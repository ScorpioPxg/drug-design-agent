"""RDKit 分子过滤器 —— 类药性筛选"""

from typing import List, Tuple
from rdkit import Chem
from rdkit.Chem import Descriptors, QED, Crippen, Lipinski


def is_valid_molecule(smiles: str) -> bool:
    """检查SMILES是否有效"""
    if not smiles:
        return False
    try:
        mol = Chem.MolFromSmiles(str(smiles))
        return mol is not None
    except Exception:
        return False


def calculate_properties(smiles: str) -> dict:
    """计算分子基本性质"""
    if not smiles:
        return {}
    try:
        mol = Chem.MolFromSmiles(str(smiles))
        if mol is None:
            return {}
        return {
            "mw": Descriptors.MolWt(mol),
            "logp": Crippen.MolLogP(mol),
            "qed": QED.qed(mol),
            "tpsa": Descriptors.TPSA(mol),
            "hbd": Lipinski.NumHDonors(mol),
            "hba": Lipinski.NumHAcceptors(mol),
            "rot_bonds": Descriptors.NumRotatableBonds(mol),
            "rings": Descriptors.RingCount(mol),
        }
    except Exception:
        return {}


def druglike_filter(smiles: str) -> Tuple[bool, str]:
    """
    类药性过滤 (Lipinski + QED + SA)
    返回 (通过/不通过, 原因)
    """
    if not smiles:
        return False, "空SMILES"
    try:
        mol = Chem.MolFromSmiles(str(smiles))
    except Exception:
        return False, "RDKit解析异常"
    if mol is None:
        return False, "无效SMILES"

    props = calculate_properties(smiles)
    if not props:
        return False, "无法计算性质"

    # Lipinski 五规则
    violations = 0
    if props["mw"] > 500:
        violations += 1
    if props["logp"] > 5:
        violations += 1
    if props["hbd"] > 5:
        violations += 1
    if props["hba"] > 10:
        violations += 1
    if violations >= 2:
        return False, f"Lipinski违规 {violations} 条"

    # QED 成药性
    if props["qed"] < 0.2:
        return False, f"QED过低 ({props['qed']:.2f})"

    # MW范围
    if props["mw"] < 150 or props["mw"] > 700:
        return False, f"MW超出范围 ({props['mw']:.0f})"

    return True, "通过"


def filter_molecules(smiles_list: List[str]) -> List[str]:
    """批量过滤，返回通过筛选的SMILES"""
    passed = []
    for smi in smiles_list:
        if not smi:
            continue
        ok, reason = druglike_filter(smi)
        if ok:
            passed.append(smi)
    print(f"[Filter] {len(smiles_list)} 个分子 → {len(passed)} 个通过类药性筛选")
    return passed
