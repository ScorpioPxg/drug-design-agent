"""Tier 2: 全文深度信息提取"""

import json
import urllib.request
import xml.etree.ElementTree as ET
from typing import Optional, List
from pathlib import Path
from langchain_openai import ChatOpenAI

from analyzer.schema import PaperAnalysis
from config import LLM_CONFIG

PROMPT_DIR = Path(__file__).parent / "prompts"


def _get_llm():
    return ChatOpenAI(
        model=LLM_CONFIG["model"],
        api_key=LLM_CONFIG["api_key"],
        base_url=LLM_CONFIG["base_url"],
        temperature=0.1,
        timeout=LLM_CONFIG["timeout"],
    )


def _load_prompt(name: str) -> str:
    with open(PROMPT_DIR / name, "r", encoding="utf-8") as f:
        return f.read()


def _clean_json(text: str) -> str:
    """清理 LLM 输出的 JSON，修复常见格式问题"""
    import re
    # 去掉 markdown 代码块
    if "```" in text:
        parts = text.split("```")
        for part in parts[1::2]:
            if part.strip().startswith("json"):
                part = part[4:]
            if part.strip().startswith("{") or part.strip().startswith("["):
                return part.strip()
        text = parts[1] if len(parts) > 1 else text
        if text.strip().startswith("json"):
            text = text.strip()[4:]

    # 去掉开头的非 JSON 文本
    text = text.strip()
    for start_char in ['{', '[']:
        idx = text.find(start_char)
        if idx > 0:
            text = text[idx:]

    # 去掉尾部的非 JSON 文本
    for end_char in ['}', ']']:
        idx = text.rfind(end_char)
        if idx >= 0 and idx < len(text) - 1:
            text = text[:idx + 1]

    # 修复单引号 → 双引号（简单替换，不处理嵌套）
    if "'" in text and '"' not in text:
        text = text.replace("'", '"')

    # 去掉尾部逗号
    text = re.sub(r',\s*([}\]])', r'\1', text)

    # 修复没有引号的键名
    text = re.sub(r'(\{|,)\s*([a-zA-Z_]\w*)\s*:', r'\1 "\2":', text)

    return text.strip()


def _call_llm_extract(prompt_template: str, paper_text: str, default_value=None):
    prompt = prompt_template.replace("{paper_text}", paper_text[:15000])
    llm = _get_llm()
    try:
        resp = llm.invoke(prompt)
        content = resp.content
        if not content:
            return default_value

        try:
            return json.loads(content)
        except json.JSONDecodeError:
            pass

        cleaned = _clean_json(content)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError as e:
            print(f"[Tier2] JSON解析失败: {e}")
            print(f"[Tier2] 原始输出前200字符: {content[:200]}")
            return default_value

    except Exception as e:
        print(f"[Tier2] LLM调用失败: {e}")
        return default_value


def _get_text_recursive(elem: ET.Element) -> str:
    """递归提取 XML 节点及其所有子节点的文本（处理 <b><i><sup> 等嵌套标签）"""
    text = ""
    if elem is None:
        return text
    if elem.text:
        text += elem.text
    for child in elem:
        text += _get_text_recursive(child)
        if child.tail:
            text += child.tail
    return text.strip()


def fetch_full_paper_from_pubmed(pmid: str) -> dict:
    """
    用 PMID 单独从 PubMed 拉取完整论文元数据（完整摘要 + PMC PDF）。
    Tier 2 专用：只对高相关的 5 篇论文做完整拉取。
    """
    if not pmid or not pmid.strip():
        return {}

    try:
        base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
        url = f"{base}/efetch.fcgi?db=pubmed&id={pmid.strip()}&retmode=xml"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "application/xml",
            },
        )
        resp = urllib.request.urlopen(req, timeout=30)
        xml_str = resp.read().decode("utf-8")
        root = ET.fromstring(xml_str)

        article = root.find(".//PubmedArticle")
        if article is None:
            return {}

        # 标题
        title_elem = article.find(".//ArticleTitle")
        title = _get_text_recursive(title_elem)

        # 完整摘要（递归提取所有 AbstractText 分段）
        abstract_parts = []
        for abst in article.findall(".//AbstractText"):
            label = abst.get("Label", "")
            text = _get_text_recursive(abst)
            if text:
                if label:
                    abstract_parts.append(f"{label}: {text}")
                else:
                    abstract_parts.append(text)
        abstract = " ".join(abstract_parts).strip()

        # PMC ID
        pmc_id = ""
        for art_id in article.findall(".//ArticleId"):
            if art_id.get("IdType") == "pmc" and art_id.text:
                pmc_id = art_id.text
                break

        # 期刊
        journal = ""
        journal_elem = article.find(".//Journal/Title")
        if journal_elem is not None:
            journal = _get_text_recursive(journal_elem)

        # DOI
        doi = ""
        for art_id in article.findall(".//ArticleId"):
            if art_id.get("IdType") == "doi" and art_id.text:
                doi = art_id.text
                break

        result = {
            "id": pmid,
            "source_id": pmid,
            "source": "pubmed",
            "title": title,
            "abstract": abstract,
            "journal": journal,
            "doi": doi,
            "pdf_url": f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc_id}/pdf/" if pmc_id else "",
        }
        print(f"[Tier2] PMID {pmid}: 完整摘要 {len(abstract)} 字符")
        return result

    except Exception as e:
        print(f"[Tier2] PubMed 拉取失败 PMID {pmid}: {e}")
        return {}


def analyze_paper(paper: dict, full_text: str = "") -> PaperAnalysis:
    """对单篇论文进行深度分析（合并提取，单次LLM调用）"""
    text = full_text or paper.get("abstract", "")
    if not text or len(text) < 200:
        return PaperAnalysis(
            paper_id=paper.get("id", paper.get("source_id", "")),
            summary="文本内容不足，无法分析",
        )

    result = _call_llm_extract(_load_prompt("combined_extract.txt"), text, {})

    if not isinstance(result, dict):
        result = {}

    target_data = result.get("target", {}) if isinstance(result.get("target"), dict) else {}
    compounds_data = result.get("compounds", []) if isinstance(result.get("compounds"), list) else []
    sar_data = result.get("sar_rules", []) if isinstance(result.get("sar_rules"), list) else []
    mechanism_data = result.get("mechanism", {}) if isinstance(result.get("mechanism"), dict) else {}
    methods_data = result.get("methods", []) if isinstance(result.get("methods"), list) else []
    diseases_data = result.get("diseases", []) if isinstance(result.get("diseases"), list) else []
    resistance_data = result.get("drug_resistances", []) if isinstance(result.get("drug_resistances"), list) else []

    return PaperAnalysis(
        paper_id=paper.get("id", paper.get("source_id", "")),
        relevance_score=paper.get("relevance_score", 0),
        relevance_reason=paper.get("relevance_reason", ""),
        target=target_data,
        compounds=compounds_data,
        sar_rules=sar_data,
        mechanism=mechanism_data,
        methods=methods_data,
        diseases=diseases_data,
        drug_resistances=resistance_data,
    )


def analyze_papers(papers: List[dict], full_texts: dict = None, require_fulltext: bool = False) -> List[dict]:
    """对多篇高相关论文进行深度分析：先从 PubMed 拉取完整摘要，再提取实体"""
    import time
    from analyzer.fulltext_fetcher import get_paper_fulltext

    full_texts = full_texts or {}
    results = []
    max_time = 180  # 最多3分钟
    start_time = time.time()

    for i, paper in enumerate(papers):
        # 超时检查
        elapsed = time.time() - start_time
        if elapsed > max_time:
            print(f"[Tier2] 超时保护: 已用 {elapsed:.0f}秒，跳过剩余 {len(papers)-i} 篇论文")
            break

        pid = paper.get("id", paper.get("source_id", ""))

        # ==============================================
        # Tier 2 关键步骤：从 PubMed 拉取完整论文数据
        # ==============================================
        if pid and pid.strip():
            full_data = fetch_full_paper_from_pubmed(pid)
            if full_data:
                # 保留原 paper 的额外字段（如 relevance_score），但用完整数据覆盖核心字段
                merged = dict(paper)
                merged.update(full_data)
                paper = merged

        # 再获取全文（优先 PMC PDF）
        text = full_texts.get(pid, "") or get_paper_fulltext(paper)
        if not text:
            text = paper.get("abstract", "")

        # 要求全文但内容过短则跳过
        if require_fulltext and len(text) < 800:
            print(f"[Tier2] 跳过论文 {pid[:30]}...: 文本过短 ({len(text)}字符 < 800)")
            continue

        print(f"[Tier2] 分析论文 {i+1}/{len(papers)}: {pid[:30]}... ({len(text)}字符)")
        analysis = analyze_paper(paper, text)
        results.append(analysis.model_dump())

    total_compounds = sum(len(r.get("compounds", [])) for r in results)
    total_sar = sum(len(r.get("sar_rules", [])) for r in results)
    total_methods = sum(len(r.get("methods", [])) for r in results)
    print(f"[Tier2] 分析了 {len(results)} 篇论文，提取 {total_compounds} 个化合物, {total_sar} 条SAR规则, {total_methods} 个方法")
    return results
