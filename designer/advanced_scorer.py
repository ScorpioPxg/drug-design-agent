"""高级分子打分器 - 包装本地的 four_layer_scorer 模块

四层结构:
  L1: 分子质量 (QED/SA/Lipinski/MW/logP/TPSA/HBD/HBA + diversity)
  L2: 结合亲和力 (DeepPurpose BindingDB 深度学习模型, 替代分子对接)
  L3: ADMET安全性 (DeepChem Tox21/BBBP/ClinTox/SIDER + RDKit 规则)
  L4: 综合排名 (L1*0.20 + L2*0.50 + L3*0.20 + UniMol*0.10)

所有依赖均内置于 designer/ 目录:
  - designer/four_layer_scorer.py  (核心打分逻辑)
  - designer/scripts/              (辅助模块)
  - designer/models/               (训练好的 .pkl 模型)
"""

import json
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# 缓存的 MoleculeScorer 实例（按 target 分组）
_scorer_cache: Dict[str, object] = {}
# 缓存的 scoring 模块
_scoring_module = None


def _import_scoring_module():
    """延迟导入本地 four_layer_scorer 模块，并还原它对 os.makedirs / os.mkdir 的 monkey-patch。

    four_layer_scorer.py 在 module 顶层会重写 os.makedirs / os.mkdir，把所有 logs/ 和 result/
    目录重定向到 outputs/。这对其他模块有害，必须还原。
    """
    global _scoring_module
    if _scoring_module is not None:
        return _scoring_module

    from . import four_layer_scorer as scoring
    _scoring_module = scoring

    # 还原被改写的全局函数
    os.makedirs = scoring._original_makedirs
    os.mkdir = scoring._original_mkdir

    return scoring


def _get_scorer(target_name, target_sequence, vina_pdb_path=None, vina_hotspot=None):
    """获取（缓存）MoleculeScorer 实例"""
    key = (target_name, target_sequence, vina_pdb_path)
    if key not in _scorer_cache:
        scoring = _import_scoring_module()
        kwargs = dict(deeppurpose_target=target_name, deeppurpose_target_seq=target_sequence)
        if vina_pdb_path:
            kwargs["vina_pdb_path"] = vina_pdb_path
            kwargs["vina_hotspot"] = vina_hotspot
        _scorer_cache[key] = scoring.MoleculeScorer(**kwargs)
    return _scorer_cache[key]


def reset_cache():
    """清空打分器缓存（用于切换靶点时释放显存）"""
    global _scorer_cache
    _scorer_cache = {}


def is_available() -> bool:
    """检查四层漏斗打分器是否可用"""
    try:
        _import_scoring_module()
        return True
    except Exception:
        return False


def _serialize_value(v):
    """把 numpy / torch 标量转成 Python float，便于 JSON 序列化"""
    if v is None:
        return None
    if isinstance(v, (int, float, str, bool)):
        return v
    # numpy 标量
    if hasattr(v, "item"):
        try:
            return v.item()
        except Exception:
            pass
    return str(v)


def _serialize_row(row: Dict) -> Dict:
    """序列化一行打分结果"""
    return {k: _serialize_value(v) for k, v in row.items()}


def rank_molecules_advanced(
    smiles_list: List[str],
    target: str = "HIV-1_protease",
    target_sequence: Optional[str] = None,
    vina_pdb_path: Optional[str] = None,
    vina_hotspot: Optional[List[int]] = None,
    cif_paths: Optional[dict] = None,
) -> List[Dict]:
    """对一组 SMILES 调用四层漏斗打分，返回按 final_score 降序排列的结果

    Args:
        smiles_list: SMILES 字符串列表
        target: 靶点名称
        target_sequence: 蛋白序列（激活 L2 DeepPurpose 预测）
        vina_pdb_path: 靶标 PDB 路径（激活 L2 Vina 对接，优先于 DeepPurpose）
        vina_hotspot: hotspot 残基编号列表（Vina 口袋计算用）

    Returns:
        排序后的结果列表，每项含 L1/L2/L3/UniMol/final_score/toxicity_flags 等
    """
    if not target_sequence and not vina_pdb_path:
        raise ValueError("缺少 target_sequence 或 vina_pdb_path，无法激活 L2")

    scorer = _get_scorer(target, target_sequence or "", vina_pdb_path, vina_hotspot)
    molecules = [(f"M{i+1}", smi) for i, smi in enumerate(smiles_list)]
    results = scorer.score_batch(molecules, cif_paths=cif_paths)
    return [_serialize_row(r) for r in results]


__all__ = [
    "rank_molecules_advanced",
    "is_available",
    "reset_cache",
]
