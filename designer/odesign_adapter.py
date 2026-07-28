# -*- coding: utf-8 -*-
"""
ODesign 分子生成适配器
=======================
把 agent 的分子生成需求转成 ODesign 调用，返回 SMILES 分子列表。

核心流程：
  靶标 PDB -> 提取 hotspot(口袋残基) -> 构建 ODesign input JSON
  -> 调 ODesign 生成(3D 结构) -> CIF 转 SMILES -> RDKit 验证
  -> 返回 [{"smiles": ..., "design_reason": ..., "expected_ic50_range": ...}]

运行环境说明：
  - 本文件运行在 drug-design-agent 的 drug_design conda 环境
    （依赖：requests / RDKit / Open Babel(obabel 命令)）
  - ODesign 推理通过 `conda run -n odesign` 切到 odesign 环境执行
    （torch 2.8 + biotite + hydra），用 cwd=ODESIGN_ROOT 避免中文路径问题

接入方式（见文件末尾示例）：
  - 替换 agent/tools.py 中 design_molecules 的 LLM 生成块（约 942-959 行）
  - 替换 evolution_step 内部 _gen 的 LLM 生成块（约 1082-1091 行）
  - config.py 加 USE_ODESIGN 开关
"""

import os
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

# ===================== 配置（按实际路径修改）=====================
# ODesign 路径：优先读环境变量 ODESIGN_ROOT（.env 配置），默认相对路径 ../ODesign-main
_ROOT_DIR = Path(__file__).parent.parent  # drug-design-agent 根目录
ODESIGN_ROOT = os.environ.get(
    "ODESIGN_ROOT",
    str(_ROOT_DIR.parent / "ODesign" / "ODesign-main"),  # 默认 ../ODesign/ODesign-main
)
ODESIGN_DATA_DIR = os.path.join(ODESIGN_ROOT, "data")
ODESIGN_RESULTS_DIR = os.path.join(ODESIGN_ROOT, "outputs")
ODESIGN_CONDA_ENV = os.environ.get("ODESIGN_CONDA_ENV", "odesign")  # conda 环境名
DEFAULT_N_SAMPLE = 8                    # 一次生成几个候选

# 模态 -> ODesign 权重 / 训练配置 / chain_type / design_modality
# ligand 权重已替换为蛋白酶类微调后的权重（DDPO 训练，+2.4% Vina 提升）
# 如需切回原始权重，改为 "odesign_base_ligand_rigid"
MODALITY_INFO = {
    "ligand":       ("odesign_protease_finetuned", "train_odesign_base_ligand_rigid", "ligand",       "ligand"),
    "protein":      ("odesign_base_prot_rigid",   "train_odesign_base_prot_rigid",   "proteinChain", "protein"),
    "protein_flex": ("odesign_base_prot_flex",    "train_odesign_base_prot_flex",    "proteinChain", "protein"),
    "na":           ("odesign_base_na_rigid",     "train_odesign_base_na_rigid",     "rnaChain",     "rna"),
}

# 三字母 -> 单字母氨基酸（extract_hotspot 用）
T2O = {
    "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C", "GLN": "Q",
    "GLU": "E", "GLY": "G", "HIS": "H", "ILE": "I", "LEU": "L", "LYS": "K",
    "MET": "M", "PHE": "F", "PRO": "P", "SER": "S", "THR": "T", "TRP": "W",
    "TYR": "Y", "VAL": "V",
}


# ===================== 1. 下载 PDB =====================
def download_pdb(pdb_id, out_dir=None):
    """
    从 RCSB 下载 PDB 结构，返回本地文件路径。

    Args:
        pdb_id: PDB ID（如 "2HTQ"）
        out_dir: 保存目录，默认放 ODESIGN_DATA_DIR
    Returns:
        本地 .pdb 文件绝对路径
    """
    import requests
    out_dir = out_dir or ODESIGN_DATA_DIR
    os.makedirs(out_dir, exist_ok=True)
    url = f"https://files.rcsb.org/download/{pdb_id}.pdb"
    resp = requests.get(url, timeout=60)
    resp.raise_for_status()
    path = os.path.join(out_dir, f"{pdb_id}.pdb")
    with open(path, "w", encoding="utf-8") as f:
        f.write(resp.text)
    return path


# ===================== 2. 提取 hotspot =====================
def extract_hotspot(pdb_path, ligand_code=None, radius=10.0, chain_id=None):
    """
    从 PDB 提取结合口袋残基作为 hotspot：距配体 radius Å 内的蛋白残基。

    Args:
        pdb_path: 靶标 PDB 文件路径
        ligand_code: 配体三字母码（如 "ZMR"）。None 则取所有 HETATM 配体原子
        radius: 口袋半径（Å），默认 10
        chain_id: 只统计这条链（None 则全部链）
    Returns:
        hotspot 残基编号列表（升序），如 [118, 152, 224, ...]
    """
    from rdkit import Chem
    import numpy as np

    # 用 MolFromPDBBlock（读内容字符串）而非 MolFromPDBFile，避免中文路径问题
    with open(pdb_path, "r", encoding="utf-8", errors="ignore") as f:
        mol = Chem.MolFromPDBBlock(f.read(), removeHs=False, sanitize=False)
    if mol is None:
        return []

    # 坐标在 conformer 里（不是 atom.GetPos）
    conf = mol.GetConformer()
    lig_coords = []
    prot_atoms = []  # (pos, res_id, res_name)
    for atom in mol.GetAtoms():
        info = atom.GetPDBResidueInfo()
        if info is None:
            continue
        res_name = info.GetResidueName().strip()
        chain = info.GetChainId()
        is_het = info.GetIsHeteroAtom()
        pos = conf.GetAtomPosition(atom.GetIdx())
        if is_het and res_name not in ("HOH", "WAT"):
            if ligand_code is None or res_name == ligand_code:
                lig_coords.append([pos.x, pos.y, pos.z])
        elif not is_het:
            if chain_id is None or chain == chain_id:
                prot_atoms.append((pos, int(info.GetResidueNumber()), res_name))

    if not lig_coords or not prot_atoms:
        return []

    lig_arr = np.array(lig_coords)
    hotspot = {}  # res_id -> res_name（去重）
    for pos, res_id, res_name in prot_atoms:
        d = np.linalg.norm(lig_arr - np.array([pos.x, pos.y, pos.z]), axis=1).min()
        if d <= radius:
            hotspot[res_id] = res_name
    # 返回 [(res_id, res_name), ...]（按 res_id 排序）
    return [(r, hotspot[r]) for r in sorted(hotspot)]


# ===================== 3. 构建 input JSON =====================
def _residues_to_segments(residues):
    """把残基编号列表合并成连续段，单残基也写成 start-start（ODesign 要求）。
    如 [117,118,119,121,133] -> '117-119,121-121,133-133'"""
    if not residues:
        return ""
    residues = sorted(set(int(r) for r in residues))
    segments = []
    start = prev = residues[0]
    for r in residues[1:]:
        if r == prev + 1:
            prev = r
        else:
            segments.append(f"{start}-{prev}")
            start = prev = r
    segments.append(f"{start}-{prev}")
    return ",".join(segments)


def build_input_json(pdb_path, hotspot_res, modality="ligand",
                     binder_len=25, chain_id="A", task_name="odesign_task",
                     prot_chain_end=None):
    """
    构建 ODesign input JSON（写入 ./data/{task_name}_input.json）。
    proteinChain 用 hotspot 残基合并成段（pocket 残基），与之前跑通的 flu_na_input 一致。
    """
    _, _, chain_type, _ = MODALITY_INFO[modality]
    # proteinChain sequence：pocket 残基段（A/117-121,A/133-136,...）
    segs = _residues_to_segments(hotspot_res)
    prot_seq = ",".join(f"{chain_id}/{s}" for s in segs.split(","))
    chains = [
        {"chain_type": "proteinChain", "sequence": prot_seq},
        {"chain_type": chain_type, "sequence": f"{binder_len}-{binder_len}"},
    ]
    hotspot = ",".join(f"{chain_id}/{r}" for r in hotspot_res)
    # ref_file 用相对 ODESIGN_ROOT 的路径（如 ./data/2HTQ.pdb）
    if os.path.isabs(pdb_path):
        try:
            rel_pdb = os.path.relpath(pdb_path, ODESIGN_ROOT).replace("\\", "/")
        except ValueError:
            rel_pdb = pdb_path
    else:
        rel_pdb = pdb_path
    if not rel_pdb.startswith(("./", "/", "\\")):
        rel_pdb = "./" + rel_pdb
    task = {
        "name": task_name,
        "ref_file": rel_pdb,
        "chains": chains,
        "hotspot": hotspot,
        "center_method": "hotspot_center",
    }
    rel_path = f"./data/{task_name}_input.json"
    abs_path = os.path.join(ODESIGN_DATA_DIR, f"{task_name}_input.json")
    with open(abs_path, "w", encoding="utf-8") as f:
        json.dump([task], f, ensure_ascii=False, indent=2)
    return rel_path


# ===================== 4. 调 ODesign 推理 =====================
def run_odesign(input_json_rel, modality="ligand", task_name="odesign_task",
                n_sample=DEFAULT_N_SAMPLE, partial_diff=False, snr=0.1,
                timeout=1800, verbose=False, seed=42):
    """
    调 ODesign 推理生成。用 conda run -n odesign + cwd=ODESIGN_ROOT。

    Args:
        input_json_rel: input JSON 相对 ODESIGN_ROOT 的路径（如 ./data/x_input.json）
        modality: ligand / protein / protein_flex / na
        task_name: 任务名（结果在 ODESIGN_ROOT/results/{task_name}/）
        n_sample: 生成几个候选
        partial_diff: 是否用 partial diffusion（迭代优化，从已有结构优化）
        snr: partial_diff 的噪声强度（默认 0.1）
    Returns:
        生成的 .cif 文件绝对路径列表
    """
    weight, exp_cfg, _, design_modality = MODALITY_INFO[modality]
    cmd = [
        "conda", "run", "-n", ODESIGN_CONDA_ENV, "--no-capture-output",
        "python", "scripts/inference.py",
        f"exp={exp_cfg}",
        "data_root_dir=./data",
        "ckpt_root_dir=./ckpt",
        f"exp.infer_model_name={weight}",
        f"exp.design_modality={design_modality}",
        f"exp.input_json_path={input_json_rel}",
        f"exp.exp_name={task_name}",
        f"+seeds=[{seed}]",
        f"exp.model.sample_diffusion.N_sample={n_sample}",
        "exp.use_msa=false",
        "exp.num_workers=0",
    ]
    if partial_diff:
        # partial diffusion：从已有结构加少量噪声去噪，用于迭代优化
        cmd += [
            "exp.model.inference_noise_schedulers.coordinate.partial_diffusion.enable=true",
            f"exp.model.inference_noise_schedulers.coordinate.partial_diffusion.snr={snr}",
        ]
    result = subprocess.run(
        cmd, cwd=ODESIGN_ROOT, capture_output=True, timeout=timeout
    )
    stdout = result.stdout.decode('latin-1', errors='replace') if result.stdout else ''
    stderr = result.stderr.decode('latin-1', errors='replace') if result.stderr else ''
    if verbose:
        # 只打印关键行（Hotspot/succeeded/N_token/Results saved），过滤 CCD warnings
        for line in stdout.splitlines():
            ls = line.strip()
            if any(k in ls for k in ["Hotspot", "succeeded", "N_token", "N_atom", "N_asym", "Error", "error", "Traceback", "Results saved"]):
                print(f"[ODesign推理] {ls}", flush=True)
        if result.returncode != 0:
            print("[run_odesign][stderr]", stderr[-1000:], flush=True)
    # 收集结果（results/{task_name}/ 下的 .cif）
    result_dir = os.path.join(ODESIGN_RESULTS_DIR, task_name)
    cif_files = sorted(Path(result_dir).glob("**/*.cif"))
    return [str(p) for p in cif_files]


# ===================== 5. CIF 转 SMILES =====================
def cif_to_smiles(cif_path, out_dir=None):
    """
    把 ODesign 生成的 .cif 里的配体转成 SMILES。
    先用 biotite(odesign 环境) 提取配体（hetero，非蛋白/非水），再 obabel 转 SMILES。
    Returns:
        SMILES 字符串列表（一个 cif 可能含多个配体）
    """
    helper = os.path.join(os.path.dirname(__file__), "_extract_ligand.py")
    result = subprocess.run(
        ["conda", "run", "-n", ODESIGN_CONDA_ENV, "--no-capture-output",
         "python", helper, cif_path],
        capture_output=True, timeout=180,
    )
    stdout = result.stdout.decode('latin-1', errors='replace') if result.stdout else ''
    smiles = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        smi = line.split()[0]
        if smi:
            smiles.append(smi)
    return smiles


# ===================== 6. RDKit 验证 =====================
def validate_smiles(smiles_list):
    """RDKit 验证 SMILES 是否可解析，返回有效列表。"""
    from rdkit import Chem
    valid = []
    for s in smiles_list:
        if not s:
            continue
        try:
            if Chem.MolFromSmiles(s) is not None:
                valid.append(s)
        except Exception:
            continue
    return valid


# ===================== 7. 主接口 =====================
def generate_molecules(
    target,
    target_sequence="",
    binding_site="",
    pdb_id=None,
    pdb_path=None,
    ligand_code=None,
    hotspot_residues=None,
    chain_id="A",
    modality="ligand",
    binder_len=25,
    num_molecules=DEFAULT_N_SAMPLE,
    seed_smiles=None,
    context=None,
    verbose=False,
):
    """
    ODesign 分子生成统一接口（给 agent/tools.py 调用）。

    Args:
        target: 靶点名（如 "HIV-1 protease"）
        target_sequence: 靶标氨基酸序列（保留参数，ODesign 主要用 PDB 结构）
        binding_site: 结合位点描述（文本，保留）
        pdb_id: 靶标 PDB ID（无 pdb_path 时用它下载）
        pdb_path: 已有靶标 PDB 路径（优先于 pdb_id）
        ligand_code: PDB 里的配体三字母码（用于提取 hotspot，如 "ZMR"）
        hotspot_residues: 已知的 hotspot 残基编号列表（不给则自动提取）
        chain_id: 靶标蛋白链 ID
        modality: ligand / protein / protein_flex / na
        binder_len: binder 长度
        num_molecules: 生成个数
        seed_smiles: 种子分子（迭代时用，配合 partial_diff）
        context: 迭代上下文（含 best_smiles / generation / hypothesis）
    Returns:
        [{"smiles": ..., "design_reason": ..., "expected_ic50_range": ...}]
        结构与原 LLM 生成一致，下游 score_molecules_advanced 直接可用
    """
    # 1. 获取靶标 PDB
    gen_tag = f"gen={context.get('generation', '?')}" if context else "de novo"
    use_partial = False  # partial_diff 暂禁用（未实现传 best 3D 结构，开了会生成 0 个 CIF）
    print(f"[ODesign][{gen_tag}] 开始: target={target}, pdb_id={pdb_id}, modality={modality}, "
          f"binder_len={binder_len}, N={num_molecules}, partial_diff={use_partial}", flush=True)
    if not pdb_path and pdb_id:
        print(f"[ODesign][{gen_tag}] 下载 PDB: {pdb_id}", flush=True)
        pdb_path = download_pdb(pdb_id, ODESIGN_DATA_DIR)
    if not pdb_path or not os.path.exists(pdb_path):
        raise ValueError("需要靶标 PDB 结构：请提供 pdb_path 或 pdb_id")

    # 2. 提取 / 使用 hotspot（统一为 list of (res_id, res_name)）
    if hotspot_residues:
        # LLM 传的可能是 list of int，转成 (int, "")
        if not isinstance(hotspot_residues[0], (tuple, list)):
            hotspot_residues = [(int(r), "") for r in hotspot_residues]
    if not hotspot_residues:
        # auto: 按 generation 换口袋（不同半径 + 随机子集），让 auto 真正换口袋
        gen = context.get("generation", 1) if context else 1
        radius = [8.0, 10.0, 12.0, 15.0][(gen - 1) % 4]  # 换半径：8/10/12/15Å 循环
        all_hs = extract_hotspot(pdb_path, ligand_code, radius=radius, chain_id=chain_id)
        import random
        random.seed(gen * 42 + 7)
        ratio = 0.6 + 0.1 * ((gen - 1) % 4)  # 子集比例：0.6/0.7/0.8/0.9
        hotspot_residues = sorted(random.sample(all_hs, max(5, int(len(all_hs) * ratio))), key=lambda x: x[0])
        print(f"[ODesign][{gen_tag}] auto 换口袋: radius={radius}Å, 子集={len(hotspot_residues)}/{len(all_hs)}", flush=True)
    if not hotspot_residues:
        raise ValueError("未能提取 hotspot 口袋残基，请检查 ligand_code 或手动传入 hotspot_residues")
    # 显示带类型的 hotspot（前 15 个）
    hs_display = ",".join(f"{r}:{n}" if n else str(r) for r, n in hotspot_residues[:15])
    print(f"[ODesign][{gen_tag}] hotspot: {len(hotspot_residues)} 残基, PDB={os.path.basename(pdb_path)}, 前15: {hs_display}", flush=True)

    # 3. 任务名 + 构建 input JSON
    safe_target = "".join(c if c.isalnum() else "_" for c in target)[:20]
    task_name = f"{safe_target}_{os.getpid()}_gen{context.get('generation', 0)}" if context else f"{safe_target}_{os.getpid()}"
    input_rel = build_input_json(
        pdb_path, [r for r, _ in hotspot_residues], modality, binder_len, chain_id, task_name
    )
    print(f"[ODesign][{gen_tag}] input JSON: {input_rel}", flush=True)

    # 4. 调 ODesign 生成（每代不同 seed，避免相同分子；verbose=True 打印推理关键日志）
    seed = (context.get("generation", 1) * 42 + 7) if context else 42
    print(f"[ODesign][{gen_tag}] 调 ODesign 推理 (N_sample={num_molecules}, partial_diff={use_partial}, seed={seed})...", flush=True)
    cif_files = run_odesign(
        input_rel, modality, task_name, num_molecules,
        partial_diff=use_partial, verbose=True, seed=seed,
    )
    print(f"[ODesign][{gen_tag}] ODesign 完成, 生成 {len(cif_files)} 个 CIF", flush=True)

    # 5. CIF -> SMILES（保留 CIF 路径，方案 B 用 ODesign 3D 做 Vina）
    smiles_cif = []  # [(smiles, cif_path), ...]
    for cif in cif_files:
        try:
            smis = cif_to_smiles(cif)
            for smi in smis:
                smiles_cif.append((smi, cif))
        except Exception as e:
            print(f"[ODesign][{gen_tag}] CIF转SMILES失败 {cif}: {e}", flush=True)

    # 6. RDKit 验证 + 去重 + 限数量（保留 CIF 路径）
    from rdkit import Chem as _Chem
    _seen = set()
    result_pairs = []
    for smi, cif in smiles_cif:
        if smi not in _seen:
            try:
                if _Chem.MolFromSmiles(smi) is not None:
                    _seen.add(smi)
                    result_pairs.append((smi, cif))
            except Exception:
                continue
        if len(result_pairs) >= num_molecules:
            break
    smiles_list = [s for s, _ in result_pairs]
    print(f"[ODesign][{gen_tag}] 有效 SMILES: {len(smiles_list)}", flush=True)
    for i, s in enumerate(smiles_list):
        print(f"[ODesign][{gen_tag}] 分子{i+1}: {s}", flush=True)

    # 8. 返回（结构与原 LLM 生成一致）
    design_reason = (
        f"ODesign {modality} 生成，hotspot 残基 {hotspot_residues[:5]}...，"
        f"基于 {os.path.basename(pdb_path)} 结构"
    )
    hotspot_str = ",".join(f"{r}:{n}" if n else str(r) for r, n in hotspot_residues)
    print(f"[ODesign][{gen_tag}] 返回 hotspot_str={hotspot_str[:100]!r} (len={len(hotspot_str)})", flush=True)
    return [
        {
            "smiles": s,
            "design_reason": design_reason,
            "expected_ic50_range": "",
            "hotspot_residues": hotspot_str,
            "cif_path": c,
        }
        for s, c in result_pairs
    ]


# ===================== 8. 接入 agent/tools.py 示例 =====================
#
# 【接入 design_molecules（tools.py 约 942-959 行）】
#   原来：
#     llm = ChatOpenAI(...); resp = llm.invoke(prompt); molecules = json.loads(...)
#   改为：
#     from config import USE_ODESIGN
#     if USE_ODESIGN:
#         from designer.odesign_adapter import generate_molecules
#         molecules = generate_molecules(
#             target=target, target_sequence=target_sequence,
#             pdb_id=best_pdb_id,               # search_pdb 返回的 best_pdb_id
#             ligand_code=ligand_code,           # 已知配体码（可选，用于提取 hotspot）
#             hotspot_residues=hotspot_residues, # 或自动提取
#             modality="ligand", num_molecules=8,
#         )
#     else:
#         ... 原 LLM 生成 ...
#
# 【接入 evolution_step 的 _gen（tools.py 约 1082-1091 行）】
#     def _gen(experience, best_ever_smiles, best_ever_score, hypothesis, gen):
#         if USE_ODESIGN:
#             mols = generate_molecules(
#                 target=target, pdb_id=best_pdb_id,
#                 modality="ligand", num_molecules=smiles_per_gen,
#                 context={"best_smiles": best_ever_smiles, "generation": gen,
#                          "hypothesis": hypothesis, "experience": experience},
#             )
#             return [m["smiles"] for m in mols]
#         ... 原 LLM 生成 ...
#
# 【config.py 加开关】
#     USE_ODESIGN = True   # False 回退原 LLM 生成


if __name__ == "__main__":
    # 简单自测（需要你提供一个有配体的 PDB，如 NA 2HTQ + ZMR）
    test_pdb = download_pdb("2HTQ") if len(os.sys.argv) > 1 else None
    if test_pdb:
        hs = extract_hotspot(test_pdb, ligand_code="ZMR")
        print("hotspot residues:", hs[:20], "...")
        print("test download+extract OK. (generate_molecules 需 ODesign 权重)")
