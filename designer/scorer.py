"""多目标分子打分器"""

from typing import List, Tuple
from rdkit import Chem
from rdkit.Chem import Descriptors, QED, Crippen, Lipinski


def score_molecule(smiles: str, target_sequence: str = "") -> dict:
    """
    对单个分子进行多维度打分 (L1-L4 简化版)

    返回 dict 含各层得分和综合分
    """
    if not smiles:
        return {"smiles": smiles or "", "error": "空SMILES", "final_score": 0}
    try:
        mol = Chem.MolFromSmiles(str(smiles))
    except Exception:
        return {"smiles": str(smiles), "error": "RDKit解析异常", "final_score": 0}
    if mol is None:
        return {"smiles": str(smiles), "error": "无效SMILES", "final_score": 0}

    l1 = _score_l1_molecular_quality(mol)
    l2 = _score_l2_binding_placeholder(smiles, target_sequence)
    l3 = _score_l3_admet(mol)
    l4 = _score_l4_drug_likeness(mol)

    final = l1 * 0.20 + l2 * 0.50 + l3 * 0.20 + l4 * 0.10

    return {
        "smiles": smiles,
        "final_score": round(final, 4),
        "l1_molecular_quality": round(l1, 4),
        "l2_binding": round(l2, 4),
        "l3_admet": round(l3, 4),
        "l4_drug_likeness": round(l4, 4),
        "mw": round(Descriptors.MolWt(mol), 1),
        "logp": round(Crippen.MolLogP(mol), 2),
        "qed": round(QED.qed(mol), 3),
    }


def _score_l1_molecular_quality(mol) -> float:
    """L1: 分子质量评分 (0-1)"""
    mw = Descriptors.MolWt(mol)
    logp = Crippen.MolLogP(mol)
    qed = QED.qed(mol)
    tpsa = Descriptors.TPSA(mol)
    hbd = Lipinski.NumHDonors(mol)
    hba = Lipinski.NumHAcceptors(mol)

    # MW: 150-600 理想
    mw_score = 1.0 if 150 <= mw <= 600 else max(0, 1 - abs(mw - 375) / 500)
    # logP: -0.5 ~ 4 理想
    logp_score = 1.0 if -0.5 <= logp <= 4 else max(0, 1 - abs(logp - 1.75) / 6)
    # TPSA: 20-140 理想
    tpsa_score = 1.0 if 20 <= tpsa <= 140 else max(0, 1 - abs(tpsa - 80) / 120)
    # HBD: <=4
    hbd_score = 1.0 if hbd <= 4 else max(0, 1 - (hbd - 4) * 0.2)
    # HBA: 1-10
    hba_score = 1.0 if 1 <= hba <= 10 else max(0, 1 - abs(hba - 5.5) / 10)

    return qed * 0.25 + mw_score * 0.15 + logp_score * 0.15 + tpsa_score * 0.15 + hbd_score * 0.15 + hba_score * 0.15


def _score_l2_binding_placeholder(smiles: str, target_seq: str) -> float:
    """L2: 靶点结合评分 (占位，需 DeepPurpose)"""
    return 0.5  # 中性占位值


def _score_l3_admet(mol) -> float:
    """L3: ADMET安全性简化评分 (0-1)"""
    # 简化版：基于结构警报
    mw = Descriptors.MolWt(mol)
    logp = Crippen.MolLogP(mol)
    tpsa = Descriptors.TPSA(mol)

    score = 0.8  # 基础分
    if mw > 500:
        score -= 0.15
    if logp > 5:
        score -= 0.15
    if tpsa < 40:
        score -= 0.1
    if tpsa > 140:
        score -= 0.1
    return max(0, min(1, score))


def _score_l4_drug_likeness(mol) -> float:
    """L4: 药物相似度 (0-1)"""
    return QED.qed(mol)


def rank_molecules(smiles_list: List[str], target_seq: str = "") -> List[dict]:
    """对分子列表打分并排名"""
    results = []
    for smi in smiles_list:
        r = score_molecule(smi, target_seq)
        if "error" not in r:
            results.append(r)

    results.sort(key=lambda x: x["final_score"], reverse=True)
    # 添加排名
    for i, r in enumerate(results):
        r["rank"] = i + 1

    return results
