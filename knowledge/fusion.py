"""知识融合模块 —— 实体去重、对齐、合并

解决同一实体因表述不同而重复入库的问题。
例如: "HIV-1 protease" 和 "HIV-1 protease inhibitor" 是同一靶点。

融合策略:
1. 规则归一化（快速筛选，去除常见后缀）
2. 字符串相似度（模糊匹配）
3. LLM 判断（对不确定的候选对用 LLM 判断是否同一实体）
4. 自动合并 + 关系迁移
"""

import re
import json
from typing import List, Dict, Tuple
from knowledge.graph_store import get_conn
from config import LLM_CONFIG


# ===================== 归一化规则 =====================

# 靶点名称归一化：去除常见修饰词
TARGET_STRIP_WORDS = [
    "inhibitor", "inhibitors", "inhibition",
    "design", "discovery", "development",
    "drug", "drugs", "compound", "compounds",
    "resistance", "resistant",
    "mutant", "mutants", "mutation",
    "wild-type", "wildtype", "wt",
    "complex", "structure",
]

# 化合物名称归一化
COMPOUND_STRIP_WORDS = [
    "derivative", "derivatives", "analogue", "analogs",
    "compound", "compounds", "drug", "drugs",
    "ligand", "ligands", "inhibitor", "inhibitors",
]

# 占位符化合物名称（无法识别真实化合物，直接跳过去重）
_PLACEHOLDER_PATTERNS = [
    re.compile(r'^\s*(designed\s+)?compound\s+[\w\d\-\.,/]+\s*$', re.IGNORECASE),
    re.compile(r'^\s*(lead|optimized|reference|control|target|parent|new|novel)\s+(compound|analogue|analog|molecule|inhibitor|ligand)s?\s*$', re.IGNORECASE),
    re.compile(r'^\s*\d+[a-z\-]*\s*$', re.IGNORECASE),  # "6d", "10i", "6a-6l"
    re.compile(r'^\s*[a-z\-]*\s*\d+[a-z\-]*\s*\(.*\)\s*$', re.IGNORECASE),  # "6a-6l (series of ...)"
    re.compile(r'derivatives?\s*$', re.IGNORECASE),  # 以 "derivatives" 结尾的泛指
    re.compile(r'^\s*series\s+of', re.IGNORECASE),
]


def _is_placeholder_compound_name(name: str) -> bool:
    """识别占位符化合物名（如 'compound 6d', 'lead compound', 'Designed compound 1'）"""
    if not name or len(name.strip()) < 2:
        return True
    n = name.strip()
    # 太短（少于 4 字符且非全大写缩写）
    if len(n) < 4 and not n.isupper():
        return True
    for pat in _PLACEHOLDER_PATTERNS:
        if pat.search(n):
            return True
    return False


def normalize_target_name(name: str) -> str:
    """靶点名称归一化"""
    if not name:
        return ""
    n = name.strip().lower()
    # 去除括号内容
    n = re.sub(r'\(.*?\)', '', n)
    # 去除常见修饰词（只在末尾）
    for word in TARGET_STRIP_WORDS:
        n = re.sub(rf'\b{word}\b$', '', n).strip()
    # 去除多余空格
    n = re.sub(r'\s+', ' ', n).strip()
    return n


def normalize_compound_name(name: str) -> str:
    """化合物名称归一化"""
    if not name:
        return ""
    n = name.strip().lower()
    n = re.sub(r'\(.*?\)', '', n)
    for word in COMPOUND_STRIP_WORDS:
        n = re.sub(rf'\b{word}\b$', '', n).strip()
    n = re.sub(r'\s+', ' ', n).strip()
    return n


def normalize_disease_name(name: str) -> str:
    """疾病名称归一化"""
    if not name:
        return ""
    n = name.strip().lower()
    n = re.sub(r'\(.*?\)', '', n)
    n = re.sub(r'\s+', ' ', n).strip()
    return n


# ===================== 字符串相似度 =====================

def _simple_similarity(a: str, b: str) -> float:
    """简单的字符串相似度（无需额外依赖）"""
    if not a or not b:
        return 0.0
    a, b = a.lower(), b.lower()
    if a == b:
        return 1.0
    # 包含关系
    if a in b or b in a:
        shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
        return len(shorter) / len(longer)
    # 字符集重叠
    set_a, set_b = set(a), set(b)
    intersection = len(set_a & set_b)
    union = len(set_a | set_b)
    return intersection / union if union > 0 else 0.0


def _fuzzy_ratio(a: str, b: str) -> float:
    """尝试用 fuzzywuzzy，否则用简单算法"""
    try:
        from fuzzywuzzy import fuzz
        return fuzz.ratio(a, b) / 100.0
    except ImportError:
        return _simple_similarity(a, b)


# ===================== LLM 判断 =====================

def _llm_judge_same_entity(name_a: str, name_b: str, entity_type: str) -> Dict:
    """
    用 LLM 判断两个实体名称是否指同一事物。

    返回: {"is_same": True/False, "reason": "...", "merged_name": "..."}
    """
    from langchain_openai import ChatOpenAI

    llm = ChatOpenAI(
        model=LLM_CONFIG["model"],
        api_key=LLM_CONFIG["api_key"],
        base_url=LLM_CONFIG["base_url"],
        temperature=0.0,
        timeout=LLM_CONFIG["timeout"],
    )

    prompt = f"""判断以下两个{entity_type}名称是否指同一事物。

名称A: {name_a}
名称B: {name_b}

判断标准:
- 如果一个是另一个的简称/缩写/别名，算同一事物
- 如果一个包含另一个加上修饰词（如"inhibitor"、"design"），算同一事物
- 如果指完全不同的实体，算不同事物

仅输出JSON:
{{"is_same": true/false, "reason": "简短理由", "merged_name": "合并后的最佳名称"}}"""

    try:
        resp = llm.invoke(prompt)
        content = resp.content
        # 提取 JSON
        if "```" in content:
            content = content.split("```")[1]
            if content.startswith("json"):
                content = content[4:]
        content = content.strip()
        # 找到 JSON 对象
        start = content.find("{")
        end = content.rfind("}") + 1
        if start >= 0 and end > start:
            return json.loads(content[start:end])
    except Exception as e:
        print(f"[fusion] LLM判断失败: {e}")

    # 默认返回不同
    return {"is_same": False, "reason": "LLM判断失败", "merged_name": name_a}


# ===================== 实体发现 =====================

def find_duplicate_targets(threshold: float = 0.75, use_llm: bool = True) -> List[Dict]:
    """
    发现可能重复的靶点对。

    策略:
    1. 规则归一化后完全相同 → 直接标记为重复
    2. 包含关系 → 直接标记为重复
    3. 字符串相似度 >= threshold → 标记为重复
    4. 相似度 0.4-0.75 且 use_llm=True → 用 LLM 判断

    返回: [{"id_a": 1, "name_a": "...", "id_b": 2, "name_b": "...", "similarity": 0.85, "reason": "..."}]
    """
    conn = get_conn()
    targets = conn.execute("SELECT id, name FROM targets").fetchall()
    conn.close()

    # 收集需要 LLM 判断的候选对
    llm_candidates = []
    duplicates = []

    for i, t1 in enumerate(targets):
        for t2 in targets[i+1:]:
            norm1 = normalize_target_name(t1["name"])
            norm2 = normalize_target_name(t2["name"])

            # 规则匹配：归一化后完全相同
            if norm1 == norm2:
                duplicates.append({
                    "id_a": t1["id"], "name_a": t1["name"],
                    "id_b": t2["id"], "name_b": t2["name"],
                    "similarity": 1.0, "reason": "归一化后相同"
                })
                continue

            # 包含关系（短名称是长名称的子串）
            if norm1 in norm2 or norm2 in norm1:
                shorter = min(len(norm1), len(norm2))
                longer = max(len(norm1), len(norm2))
                sim = shorter / longer
                # 包含关系的阈值更低（0.3），因为 "egfr" 确实是 "egfr kinase inhibitor" 的简称
                if sim >= 0.3:
                    duplicates.append({
                        "id_a": t1["id"], "name_a": t1["name"],
                        "id_b": t2["id"], "name_b": t2["name"],
                        "similarity": round(sim, 3),
                        "reason": "名称包含关系"
                    })
                    continue

            # 字符串相似度
            sim = _fuzzy_ratio(norm1, norm2)
            if sim >= threshold:
                duplicates.append({
                    "id_a": t1["id"], "name_a": t1["name"],
                    "id_b": t2["id"], "name_b": t2["name"],
                    "similarity": round(sim, 3),
                    "reason": f"字符串相似度 {sim:.0%}"
                })
            elif use_llm and 0.4 <= sim < threshold:
                # 相似度中等，用 LLM 判断
                llm_candidates.append((t1, t2, sim))

    # 用 LLM 判断不确定的候选对
    if llm_candidates:
        print(f"[fusion] 对 {len(llm_candidates)} 个候选对进行 LLM 判断...")
        for t1, t2, sim in llm_candidates:
            result = _llm_judge_same_entity(t1["name"], t2["name"], "靶点")
            if result.get("is_same"):
                duplicates.append({
                    "id_a": t1["id"], "name_a": t1["name"],
                    "id_b": t2["id"], "name_b": t2["name"],
                    "similarity": round(sim, 3),
                    "reason": f"LLM判断: {result.get('reason', '')}",
                    "merged_name": result.get("merged_name", t1["name"])
                })
                print(f"[fusion] LLM判定相同: '{t1['name']}' == '{t2['name']}' ({result.get('reason', '')})")

    return duplicates


def find_duplicate_compounds(threshold: float = 0.85, use_llm: bool = True, paper_ids: List[str] = None) -> List[Dict]:
    """
    发现可能重复的化合物对（基于名称相似度，SMILES 相同的已被 graph_store 自动去重）。

    Args:
        threshold: 相似度阈值
        use_llm: 是否对中等相似度的候选对调用 LLM 判断
        paper_ids: 仅扫描这些论文涉及的化合物（增量融合时传入，避免每次扫全库）
    """
    conn = get_conn()
    if paper_ids:
        # 仅扫本批次新增论文涉及的化合物 + 历史库中可能与之重复的化合物
        placeholders = ",".join("?" * len(paper_ids))
        new_compounds = conn.execute(
            f"""SELECT DISTINCT c.id, c.name FROM compounds c
                JOIN paper_compounds pc ON c.id = pc.compound_id
                WHERE pc.paper_id IN ({placeholders})
                  AND c.canonical_smiles IS NULL
                  AND c.name IS NOT NULL AND c.name != ''""",
            paper_ids
        ).fetchall()
        # 历史库（不在本批次中的其他化合物）
        old_compounds = conn.execute(
            f"""SELECT id, name FROM compounds
                WHERE canonical_smiles IS NULL AND name IS NOT NULL AND name != ''
                  AND id NOT IN (
                      SELECT DISTINCT c.id FROM compounds c
                      JOIN paper_compounds pc ON c.id = pc.compound_id
                      WHERE pc.paper_id IN ({placeholders})
                  )""",
            paper_ids
        ).fetchall()
    else:
        new_compounds = conn.execute(
            "SELECT id, name FROM compounds WHERE canonical_smiles IS NULL AND name IS NOT NULL AND name != ''"
        ).fetchall()
        old_compounds = []
    conn.close()

    # 过滤占位符名称
    new_compounds = [c for c in new_compounds if not _is_placeholder_compound_name(c["name"])]
    old_compounds = [c for c in old_compounds if not _is_placeholder_compound_name(c["name"])]

    llm_candidates = []
    duplicates = []

    # 候选对：新×新 + 新×旧（不做旧×旧，旧库历次已融合过）
    pairs = []
    for i, c1 in enumerate(new_compounds):
        for c2 in new_compounds[i+1:]:
            pairs.append((c1, c2))
        for c2 in old_compounds:
            pairs.append((c1, c2))

    skipped_placeholder = 0
    for c1, c2 in pairs:
        name1 = normalize_compound_name(c1["name"])
        name2 = normalize_compound_name(c2["name"])

        if name1 == name2:
            duplicates.append({
                "id_a": c1["id"], "name_a": c1["name"],
                "id_b": c2["id"], "name_b": c2["name"],
                "similarity": 1.0, "reason": "归一化后相同"
            })
            continue

        sim = _fuzzy_ratio(name1, name2)
        if sim >= threshold:
            duplicates.append({
                "id_a": c1["id"], "name_a": c1["name"],
                "id_b": c2["id"], "name_b": c2["name"],
                "similarity": round(sim, 3),
                "reason": f"字符串相似度 {sim:.0%}"
            })
        elif use_llm and 0.5 <= sim < threshold:
            llm_candidates.append((c1, c2, sim))

    # LLM 候选数量上限保护（避免单次会话被卡死）
    LLM_BUDGET = 30
    if len(llm_candidates) > LLM_BUDGET:
        print(f"[fusion] LLM 化合物候选 {len(llm_candidates)} 对超出预算 {LLM_BUDGET}，按相似度截断")
        llm_candidates.sort(key=lambda x: x[2], reverse=True)
        llm_candidates = llm_candidates[:LLM_BUDGET]

    if llm_candidates:
        print(f"[fusion] 对 {len(llm_candidates)} 个化合物候选对进行 LLM 判断...")
        for c1, c2, sim in llm_candidates:
            result = _llm_judge_same_entity(c1["name"], c2["name"], "化合物")
            if result.get("is_same"):
                duplicates.append({
                    "id_a": c1["id"], "name_a": c1["name"],
                    "id_b": c2["id"], "name_b": c2["name"],
                    "similarity": round(sim, 3),
                    "reason": f"LLM判断: {result.get('reason', '')}",
                    "merged_name": result.get("merged_name", c1["name"])
                })

    return duplicates


def find_duplicate_diseases(threshold: float = 0.80, use_llm: bool = True) -> List[Dict]:
    """发现可能重复的疾病对。"""
    conn = get_conn()
    diseases = conn.execute("SELECT id, name FROM diseases").fetchall()
    conn.close()

    llm_candidates = []
    duplicates = []

    for i, d1 in enumerate(diseases):
        for d2 in diseases[i+1:]:
            norm1 = normalize_disease_name(d1["name"])
            norm2 = normalize_disease_name(d2["name"])

            if norm1 == norm2:
                duplicates.append({
                    "id_a": d1["id"], "name_a": d1["name"],
                    "id_b": d2["id"], "name_b": d2["name"],
                    "similarity": 1.0, "reason": "归一化后相同"
                })
                continue

            sim = _fuzzy_ratio(norm1, norm2)
            if sim >= threshold:
                duplicates.append({
                    "id_a": d1["id"], "name_a": d1["name"],
                    "id_b": d2["id"], "name_b": d2["name"],
                    "similarity": round(sim, 3),
                    "reason": f"字符串相似度 {sim:.0%}"
                })
            elif use_llm and 0.4 <= sim < threshold:
                llm_candidates.append((d1, d2, sim))

    if llm_candidates:
        print(f"[fusion] 对 {len(llm_candidates)} 个疾病候选对进行 LLM 判断...")
        for d1, d2, sim in llm_candidates:
            result = _llm_judge_same_entity(d1["name"], d2["name"], "疾病")
            if result.get("is_same"):
                duplicates.append({
                    "id_a": d1["id"], "name_a": d1["name"],
                    "id_b": d2["id"], "name_b": d2["name"],
                    "similarity": round(sim, 3),
                    "reason": f"LLM判断: {result.get('reason', '')}",
                    "merged_name": result.get("merged_name", d1["name"])
                })

    return duplicates


# ===================== 实体合并 =====================

def merge_targets(keep_id: int, remove_id: int) -> int:
    """
    合并两个靶点：保留 keep_id，删除 remove_id，迁移所有关系。

    返回: 迁移的关系数量
    """
    conn = get_conn()
    migrated = 0

    try:
        # 禁用外键约束
        conn.execute("PRAGMA foreign_keys = OFF")

        # 迁移 paper_targets
        conn.execute("""
            UPDATE OR IGNORE paper_targets SET target_id = ? WHERE target_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 删除重复的 paper_targets
        conn.execute("""
            DELETE FROM paper_targets WHERE rowid NOT IN (
                SELECT MIN(rowid) FROM paper_targets GROUP BY paper_id, target_id
            )
        """)

        # 迁移 activities
        conn.execute("""
            UPDATE OR IGNORE activities SET target_id = ? WHERE target_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 迁移 target_diseases
        conn.execute("""
            DELETE FROM target_diseases WHERE target_id = ? AND disease_id IN (
                SELECT disease_id FROM target_diseases WHERE target_id = ?
            )
        """, (remove_id, keep_id))
        conn.execute("""
            UPDATE OR IGNORE target_diseases SET target_id = ? WHERE target_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 迁移 resistance_targets
        conn.execute("""
            DELETE FROM resistance_targets WHERE resistance_id IN (
                SELECT rt1.resistance_id FROM resistance_targets rt1
                JOIN resistance_targets rt2 ON rt1.resistance_id = rt2.resistance_id
                WHERE rt1.target_id = ? AND rt2.target_id = ?
            )
        """, (remove_id, keep_id))
        conn.execute("""
            UPDATE OR IGNORE resistance_targets SET target_id = ? WHERE target_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 迁移 target_relationships
        conn.execute("""
            UPDATE OR IGNORE target_relationships SET target_a_id = ? WHERE target_a_id = ?
        """, (keep_id, remove_id))
        conn.execute("""
            UPDATE OR IGNORE target_relationships SET target_b_id = ? WHERE target_b_id = ?
        """, (keep_id, remove_id))
        # 删除自环
        conn.execute("""
            DELETE FROM target_relationships WHERE target_a_id = target_b_id
        """)

        # 删除旧靶点
        conn.execute("DELETE FROM targets WHERE id = ?", (remove_id,))

        conn.execute("PRAGMA foreign_keys = ON")
        conn.commit()

    except Exception as e:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.commit()
        print(f"[fusion] 合并靶点失败: {e}")

    conn.close()
    return migrated


def merge_compounds(keep_id: int, remove_id: int) -> int:
    """合并两个化合物。"""
    conn = get_conn()
    migrated = 0

    try:
        conn.execute("PRAGMA foreign_keys = OFF")

        # 迁移 paper_compounds
        conn.execute("""
            DELETE FROM paper_compounds WHERE compound_id = ? AND paper_id IN (
                SELECT paper_id FROM paper_compounds WHERE compound_id = ?
            )
        """, (remove_id, keep_id))
        conn.execute("""
            UPDATE OR IGNORE paper_compounds SET compound_id = ? WHERE compound_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 迁移 activities
        conn.execute("""
            UPDATE OR IGNORE activities SET compound_id = ? WHERE compound_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 迁移 compound_scaffolds
        conn.execute("""
            DELETE FROM compound_scaffolds WHERE compound_id = ? AND scaffold_id IN (
                SELECT scaffold_id FROM compound_scaffolds WHERE compound_id = ?
            )
        """, (remove_id, keep_id))
        conn.execute("""
            UPDATE OR IGNORE compound_scaffolds SET compound_id = ? WHERE compound_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 迁移 compound_similarities
        conn.execute("""
            DELETE FROM compound_similarities
            WHERE (compound_a_id = ? AND compound_b_id IN (SELECT compound_b_id FROM compound_similarities WHERE compound_a_id = ?))
               OR (compound_b_id = ? AND compound_a_id IN (SELECT compound_a_id FROM compound_similarities WHERE compound_b_id = ?))
        """, (remove_id, keep_id, remove_id, keep_id))
        conn.execute("""
            UPDATE OR IGNORE compound_similarities SET compound_a_id = ? WHERE compound_a_id = ?
        """, (keep_id, remove_id))
        conn.execute("""
            UPDATE OR IGNORE compound_similarities SET compound_b_id = ? WHERE compound_b_id = ?
        """, (keep_id, remove_id))
        # 删除自环
        conn.execute("DELETE FROM compound_similarities WHERE compound_a_id = compound_b_id")

        # 迁移 resistance_compounds
        conn.execute("""
            UPDATE OR IGNORE resistance_compounds SET compound_id = ? WHERE compound_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 迁移 patent_compounds
        conn.execute("""
            UPDATE OR IGNORE patent_compounds SET compound_id = ? WHERE compound_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 迁移 compound_diseases
        conn.execute("""
            DELETE FROM compound_diseases WHERE compound_id = ? AND disease_id IN (
                SELECT disease_id FROM compound_diseases WHERE compound_id = ?
            )
        """, (remove_id, keep_id))
        conn.execute("""
            UPDATE OR IGNORE compound_diseases SET compound_id = ? WHERE compound_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 删除旧化合物
        conn.execute("DELETE FROM compounds WHERE id = ?", (remove_id,))

        conn.execute("PRAGMA foreign_keys = ON")
        conn.commit()

    except Exception as e:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.commit()
        print(f"[fusion] 合并化合物失败: {e}")

    conn.close()
    return migrated


def merge_diseases(keep_id: int, remove_id: int) -> int:
    """合并两个疾病。"""
    conn = get_conn()
    migrated = 0

    try:
        conn.execute("PRAGMA foreign_keys = OFF")

        # 迁移 paper_diseases
        conn.execute("""
            DELETE FROM paper_diseases WHERE disease_id = ? AND paper_id IN (
                SELECT paper_id FROM paper_diseases WHERE disease_id = ?
            )
        """, (remove_id, keep_id))
        conn.execute("""
            UPDATE OR IGNORE paper_diseases SET disease_id = ? WHERE disease_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 迁移 target_diseases
        conn.execute("""
            DELETE FROM target_diseases WHERE disease_id = ? AND target_id IN (
                SELECT target_id FROM target_diseases WHERE disease_id = ?
            )
        """, (remove_id, keep_id))
        conn.execute("""
            UPDATE OR IGNORE target_diseases SET disease_id = ? WHERE disease_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 迁移 compound_diseases
        conn.execute("""
            DELETE FROM compound_diseases WHERE disease_id = ? AND compound_id IN (
                SELECT compound_id FROM compound_diseases WHERE disease_id = ?
            )
        """, (remove_id, keep_id))
        conn.execute("""
            UPDATE OR IGNORE compound_diseases SET disease_id = ? WHERE disease_id = ?
        """, (keep_id, remove_id))
        migrated += conn.execute("SELECT changes()").fetchone()[0]

        # 删除旧疾病
        conn.execute("DELETE FROM diseases WHERE id = ?", (remove_id,))

        conn.execute("PRAGMA foreign_keys = ON")
        conn.commit()

    except Exception as e:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.commit()
        print(f"[fusion] 合并疾病失败: {e}")

    conn.close()
    return migrated


# ===================== 自动融合 =====================

def auto_fuse(paper_ids: List[str] = None) -> Dict:
    """
    自动执行知识融合：发现重复实体 → 合并 → 返回融合报告。

    Args:
        paper_ids: 仅对这些论文涉及的化合物做增量融合（不传则扫全库，慎用）

    返回: {
        "targets_merged": 3,
        "compounds_merged": 1,
        "diseases_merged": 2,
        "details": [...]
    }
    """
    report = {"targets_merged": 0, "compounds_merged": 0, "diseases_merged": 0, "details": []}

    # 靶点融合
    target_dups = find_duplicate_targets()
    for d in target_dups:
        # 保留 ID 较小的（通常是先入库的）
        keep_id = min(d["id_a"], d["id_b"])
        remove_id = max(d["id_a"], d["id_b"])
        migrated = merge_targets(keep_id, remove_id)
        report["targets_merged"] += 1
        report["details"].append({
            "type": "target",
            "kept": d["name_a"] if keep_id == d["id_a"] else d["name_b"],
            "removed": d["name_b"] if keep_id == d["id_a"] else d["name_a"],
            "similarity": d["similarity"],
            "migrated_relations": migrated,
        })

    # 化合物融合（增量范围）
    compound_dups = find_duplicate_compounds(paper_ids=paper_ids)
    for d in compound_dups:
        keep_id = min(d["id_a"], d["id_b"])
        remove_id = max(d["id_a"], d["id_b"])
        migrated = merge_compounds(keep_id, remove_id)
        report["compounds_merged"] += 1
        report["details"].append({
            "type": "compound",
            "kept": d["name_a"] if keep_id == d["id_a"] else d["name_b"],
            "removed": d["name_b"] if keep_id == d["id_a"] else d["name_a"],
            "similarity": d["similarity"],
            "migrated_relations": migrated,
        })

    # 疾病融合
    disease_dups = find_duplicate_diseases()
    for d in disease_dups:
        keep_id = min(d["id_a"], d["id_b"])
        remove_id = max(d["id_a"], d["id_b"])
        migrated = merge_diseases(keep_id, remove_id)
        report["diseases_merged"] += 1
        report["details"].append({
            "type": "disease",
            "kept": d["name_a"] if keep_id == d["id_a"] else d["name_b"],
            "removed": d["name_b"] if keep_id == d["id_a"] else d["name_a"],
            "similarity": d["similarity"],
            "migrated_relations": migrated,
        })

    return report


# ===================== 候选合并列表（人工确认用） =====================

def list_candidates() -> Dict:
    """
    列出所有待合并的候选对，供人工确认。

    返回: {
        "targets": [...],
        "compounds": [...],
        "diseases": [...]
    }
    """
    return {
        "targets": find_duplicate_targets(),
        "compounds": find_duplicate_compounds(),
        "diseases": find_duplicate_diseases(),
    }
