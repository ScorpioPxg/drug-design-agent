"""LangChain Tools —— Agent 可调用的全部工具"""

import json
import logging
import os
from pathlib import Path
from langchain_core.tools import tool

from config import LLM_CONFIG, USE_ODESIGN, ODESIGN_CONFIG

logger = logging.getLogger("drug_pipeline")
logger.setLevel(logging.DEBUG)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter('[%(asctime)s] %(name)s %(levelname)s: %(message)s', datefmt='%H:%M:%S'))
    logger.addHandler(handler)


# ===================== 论文搜索与分析 =====================

@tool
def search_papers(query: str, max_results: int = 30, sort_by: str = "relevance") -> str:
    """
    在 PubMed 免费学术 API 中搜索论文（生物医药/药物化学论文主场）。
    当用户需要查找与某个靶点、疾病或研究方向相关的论文时使用。

    **默认按相关性排序**（relevance），便于找到与查询最匹配的论文：
    如需增量更新（找新论文），可显式传 `sort_by="date"`。
    返回的每篇论文会带 `in_graph` 标志：
      - `in_graph=True` 表示该论文已在图谱中，可跳过（避免重复分析）
      - `in_graph=False` 表示该论文是新的，需要分析

    Args:
        query: 搜索查询字符串，如 "HIV-1 protease inhibitor design"
        max_results: 最大返回结果数，默认 30
        sort_by: "relevance"（按相关性，默认）/ "date"（按发表日期，最新优先，用于增量更新）

    Returns:
        去重后的论文列表JSON，每篇含 `in_graph` 标志
    """
    from core.papers import search_papers as do_search
    from knowledge.graph_store import init_db, get_existing_paper_ids

    logger.info(f"[search_papers] 搜索: '{query}', max_results={max_results}, sort_by={sort_by}")
    papers = do_search(query=query, max_results=max_results, sort_by=sort_by)

    # 查图谱里已有的 paper id 集合
    init_db()
    try:
        existing_ids = get_existing_paper_ids()
    except Exception as e:
        logger.warning(f"[search_papers] 查图谱失败: {e}，in_graph 全部置为 False")
        existing_ids = set()

    paper_list = []
    new_count = 0
    for p in papers:
        d = p.to_dict()
        # 与 save_paper 的 id 格式保持一致
        pid = f"{d.get('source', 'unknown')}:{d.get('source_id', '')}"
        d["in_graph"] = pid in existing_ids
        if not d["in_graph"]:
            new_count += 1
        paper_list.append(d)

    logger.info(f"[search_papers] 找到 {len(paper_list)} 篇论文，其中 {new_count} 篇为新增")

    return json.dumps({
        "query": query,
        "sort_by": sort_by,
        "total": len(paper_list),
        "new_count": new_count,
        "existing_count": len(paper_list) - new_count,
        "papers": paper_list,
    }, ensure_ascii=False)


@tool
def screen_and_analyze(target_description: str, papers_json: str = "") -> str:
    """
    对论文进行相关性筛选（Tier1）+ 深度信息提取（Tier2）。
    从论文中提取：靶点信息、活性化合物（含SMILES/IC50）、SAR规则、作用机制。
    结果自动写入知识图谱。

    Args:
        target_description: 靶点或研究方向的描述，如 "HIV-1 protease inhibitor"
        papers_json: 论文列表JSON（来自 search_papers 的输出），如果为空则跳过

    Returns:
        JSON，含高相关论文及其深度分析结果
    """
    from analyzer.tier1_abstract import screen_papers
    from analyzer.tier2_fulltext import analyze_papers as deep_analyze

    if not papers_json:
        return json.dumps({"error": "请先使用 search_papers 获取论文列表"}, ensure_ascii=False)

    try:
        paper_data = json.loads(papers_json)
    except (json.JSONDecodeError, TypeError):
        import re
        paper_data = None
        m = re.search(r'"papers"\s*:\s*\[', papers_json)
        if m:
            start = m.start()
            depth = 0
            end = start
            for i, ch in enumerate(papers_json[start:], start):
                if ch == '[': depth += 1
                elif ch == ']':
                    depth -= 1
                    if depth == 0:
                        end = i + 1
                        break
            if end > start:
                try:
                    inner = papers_json[start:end]
                    paper_data = json.loads("{" + inner + "}")
                except json.JSONDecodeError:
                    pass
        if paper_data is None:
            return json.dumps({
                "error": "论文数据格式无效，请重新调用 search_papers 获取",
                "detail": papers_json[:200]
            }, ensure_ascii=False)

    if isinstance(paper_data, list):
        papers = paper_data
    elif isinstance(paper_data, dict):
        papers = paper_data.get("papers", [])
    else:
        papers = []

    if not papers:
        logger.warning("[screen_and_analyze] 没有论文可供分析")
        return json.dumps({"message": "没有论文可供分析"}, ensure_ascii=False)

    logger.info(f"[screen_and_analyze] 收到 {len(papers)} 篇论文，开始 Tier1 筛选...")

    # Tier 1: 摘要相关性筛选（降低阈值以保留更多论文）
    high_rel = screen_papers(papers, target_description, threshold=4.0)
    logger.info(f"[screen_and_analyze] Tier1 完成: {len(high_rel)} 篇高相关论文 (阈值≥4.0)")

    if not high_rel:
        logger.warning("[screen_and_analyze] 没有高相关论文")
        return json.dumps({
            "tier1_total": len(papers),
            "tier1_high_relevance": 0,
            "message": "没有高相关论文（相关度≥4）",
        }, ensure_ascii=False)

    # 增量更新过滤：跳过已在图谱中的高相关论文（避免重复 LLM 分析）
    already_in_graph = [p for p in high_rel if p.get("in_graph")]
    new_high_rel = [p for p in high_rel if not p.get("in_graph")]
    if already_in_graph:
        logger.info(f"[screen_and_analyze] 跳过 {len(already_in_graph)} 篇已在图谱的高相关论文（增量更新）")
    if not new_high_rel:
        return json.dumps({
            "tier1_total": len(papers),
            "tier1_high_relevance": len(high_rel),
            "skipped_in_graph": len(already_in_graph),
            "message": f"高相关论文共 {len(high_rel)} 篇，全部已在图谱中，无需重新分析",
        }, ensure_ascii=False)

    # 用过滤后的论文进行后续排序
    high_rel = new_high_rel

    # Tier 2: PubMed 论文（药化内容完整）
    max_papers = 5
    logger.info(f"[screen_and_analyze] 开始 Tier2 深度分析 (PubMed:{len(high_rel)}篇, 最多{max_papers}篇)...")
    analyses = deep_analyze(high_rel[:max_papers], require_fulltext=True)
    logger.info(f"[screen_and_analyze] Tier2 完成: 分析了 {len(analyses)} 篇论文")

    # 构建论文 ID → 原始数据的映射（保留标题等元数据）
    paper_lookup = {}
    for p in high_rel:
        pid = p.get("id", p.get("source_id", ""))
        if pid:
            paper_lookup[pid] = p

    # ========== 写入知识图谱 ==========
    logger.info("[screen_and_analyze] 开始写入知识图谱...")
    from knowledge.graph_store import (
        init_db, save_paper, save_target, save_compound, save_activity,
        save_sar_rule, save_mechanism, link_paper_target,
        save_research_field, compute_compound_similarities,
        save_method, link_paper_method,
        save_disease, link_target_disease, link_paper_disease,
        save_drug_resistance, link_resistance_target,
        save_patent, link_paper_patent
    )
    init_db()

    all_compounds = []
    all_sar = []
    # 提取靶点名称，如果为空则使用 target_description
    extracted_target_name = analyses[0].get("target", {}).get("name", "") if analyses else ""
    target_name = extracted_target_name if extracted_target_name else target_description
    logger.info(f"[screen_and_analyze] 靶点: {target_name} (提取: '{extracted_target_name}', 描述: '{target_description}')")

    # 保存研究领域
    field_id = save_research_field(target_description)
    logger.info(f"[screen_and_analyze] 研究领域 ID: {field_id}")

    # 保存靶点
    target_info = analyses[0].get("target", {}) if analyses else {}
    target_id = save_target({
        "name": target_name,
        "uniprot_id": target_info.get("uniprot_id", ""),
        "pdb_id": target_info.get("pdb_id", ""),
        "organism": target_info.get("organism", ""),
        "protein_family": target_info.get("protein_family", ""),
        "binding_site_description": target_info.get("binding_site_description", ""),
        "key_residues": target_info.get("key_residues", []),
    })
    logger.info(f"[screen_and_analyze] 靶点 ID: {target_id}")

    for i, a in enumerate(analyses):
        pid = a.get("paper_id", "")
        logger.info(f"[screen_and_analyze] 论文 {i+1}/{len(analyses)}: {pid}")
        logger.info(f"  化合物: {len(a.get('compounds', []))}, SAR: {len(a.get('sar_rules', []))}, 方法: {len(a.get('methods', []))}, 疾病: {len(a.get('diseases', []))}")

        # 从原始论文数据中获取元数据
        orig = paper_lookup.get(pid, {})

        # 保存论文（保留标题、作者、年份等元数据）
        save_paper({
            "id": pid,
            "source": orig.get("source", ""),
            "source_id": orig.get("source_id", pid),
            "title": orig.get("title", ""),
            "authors": orig.get("authors", []),
            "year": orig.get("year"),
            "abstract": orig.get("abstract", ""),
            "doi": orig.get("doi", ""),
            "journal": orig.get("journal", ""),
            "url": orig.get("url", ""),
            "relevance_score": a.get("relevance_score", 0),
        }, research_field_id=field_id)

        # 建立论文-靶点关系
        if target_id:
            link_paper_target(pid, target_id)

        # 保存化合物 + 活性数据
        comps = a.get("compounds", [])
        for c in comps:
            compound_name = c.get("name", "?")
            compound_smiles = c.get("smiles", "")
            logger.info(f"  化合物: {compound_name}, SMILES: {compound_smiles[:30] if compound_smiles else '无'}")
            compound_id = save_compound(c, source_paper_id=pid)
            if compound_id and target_id:
                # 保存活性数据（如果有）
                if c.get("activity_value") and c.get("activity_type"):
                    save_activity({
                        "compound_id": compound_id,
                        "target_id": target_id,
                        "activity_type": c.get("activity_type", ""),
                        "activity_value": c.get("activity_value", 0),
                        "activity_unit": c.get("activity_unit", ""),
                        "source_paper_id": pid,
                    })
                # 计算化合物相似度
                smiles = c.get("smiles", "")
                if smiles:
                    compute_compound_similarities(compound_id, smiles)
        all_compounds.extend(comps)

        # 保存 SAR 规则
        sars = a.get("sar_rules", [])
        for s in sars:
            save_sar_rule(s, source_paper_id=pid)
        all_sar.extend(sars)

        # 保存机制
        mech = a.get("mechanism", {})
        if mech and mech.get("mechanism_type"):
            save_mechanism(mech)

        # 保存研究方法
        methods = a.get("methods", [])
        for m in methods:
            if m.get("name"):
                logger.info(f"  方法: {m['name']} ({m.get('category', '')})")
                method_id = save_method(m["name"], m.get("category", ""), m.get("description", ""))
                if method_id and pid:
                    link_paper_method(pid, method_id)

        # 保存疾病
        diseases = a.get("diseases", [])
        for d in diseases:
            if d.get("name"):
                logger.info(f"  疾病: {d['name']} ({d.get('disease_type', '')})")
                disease_id = save_disease(d)
                if disease_id:
                    if pid:
                        link_paper_disease(pid, disease_id)
                    if target_id:
                        link_target_disease(target_id, disease_id)

        # 保存耐药性
        resistances = a.get("drug_resistances", [])
        for r in resistances:
            if r.get("name"):
                resistance_id = save_drug_resistance(r, source_paper_id=pid)
                if resistance_id and target_id:
                    link_resistance_target(resistance_id, target_id)

        # 保存专利
        patents = a.get("patents", [])
        for p in patents:
            if p.get("patent_number"):
                logger.info(f"  专利: {p['patent_number']}")
                patent_id = save_patent(p)
                if patent_id and pid:
                    link_paper_patent(pid, patent_id)

    # ========== 知识融合 ==========
    logger.info("[screen_and_analyze] 开始知识融合...")
    from knowledge.fusion import auto_fuse
    analyzed_pids = [a.get("paper_id", "") for a in analyses if a.get("paper_id")]
    fusion_report = auto_fuse(paper_ids=analyzed_pids)
    if fusion_report["targets_merged"] or fusion_report["compounds_merged"] or fusion_report["diseases_merged"]:
        logger.info(f"[screen_and_analyze] 融合完成: 合并靶点{fusion_report['targets_merged']}个, "
                    f"化合物{fusion_report['compounds_merged']}个, 疾病{fusion_report['diseases_merged']}个")
        for d in fusion_report["details"]:
            logger.info(f"  [{d['type']}] '{d['removed']}' → '{d['kept']}' (相似度{d['similarity']:.0%})")

    # 汇总日志
    from knowledge.graph_store import get_stats
    stats = get_stats()
    logger.info(f"[screen_and_analyze] 图谱写入完成:")
    logger.info(f"  论文: {stats.get('papers', 0)}, 化合物: {stats.get('compounds', 0)}, 靶点: {stats.get('targets', 0)}")
    logger.info(f"  方法: {stats.get('methods', 0)}, 疾病: {stats.get('diseases', 0)}, 专利: {stats.get('patents', 0)}")
    logger.info(f"  活性数据: {stats.get('activities', 0)}, SAR: {stats.get('sar_rules', 0)}, 机制: {stats.get('mechanisms', 0)}")

    # 提取分析过的论文 ID（供 extract_cot 直接用）
    analyzed_paper_ids = [a.get("paper_id", "") for a in analyses if a.get("paper_id", "")]

    return json.dumps({
        "tier1_total": len(papers),
        "tier1_high_relevance": len(high_rel) + len(already_in_graph),
        "skipped_in_graph": len(already_in_graph),
        "tier2_analyzed": len(analyses),
        "compounds_found": len(all_compounds),
        "sar_rules_found": len(all_sar),
        "target_info": analyses[0].get("target", {}) if analyses else {},
        "top_compounds": all_compounds[:10],
        "sar_rules": all_sar[:10],
        "analyzed_paper_ids": analyzed_paper_ids,
        "analyses_summary": f"已分析 {len(analyses)} 篇论文（全文分析），"
                            f"提取 {len(all_compounds)} 个化合物，{len(all_sar)} 条SAR规则，"
                            f"已写入知识图谱"
                            + (f"，跳过 {len(already_in_graph)} 篇已在图谱的论文" if already_in_graph else ""),
    }, ensure_ascii=False)


# ===================== 知识图谱查询 =====================

@tool
def query_knowledge(query_type: str, target: str) -> str:
    """
    查询知识图谱：已知化合物、SAR规则、论文、统计信息等。

    Args:
        query_type: 查询类型: "compounds" / "sar" / "papers" / "methods" / "diseases" / "all" / "stats"
        target: 靶点名称

    Returns:
        JSON格式查询结果
    """
    logger.info(f"[query_knowledge] 查询: type={query_type}, target='{target}'")
    from knowledge.graph_store import init_db, get_conn
    init_db()

    conn = get_conn()
    result = {"target": target, "query_type": query_type}

    tn = f"%{target.strip().lower()}%"

    if query_type in ("compounds", "all"):
        rows = conn.execute("""
            SELECT c.canonical_smiles, c.name, c.molecular_weight, c.logp,
                   a.activity_type, a.activity_value, a.activity_unit
            FROM compounds c
            JOIN activities a ON c.id = a.compound_id
            JOIN targets t ON a.target_id = t.id
            WHERE t.normalized_name LIKE ?
            ORDER BY a.activity_value
            LIMIT 50
        """, (tn,)).fetchall()
        result["compounds"] = [dict(r) for r in rows]

    if query_type in ("sar", "all"):
        rows = conn.execute("""
            SELECT * FROM sar_rules WHERE source_paper_id IN (
                SELECT paper_id FROM paper_targets pt
                JOIN targets t ON pt.target_id = t.id
                WHERE t.normalized_name LIKE ?
            ) LIMIT 20
        """, (tn,)).fetchall()
        result["sar_rules"] = [dict(r) for r in rows]

    if query_type in ("papers", "all"):
        rows = conn.execute("""
            SELECT p.id, p.title, p.year, p.doi, p.relevance_score
            FROM papers p
            JOIN paper_targets pt ON p.id = pt.paper_id
            JOIN targets t ON pt.target_id = t.id
            WHERE t.normalized_name LIKE ?
            ORDER BY p.year DESC, p.relevance_score DESC
            LIMIT 30
        """, (tn,)).fetchall()
        result["papers"] = [dict(r) for r in rows]

        # 时间线数据
        timeline = conn.execute("""
            SELECT p.year, COUNT(DISTINCT p.id) as papers,
                   COUNT(DISTINCT pc.compound_id) as compounds
            FROM papers p
            JOIN paper_targets pt ON p.id = pt.paper_id
            JOIN targets t ON pt.target_id = t.id
            LEFT JOIN paper_compounds pc ON p.id = pc.paper_id
            WHERE t.normalized_name LIKE ? AND p.year IS NOT NULL
            GROUP BY p.year
            ORDER BY p.year
        """, (tn,)).fetchall()
        result["timeline"] = [dict(r) for r in timeline]

    if query_type in ("methods", "all"):
        rows = conn.execute("""
            SELECT DISTINCT m.name, m.category, m.description, COUNT(pm.paper_id) as paper_count
            FROM methods m
            JOIN paper_methods pm ON m.id = pm.method_id
            JOIN paper_targets pt ON pm.paper_id = pt.paper_id
            JOIN targets t ON pt.target_id = t.id
            WHERE t.normalized_name LIKE ?
            GROUP BY m.id
            ORDER BY paper_count DESC
        """, (tn,)).fetchall()
        result["methods"] = [dict(r) for r in rows]

    if query_type in ("diseases", "all"):
        rows = conn.execute("""
            SELECT DISTINCT d.name, d.disease_type, d.description
            FROM diseases d
            JOIN target_diseases td ON d.id = td.disease_id
            JOIN targets t ON td.target_id = t.id
            WHERE t.normalized_name LIKE ?
        """, (tn,)).fetchall()
        result["diseases"] = [dict(r) for r in rows]

    if query_type == "stats":
        from knowledge.graph_store import get_stats
        result["stats"] = get_stats()

    conn.close()

    # 日志输出查询结果摘要
    for key in ["papers", "compounds", "sar_rules", "methods", "diseases", "timeline"]:
        if key in result and result[key]:
            logger.info(f"[query_knowledge] {key}: {len(result[key])} 条")

    return json.dumps(result, ensure_ascii=False)


@tool
def query_knowledge_graph(query_mode: str, target: str = "", params: str = "") -> str:
    """
    知识图谱高级查询：时间线、深度检索、骨架演进、跨域关联。

    Args:
        query_mode: 查询模式
            - "timeline": 某靶点研究的时间线（按年统计论文数、化合物数、最佳活性）
            - "deep_search": 高效价化合物检索（含骨架和来源论文）
            - "scaffold": 骨架演进分析（某骨架在不同年份的活性变化）
            - "cross_domain": 跨域关联（找共享骨架/相似化合物及其靶点）
            - "search": FTS5 全文搜索论文
            - "summary": 图谱统计概览
        target: 靶点名称（timeline/deep_search/summary 需要）
        params: JSON 格式的额外参数（可选），如:
            - deep_search: {"activity_type": "IC50", "threshold": 100}
            - scaffold: {"scaffold_id": 1}
            - cross_domain: {"compound_id": 1}
            - search: {"query": "关键词"}

    Returns:
        JSON 格式查询结果
    """
    from knowledge.queries import (
        timeline, deep_search, scaffold_evolution, cross_domain,
        search_papers_fts, graph_summary
    )
    from knowledge.graph_store import init_db
    init_db()

    extra = {}
    if params:
        try:
            extra = json.loads(params)
        except (json.JSONDecodeError, TypeError):
            pass

    if query_mode == "timeline":
        return json.dumps(timeline(target), ensure_ascii=False)

    elif query_mode == "deep_search":
        return json.dumps(deep_search(
            target,
            activity_type=extra.get("activity_type", "IC50"),
            threshold=extra.get("threshold", 100),
        ), ensure_ascii=False)

    elif query_mode == "scaffold":
        return json.dumps(scaffold_evolution(
            scaffold_id=extra.get("scaffold_id"),
            target_name=target or None,
        ), ensure_ascii=False)

    elif query_mode == "cross_domain":
        cid = extra.get("compound_id", 0)
        if not cid:
            return json.dumps({"error": "需要提供 compound_id 参数"}, ensure_ascii=False)
        return json.dumps(cross_domain(cid), ensure_ascii=False)

    elif query_mode == "search":
        q = extra.get("query", target)
        return json.dumps(search_papers_fts(q), ensure_ascii=False)

    elif query_mode == "summary":
        return json.dumps(graph_summary(target or None), ensure_ascii=False)

    return json.dumps({"error": f"未知查询模式: {query_mode}"}, ensure_ascii=False)


@tool
def export_graph_data(target: str = "") -> str:
    """
    导出知识图谱数据为 Cytoscape.js 可视化格式。
    可指定靶点名称导出子图，或留空导出全图。

    Args:
        target: 靶点名称（可选），留空导出全图

    Returns:
        JSON，含 nodes 和 edges 数组，可直接传给 Cytoscape.js
    """
    from knowledge.queries import export_graph
    from knowledge.graph_store import init_db
    init_db()
    return json.dumps(export_graph(target), ensure_ascii=False)


# ===================== 分子生成与打分 =====================

@tool
def generate_and_score(
    target: str,
    target_sequence: str = "",
    smiles_list: str = "",
    num_mols: int = 50,
) -> str:
    """
    对候选药物分子进行**四层漏斗完整打分**并排名。
    如果提供 SMILES 列表，直接打分；否则从知识图谱中提取已知化合物进行评分。

    **四层漏斗结构**:
      L1 分子质量 (QED + SA + Lipinski + MW/logP/TPSA/HBD/HBA + Tanimoto 多样性)
      L2 结合亲和力 (DeepPurpose BindingDB 深度学习模型, 替代分子对接)
      L3 ADMET 安全性 (DeepChem Tox21/BBBP/ClinTox/SIDER + 40+ 毒性 SMARTS)
      L4 综合排名 (L1*0.20 + L2*0.50 + L3*0.20 + UniMol*0.10)

    Args:
        target: 靶点名称，如 "HIV-1 protease"
        target_sequence: 靶点氨基酸序列（**强烈建议传入**以激活 L2 深度学习预测）
        smiles_list: 逗号分隔的 SMILES 列表（可选）
        num_mols: 最多打分分子数（默认 50）

    Returns:
        JSON，含 L1/L2/L3/UniMol/final_score/毒性标志/quality_gate 等完整字段
    """
    logger.info(f"[generate_and_score] 靶点: '{target}', has_seq: {bool(target_sequence)}, "
                f"smiles_list: {bool(smiles_list)}, num_mols: {num_mols}")

    candidates = []
    if smiles_list:
        candidates = [s.strip() for s in smiles_list.split(",") if s.strip()]

    if not candidates:
        from knowledge.graph_store import init_db, get_conn
        init_db()
        conn = get_conn()
        tn = f"%{target.strip().lower()}%"
        rows = conn.execute("""
            SELECT DISTINCT c.canonical_smiles, c.name
            FROM compounds c
            JOIN activities a ON c.id = a.compound_id
            JOIN targets t ON a.target_id = t.id
            WHERE t.normalized_name LIKE ?
            ORDER BY a.activity_value
            LIMIT ?
        """, (tn, num_mols * 2)).fetchall()
        candidates = [r["canonical_smiles"] for r in rows if r["canonical_smiles"]]

        if not candidates:
            rows = conn.execute("""
                SELECT DISTINCT c.canonical_smiles, c.name
                FROM compounds c
                JOIN paper_compounds pc ON c.id = pc.compound_id
                JOIN paper_targets pt ON pc.paper_id = pt.paper_id
                JOIN targets t ON pt.target_id = t.id
                WHERE t.normalized_name LIKE ?
                LIMIT ?
            """, (tn, num_mols * 2)).fetchall()
            candidates = [r["canonical_smiles"] for r in rows if r["canonical_smiles"]]

        conn.close()

        if not candidates:
            return json.dumps({
                "target": target,
                "message": "知识图谱中没有该靶点的候选分子（化合物没有SMILES数据）。"
                           "如果你已经调用了 design_molecules 设计出新分子，请改用 score_molecules_advanced 工具，"
                           "把新分子的 SMILES 通过 smiles_list 参数传入进行打分。",
                "molecules": [],
                "hint": "use score_molecules_advanced(smiles_list=...) instead",
            }, ensure_ascii=False)

    from designer.filters import filter_molecules
    valid = filter_molecules(candidates[:num_mols * 2])[:num_mols]

    # 尝试用四层漏斗打分器（DeepPurpose + DeepChem）
    try:
        from designer.advanced_scorer import rank_molecules_advanced
        if not target_sequence:
            return json.dumps({
                "target": target,
                "error": "四层漏斗打分需要 target_sequence 参数。请从 search_pdb 工具获取靶点蛋白序列后传入。",
                "molecules": [],
            }, ensure_ascii=False)
        results = rank_molecules_advanced(valid, target, target_sequence)
        used_engine = "four_layer_funnel_v1 (DeepPurpose + DeepChem + UniMol)"
    except Exception as e:
        # 兜底：使用简化版打分器
        logger.warning(f"[generate_and_score] 四层漏斗不可用 ({e})，回退到简化版")
        from designer.scorer import rank_molecules
        results = rank_molecules(valid, target_sequence)
        used_engine = "simplified_fallback"

    return json.dumps({
        "target": target,
        "engine": used_engine,
        "total_candidates": len(candidates),
        "after_filter": len(valid),
        "top_molecules": results[:10],
    }, ensure_ascii=False)


@tool
def score_molecules_advanced(
    smiles_list: str,
    target: str,
    target_sequence: str = "",
) -> str:
    """
    用四层漏斗（L1+L2+L3+UniMol）对一组 SMILES 完整打分，返回全字段结果。
    区别于 generate_and_score：不会从图谱拉取化合物，专用于对外部传入的分子打分。

    Args:
        smiles_list: 逗号分隔的 SMILES 列表
        target: 靶点名称
        target_sequence: 靶点氨基酸序列（必需，激活 L2 深度学习预测）

    Returns:
        JSON 数组，每个分子含 L1/L2/L3/UniMol/final_score/toxicity_flags 等字段
    """
    from designer.advanced_scorer import rank_molecules_advanced, is_available

    if not is_available():
        return json.dumps({
            "error": "四层漏斗打分器不可用（DeepPurpose/DeepChem 未安装或模型缺失）",
            "molecules": [],
        }, ensure_ascii=False)

    if not target_sequence:
        return json.dumps({
            "error": "缺少 target_sequence。请先调用 search_pdb 获取靶点蛋白序列。",
            "molecules": [],
        }, ensure_ascii=False)

    smiles = [s.strip() for s in smiles_list.split(",") if s.strip()]
    if not smiles:
        return json.dumps({"error": "smiles_list 为空", "molecules": []}, ensure_ascii=False)

    logger.info(f"[score_molecules_advanced] 靶点: '{target}', 分子数: {len(smiles)}")
    results = rank_molecules_advanced(smiles, target, target_sequence)

    return json.dumps({
        "target": target,
        "engine": "four_layer_funnel_v1 (DeepPurpose + DeepChem + UniMol)",
        "total": len(results),
        "top_molecules": results[:10],
    }, ensure_ascii=False)


# ===================== 知识融合 =====================

@tool
def fuse_knowledge(auto: bool = True) -> str:
    """
    对知识图谱中的重复实体进行融合（去重合并）。
    自动识别同义靶点、化合物、疾病并合并。

    Args:
        auto: True=自动合并, False=只列出候选对不合并

    Returns:
        JSON，含融合结果或候选列表
    """
    from knowledge.fusion import auto_fuse, list_candidates
    from knowledge.graph_store import init_db
    init_db()

    if auto:
        report = auto_fuse()
        return json.dumps({
            "action": "auto_fuse",
            "targets_merged": report["targets_merged"],
            "compounds_merged": report["compounds_merged"],
            "diseases_merged": report["diseases_merged"],
            "details": report["details"],
            "summary": f"合并靶点{report['targets_merged']}个, 化合物{report['compounds_merged']}个, 疾病{report['diseases_merged']}个"
        }, ensure_ascii=False)
    else:
        candidates = list_candidates()
        return json.dumps({
            "action": "list_candidates",
            "target_pairs": len(candidates["targets"]),
            "compound_pairs": len(candidates["compounds"]),
            "disease_pairs": len(candidates["diseases"]),
            "candidates": candidates,
        }, ensure_ascii=False)


# ===================== 思维链提取 =====================

@tool
def extract_cot(target: str = "", paper_ids: str = "", max_papers: int = 10) -> str:
    """
    对知识图谱中已分析的论文进行 Tier3 思维链（CoT）提取。
    提取药物设计推理：问题 → 推理思维链 → 答案。
    仅处理 PubMed 论文（生物医药药化内容完整）。

    需要在 screen_and_analyze 之后调用。推荐直接使用 screen_and_analyze
    返回的 analyzed_paper_ids 字段，确保只提取本次分析的论文。

    Args:
        target: 靶点名称（二选一），如 "HIV-1 protease"
        paper_ids: 逗号分隔的论文 ID 列表（二选一），如 "pubmed:37079533,pubmed:35089990"
        max_papers: 最多检索的论文数，默认10

    Returns:
        JSON，含提取的 CoT 条目数量和保存路径
    """
    from knowledge.graph_store import init_db, get_conn
    from analyzer.tier3_cot import analyze_papers_cot
    from analyzer.tier3_cot import load_cot_entries

    init_db()
    conn = get_conn()

    # 优先使用 paper_ids（精确匹配本次分析的论文）
    if paper_ids and paper_ids.strip():
        id_list = [pid.strip() for pid in paper_ids.split(',') if pid.strip()]
        placeholders = ','.join(['?'] * len(id_list))
        rows = conn.execute(f"""
            SELECT DISTINCT p.id, p.source, p.source_id, p.title, p.year, p.abstract
            FROM papers p
            WHERE p.id IN ({placeholders})
        """, id_list).fetchall()
        logger.info(f"[extract_cot] 使用指定论文 ID: {len(id_list)} 篇")
    else:
        # 按靶点名模糊搜索（兼容旧用法）
        if not target:
            return json.dumps({"error": "target 或 paper_ids 必须提供其一"}, ensure_ascii=False)
        tn = f"%{target.strip().lower()}%"
        rows = conn.execute("""
            SELECT DISTINCT p.id, p.source, p.source_id, p.title, p.year, p.abstract
            FROM papers p
            JOIN paper_targets pt ON p.id = pt.paper_id
            JOIN targets t ON pt.target_id = t.id
            WHERE t.normalized_name LIKE ?
            ORDER BY p.year DESC, p.relevance_score DESC
            LIMIT ?
        """, (tn, max_papers)).fetchall()
        logger.info(f"[extract_cot] 按靶点名搜索论文: {target}")

    conn.close()

    papers = [dict(r) for r in rows]

    # ==============================================
    # Tier3 关键步骤：用 PMID 重新拉取完整摘要
    # 图谱里存的是搜索阶段截断的（100-200字符），CoT 需要完整内容
    # ==============================================
    from analyzer.tier2_fulltext import fetch_full_paper_from_pubmed
    from analyzer.fulltext_fetcher import get_paper_fulltext

    papers_with_fulltext = []
    for p in papers:
        pid = p.get("source_id", "")
        if pid and pid.strip():
            # 用 PMID 拉取完整数据
            full_data = fetch_full_paper_from_pubmed(pid)
            if full_data:
                # 合并到原 paper 对象
                merged = dict(p)
                merged.update(full_data)
                papers_with_fulltext.append(merged)
            else:
                papers_with_fulltext.append(p)
        else:
            papers_with_fulltext.append(p)

    # 确保每篇都有完整文本（摘要 + PDF）
    for p in papers_with_fulltext:
        text = get_paper_fulltext(p)
        p["abstract"] = text  # 覆盖为完整文本

    pubmed_count = sum(1 for p in papers_with_fulltext if p.get("source") == "pubmed")

    if not papers_with_fulltext:
        return json.dumps({"error": f"未找到匹配的论文，请先运行 screen_and_analyze"}, ensure_ascii=False)

    logger.info(f"[extract_cot] 开始对 {len(papers_with_fulltext)} 篇论文进行 CoT 提取 (PubMed:{pubmed_count}篇)...")
    result = analyze_papers_cot(papers_with_fulltext)

    entries = load_cot_entries()
    logger.info(f"[extract_cot] 提取完成: 成功{result['extracted']}条, 跳过{result['skipped']}条, 总计{len(entries)}条")

    return json.dumps({
        "target": target,
        "papers_analyzed": len(papers),
        "extracted": result["extracted"],
        "skipped": result["skipped"],
        "saved": result["saved"],
        "total_entries": len(entries),
        "file": str(Path("data/cot.json")),
        "summary": f"从 {len(papers)} 篇论文中提取了 {result['extracted']} 条思维链，保存至 data/cot.json"
    }, ensure_ascii=False)


# ===================== 药物分子设计 =====================

@tool
def design_molecules(
    target: str,
    sar_rules_json: str = "",
    base_smiles: str = "",
    design_strategies: str = "",
    target_sequence: str = "",
    binding_site: str = "",
    pdb_id: str = "",
    ligand_code: str = "",
) -> str:
    """
    基于已分析的论文、SAR 规则和靶点结构，有理有据地设计新的药物分子。
    需要在 query_knowledge、extract_cot 和 search_pdb 之后调用。

    Args:
        target: 靶点名称
        sar_rules_json: 图谱中的 SAR 规则 JSON（从 query_knowledge 获取）
        base_smiles: 逗号分隔的代表化合物 SMILES（从 query_knowledge 获取）
        design_strategies: 药物设计策略（从 extract_cot 提取的思维链总结）
        target_sequence: 靶点蛋白序列（**从 search_pdb 取出**，用于结构层面设计理由）
        binding_site: 关键活性位点残基（**从 search_pdb 取出**，用于指导基团朝向/氢键设计）
        pdb_id: 靶标 PDB ID（**从 search_pdb 的 best_pdb_id 取出**，启用 ODesign 3D 生成）
        ligand_code: PDB 配体三字母码（如 "ZMR"，用于提取 hotspot；空则自动取所有 HETATM）

    Returns:
        JSON，含设计出来的分子列表，每个含 SMILES、设计理由、预期活性区间
    """
    import json
    from langchain_openai import ChatOpenAI

    logger.info(f"[design_molecules] 靶点: '{target}', SAR规则: {bool(sar_rules_json)}, "
                f"基础分子: {bool(base_smiles)}, target_seq: {bool(target_sequence)}, "
                f"binding_site: {bool(binding_site)}")

    # 加载 SAR 规则
    sar_rules = []
    if sar_rules_json:
        try:
            sar_rules = json.loads(sar_rules_json)
        except:
            pass

    # 加载基础分子
    base_mols = []
    if base_smiles:
        base_mols = [s.strip() for s in base_smiles.split(",") if s.strip()]

    # 构建设计提示词
    prompt = f"""你是资深药物化学家，基于以下信息，有理有据地设计5-8个新的抗{target}药物分子。

设计依据：
1. 靶点: {target}
2. SAR规则:
"""
    for i, rule in enumerate(sar_rules[:5], 1):
        if isinstance(rule, dict):
            mod = rule.get("modification", "")
            eff = rule.get("effect", "")
            prompt += f"   {i}. {mod} → {eff}\n"
        else:
            prompt += f"   {i}. {rule}\n"

    if base_mols:
        prompt += f"\n3. 代表化合物参考SMILES（在此基础上合理修饰）:\n"
        for i, smi in enumerate(base_mols[:3], 1):
            prompt += f"   {i}. {smi}\n"

    if design_strategies:
        prompt += f"\n4. 药物设计策略（从思维链提取）:\n"
        prompt += f"   {design_strategies}\n"

    if target_sequence:
        prompt += f"\n5. 靶点蛋白序列（前 80 aa，已从 PDB 结构获取）:\n   {target_sequence[:80]}...\n"
        prompt += f"   （共 {len(target_sequence)} 个残基）\n"

    if binding_site:
        prompt += f"\n6. 关键活性位点 / 结合位点（从 PDB 结构获取）:\n   {binding_site}\n"
        prompt += f"   设计时必须考虑：基团应能形成氢键/疏水作用与这些残基匹配\n"

    prompt += """
设计要求：
- 只返回 JSON，无其他文本
- 每个分子必须有：smiles, design_reason（设计理由，100字以内）, expected_ic50_range（预期IC50，如"1-10 nM"）
- 所有SMILES必须是RDKit可解析的有效分子
- 必须有理有据：说明对某个基础分子做了什么修饰，参考了哪条SAR规则
- **如果提供了靶点序列和结合位点**，设计理由中必须显式引用（如"针对残基 Asp25 引入氢键受体基团"）

输出格式示例：
{"molecules": [{"smiles": "...", "design_reason": "...", "expected_ic50_range": "..."}]}
"""

    # 自动获取 pdb_id（agent 可能没传，用 target 调 search_pdb 拿 best_pdb_id）
    if USE_ODESIGN and not pdb_id:
        try:
            _pdb_result = search_pdb.invoke({"target_name": target})
            pdb_id = json.loads(_pdb_result).get("best_pdb_id", "")
            if pdb_id:
                logger.info(f"[design_molecules] 自动获取 pdb_id={pdb_id}")
        except Exception as e:
            logger.warning(f"[design_molecules] 自动获取 pdb_id 失败: {e}")

    molecules = []
    # 优先用 ODesign 3D 生成（需要 pdb_id）
    if USE_ODESIGN and pdb_id:
        try:
            from designer.odesign_adapter import generate_molecules as odesign_gen
            mols = odesign_gen(
                target=target,
                pdb_id=pdb_id,
                ligand_code=ligand_code or ODESIGN_CONFIG.get("ligand_code") or None,
                modality=ODESIGN_CONFIG.get("modality", "ligand"),
                binder_len=ODESIGN_CONFIG.get("binder_len", 25),
                num_molecules=ODESIGN_CONFIG.get("num_molecules", 8),
            )
            molecules = [
                {"smiles": m["smiles"], "design_reason": m.get("design_reason", ""),
                 "expected_ic50_range": m.get("expected_ic50_range", "")}
                for m in mols
            ]
            logger.info(f"[design_molecules] ODesign 生成 {len(molecules)} 个分子")
        except Exception as e:
            logger.error(f"[design_molecules] ODesign 失败，回退 LLM: {e}")
            molecules = []

    # 回退 / 未启用 ODesign：走原 LLM 生成
    if not molecules:
        llm = ChatOpenAI(
            model="deepseek-v4-flash",
            api_key=LLM_CONFIG["api_key"],
            base_url="https://api.deepseek.com",
            temperature=0.3,
            timeout=120,
        )
        try:
            resp = llm.invoke(prompt)
            content = resp.content.strip()
            if "```" in content:
                import re
                match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', content)
                if match:
                    content = match.group(1)
            result = json.loads(content)
            molecules = result.get("molecules", [])
            logger.info(f"[design_molecules] LLM 设计了 {len(molecules)} 个新分子")
        except Exception as e:
            logger.error(f"[design_molecules] LLM 设计失败: {e}")
            return json.dumps({"target": target, "error": str(e), "molecules": []}, ensure_ascii=False)

    basis_parts = [f"{len(sar_rules)} 条SAR规则", f"{len(base_mols)} 个代表化合物"]
    if target_sequence:
        basis_parts.append("靶点结构信息")
    if USE_ODESIGN and pdb_id:
        basis_parts.append("ODesign 3D 生成")
    design_basis = "基于 " + " + ".join(basis_parts)

    return json.dumps({
        "target": target,
        "molecules": molecules,
        "design_basis": design_basis,
    }, ensure_ascii=False)


# ===================== 进化优化(自治闭环,单代步骤)=====================

@tool
async def evolution_step(
    target: str,
    target_sequence: str,
    generation: int,
    best_smiles: str = "",
    best_score: float = 0.0,
    experience: str = "",
    no_improve: int = 0,
    hypothesis: str = "",
    sar_rules_json: str = "",
    base_smiles: str = "",
    binding_site: str = "",
    smiles_per_gen: int = 2,
    patience: int = 3,
    max_generations: int = 10,
    pdb_id: str = "",
    hotspot_residues: str = "",
    binder_len: int = 0,
    use_partial_diff: bool = False,
) -> str:
    """进化优化的单代步骤:生成分子 -> 四层漏斗打分 -> 因果推理 -> 提出下代参数。

    多代进化由 agent 循环调用此工具实现:
    1. 第 1 代:generation=1,best_smiles/best_score/experience/no_improve/hypothesis 留空
    2. 每代调用后,把返回的 best_smiles/best_score/experience/no_improve/hypothesis 原样传给下一代(generation+1)
    3. 当返回的 should_continue=false,停止调用,向用户汇报最终最优分子

    每代含显式推理:因果分析 best/worst 结构-活性差异 + 检验上代假设 -> 提出下代假设(假设驱动)。

    Args:
        target: 靶点名称
        target_sequence: 靶点蛋白序列(必需,来自 search_pdb)
        generation: 当前代数(从 1 开始)
        best_smiles: 历史最优分子 SMILES(上代返回,首代留空)
        best_score: 历史最优 final_score(上代返回,首代 0)
        experience: 累积经验(上代返回,首代留空)
        no_improve: 连续无提升代数(上代返回,首代 0)
        hypothesis: 上代提出的待验证假设(上代返回的 next_hypothesis,首代留空)
        sar_rules_json: SAR 规则 JSON(可选)
        base_smiles: 种子分子(可选)
        binding_site: 结合位点(可选)
        smiles_per_gen: 每代生成分子数,默认 6
        patience: 连续多少代无提升即收敛,默认 3
        max_generations: 最大代数,默认 10

    Returns:
        JSON: generation, gen_best, best_smiles, best_score, experience,
        no_improve, improved, hypothesis, next_hypothesis, reason,
        should_continue, summary
    """
    import asyncio
    import json
    from langchain_openai import ChatOpenAI
    from designer.advanced_scorer import rank_molecules_advanced

    logger.info(f"[evolution_step] 靶点={target}, gen={generation}, "
                f"best_score={best_score}, no_improve={no_improve}")

    if not target_sequence:
        return json.dumps({"error": "缺少 target_sequence,请先调用 search_pdb"}, ensure_ascii=False)

    sar_rules = []
    if sar_rules_json:
        try:
            sar_rules = json.loads(sar_rules_json)
        except Exception:
            pass
    base_mols = [s.strip() for s in base_smiles.split(",") if s.strip()] if base_smiles else []

    # 自动获取 pdb_id（agent 可能没传，用 target 调 search_pdb 拿 best_pdb_id）
    if USE_ODESIGN and not pdb_id:
        try:
            _pdb_result = search_pdb.invoke({"target_name": target})
            pdb_id = json.loads(_pdb_result).get("best_pdb_id", "")
            if pdb_id:
                logger.info(f"[evolution_step] gen={generation} 自动获取 pdb_id={pdb_id}")
        except Exception as e:
            logger.warning(f"[evolution_step] 自动获取 pdb_id 失败: {e}")

    # 工具内 LLM(沿用 design_molecules 模式,与 agent backend 解耦)
    def _llm():
        return ChatOpenAI(
            model="deepseek-v4-flash",
            api_key=LLM_CONFIG["api_key"],
            base_url="https://api.deepseek.com",
            temperature=0.4,
            timeout=120,
        )

    def _gen_prompt(experience, best_ever_smiles, best_ever_score, hypothesis, gen):
        p = f"你是资深药物化学家,对抗{target}进行新一轮分子设计。本轮是进化第 {gen} 代,要产出 {smiles_per_gen} 个候选分子。\n\n靶点: {target}\n"
        if sar_rules:
            p += "\nSAR 规则参考:\n"
            for i, r in enumerate(sar_rules[:5], 1):
                if isinstance(r, dict):
                    p += f"  {i}. {r.get('modification', '')} -> {r.get('effect', '')}\n"
                else:
                    p += f"  {i}. {r}\n"
        if base_mols:
            p += "\n种子分子(可在其结构上合理修饰):\n"
            for i, s in enumerate(base_mols[:3], 1):
                p += f"  {i}. {s}\n"
        if binding_site:
            p += f"\n结合位点残基: {binding_site}\n  设计时应考虑与这些残基的氢键/疏水作用。\n"
        if target_sequence:
            p += f"\n靶点序列(前80aa): {target_sequence[:80]}...\n"
        if best_ever_smiles:
            p += f"\n【历史最优分子】SMILES: {best_ever_smiles}  final_score: {best_ever_score:.4f}\n  请在其基础上探索改进方向,不要简单重复。\n"
        if experience:
            p += f"\n【累积经验(自我改进)】\n{experience}\n  请吸取经验,避免已知坑,延续有效策略。\n"
        if hypothesis:
            p += f"\n【上代假设(本代重点验证)】\n{hypothesis}\n  请围绕此假设设计:直接验证 + 探索相关变体。\n"
        p += f"\n设计要求:\n- 只返回 JSON,无其他文本\n- 产出 {smiles_per_gen} 个分子,每个含 smiles, design_reason, expected_ic50_range\n- 所有 SMILES 必须 RDKit 可解析\n- 鼓励结构多样性\n\n输出格式: {{\"molecules\": [{{\"smiles\":\"...\",\"design_reason\":\"...\",\"expected_ic50_range\":\"...\"}}]}}\n"
        return p

    def _gen(experience, best_ever_smiles, best_ever_score, hypothesis, gen):
        # 优先 ODesign 3D 生成（需要 pdb_id；有 best 时走 partial_diff 迭代优化）
        if USE_ODESIGN and pdb_id:
            try:
                from designer.odesign_adapter import generate_molecules as odesign_gen
                # 解析 LLM 调的 hotspot（"117,118,152" -> list），空则自动提取
                hs_list = [int(x) for x in hotspot_residues.split(",") if x.strip().isdigit()] if hotspot_residues else None
                bl = binder_len if binder_len > 0 else ODESIGN_CONFIG.get("binder_len", 25)
                mols = odesign_gen(
                    target=target,
                    pdb_id=pdb_id,
                    ligand_code=ODESIGN_CONFIG.get("ligand_code") or None,
                    hotspot_residues=hs_list,
                    modality=ODESIGN_CONFIG.get("modality", "ligand"),
                    binder_len=bl,
                    num_molecules=ODESIGN_CONFIG.get("num_molecules", 2),
                    context={"best_smiles": best_ever_smiles, "generation": gen,
                             "hypothesis": hypothesis, "experience": experience,
                             "force_partial": use_partial_diff},
                )
                smiles = [item["smiles"] for item in mols if item.get("smiles")]
                actual_hotspot = mols[0].get("hotspot_residues", "") if mols else hotspot_residues
                cif_paths = {f"M{i+1}": item.get("cif_path") for i, item in enumerate(mols) if item.get("smiles")}
                print(f"[evolution_step] gen={gen} mols_count={len(mols)} keys={list(mols[0].keys()) if mols else 'NA'} actual_hotspot={actual_hotspot[:80]!r}", flush=True)
                if smiles:
                    return smiles, actual_hotspot, cif_paths
                logger.warning(f"[evolution_step] ODesign gen={gen} 返回空，回退 LLM")
            except Exception as e:
                logger.error(f"[evolution_step] ODesign 失败，回退 LLM: {e}")
        # 回退 / 未启用：原 LLM 生成
        resp = _llm().invoke(_gen_prompt(experience, best_ever_smiles, best_ever_score, hypothesis, gen))
        content = resp.content.strip()
        if "```" in content:
            import re
            m = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', content)
            if m:
                content = m.group(1)
        data = json.loads(content)
        return [m["smiles"] for m in data.get("molecules", []) if m.get("smiles")], hotspot_residues, {}

    def _reason_prompt(gen_best, gen_worst, hypothesis, improved):
        h_text = f"【上代假设】{hypothesis}" if hypothesis else "【上代假设】(无,首代)"
        return f"""你是药物设计因果分析专家。分析本轮最优与最差分子的结构-活性因果关系,并检验上代假设。

{h_text}
【本轮最优】SMILES: {gen_best.get('smiles', '')}  final_score: {gen_best.get('final_score', 0):.4f}
  L1(质量)={gen_best.get('layer1_score', 0):.3f}  L2(结合)={gen_best.get('docking_normalized', 0):.3f}  L3(ADMET)={gen_best.get('admet_score', 0):.3f}  L4(UniMol)={gen_best.get('unimol_score', 0):.3f}  门槛={gen_best.get('gate_status', '')}
【本轮最差】SMILES: {gen_worst.get('smiles', '')}  final_score: {gen_worst.get('final_score', 0):.4f}
  L1={gen_worst.get('layer1_score', 0):.3f}  L2={gen_worst.get('docking_normalized', 0):.3f}  L3={gen_worst.get('admet_score', 0):.3f}
【本轮是否提升】{'是' if improved else '否'}

请做因果分析(不超过 250 字):
1. 最优分子为何高分?从结构->相互作用->活性的因果链说明(如"X 基团与 Y 残基氢键,提升 L2")。
2. 最差分子为何低分?哪个结构特征拖累(如"长烷基链致 L3 差")。
3. 若有上代假设:本轮结果是否支持它?对/错在哪?
4. 最优 vs 最差的关键结构差异如何导致分数差。
直接给分析,不要寒暄。"""

    def _reason(gen_best, gen_worst, hypothesis, improved):
        resp = _llm().invoke(_reason_prompt(gen_best, gen_worst, hypothesis, improved))
        return resp.content.strip()

    def _hypothesize_prompt(gen_best, gen_worst, reason, experience, hypothesis, improved, best_smiles, best_score, cur_hotspot, cur_binder_len):
        return f"""你是药物设计参数调度专家。基于本轮因果分析,提出下一代 ODesign 生成参数。

【因果分析】{reason}
【累积经验】{experience or '(无)'}
【历史最优】SMILES: {best_smiles}  final_score: {best_score:.4f}
【本轮最优】SMILES: {gen_best.get('smiles', '')}  final_score: {gen_best.get('final_score', 0):.4f}
  L1(质量)={gen_best.get('layer1_score', 0):.3f}  L2(结合)={gen_best.get('docking_normalized', 0):.3f}  L3(ADMET)={gen_best.get('admet_score', 0):.3f}
【本轮最差】SMILES: {gen_worst.get('smiles', '')}  final_score: {gen_worst.get('final_score', 0):.4f}
【本轮是否提升】{'是' if improved else '否(必须换方向!)'}
【上代假设】{hypothesis or '(无)'}
【当前参数】hotspot={cur_hotspot or '(自动)'}, binder_len={cur_binder_len}

**调参原则(重要!):**
1. **大胆调参,不要保守!** binder_len 每次至少调 ±3(如 25->22 或 25->28),不要只调 ±1
2. **未提升必须换 hotspot!** 本轮未提升时,hotspot_action 禁止选"keep",必须换("auto"或具体残基)
3. **L2(结合)低** -> 换 hotspot(换口袋位点),让分子结合不同位置
4. **L3(ADMET)低** -> 大幅调 binder_len(改分子大小,20-30)
5. **有提升** -> 可微调 binder_len(±2),hotspot 可 keep
6. **hotspot 换法**: "auto"(自动提取不同口袋) 或 具体残基编号(如"118,152,224")
7. **根据历史 hotspot 调参(重要!)**: 看【累积经验】里的[历史hotspot]记录:
   - 历史 best 用的 hotspot 多少残基？下代选类似大小的子集
   - 如历史 best=0.74 用 124 残基 -> 下代选 100-150 残基(从当前 hotspot 里选)
   - **不要盲目选 auto!** 根据历史 best 的 hotspot 大小,从当前 hotspot 里选具体残基
   - 选法: 从当前 hotspot 里选带电/极性残基(ARG,ASP,GLU,HIS,ASN,GLN,SER,THR),或选前 N 个

请输出 JSON:
- next_hypothesis: 下代假设(不超过 150 字,说明为什么这样调参)
- experience: 更新后的累积经验(不超过 600 字)
- next_params: 下一代 ODesign 参数
  - hotspot_action: "keep"(仅提升时) / "auto"(自动换口袋) / 具体残基如"118,152,224"
  - binder_len: 下代 binder 长度(20-30,大幅调)
  - partial_diff: true/false
输出格式: {{"next_hypothesis": "...", "experience": "...", "next_params": {{"hotspot_action": "auto", "binder_len": 22, "partial_diff": true}}}}"""

    def _hypothesize(gen_best, gen_worst, reason, experience, hypothesis, improved, best_smiles, best_score, cur_hotspot, cur_binder_len):
        resp = _llm().invoke(_hypothesize_prompt(gen_best, gen_worst, reason, experience, hypothesis, improved, best_smiles, best_score, cur_hotspot, cur_binder_len))
        content = resp.content.strip()
        if "```" in content:
            import re
            m = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', content)
            if m:
                content = m.group(1)
        try:
            data = json.loads(content)
            nh = data.get("next_hypothesis", "").strip()
            exp = data.get("experience", "").strip()
            nparams = data.get("next_params", {}) or {}
            # 把当前 hotspot + best 加到 experience（供下一代参考历史 hotspot）
            hs_count = len(cur_hotspot.split(",")) if cur_hotspot else 0
            history = f"\n[历史hotspot] {cur_hotspot[:80]}... ({hs_count}残基) best={best_score:.4f}"
            exp = (exp or experience) + history
            return nh, exp[-800:], nparams
        except Exception:
            return "", (experience or ""), {}

    try:
        # 1. CoT 生成(注入累积经验 + 历史最优 + 上代假设)
        smiles, actual_hotspot, cif_paths = await asyncio.to_thread(_gen, experience, best_smiles, best_score, hypothesis, generation)
        if not smiles:
            logger.warning(f"[evolution_step] gen{generation} 未生成有效分子,用种子兜底")
            smiles = list(base_mols)
            if not smiles:
                return json.dumps({"error": "未生成有效分子", "should_continue": False,
                                   "generation": generation}, ensure_ascii=False)
        # 2. 外部验证(四层漏斗,已按 final_score 降序)
        # 如果有 pdb_id，用 Vina 对接（L2）；否则用 DeepPurpose
        vina_pdb = None
        vina_hs = None
        if USE_ODESIGN and pdb_id:
            try:
                from designer.odesign_adapter import download_pdb, ODESIGN_DATA_DIR
                vina_pdb = os.path.join(ODESIGN_DATA_DIR, f"{pdb_id}.pdb")
                if not os.path.exists(vina_pdb):
                    vina_pdb = download_pdb(pdb_id, ODESIGN_DATA_DIR)
                vina_hs = [int(x) for x in hotspot_residues.split(",") if x.strip().isdigit()] if hotspot_residues else None
            except Exception as e:
                logger.warning(f"[evolution_step] Vina PDB 准备失败，用 DeepPurpose: {e}")
        results = await asyncio.to_thread(rank_molecules_advanced, smiles, target, target_sequence, vina_pdb, vina_hs, cif_paths)
        if not results:
            return json.dumps({"error": "打分失败", "should_continue": False,
                               "generation": generation}, ensure_ascii=False)
        gen_best = results[0]
        gen_worst = results[-1]
        # 3. 更新历史最优 + 收敛判断(先算 improved,供因果分析用)
        cur_score = gen_best.get("final_score", 0)
        if not best_smiles or cur_score > best_score + 1e-4:
            best_smiles = gen_best.get("smiles", "")
            best_score = cur_score
            no_improve = 0
            improved = True
        else:
            no_improve = no_improve + 1
            improved = False
        # 4. 因果推理:分析 best/worst 结构-活性因果 + 检验上代假设
        reason = await asyncio.to_thread(_reason, gen_best, gen_worst, hypothesis, improved)
        # 5. 假设生成 + 经验更新:提出下代假设,合并经验
        next_hypothesis, experience, next_params = await asyncio.to_thread(
            _hypothesize, gen_best, gen_worst, reason, experience, hypothesis, improved, best_smiles, best_score, actual_hotspot, binder_len or ODESIGN_CONFIG.get("binder_len", 25))
        should_continue = no_improve < patience and generation < max_generations
        # 解析下代参数（LLM 调度）
        next_hs = next_params.get("hotspot_action", "keep")
        next_bl = next_params.get("binder_len", binder_len or ODESIGN_CONFIG.get("binder_len", 25))
        next_pd = next_params.get("partial_diff", False)
        next_hotspot_str = hotspot_residues if next_hs == "keep" else ("" if str(next_hs) == "auto" else str(next_hs))
        logger.info(f"[evolution_step] gen{generation} 本代best={cur_score:.4f} 历史best={best_score:.4f} "
                    f"improved={improved} no_improve={no_improve}/{patience} continue={should_continue} "
                    f"下代参数: hotspot={next_hotspot_str or '(自动)'}, binder_len={next_bl}, partial_diff={next_pd}")
        if should_continue:
            continue_hint = (f'继续调用下一代 evolution_step(generation={generation+1}, '
                             f'best_smiles/best_score/experience/no_improve/hypothesis 用本代返回值, '
                             f'hotspot_residues="{next_hotspot_str}", binder_len={next_bl}, '
                             f'use_partial_diff={str(next_pd).lower()})')
        else:
            continue_hint = '已收敛/达上限,停止调用,向用户汇报最优分子。'
        summary = (f"第{generation}代:本代最优 final_score={cur_score:.4f},历史最优={best_score:.4f}"
                   f"({'提升' if improved else '未提升'}),连续无提升 {no_improve}/{patience}。\n"
                   f"【因果】{reason[:150]}\n"
                   f"【下代参数】hotspot={next_hotspot_str or '(自动)'}, binder_len={next_bl}, partial_diff={next_pd}\n"
                   f"【下代假设】{next_hypothesis[:150]}\n"
                   f"{continue_hint}")
        return json.dumps({
            "generation": generation,
            "gen_best": gen_best,
            "molecules": results,  # 所有打分结果（前端显示全部分子）
            "best_smiles": best_smiles,
            "best_score": best_score,
            "experience": experience,
            "no_improve": no_improve,
            "improved": improved,
            "hypothesis": hypothesis,
            "next_hypothesis": next_hypothesis,
            "next_params": next_params,
            "reason": reason,
            "should_continue": should_continue,
            "summary": summary,
        }, ensure_ascii=False)
    except Exception as e:
        logger.error(f"[evolution_step] 失败: {e}")
        return json.dumps({"error": str(e), "should_continue": False,
                           "generation": generation}, ensure_ascii=False)


# ===================== PDB 查询 =====================

@tool
def search_pdb(target_name: str) -> str:
    """
    在PDB数据库中搜索靶点的3D蛋白结构。

    **返回的关键字段**（后续打分/设计工具需要）：
      - `target_sequence`: 蛋白氨基酸序列（必须传给 score_molecules_advanced 才能激活 L2 DeepPurpose）
      - `binding_site`: 关键活性位点残基（可传给 design_molecules 用于结构导向设计）
      - `best_pdb_id`: 最佳结构（分辨率最高且方法可靠）

    Args:
        target_name: 靶点名称，如 "HIV-1 protease"

    Returns:
        JSON，含PDB ID列表、分辨率、方法、target_sequence、binding_site、best_pdb_id
    """
    import requests
    try:
        url = "https://search.rcsb.org/rcsbsearch/v2/query"
        query_data = {
            "query": {
                "type": "terminal",
                "service": "full_text",
                "parameters": {"value": target_name},
            },
            "return_type": "entry",
            "request_options": {"paginate": {"rows": 10}},
        }
        resp = requests.post(url, json=query_data, timeout=15)
        data = resp.json()
        pdb_ids = [e.get("identifier") for e in data.get("result_set", []) if e.get("identifier")]

        if not pdb_ids:
            return json.dumps({"target": target_name, "pdb_entries": []}, ensure_ascii=False)

        gql_url = "https://data.rcsb.org/graphql"
        gql_query = (
            "{\n"
            "  entries(entry_ids: " + json.dumps(pdb_ids) + ") {\n"
            "    rcsb_id\n"
            "    struct { title }\n"
            "    exptl { method }\n"
            "    rcsb_entry_info { resolution_combined }\n"
            "    polymer_entities {\n"
            "      entity_poly { pdbx_seq_one_letter_code_can }\n"
            "      rcsb_polymer_entity_container_identifiers { asym_ids }\n"
            "      rcsb_polymer_entity_feature {\n"
            "        type\n"
            "        name\n"
            "        feature_positions { beg_seq_id end_seq_id }\n"
            "      }\n"
            "    }\n"
            "  }\n"
            "}"
        )
        gql_resp = requests.post(gql_url, json={"query": gql_query}, timeout=20)
        gql_data = gql_resp.json()

        entries = []
        target_sequence = ""
        binding_site_parts = []
        best_pdb_id = ""
        best_resolution = float("inf")

        for e in gql_data.get("data", {}).get("entries", []) or []:
            info = e.get("rcsb_entry_info") or {}
            res_list = info.get("resolution_combined") or []
            res = res_list[0] if res_list else None
            exptl_list = e.get("exptl") or []
            exptl_first = exptl_list[0] if exptl_list else {}
            method = exptl_first.get("method", "N/A") if isinstance(exptl_first, dict) else "N/A"
            pdb_id = e.get("rcsb_id", "")

            # 拿蛋白序列（取最长的 polymer entity，跳过 < 20 残基的短链）
            polymers = e.get("polymer_entities") or []
            best_seq = ""
            for p in polymers:
                ep = p.get("entity_poly") or {}
                seq = ep.get("pdbx_seq_one_letter_code_can", "") or ""
                if seq and len(seq) > 20 and len(seq) > len(best_seq):
                    best_seq = seq

            if best_seq and not target_sequence:
                target_sequence = best_seq

            # 拿结构域/结合特征（Pfam / modified_monomer / disorder_binding 等）
            site_pieces = []
            for p in polymers:
                feats = p.get("rcsb_polymer_entity_feature") or []
                for f in feats:
                    ftype = f.get("type", "")
                    fname = f.get("name", "")
                    fpos = f.get("feature_positions") or []
                    pos_str = ""
                    if fpos:
                        beg = fpos[0].get("beg_seq_id", "?")
                        end = fpos[0].get("end_seq_id", "?")
                        pos_str = f" (residue {beg}-{end})"
                    if ftype in ("Pfam", "modified_monomer", "disorder_binding", "Molecule Interaction"):
                        site_pieces.append(f"{ftype}: {fname}{pos_str}")
                if len(site_pieces) >= 3:
                    break
            if site_pieces and not binding_site_parts:
                binding_site_parts = site_pieces[:3]

            entries.append({
                "pdb_id": pdb_id,
                "title": (e.get("struct") or {}).get("title", "")[:80],
                "resolution": f"{res} Å" if res else "N/A",
                "method": method,
            })

            # 选最佳结构：分辨率最小且是 X-ray / Cryo-EM
            if res and method in ("X-RAY DIFFRACTION", "ELECTRON MICROSCOPY") and res < best_resolution:
                best_resolution = res
                best_pdb_id = pdb_id

        binding_site = " | ".join(binding_site_parts) if binding_site_parts else ""

        return json.dumps({
            "target": target_name,
            "pdb_entries": entries,
            "best_pdb_id": best_pdb_id,
            "target_sequence": target_sequence,
            "binding_site": binding_site,
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"target": target_name, "error": str(e)}, ensure_ascii=False)


# 所有工具列表
ALL_TOOLS = [
    search_papers,
    screen_and_analyze,
    query_knowledge,
    query_knowledge_graph,
    export_graph_data,
    design_molecules,
    score_molecules_advanced,
    evolution_step,
    search_pdb,
    fuse_knowledge,
    extract_cot,
]
