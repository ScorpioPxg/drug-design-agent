"""论文知识图谱高级查询接口

提供时间线、深度检索、骨架演进、跨域关联、图谱导出等查询功能。
"""

import json
import sqlite3
from typing import List, Dict, Any, Optional

from knowledge.graph_store import get_conn, DB_PATH


def _row_to_dict(row) -> dict:
    return dict(row) if row else {}


# ===================== 时间线查询 =====================

def timeline(target_name: str) -> dict:
    """
    某靶点研究的年度时间线：论文数、新化合物数、最佳活性值。

    返回:
        {
            "target": "...",
            "years": [
                {"year": 2020, "papers": 5, "compounds": 12, "best_ic50": 2.3},
                ...
            ]
        }
    """
    conn = get_conn()
    rows = conn.execute("""
        SELECT p.year,
               COUNT(DISTINCT p.id) as papers,
               COUNT(DISTINCT pc.compound_id) as compounds,
               MIN(a.activity_value) as best_activity,
               a.activity_type as best_activity_type,
               a.activity_unit as best_activity_unit
        FROM papers p
        JOIN paper_targets pt ON p.id = pt.paper_id
        JOIN targets t ON pt.target_id = t.id
        LEFT JOIN paper_compounds pc ON p.id = pc.paper_id
        LEFT JOIN activities a ON pc.compound_id = a.compound_id AND a.target_id = t.id
        WHERE t.normalized_name LIKE ?
        GROUP BY p.year
        ORDER BY p.year
    """, (f"%{target_name.strip().lower()}%",)).fetchall()
    conn.close()

    return {
        "target": target_name,
        "years": [{
            "year": r["year"],
            "papers": r["papers"],
            "compounds": r["compounds"],
            "best_activity": r["best_activity"],
            "best_activity_type": r["best_activity_type"],
            "best_activity_unit": r["best_activity_unit"],
        } for r in rows if r["year"]]
    }


# ===================== 深度检索 =====================

def deep_search(target_name: str, activity_type: str = "IC50",
                threshold: float = 100, limit: int = 50) -> dict:
    """
    高效价化合物检索：含骨架、来源论文、活性数据。

    返回:
        {
            "target": "...",
            "criteria": {"activity_type": "IC50", "threshold": 100},
            "compounds": [
                {
                    "smiles": "...", "name": "...",
                    "activity_value": 2.3, "activity_type": "IC50",
                    "scaffold": "...",
                    "paper_title": "...", "paper_year": 2024, "doi": "..."
                }, ...
            ]
        }
    """
    conn = get_conn()
    rows = conn.execute("""
        SELECT c.canonical_smiles, c.name, a.activity_value, a.activity_type, a.activity_unit,
               s.smiles as scaffold, s.name as scaffold_name,
               p.title as paper_title, p.year as paper_year, p.doi
        FROM activities a
        JOIN compounds c ON a.compound_id = c.id
        JOIN targets t ON a.target_id = t.id
        LEFT JOIN compound_scaffolds cs ON c.id = cs.compound_id
        LEFT JOIN scaffolds s ON cs.scaffold_id = s.id
        LEFT JOIN paper_compounds pc ON c.id = pc.compound_id
        LEFT JOIN papers p ON pc.paper_id = p.id
        WHERE t.normalized_name LIKE ?
          AND a.activity_type = ?
          AND a.activity_value <= ?
        ORDER BY a.activity_value
        LIMIT ?
    """, (f"%{target_name.strip().lower()}%", activity_type, threshold, limit)).fetchall()
    conn.close()

    return {
        "target": target_name,
        "criteria": {"activity_type": activity_type, "threshold": threshold},
        "total": len(rows),
        "compounds": [{
            "smiles": r["canonical_smiles"],
            "name": r["name"],
            "activity_value": r["activity_value"],
            "activity_type": r["activity_type"],
            "activity_unit": r["activity_unit"],
            "scaffold": r["scaffold"],
            "scaffold_name": r["scaffold_name"],
            "paper_title": r["paper_title"],
            "paper_year": r["paper_year"],
            "doi": r["doi"],
        } for r in rows]
    }


# ===================== 骨架演进 =====================

def scaffold_evolution(scaffold_id: int = None, target_name: str = None) -> dict:
    """
    某骨架在不同年份的活性数据变化。

    返回:
        {
            "scaffold": "...",
            "target": "...",
            "timeline": [
                {"year": 2020, "compound": "...", "smiles": "...", "activity": 5.2}, ...
            ]
        }
    """
    conn = get_conn()
    conditions = []
    params = []

    if scaffold_id:
        conditions.append("s.id = ?")
        params.append(scaffold_id)
    if target_name:
        conditions.append("t.normalized_name LIKE ?")
        params.append(f"%{target_name.strip().lower()}%")

    where = "WHERE " + " AND ".join(conditions) if conditions else ""

    rows = conn.execute(f"""
        SELECT p.year, c.canonical_smiles, c.name, a.activity_value, a.activity_type,
               s.smiles as scaffold_smiles
        FROM activities a
        JOIN compounds c ON a.compound_id = c.id
        JOIN compound_scaffolds cs ON c.id = cs.compound_id
        JOIN scaffolds s ON cs.scaffold_id = s.id
        JOIN paper_compounds pc ON c.id = pc.compound_id
        JOIN papers p ON pc.paper_id = p.id
        JOIN targets t ON a.target_id = t.id
        {where}
        ORDER BY p.year, a.activity_value
    """, params).fetchall()
    conn.close()

    return {
        "scaffold": rows[0]["scaffold_smiles"] if rows else "",
        "target": target_name or "",
        "timeline": [{
            "year": r["year"],
            "compound": r["name"],
            "smiles": r["canonical_smiles"],
            "activity": r["activity_value"],
            "activity_type": r["activity_type"],
        } for r in rows]
    }


# ===================== 跨域关联 =====================

def cross_domain(compound_id: int) -> dict:
    """
    化合物跨域关联：找共享骨架/高相似度的化合物及其靶点。

    返回:
        {
            "compound": "...",
            "related": [
                {"smiles": "...", "name": "...", "target": "...",
                 "activity": 3.2, "similarity": 0.85}, ...
            ]
        }
    """
    conn = get_conn()

    # 获取目标化合物信息
    comp = conn.execute("SELECT * FROM compounds WHERE id = ?", (compound_id,)).fetchone()
    if not comp:
        conn.close()
        return {"compound": "", "related": []}

    # 方法1: 共享骨架的化合物
    scaffold_related = conn.execute("""
        SELECT DISTINCT c2.id, c2.canonical_smiles, c2.name,
               t.name as target, a.activity_value, a.activity_type,
               'scaffold' as relation_type
        FROM compound_scaffolds cs1
        JOIN compound_scaffolds cs2 ON cs1.scaffold_id = cs2.scaffold_id
        JOIN compounds c2 ON cs2.compound_id = c2.id
        LEFT JOIN activities a ON c2.id = a.compound_id
        LEFT JOIN targets t ON a.target_id = t.id
        WHERE cs1.compound_id = ? AND c2.id != ?
        LIMIT 20
    """, (compound_id, compound_id)).fetchall()

    # 方法2: 高相似度化合物
    sim_related = conn.execute("""
        SELECT c2.id, c2.canonical_smiles, c2.name,
               t.name as target, a.activity_value, a.activity_type,
               cs.tanimoto as similarity
        FROM compound_similarities cs
        JOIN compounds c2 ON (CASE WHEN cs.compound_a_id = ? THEN cs.compound_b_id ELSE cs.compound_a_id END) = c2.id
        LEFT JOIN activities a ON c2.id = a.compound_id
        LEFT JOIN targets t ON a.target_id = t.id
        WHERE (cs.compound_a_id = ? OR cs.compound_b_id = ?)
          AND c2.id != ?
        ORDER BY cs.tanimoto DESC
        LIMIT 20
    """, (compound_id, compound_id, compound_id, compound_id)).fetchall()

    conn.close()

    related = []
    seen = set()
    for r in list(scaffold_related) + list(sim_related):
        if r["id"] not in seen:
            seen.add(r["id"])
            related.append({
                "id": r["id"],
                "smiles": r["canonical_smiles"],
                "name": r["name"],
                "target": r["target"],
                "activity": r["activity_value"],
                "activity_type": r["activity_type"],
                "relation_type": r.get("relation_type", "similar"),
                "similarity": r.get("similarity"),
            })

    return {
        "compound": comp["name"] or comp["canonical_smiles"],
        "smiles": comp["canonical_smiles"],
        "related": related
    }


# ===================== 全文搜索 =====================

def search_papers_fts(query: str, limit: int = 20) -> List[dict]:
    """FTS5 全文搜索论文"""
    conn = get_conn()

    # 清理 FTS5 查询：转义特殊字符，避免 FTS5 将 - 等解析为列名
    import re
    safe_query = re.sub(r'[-\+\*\(\)\[\]{}~@#\$%^&=\|\\]', ' ', query)
    safe_query = ' '.join(safe_query.split())  # 压缩空白

    if not safe_query:
        conn.close()
        return []

    try:
        rows = conn.execute("""
            SELECT p.id, p.title, p.year, p.doi, p.relevance_score
            FROM papers_fts
            JOIN papers p ON papers_fts.rowid = p.rowid
            WHERE papers_fts MATCH ?
            ORDER BY rank
            LIMIT ?
        """, (safe_query, limit)).fetchall()
    except Exception:
        # FTS5 失败时用 LIKE 兜底
        like_pattern = f"%{safe_query}%"
        rows = conn.execute("""
            SELECT p.id, p.title, p.year, p.doi, p.relevance_score
            FROM papers p
            WHERE p.title LIKE ? OR p.abstract LIKE ?
            ORDER BY p.relevance_score DESC
            LIMIT ?
        """, (like_pattern, like_pattern, limit)).fetchall()

    conn.close()
    return [dict(r) for r in rows]


# ===================== 图谱导出 =====================

def export_graph(target_name: str = None, limit: int = 200) -> dict:
    """
    导出图谱数据为 Cytoscape.js 格式。

    返回:
        {
            "nodes": [{"data": {"id": "...", "label": "...", "type": "...", ...}}],
            "edges": [{"data": {"source": "...", "target": "...", "label": "...", ...}}]
        }
    """
    conn = get_conn()
    nodes = []
    edges = []
    seen_nodes = set()

    # 查询条件
    target_filter = ""
    params = []
    if target_name:
        target_filter = "WHERE t.normalized_name LIKE ?"
        params = [f"%{target_name.strip().lower()}%"]

    # 获取靶点
    targets = conn.execute(f"""
        SELECT DISTINCT t.id, t.name, t.uniprot_id, t.protein_family
        FROM targets t
        LEFT JOIN paper_targets pt ON t.id = pt.target_id
        LEFT JOIN paper_compounds pc ON pt.paper_id = pc.paper_id
        LEFT JOIN activities a ON pc.compound_id = a.compound_id AND a.target_id = t.id
        {target_filter}
        LIMIT 20
    """, params).fetchall()

    for t in targets:
        tid = f"target_{t['id']}"
        if tid not in seen_nodes:
            seen_nodes.add(tid)
            nodes.append({"data": {
                "id": tid, "label": t["name"], "type": "target",
                "uniprot_id": t["uniprot_id"] or "", "protein_family": t["protein_family"] or ""
            }})

    # 获取化合物及活性数据
    compound_ids = set()
    for t in targets:
        comps = conn.execute("""
            SELECT DISTINCT c.id, c.canonical_smiles, c.name, c.molecular_weight,
                   a.activity_value, a.activity_type, a.activity_unit
            FROM compounds c
            JOIN activities a ON c.id = a.compound_id
            WHERE a.target_id = ?
            ORDER BY a.activity_value
            LIMIT 50
        """, (t["id"],)).fetchall()

        tid = f"target_{t['id']}"
        for c in comps:
            cid = f"compound_{c['id']}"
            if cid not in seen_nodes:
                seen_nodes.add(cid)
                label = c["name"] or (c["canonical_smiles"][:20] if c["canonical_smiles"] else f"Compound {c['id']}")
                nodes.append({"data": {
                    "id": cid,
                    "label": label,
                    "type": "compound",
                    "smiles": c["canonical_smiles"] or "",
                    "mw": c["molecular_weight"],
                    "name": c["name"] or "",
                }})
                compound_ids.add(c["id"])

            # 化合物→靶点 边
            edges.append({"data": {
                "id": f"act_{c['id']}_{t['id']}",
                "source": cid, "target": tid,
                "label": f"{c['activity_type']}: {c['activity_value']} {c['activity_unit']}",
                "type": "activity",
                "weight": max(1, min(5, 5 - (c['activity_value'] or 100) / 100))
            }})

    # 获取骨架及关联
    for cid in list(compound_ids)[:50]:
        scaffolds = conn.execute("""
            SELECT s.id, s.smiles, s.name, s.compound_count
            FROM scaffolds s
            JOIN compound_scaffolds cs ON s.id = cs.scaffold_id
            WHERE cs.compound_id = ?
        """, (cid,)).fetchall()

        for s in scaffolds:
            sid = f"scaffold_{s['id']}"
            if sid not in seen_nodes:
                seen_nodes.add(sid)
                nodes.append({"data": {
                    "id": sid,
                    "label": s["name"] or s["smiles"][:20],
                    "type": "scaffold",
                    "smiles": s["smiles"],
                    "compound_count": s["compound_count"],
                }})

            edges.append({"data": {
                "id": f"scf_{cid}_{s['id']}",
                "source": f"compound_{cid}", "target": sid,
                "label": "scaffold", "type": "scaffold"
            }})

    # 获取论文
    if target_name:
        papers = conn.execute("""
            SELECT DISTINCT p.id, p.title, p.year
            FROM papers p
            JOIN paper_targets pt ON p.id = pt.paper_id
            JOIN targets t ON pt.target_id = t.id
            WHERE t.normalized_name LIKE ?
            ORDER BY p.year DESC LIMIT 30
        """, (f"%{target_name.strip().lower()}%",)).fetchall()
    else:
        papers = conn.execute("""
            SELECT DISTINCT p.id, p.title, p.year
            FROM papers p
            ORDER BY p.year DESC LIMIT 30
        """).fetchall()

    # 添加论文节点和边
    for p in papers:
        pid = f"paper_{p['id']}"
        if pid not in seen_nodes:
            seen_nodes.add(pid)
            title = p["title"] or f"Paper ({p['year'] or '?'})"
            nodes.append({"data": {
                "id": pid, "label": title[:40],
                "type": "paper", "year": p["year"],
                "full_title": p["title"] or "",
            }})

        # 论文→靶点 边
        for t in targets:
            pt_link = conn.execute(
                "SELECT 1 FROM paper_targets WHERE paper_id = ? AND target_id = ?",
                (p["id"], t["id"])
            ).fetchone()
            if pt_link:
                edges.append({"data": {
                    "id": f"pt_{p['id']}_{t['id']}",
                    "source": pid, "target": f"target_{t['id']}",
                    "label": "research", "type": "paper_target"
                }})

        # 论文→化合物 边
        pc_links = conn.execute("""
            SELECT compound_id FROM paper_compounds WHERE paper_id = ?
        """, (p["id"],)).fetchall()
        for pc in pc_links:
            if pc["compound_id"] in compound_ids:
                edges.append({"data": {
                    "id": f"pc_{p['id']}_{pc['compound_id']}",
                    "source": pid, "target": f"compound_{pc['compound_id']}",
                    "label": "reported", "type": "paper_compound"
                }})

        # 论文→方法 边
        pm_links = conn.execute("""
            SELECT m.id, m.name, m.category
            FROM methods m
            JOIN paper_methods pm ON m.id = pm.method_id
            WHERE pm.paper_id = ?
        """, (p["id"],)).fetchall()
        for m in pm_links:
            mid = f"method_{m['id']}"
            if mid not in seen_nodes:
                seen_nodes.add(mid)
                nodes.append({"data": {
                    "id": mid, "label": m["name"],
                    "type": "method", "category": m["category"] or "",
                }})
            edges.append({"data": {
                "id": f"pm_{p['id']}_{m['id']}",
                "source": pid, "target": mid,
                "label": "uses", "type": "paper_method"
            }})

        # 论文→疾病 边
        pd_links = conn.execute("""
            SELECT d.id, d.name, d.disease_type
            FROM diseases d
            JOIN paper_diseases pd ON d.id = pd.disease_id
            WHERE pd.paper_id = ?
        """, (p["id"],)).fetchall()
        for d in pd_links:
            did = f"disease_{d['id']}"
            if did not in seen_nodes:
                seen_nodes.add(did)
                nodes.append({"data": {
                    "id": did, "label": d["name"],
                    "type": "disease", "disease_type": d["disease_type"] or "",
                }})
            edges.append({"data": {
                "id": f"pd_{p['id']}_{d['id']}",
                "source": pid, "target": did,
                "label": "studies", "type": "paper_disease"
            }})

    # 获取靶点-疾病关系
    for t in targets:
        td_links = conn.execute("""
            SELECT d.id, d.name, d.disease_type, td.relationship_type
            FROM diseases d
            JOIN target_diseases td ON d.id = td.disease_id
            WHERE td.target_id = ?
        """, (t["id"],)).fetchall()
        for d in td_links:
            did = f"disease_{d['id']}"
            if did not in seen_nodes:
                seen_nodes.add(did)
                nodes.append({"data": {
                    "id": did, "label": d["name"],
                    "type": "disease", "disease_type": d["disease_type"] or "",
                }})
            edges.append({"data": {
                "id": f"td_{t['id']}_{d['id']}",
                "source": f"target_{t['id']}", "target": did,
                "label": d["relationship_type"] or "associated", "type": "target_disease"
            }})

    # 获取化合物-疾病关系（适应症）
    for cid in list(compound_ids)[:30]:
        cd_links = conn.execute("""
            SELECT d.id, d.name, d.disease_type, cd.indication_type
            FROM diseases d
            JOIN compound_diseases cd ON d.id = cd.disease_id
            WHERE cd.compound_id = ?
        """, (cid,)).fetchall()
        for d in cd_links:
            did = f"disease_{d['id']}"
            if did not in seen_nodes:
                seen_nodes.add(did)
                nodes.append({"data": {
                    "id": did, "label": d["name"],
                    "type": "disease", "disease_type": d["disease_type"] or "",
                }})
            edges.append({"data": {
                "id": f"cd_{cid}_{d['id']}",
                "source": f"compound_{cid}", "target": did,
                "label": d["indication_type"] or "indication", "type": "compound_disease"
            }})

    # 获取耐药性信息
    for t in targets:
        rt_links = conn.execute("""
            SELECT dr.id, dr.name, dr.mutation_site, dr.resistance_mechanism
            FROM drug_resistances dr
            JOIN resistance_targets rt ON dr.id = rt.resistance_id
            WHERE rt.target_id = ?
        """, (t["id"],)).fetchall()
        for r in rt_links:
            rid = f"resistance_{r['id']}"
            if rid not in seen_nodes:
                seen_nodes.add(rid)
                nodes.append({"data": {
                    "id": rid, "label": r["mutation_site"] or r["name"],
                    "type": "resistance", "mechanism": r["resistance_mechanism"] or "",
                }})
            edges.append({"data": {
                "id": f"rt_{r['id']}_{t['id']}",
                "source": rid, "target": f"target_{t['id']}",
                "label": "resistance", "type": "resistance_target"
            }})

    # 获取专利信息
    if target_name:
        patents = conn.execute("""
            SELECT DISTINCT pt.id, pt.patent_number, pt.title, pt.assignee
            FROM patents pt
            JOIN paper_patents pp ON pt.id = pp.patent_id
            JOIN paper_targets pta ON pp.paper_id = pta.paper_id
            JOIN targets t ON pta.target_id = t.id
            WHERE t.normalized_name LIKE ?
            LIMIT 20
        """, (f"%{target_name.strip().lower()}%",)).fetchall()
        for pt in patents:
            ptid = f"patent_{pt['id']}"
            if ptid not in seen_nodes:
                seen_nodes.add(ptid)
                nodes.append({"data": {
                    "id": ptid, "label": pt["patent_number"],
                    "type": "patent", "title": pt["title"] or "", "assignee": pt["assignee"] or "",
                }})

    conn.close()

    return {
        "nodes": nodes,
        "edges": edges,
        "stats": {"total_nodes": len(nodes), "total_edges": len(edges)}
    }


# ===================== 统计概览 =====================

def graph_summary(target_name: str = None) -> dict:
    """图谱概览统计"""
    conn = get_conn()

    stats = {}
    for table in ["papers", "compounds", "targets", "scaffolds", "activities", "authors"]:
        try:
            row = conn.execute(f"SELECT COUNT(*) as cnt FROM {table}").fetchone()
            stats[table] = row["cnt"]
        except:
            stats[table] = 0

    # 如果指定了靶点，返回靶点相关统计
    target_stats = {}
    if target_name:
        tn = f"%{target_name.strip().lower()}%"
        target_stats = {
            "papers": conn.execute(
                "SELECT COUNT(DISTINCT p.id) as cnt FROM papers p JOIN paper_targets pt ON p.id = pt.paper_id JOIN targets t ON pt.target_id = t.id WHERE t.normalized_name LIKE ?",
                (tn,)
            ).fetchone()["cnt"],
            "compounds": conn.execute(
                "SELECT COUNT(DISTINCT c.id) as cnt FROM compounds c JOIN activities a ON c.id = a.compound_id JOIN targets t ON a.target_id = t.id WHERE t.normalized_name LIKE ?",
                (tn,)
            ).fetchone()["cnt"],
        }

    conn.close()
    return {"overall": stats, "target": target_stats if target_name else None}
