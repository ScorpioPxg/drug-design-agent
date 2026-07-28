"""
AI Drug Molecule Scoring System (Four-Layer Funnel)

Four layers:
  L1: Molecular Quality (QED/SA/Lipinski/MW/logP/TPSA/HBD/HBA + diversity)
  L2: Binding Affinity (DeepPurpose BindingDB model)
  L3: ADMET Safety (DeepChem Tox21/BBBP/ClinTox/SIDER + RDKit rules)
  L4: Aggregated Ranking (L1*0.20 + L2*0.50 + L3*0.20 + UniMol*0.10)

All model files use paths relative to this file, no hard-coded absolute paths.

Usage:
    from designer.four_layer_scorer import MoleculeScorer
    scorer = MoleculeScorer()
    result = scorer.score_one("CC(=O)Oc1ccccc1C(=O)O")
"""

import argparse
import csv
import math
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import torch

# 重定向第三方库产生的 logs/ 和 result/ 到 outputs/
_OUTPUT_DIR = Path(__file__).parent / "outputs"
_original_makedirs = os.makedirs
_original_mkdir = os.mkdir

def _is_trash_dir(path: str) -> bool:
    """判断是否是第三方库产生的 logs/ 或 result/ 目录"""
    p = os.path.normpath(path)
    name = os.path.basename(p)
    return name in ("logs", "result")

def _redirected_makedirs(path, *args, **kwargs):
    if _is_trash_dir(str(path)):
        path = str(_OUTPUT_DIR / os.path.basename(os.path.normpath(path)))
    return _original_makedirs(path, *args, **kwargs)

def _redirected_mkdir(path, *args, **kwargs):
    if _is_trash_dir(str(path)):
        path = str(_OUTPUT_DIR / os.path.basename(os.path.normpath(path)))
    return _original_mkdir(path, *args, **kwargs)

os.makedirs = _redirected_makedirs
os.mkdir = _redirected_mkdir

from rdkit import Chem
from rdkit.Chem import (
    Descriptors,
    Lipinski,
    QED,
    rdFingerprintGenerator,
)
from rdkit.DataStructs import TanimotoSimilarity


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 工具函数
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def tanimoto(smi_a: str, smi_b: str) -> float:
    mol_a, mol_b = Chem.MolFromSmiles(smi_a), Chem.MolFromSmiles(smi_b)
    if mol_a is None or mol_b is None:
        return 0.0
    fpg = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048)
    return TanimotoSimilarity(fpg.GetFingerprint(mol_a), fpg.GetFingerprint(mol_b))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Layer 1: 分子质量评分
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# 毒性预警 SMARTS
TOXIC_SMARTS = {
    # ── 高优先级: DNA反应性/致癌 ──
    "亚硝胺(N-亚硝基,强致癌)":   "[#7]-[#7]=[#8]",
    "氮芥(烷化剂)":              "N(CCCl)CCCl",
    "硫芥(糜烂性毒剂)":          "SCCCl",
    "环氧化物(烷化)":            "C1OC1",
    "硫酸二甲酯(强烷化剂)":      "COS(=O)(=O)OC",
    "氯甲酸酯(烷化剂)":          "ClC(=O)O[#6]",
    "卤代乙酰(催泪/烷化)":       "[F,Cl,Br,I]CC(=O)",
    "磺酸酯(潜在烷化剂)":        "[SX4](=O)(=O)O[#6]",
    "氮丙啶(高活性烷化剂)":      "C1CN1",
    "β-丙内酯(致癌)":           "O=C1CCO1",
    "卤代醚(致癌,BCME类)":       "[Cl,Br]COC[Cl,Br]",
    "炔丙基卤(高反应性)":        "C#CC[Cl,Br,I]",
    "烯丙基卤(反应性)":          "C=CC[Cl,Br,I]",
    # ── 高优先级: 神经毒/急性毒 ──
    "有机磷酸酯(神经毒)":        "[P](=O)([O,N])([F,Cl,Br,I])[#6]",
    "叠氮基(爆炸性/毒)":         "[#7-]=[#7+]=[#7-]",
    "联吡啶季铵盐(百草枯类)":    "[n+]1ccc(cc1)-c2cc[n+]cc2",
    # ── 中优先级: 器官毒性/致癌 ──
    "Michael受体(αβ不饱和酮)":  "C=C[CX3](=O)",
    "甲醛/活性醛":               "[CX3H2](=O)",
    "醛基_反应性":               "[CX3H1](=O)[#6]",
    "异氰酸酯(呼吸致敏)":        "[NX2]=C=[OX1]",
    "异硫氰酸酯(致敏)":          "[NX2]=C=[SX1]",
    "丙烯酰胺(神经毒)":           "[CH2]=[CH]C(=O)N",
    "醌类(氧化应激)":            "O=c1[cX3]=c([cX3])[cX3]=c([cX3])c1=O",
    "硫脲(肝毒)":                "NC(=S)N",
    "硫代乙酰胺(肝毒)":          "CC(=S)N",
    "肼类(肝毒/致癌)":           "[#7X3H2][#7X3H1,#7X3H2]",
    "芳基肼(致癌)":              "[NX3]([NX3])[c]",
    "苯胺_卤代(致癌)":           "Nc1ccc([Cl,Br])cc1",
    "苯胺_N-烷基(致癌)":         "[#6]N([#6])c1ccccc1",
    "硝基芳香(致突变)":          "[NX3](=O)=Oc1ccccc1",
    "偶氮基(潜在致癌)":          "[c]~[NX2]=[NX2]~[c]",
    # ── 中优先级: 发育/生殖毒 ──
    "邻苯二甲酰亚胺(致畸)":       "O=C1C2=C(C=CC=C2)C(=O)N1",
    # ── 低优先级: 环境持久性/慢毒 ──
    "多环芳烃_4环+(致癌)":       "c1ccc2c(c1)ccc1c2cccc1",
    "多氯联苯(环境毒素)":        "Clc1c(Cl)c(Cl)c(Cl)c(Cl)c1",
    "多氯二噁英/呋喃(TCDD类)":   "Clc1cc2Oc3cc(Cl)c(Cl)cc3Oc2cc1Cl",
    "多卤代烃_3+":               "[CX4]([Cl,Br,I])([Cl,Br,I])[Cl,Br,I]",
    "磺酰卤(反应性)":            "[SX4](=O)(=O)[Cl,Br]",
    "酸酐(反应性)":              "[CX3](=O)O[CX3](=O)",
}
# 严重毒性基团: 命中任意一条 → L3上限0.35
TOXIC_SEVERE = {
    "亚硝胺(N-亚硝基,强致癌)", "氮芥(烷化剂)", "硫芥(糜烂性毒剂)",
    "硫酸二甲酯(强烷化剂)", "氯甲酸酯(烷化剂)",
    "卤代醚(致癌,BCME类)", "有机磷酸酯(神经毒)", "叠氮基(爆炸性/毒)",
    "多氯二噁英/呋喃(TCDD类)", "甲醛/活性醛",
    "联吡啶季铵盐(百草枯类)", "无机氰化物(急性剧毒)",
}
# 重金属原子: 命中任意一个 → L3上限0.25
HEAVY_METALS = {80, 82, 33, 48, 50, 51, 81}  # Hg, Pb, As, Cd, Sn, Sb, Tl
# 碱金属: 与C≡N组合 → 无机氰化物
ALKALI_METALS = {3, 11, 19, 37, 55}  # Li, Na, K, Rb, Cs


class Layer1Scorer:
    """分子质量评分: QED / SA / Lipinski / MW / logP / TPSA / HBD / HBA"""

    WEIGHTS = {
        "qed": 0.20, "sa": 0.15, "lipinski": 0.15,
        "mw": 0.12, "logp": 0.12, "tpsa": 0.10,
        "hbd": 0.08, "hba": 0.08,
    }

    @staticmethod
    def properties(smiles: str) -> Dict:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return {"valid": 0, "error": "invalid_smiles"}

        mw      = Descriptors.MolWt(mol)
        logp    = Descriptors.MolLogP(mol)
        tpsa    = Descriptors.TPSA(mol)
        hbd     = Lipinski.NumHDonors(mol)
        hba     = Lipinski.NumHAcceptors(mol)
        rot     = Lipinski.NumRotatableBonds(mol)
        heavy   = mol.GetNumHeavyAtoms()
        rings   = Lipinski.RingCount(mol)
        arom    = Lipinski.NumAromaticRings(mol)
        charge  = Chem.GetFormalCharge(mol)
        csp3    = Descriptors.FractionCSP3(mol)
        qed     = QED.qed(mol)
        bertz   = Descriptors.BertzCT(mol)
        lv      = sum([mw > 500, logp > 5, hbd > 5, hba > 10])

        # SA (片段计数法)
        hetero = sum(1 for a in mol.GetAtoms() if a.GetAtomicNum() not in (6, 1))
        halogen = sum(1 for a in mol.GetAtoms() if a.GetAtomicNum() in (9, 17, 35, 53))
        sa_pen = (max(0, rings - 3) * 0.15 + max(0, arom - 2) * 0.10
                  + max(0, rot - 6) * 0.08 + max(0, hetero - 6) * 0.06
                  + halogen * 0.05 + max(0, heavy - 35) * 0.02)
        sa = clamp(0.95 - sa_pen)

        return {
            "valid": 1, "mw": round(mw, 2), "logp": round(logp, 3),
            "tpsa": round(tpsa, 2), "hbd": hbd, "hba": hba,
            "rotatable_bonds": rot, "heavy_atoms": heavy,
            "rings": rings, "aromatic_rings": arom,
            "formal_charge": charge, "fraction_csp3": round(csp3, 4),
            "lipinski_violations": lv, "qed": round(qed, 4),
            "sa": round(sa, 4), "bertz": round(bertz, 2),
        }

    @classmethod
    def score(cls, smiles: str, all_smiles: Optional[List[str]] = None) -> Dict:
        props = cls.properties(smiles)
        if not props.get("valid"):
            return {**props, "layer1_score": 0.0, "diversity": 0.0}

        sub = {}
        sub["qed"]     = props["qed"]
        sub["sa"]      = props["sa"]
        sub["lipinski"] = clamp(1.0 - props["lipinski_violations"] / 4.0)

        mw = props["mw"]
        # MW: 150-600满分(药物常见区间), 600-800缓降, <150逐步降
        sub["mw"] = (0.1 if mw < 50 else 0.5 + 0.5 * (mw - 50) / 100 if mw < 150
                     else 1.0 if mw <= 600 else 1.0 - (mw - 600) / 200 * 0.4 if mw <= 800 else 0.2)

        lp = props["logp"]
        # logP: -0.5~4满分, 4~6缓降到0.5, >6继续降
        sub["logp"] = (0.3 if lp < -2 else 0.5 + 0.5 * (lp + 2) / 1.5 if lp < -0.5
                       else 1.0 if lp <= 4 else 1.0 - (lp - 4) / 2 * 0.4 if lp <= 6 else 0.3)

        tp = props["tpsa"]
        # TPSA: 20-140满分, 140-200缓降
        sub["tpsa"] = (0.4 if tp < 20 else 1.0 if tp <= 140
                       else 1.0 - (tp - 140) / 60 * 0.5 if tp <= 200 else 0.3)

        sub["hbd"] = clamp(1.0 - max(0, props["hbd"] - 4) / 5.0)
        # HBA: 1-10满分, 10-16缓降
        sub["hba"] = (0.3 if props["hba"] < 1 else 1.0 if props["hba"] <= 10
                      else clamp(1.0 - (props["hba"] - 10) / 6.0))

        l1 = clamp(sum(sub[k] * cls.WEIGHTS[k] for k in cls.WEIGHTS))

        # 多样性
        div = 0.0
        if all_smiles and len(all_smiles) > 1:
            sims = [tanimoto(smiles, o) for o in all_smiles if o != smiles]
            div = clamp(1.0 - sum(sims) / len(sims)) if sims else 1.0

        return {**props, "layer1_score": round(l1, 4), "diversity": round(div, 4)}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Layer 2: DeepPurpose 结合亲和力预测 (替代分子对接)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━



# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Layer 3: ADMET预测
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Layer 3: ADMET预测 (DeepChem模型 + RDKit规则混合)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class Layer3Scorer:
    """ADMET预测: DeepChem训练模型 (Tox21/BBBP/ClinTox/SIDER) + RDKit规则补充"""

    def __init__(self):
        self._models = None

    @property
    def models(self):
        if self._models is None:
            self._models = self._load_models()
        return self._models

    @staticmethod
    def _load_models() -> Dict:
        import pickle
        # 模型路径：designer/models/admet/
        model_dir = Path(__file__).parent / "models" / "admet"
        models = {}
        for name in ["tox21", "bbbp", "clintox", "sider"]:
            path = model_dir / f"{name}.pkl"
            if path.exists():
                with open(path, "rb") as f:
                    data = pickle.load(f)
                    models[name] = data
        return models

    @staticmethod
    def _fp(smiles: str) -> "np.ndarray":
        fpg = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=1024)
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return np.zeros(1024, dtype=np.float32)
        return np.array(fpg.GetFingerprintAsNumPy(mol), dtype=np.float32).reshape(1, -1)

    def predict_tox21(self, smiles: str) -> Dict:
        """Tox21: 12个核受体+应激反应毒性任务"""
        m = self.models.get("tox21")
        if m is None:
            return {}
        fp = self._fp(smiles)
        probs = m["model"].predict_proba(fp) if hasattr(m["model"], "predict_proba") else None
        if probs is None:
            return {}
        # 提取每个任务的毒性概率(类别1)
        results = {}
        for i, task in enumerate(m["meta"]["tasks"]):
            if isinstance(probs, list) and i < len(probs):
                prob = probs[i][0][1] if probs[i].shape[1] > 1 else probs[i][0][0]
                results[task] = round(float(prob), 4)
        return results

    def predict_bbbp(self, smiles: str) -> float:
        """BBB穿透性"""
        m = self.models.get("bbbp")
        if m is None:
            return 0.5
        fp = self._fp(smiles)
        prob = m["model"].predict_proba(fp)[0][1]
        return round(float(prob), 4)

    def predict_clintox(self, smiles: str) -> Dict:
        """临床毒性: FDA批准状态 + 临床试验毒性"""
        m = self.models.get("clintox")
        if m is None:
            return {}
        fp = self._fp(smiles)
        probs = m["model"].predict_proba(fp)
        results = {}
        for i, task in enumerate(m["meta"]["tasks"]):
            results[task] = round(float(probs[i][0][1]), 4) if probs[i].shape[1] > 1 else 0.0
        return results

    def predict_sider(self, smiles: str) -> Dict:
        """SIDER: 27个副作用类别"""
        m = self.models.get("sider")
        if m is None:
            return {}
        fp = self._fp(smiles)
        probs = m["model"].predict_proba(fp)
        results = {}
        for i, task in enumerate(m["meta"]["tasks"]):
            prob = probs[i][0][1] if probs[i].shape[1] > 1 else probs[i][0][0]
            if prob > 0.8:  # 只返回高置信度副作用
                results[task] = round(float(prob), 4)
        return results

    def score(self, smiles: str) -> Dict:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return {"admet_score": 0.0, "toxicity_count": 0, "toxicity_flags": "invalid"}

        # ── DeepChem模型预测 ──
        # Tox21毒性
        tox21 = self.predict_tox21(smiles)
        tox21_risk = sum(tox21.values()) / max(len(tox21), 1) if tox21 else 0.5

        # BBB穿透
        bbb_p = self.predict_bbbp(smiles)

        # ClinTox临床毒性
        clintox = self.predict_clintox(smiles)
        ct_tox = clintox.get("CT_TOX", 0.5)

        # SIDER副作用
        sider = self.predict_sider(smiles)
        sider_risk = sum(sider.values()) / max(len(sider), 1) if sider else 0.0

        # ── RDKit规则补充 ──
        # 溶解度 (ESOL)
        lp, mw, tp = Descriptors.MolLogP(mol), Descriptors.MolWt(mol), Descriptors.TPSA(mol)
        sol = 0.16 - 0.63 * lp - 0.0062 * mw + 0.066 * tp / 100

        # hERG风险 (规则)
        arom, rot = Lipinski.NumAromaticRings(mol), Lipinski.NumRotatableBonds(mol)
        herg = clamp(0.15 * (mw > 350) + 0.1 * (mw > 500) + 0.15 * (lp > 3)
                     + 0.1 * (lp > 5) + 0.15 * (arom >= 2) + 0.1 * (rot > 5))

        # SMARTS毒性基团
        tox_smarts = {}
        for name, smarts in TOXIC_SMARTS.items():
            pat = Chem.MolFromSmarts(smarts)
            if pat and mol.HasSubstructMatch(pat):
                tox_smarts[name] = len(mol.GetSubstructMatches(pat))

        # CYP风险
        hba_val = Lipinski.NumHAcceptors(mol)
        cyp3a4 = clamp(0.2 * (mw > 400) + 0.2 * (lp > 3)
                       + 0.2 * (arom >= 3) + 0.1 * (hba_val > 5))
        cyp2d6 = clamp(0.2 * (lp > 2.5) + 0.2 * (arom >= 2)
                       + 0.1 * (Descriptors.NumAliphaticRings(mol) > 0))

        # ── 重金属/碱金属检测 ──
        has_heavy_metal = any(a.GetAtomicNum() in HEAVY_METALS for a in mol.GetAtoms())
        has_alkali = any(a.GetAtomicNum() in ALKALI_METALS for a in mol.GetAtoms())

        # ── 特殊检测: 无机氰化物 (C≡N + 小分子或碱金属) ──
        cn_mol = Chem.MolFromSmarts("[#6]#[#7]")
        if cn_mol and mol.HasSubstructMatch(cn_mol) and (mw < 100 or has_alkali):
            has_inorganic_cyanide = True
        else:
            has_inorganic_cyanide = False

        # ── SMARTS毒性分级 ──

        # ── SMARTS毒性分级 ──
        n_severe = sum(1 for k in tox_smarts if k in TOXIC_SEVERE)
        n_moderate = len(tox_smarts) - n_severe
        # 无机氰化物等同于严重基团
        if has_inorganic_cyanide:
            n_severe += 1
            tox_smarts["无机氰化物(急性剧毒)"] = 1
        # 严重基团: 每条0.30 | 中等基团: 每条0.22 | 上限0.85
        smarts_penalty = clamp(n_severe * 0.30 + n_moderate * 0.22, 0.0, 0.85)

        # ── 聚合评分 ──
        # 毒性 (SMARTS硬证据权重50% + DeepChem软预测辅助)
        total_tox = (smarts_penalty * 0.50       # 结构警报(硬证据,最高权)
                     + tox21_risk * 0.20          # 细胞毒性(软预测)
                     + ct_tox * 0.15              # 临床毒性(软预测)
                     + sider_risk * 0.15)         # 副作用(软预测)

        # BBB (DeepChem BBBP模型)
        bbb_score = 1.0 - bbb_p if bbb_p < 0.5 else 0.3

        # 安全性 (ClinTox + SIDER + hERG)
        safety = clamp(1.0 - (ct_tox * 0.4
                              + sider_risk * 0.3
                              + herg * 0.3))

        # 吸收性 (溶解度 + Lipinski/Veber)
        sol_norm = clamp((sol + 6) / 7)
        vio = sum([mw > 500, lp > 5, Lipinski.NumHDonors(mol) > 5, hba_val > 10])
        oral = clamp(1.0 - vio * 0.15 - 0.1 * (rot > 10) - 0.15 * (tp > 140))

        # 综合ADMET (毒性安全权重提升至40%)
        parts = {
            "toxicity_safety": 1.0 - total_tox,
            "bbb_safety": bbb_score,
            "organ_safety": safety,
            "oral_absorption": oral,
            "solubility": sol_norm,
        }
        ws = {"toxicity_safety": 0.40, "organ_safety": 0.25,
              "oral_absorption": 0.15, "solubility": 0.10, "bbb_safety": 0.10}
        admet_raw = sum(parts[k] * ws.get(k, 0) for k in parts)
        admet_raw = clamp(admet_raw)

        # ── 红牌机制: 严重毒性基团 → L3强制天花板 ──
        if has_heavy_metal:
            admet = min(admet_raw, 0.25)
        elif n_severe >= 2:
            admet = min(admet_raw, 0.25)
        elif n_severe >= 1:
            admet = min(admet_raw, 0.35)
        elif n_moderate >= 2:
            admet = min(admet_raw, 0.50)
        else:
            admet = admet_raw

        # 构建毒性标志描述
        tox_flags = []
        if has_heavy_metal:
            tox_flags.append("HEAVY_METAL(高毒)")
        if n_severe > 0:
            severe_names = [k for k in tox_smarts if k in TOXIC_SEVERE]
            tox_flags.append(f"SEVERE: {';'.join(severe_names)}")
        if n_moderate > 0:
            moderate_names = [k for k in tox_smarts if k not in TOXIC_SEVERE]
            tox_flags.append(f"SMARTS: {';'.join(moderate_names)}")
        if sider:
            tox_flags.append(f"SIDER: {';'.join(sider.keys())}")
        if ct_tox > 0.5:
            tox_flags.append(f"ClinTox={ct_tox:.2f}")

        return {
            "admet_score": round(admet, 4),
            "toxicity_count": len(tox_smarts) + len(sider) + (1 if has_heavy_metal else 0),
            "toxicity_severe": n_severe,
            "toxicity_flags": " | ".join(tox_flags) if tox_flags else "low",
            "solubility_logS": round(sol, 2),
            "bbb_prob": bbb_p,
            "cyp3a4_risk": round(cyp3a4, 2),
            "cyp2d6_risk": round(cyp2d6, 2),
            "herg_risk": round(herg, 2),
            "hepatotoxicity_risk": round(ct_tox, 2),
            "oral_bioavailability": round(oral, 2),
            "tox21_risk": round(tox21_risk, 2),
            "sider_risk": round(sider_risk, 2),
        }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Layer 4: 综合评分 + 虚拟筛选验证
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class Layer4Aggregator:
    """综合打分 + EF/AUC/BEDROC"""

    WEIGHTS = {"layer1": 0.25, "docking": 0.40, "admet": 0.35}

    @classmethod
    def final_score(cls, l1: float, dock_norm: float, admet: float) -> float:
        return round(l1 * cls.WEIGHTS["layer1"]
                     + dock_norm * cls.WEIGHTS["docking"]
                     + admet * cls.WEIGHTS["admet"], 4)

    @staticmethod
    def quality_gate(row: Dict) -> Tuple[str, str]:
        reasons = []
        if float(row.get("docking_normalized", 0) or 0) < 0.2:
            reasons.append("L2结合弱")
        if float(row.get("admet_score", 0) or 0) < 0.5:
            reasons.append("ADMET风险高")
        if int(row.get("toxicity_count", 0) or 0) >= 2:
            reasons.append("多个毒性基团")
        if int(row.get("toxicity_severe", 0) or 0) >= 1:
            reasons.append("严重毒性基团")
        if float(row.get("oral_bioavailability", 0) or 0) < 0.4:
            reasons.append("口服利用度低")
        if float(row.get("herg_risk", 0) or 0) > 0.6:
            reasons.append("hERG风险高")
        return ("PASS", "") if len(reasons) < 2 else ("FAIL", "; ".join(reasons))

    @staticmethod
    def roc_auc(pos: List[float], neg: List[float]) -> float:
        if not pos or not neg:
            return 0.0
        wins = sum(1.0 if p < n else 0.5 if p == n else 0.0 for p in pos for n in neg)
        return round(wins / (len(pos) * len(neg)), 4)

    @staticmethod
    def enrichment_factor(pos: List[float], neg: List[float], frac: float = 0.05) -> float:
        all_s = sorted(pos + neg)
        n, n_pos = len(all_s), len(pos)
        if n == 0 or n_pos == 0:
            return 0.0
        k = max(1, int(n * frac))
        pos_set = set(pos)
        hits = sum(1 for s in all_s[:k] if s in pos_set)
        return round((hits / k) / (n_pos / n), 4) if n_pos / n > 0 else 0.0

    @staticmethod
    def bedroc(pos: List[float], neg: List[float], alpha: float = 20.0) -> float:
        all_s = pos + neg
        n, n_pos = len(all_s), len(pos)
        if n == 0 or n_pos == 0:
            return 0.0
        sorted_idx = sorted(range(n), key=lambda i: all_s[i])
        pos_set = set(range(n_pos))
        ra = sum(math.exp(-alpha * (rank + 1) / n)
                 for rank, idx in enumerate(sorted_idx) if idx in pos_set)
        ra_max = (1 - math.exp(-alpha * n_pos / n)) / (1 - math.exp(-alpha))
        return round(min(1.0, ra / ra_max), 4) if ra_max > 0 else 0.0

    @classmethod
    def vs_benchmark(cls, results: List[Dict],
                     positive_ids: Optional[set] = None) -> Dict:
        if positive_ids is None:
            positive_ids = {r["id"] for r in results[:5]}
        pos = [float(r["docking_score_kcal_mol"]) for r in results
               if r["id"] in positive_ids and r.get("docking_score_kcal_mol")]
        neg = [float(r["docking_score_kcal_mol"]) for r in results
               if r["id"] not in positive_ids and r.get("docking_score_kcal_mol")]
        return {
            "total": len(results), "positive": len(pos), "negative": len(neg),
            "roc_auc": cls.roc_auc(pos, neg),
            "ef_1pct": cls.enrichment_factor(pos, neg, 0.01),
            "ef_5pct": cls.enrichment_factor(pos, neg, 0.05),
            "ef_10pct": cls.enrichment_factor(pos, neg, 0.10),
            "bedroc_alpha20": cls.bedroc(pos, neg, 20.0),
        }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Layer 2 (新): DeepPurpose 结合亲和力预测
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class Layer2DeepPurpose:
    """DeepPurpose BindingDB 结合亲和力预测 (替代分子对接)

    基于序列的深度学习模型, 输入SMILES+蛋白序列, 直接预测结合强度。
    使用BindingDB预训练CNN_CNN模型, 覆盖92万条蛋白-配体亲和力数据。

    用法:
        l2 = Layer2DeepPurpose(target_name="HIV-1_protease")
        result = l2.score("CC(=O)Oc1ccccc1C(=O)O")
    """

    TARGET_SEQUENCES = {
        "HIV-1_protease": "PQITLWQRPLVTIKIGGQLKEALLDTGADDTVLEEMSLPGRWKPKMIGGIGGFIKVRQYDQILIEICGHKAIGTVLVGPTPVNIIGRNLLTQIGCTLNF",
    }

    def __init__(self, target_name: str = "HIV-1_protease",
                 target_sequence: Optional[str] = None,
                 model_name: str = "cnn_cnn_bindingdb"):
        self.target_name = target_name
        self.target_seq = target_sequence or self.TARGET_SEQUENCES.get(target_name)
        if self.target_seq is None:
            raise ValueError(f"未知靶点 '{target_name}', 请提供 target_sequence 参数")

        self.model_name = model_name
        self._model = None
        self._utils = None
        self._cache = {}

    @property
    def model(self):
        if self._model is None:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                from DeepPurpose import DTI
                # 模型路径：designer/models/deeppurpose/pretrained_models/model_cnn_cnn_bindingdb
                path_dir = str(Path(__file__).parent / "models" / "deeppurpose"
                               / "pretrained_models" / "model_cnn_cnn_bindingdb")
                self._model = DTI.model_pretrained(path_dir=path_dir)
        return self._model

    def _get_utils(self):
        if self._utils is None:
            from DeepPurpose import utils as dp_utils
            self._utils = dp_utils
        return self._utils

    @staticmethod
    def normalize(raw: float) -> float:
        """BindingDB原始值 → 0-1归一化: ~4(不结合)→0.0, ~9(强结合)→1.0"""
        return round(clamp((raw - 4.0) / 5.0), 4)

    def score(self, smiles: str, mol_id: str = "mol") -> Dict:
        if smiles in self._cache:
            raw = self._cache[smiles]
        else:
            try:
                utils = self._get_utils()
                X = utils.data_process_repurpose_virtual_screening(
                    X_repurpose=[smiles], target=self.target_seq,
                    drug_encoding='CNN', target_encoding='CNN', mode='repurposing')
                y = self.model.predict(X)
                raw = float(y[0])
                self._cache[smiles] = raw
            except Exception as e:
                return {"docking_score_kcal_mol": "", "docking_normalized": 0.0,
                        "docking_status": f"failed:{e}"}

        return {"docking_score_kcal_mol": round(raw, 3),
                "docking_normalized": self.normalize(raw),
                "docking_status": "success",
                "docking_method": "DeepPurpose-BindingDB"}


# Layer 2 (Vina): 分子对接结合预测
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class Layer2Vina:
    """Vina 分子对接结合亲和力预测

    输入：靶标 PDB + hotspot 残基 + 配体 SMILES
    输出：docking score（kcal/mol）-> 归一化 0-1

    依赖：vina.exe、Open Babel（obabel）、RDKit
    """

    def __init__(self, pdb_path, hotspot_residues=None, chain_id="A", box_padding=10.0):
        import os as _os
        _root = Path(__file__).parent.parent
        # vina.exe 路径：环境变量 > drug-design-agent/ckpt/ > ODesign/ckpt/
        _candidates = [
            _os.environ.get("VINA_EXE"),
            str(_root / "ckpt" / "vina.exe"),
            str(_root.parent / "ODesign" / "ODesign-main" / "ckpt" / "vina.exe"),
        ]
        self.vina_exe = next((p for p in _candidates if p and _os.path.exists(p)), None)
        if not self.vina_exe:
            raise FileNotFoundError(f"找不到 vina.exe，检查: {_candidates}")
        self.pdb_path = pdb_path
        self.hotspot_residues = set(hotspot_residues or [])
        self.chain_id = chain_id
        self.box_padding = box_padding
        self._cache = {}

        # 1. 准备 receptor PDBQT
        self.receptor_pdbqt = self._prepare_receptor(pdb_path)
        # 2. 计算口袋中心 + 盒子大小
        self.center, self.box_size = self._compute_pocket(pdb_path)
        print(f"L2: Vina 对接 (receptor={_os.path.basename(pdb_path)}, "
              f"hotspot={len(self.hotspot_residues)}残基, center={self.center})")

    def _prepare_receptor(self, pdb_path):
        """PDB -> PDBQT（Open Babel -xr 去除 ROOT/BRANCH）"""
        import subprocess
        pdbqt_path = pdb_path.replace(".pdb", "_receptor.pdbqt")
        if os.path.exists(pdbqt_path):
            return pdbqt_path
        result = subprocess.run(
            ["obabel", pdb_path, "-xr", "-O", pdbqt_path],
            capture_output=True, text=True, timeout=120
        )
        if not os.path.exists(pdbqt_path):
            raise RuntimeError(f"receptor PDBQT 转换失败: {result.stderr[-200:]}")
        return pdbqt_path

    def _compute_pocket(self, pdb_path):
        """从 hotspot 残基坐标计算口袋中心 + 盒子大小"""
        from rdkit import Chem
        import numpy as np
        with open(pdb_path, "r", encoding="utf-8", errors="ignore") as f:
            mol = Chem.MolFromPDBBlock(f.read(), removeHs=False, sanitize=False)
        if mol is None:
            raise RuntimeError("PDB 解析失败")
        conf = mol.GetConformer()
        coords = []
        for atom in mol.GetAtoms():
            info = atom.GetPDBResidueInfo()
            if info is None:
                continue
            res_id = int(info.GetResidueNumber())
            if res_id in self.hotspot_residues:
                pos = conf.GetAtomPosition(atom.GetIdx())
                coords.append([pos.x, pos.y, pos.z])
        if not coords:
            # 没找到 hotspot，用所有原子
            for atom in mol.GetAtoms():
                pos = conf.GetAtomPosition(atom.GetIdx())
                coords.append([pos.x, pos.y, pos.z])
        coords = np.array(coords)
        center = coords.mean(axis=0)
        size = coords.max(axis=0) - coords.min(axis=0) + self.box_padding
        return (float(center[0]), float(center[1]), float(center[2])), \
               (float(size[0]), float(size[1]), float(size[2]))

    def _prepare_ligand(self, smiles):
        """SMILES -> 3D -> PDBQT（RDKit + Open Babel）"""
        from rdkit import Chem
        from rdkit.Chem import AllChem
        import subprocess, tempfile
        tmp_dir = tempfile.mkdtemp(prefix="vina_ligand_")
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            raise RuntimeError(f"SMILES 解析失败: {smiles}")
        mol = Chem.AddHs(mol)
        AllChem.EmbedMolecule(mol, randomSeed=42)
        AllChem.MMFFOptimizeMolecule(mol)
        sdf_path = os.path.join(tmp_dir, "ligand.sdf")
        w = Chem.SDWriter(sdf_path)
        w.write(mol)
        w.close()
        pdbqt_path = os.path.join(tmp_dir, "ligand.pdbqt")
        result = subprocess.run(
            ["obabel", sdf_path, "-O", pdbqt_path],
            capture_output=True, text=True, timeout=60
        )
        if not os.path.exists(pdbqt_path):
            raise RuntimeError(f"ligand PDBQT 转换失败: {result.stderr[-200:]}")
        return pdbqt_path

    def _prepare_ligand_from_cif(self, cif_path):
        """从 CIF 提取配体 3D PDBQT（用 ODesign 的 3D 结合姿态，方案 B）"""
        import subprocess
        helper = os.path.join(os.path.dirname(__file__), "_extract_ligand.py")
        result = subprocess.run(
            ["conda", "run", "-n", "odesign", "--no-capture-output",
             "python", helper, cif_path, "--output-format", "pdb"],
            capture_output=True, text=True, timeout=180
        )
        pdb_path = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else None
        if not pdb_path or not os.path.exists(pdb_path):
            raise RuntimeError(f"从 CIF 提取配体 PDB 失败: {result.stderr[-200:]}")
        pdbqt_path = pdb_path.replace(".pdb", ".pdbqt")
        result = subprocess.run(
            ["obabel", pdb_path, "-O", pdbqt_path],
            capture_output=True, text=True, timeout=60
        )
        if not os.path.exists(pdbqt_path):
            raise RuntimeError(f"配体 PDBQT 转换失败: {result.stderr[-200:]}")
        return pdbqt_path

    @staticmethod
    def normalize(score):
        """Vina score -> 0-1: -10->1.0, -5->0.5, 0->0.0"""
        return round(clamp((-score - 5) / 5), 4)

    def score(self, smiles, mol_id="mol", cif_path=None):
        cache_key = (smiles, cif_path)
        if cache_key in self._cache:
            raw = self._cache[cache_key]
            return {"docking_score_kcal_mol": round(raw, 3),
                    "docking_normalized": self.normalize(raw),
                    "docking_status": "success", "docking_method": "Vina"}
        try:
            import subprocess
            if cif_path and os.path.exists(cif_path):
                ligand_pdbqt = self._prepare_ligand_from_cif(cif_path)
            else:
                ligand_pdbqt = self._prepare_ligand(smiles)
            out_pdbqt = ligand_pdbqt.replace(".pdbqt", "_out.pdbqt")
            cmd = [
                self.vina_exe,
                "--receptor", self.receptor_pdbqt,
                "--ligand", ligand_pdbqt,
                "--center_x", str(self.center[0]),
                "--center_y", str(self.center[1]),
                "--center_z", str(self.center[2]),
                "--size_x", str(self.box_size[0]),
                "--size_y", str(self.box_size[1]),
                "--size_z", str(self.box_size[2]),
                "--exhaustiveness", "8",
                "--num_modes", "5",
                "--out", out_pdbqt,
            ]
            result = subprocess.run(cmd, capture_output=True, timeout=300)
            stdout = result.stdout.decode('latin-1', errors='replace') if result.stdout else ''
            # 解析 docking score
            raw = None
            for line in stdout.splitlines():
                if line.strip().startswith("1") and len(line.split()) >= 2:
                    try:
                        raw = float(line.split()[1])
                        break
                    except ValueError:
                        continue
            if raw is None:
                return {"docking_score_kcal_mol": "", "docking_normalized": 0.0,
                        "docking_status": "failed: no score", "docking_method": "Vina"}
            self._cache[cache_key] = raw
            return {"docking_score_kcal_mol": round(raw, 3),
                    "docking_normalized": self.normalize(raw),
                    "docking_status": "success", "docking_method": "Vina"}
        except Exception as e:
            return {"docking_score_kcal_mol": "", "docking_normalized": 0.0,
                    "docking_status": f"failed:{e}", "docking_method": "Vina"}


class Layer2ESM2:
    """ESM-2 650M + Morgan FP 结合亲和力预测

    与 Layer2DeepPurpose 接口完全相同。
    使用冻结 ESM-2 编码蛋白 + Morgan 指纹编码药物 + 训练好的融合 MLP。
    """

    TARGET_SEQUENCES = {
        "HIV-1_protease": "PQITLWQRPLVTIKIGGQLKEALLDTGADDTVLEEMSLPGRWKPKMIGGIGGFIKVRQYDQILIEICGHKAIGTVLVGPTPVNIIGRNLLTQIGCTLNF",
    }

    def __init__(self, target_name: str = "HIV-1_protease",
                 target_sequence: Optional[str] = None,
                 model_name: str = "esm2_650m_morgan"):
        self.target_name = target_name
        self.target_seq = target_sequence or self.TARGET_SEQUENCES.get(target_name)
        if self.target_seq is None:
            raise ValueError(f"未知靶点 '{target_name}', 请提供 target_sequence 参数")
        self.model_name = model_name
        self._encoder = None
        self._fusion_model = None
        self._protein_emb = None
        self._cache = {}

    @property
    def encoder(self):
        if self._encoder is None:
            # 从 designer/scripts/ 相对 import
            from .scripts.esm2_protein_encoder import ESM2ProteinEncoder
            self._encoder = ESM2ProteinEncoder()
        return self._encoder

    @property
    def fusion_model(self):
        if self._fusion_model is None:
            import json
            # 模型路径：designer/models/esm2_dti/
            model_dir = Path(__file__).parent / "models" / "esm2_dti"
            cfg_path = model_dir / "config.json"
            if not cfg_path.exists():
                raise FileNotFoundError(f"ESM-2 模型未找到: {cfg_path}\n请先运行 scripts/train_esm2_dti.py")
            cfg = json.loads(cfg_path.read_text())
            from .scripts.train_esm2_dti import FusionDTI
            self._fusion_model = FusionDTI(
                protein_dim=cfg["protein_dim"],
                drug_dim=cfg["drug_dim"],
                hidden_dim=cfg.get("hidden_dim", 256),
            )
            weight_path = model_dir / "fusion_mlp.pt"
            device = "cuda" if torch.cuda.is_available() else "cpu"
            self._fusion_model.load_state_dict(
                torch.load(weight_path, map_location=device, weights_only=True))
            self._fusion_model = self._fusion_model.eval().to(device)
        return self._fusion_model

    @property
    def protein_embedding(self):
        if self._protein_emb is None:
            self._protein_emb = self.encoder.encode_one(self.target_seq)
        return self._protein_emb

    @staticmethod
    def normalize(raw: float) -> float:
        return round(clamp((raw - 4.0) / 5.0), 4)

    def score(self, smiles: str, mol_id: str = "mol") -> Dict:
        if smiles in self._cache:
            raw = self._cache[smiles]
        else:
            try:
                mol = Chem.MolFromSmiles(smiles)
                if mol is None:
                    return {"docking_score_kcal_mol": "", "docking_normalized": 0.0,
                            "docking_status": "failed:invalid_smiles"}
                fpg = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=1024)
                drug_fp = torch.tensor(
                    fpg.GetFingerprintAsNumPy(mol), dtype=torch.float32).unsqueeze(0)
                prot_emb = torch.tensor(
                    self.protein_embedding, dtype=torch.float32).unsqueeze(0)
                device = next(self.fusion_model.parameters()).device
                drug_fp = drug_fp.to(device)
                prot_emb = prot_emb.to(device)
                with torch.no_grad():
                    raw = float(self.fusion_model(prot_emb, drug_fp).item())
                self._cache[smiles] = raw
            except Exception as e:
                return {"docking_score_kcal_mol": "", "docking_normalized": 0.0,
                        "docking_status": f"failed:{e}"}

        return {"docking_score_kcal_mol": round(raw, 3),
                "docking_normalized": self.normalize(raw),
                "docking_status": "success",
                "docking_method": "ESM2-650M-Morgan"}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 统一接口
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class MoleculeScorer:
    """
    一体化打分器 (四层漏斗)

    用法:
        scorer = MoleculeScorer()
        result = scorer.score_one("CC(=O)Oc1ccccc1C(=O)O")
        results = scorer.score_batch([("mol1", "CCO"), ("mol2", "c1ccccc1")])

        # 自定义靶点
        scorer = MoleculeScorer(deeppurpose_target="HIV-1_protease")
        scorer = MoleculeScorer(deeppurpose_target_seq="PQITLWQR...")
    """

    def __init__(self, deeppurpose_target: str = "HIV-1_protease",
                 deeppurpose_target_seq: Optional[str] = None,
                 use_unimol: bool = True,
                 vina_pdb_path: Optional[str] = None,
                 vina_hotspot: Optional[List[int]] = None):
        self.l1 = Layer1Scorer()
        self.l3 = Layer3Scorer()
        self.l4 = Layer4Aggregator()
        self.unimol = None

        if use_unimol:
            try:
                from .scripts.unimol_scorer import UniMolScorer
                self.unimol = UniMolScorer(device="cpu")
            except Exception as e:
                print(f"Uni-Mol加载失败: {e}")

        if vina_pdb_path:
            self.l2 = Layer2Vina(pdb_path=vina_pdb_path, hotspot_residues=vina_hotspot)
        else:
            print(f"L2: DeepPurpose BindingDB (target={deeppurpose_target})")
            self.l2 = Layer2DeepPurpose(
                target_name=deeppurpose_target,
                target_sequence=deeppurpose_target_seq,
            )

    def score_one(self, smiles: str, mol_id: str = "mol",
                  all_smiles: Optional[List[str]] = None,
                  cif_path: Optional[str] = None) -> Dict:
        """对单个SMILES打分, 返回所有层的结果"""
        # Layer 1
        r1 = self.l1.score(smiles, all_smiles)
        l1_score = r1["layer1_score"]

        # Layer 2: 结合亲和力预测（Vina 用 cif_path 3D，DeepPurpose 不用）
        try:
            r2 = self.l2.score(smiles, mol_id, cif_path=cif_path)
        except TypeError:
            r2 = self.l2.score(smiles, mol_id)  # DeepPurpose 不接受 cif_path

        # Layer 3
        r3 = self.l3.score(smiles)

        # Uni-Mol zero-shot
        unimol_score = 0.0
        unimol_pos = 0.0
        unimol_neg = 0.0
        if self.unimol:
            um = self.unimol.score(smiles)
            unimol_score = um.get("unimol_score", 0)
            unimol_pos = um.get("pos_similarity", 0)
            unimol_neg = um.get("neg_similarity", 0)

        # Layer 4: 最终分 = Layer1*0.20 + Layer2*0.40 + Layer3*0.25 + UniMol*0.15
        dock_norm = float(r2.get("docking_normalized", 0) or 0)
        admet = float(r3.get("admet_score", 0) or 0)
        final = round(l1_score * 0.20 + dock_norm * 0.50 + admet * 0.20
                      + unimol_score * 0.10, 4)
        gate, reason = self.l4.quality_gate({**r2, **r3})

        return {
            "id": mol_id, "smiles": smiles,
            # Layer 1
            "mw": r1.get("mw"), "logp": r1.get("logp"), "tpsa": r1.get("tpsa"),
            "hbd": r1.get("hbd"), "hba": r1.get("hba"),
            "qed": r1.get("qed"), "sa": r1.get("sa"),
            "lipinski_violations": r1.get("lipinski_violations"),
            "layer1_score": l1_score, "diversity": r1.get("diversity"),
            # Uni-Mol zero-shot
            "unimol_score": unimol_score,
            "unimol_pos_sim": unimol_pos,
            "unimol_neg_sim": unimol_neg,
            # Layer 2
            "docking_score_kcal_mol": r2.get("docking_score_kcal_mol"),
            "docking_normalized": r2.get("docking_normalized"),
            "docking_status": r2.get("docking_status"),
            # Layer 3
            "admet_score": r3.get("admet_score"),
            "toxicity_count": r3.get("toxicity_count"),
            "toxicity_flags": r3.get("toxicity_flags"),
            "solubility_logS": r3.get("solubility_logS"),
            "bbb_logBB": r3.get("bbb_logBB"),
            "cyp3a4_risk": r3.get("cyp3a4_risk"),
            "cyp2d6_risk": r3.get("cyp2d6_risk"),
            "herg_risk": r3.get("herg_risk"),
            "hepatotoxicity_risk": r3.get("hepatotoxicity_risk"),
            "oral_bioavailability": r3.get("oral_bioavailability"),
            # Layer 4
            "final_score": final, "gate_status": gate, "gate_reason": reason,
        }

    def score_batch(self, molecules: List[Tuple[str, str]],
                    cif_paths: Optional[dict] = None) -> List[Dict]:
        """批量打分: [(id, smiles), ...], cif_paths: {mol_id: cif_path}"""
        all_smiles = [s for _, s in molecules]
        results = []
        for i, (mid, smi) in enumerate(molecules, 1):
            print(f"[{i}/{len(molecules)}] {mid}", end=" ... ", flush=True)
            cif_path = cif_paths.get(mid) if cif_paths else None
            r = self.score_one(smi, mid, all_smiles, cif_path=cif_path)
            print(f"L1={r['layer1_score']:.3f}  L2={r['docking_normalized']}  "
                  f"L3={r['admet_score']:.3f}  final={r['final_score']:.4f}  {r['gate_status']}")
            results.append(r)
        results.sort(key=lambda x: x["final_score"], reverse=True)
        return results

    @staticmethod
    def save_csv(results: List[Dict], path: str):
        if not results:
            return
        fieldnames = list(results[0].keys())
        with open(path, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            w.writerows(results)
        print(f"结果已写入: {path}")

    @staticmethod
    def print_ranking(results: List[Dict], top_n: int = 15):
        l2_method = results[0].get("docking_method", "L2")
        print(f"\n{'排名':>4}  {'ID':<16} {'最终分':>7} {'L1':>6} {'L2':>6} {'L3':>6} {'L4':>6} {'门槛':>6}")
        print(f"{'-' * 80}")
        for i, r in enumerate(results[:top_n], 1):
            l4 = r.get("unimol_score", 0)
            print(f"{i:>4}  {r['id']:<16} {r['final_score']:>7} "
                  f"{r['layer1_score']:>6} {r['docking_normalized']:>6} "
                  f"{r['admet_score']:>6} {l4:>6} {r['gate_status']:>6}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CLI入口
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def main():
    parser = argparse.ArgumentParser(description="AI药物分子打分系统 (四层漏斗)")
    parser.add_argument("--input", "-i", required=True, help="候选分子CSV (需含id,smiles列)")
    parser.add_argument("--output", "-o", default="scores.csv", help="输出CSV路径")
    parser.add_argument("--target", "-t", default="HIV-1_protease",
                        help="靶点名称 (默认HIV-1_protease)")
    parser.add_argument("--target-seq", help="自定义靶点蛋白序列")
    args = parser.parse_args()

    # 读取输入
    rows = []
    with open(args.input, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append((row.get("id", ""), row.get("smiles", "").strip()))

    print(f"读入 {len(rows)} 个分子")

    # 创建打分器
    scorer = MoleculeScorer(
        deeppurpose_target=args.target,
        deeppurpose_target_seq=args.target_seq,
    )

    # 批量打分
    results = scorer.score_batch(rows)

    # 输出
    scorer.save_csv(results, args.output)
    scorer.print_ranking(results)

    # 虚拟筛选基准
    bench = Layer4Aggregator.vs_benchmark(results)
    print(f"\n虚拟筛选基准: AUC={bench['roc_auc']}  EF5%={bench['ef_5pct']}  "
          f"BEDROC={bench['bedroc_alpha20']}")


if __name__ == "__main__":
    main()
