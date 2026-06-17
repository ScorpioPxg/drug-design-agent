"""全文获取模块 —— PubMed Central (PMC) PDF 解析"""

import re
import requests
import time


def _fetch_pmc_pdf(pmc_id: str, max_chars: int = 50000) -> str:
    """
    从 PubMed Central 下载 PDF 并用 pymupdf 解析文本。
    失败返回空字符串。
    """
    if not pmc_id:
        return ""
    try:
        import fitz
        import io
        url = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc_id}/pdf/"
        resp = requests.get(
            url,
            timeout=30,
            allow_redirects=True,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            },
        )
        if resp.status_code != 200 or len(resp.content) < 5000:
            return ""
        doc = fitz.open(stream=io.BytesIO(resp.content), filetype="pdf")
        chunks = []
        for page in doc:
            chunks.append(page.get_text("text"))
        doc.close()
        text = "\n".join(chunks)
        text = re.sub(r'\s+\n', '\n', text)
        text = re.sub(r'\n{3,}', '\n\n', text)
        return text[:max_chars]
    except Exception as e:
        # print(f"[fulltext] PMC PDF 抓取失败 {pmc_id}: {e}")
        return ""


def get_paper_fulltext(paper: dict) -> str:
    """
    获取论文全文（用于 Tier 2 实体提取 + Tier 3 CoT 分析）。

    优先级:
    1. PMC PDF 全文（3-5 万字符，包含实验细节、SAR 表格、分子结构描述）
    2. PubMed 摘要（兜底，800-2000 字符）
    """
    abstract = paper.get("abstract", "") or ""
    title = paper.get("title", "") or ""
    journal = paper.get("journal", "") or ""
    doi = paper.get("doi", "") or ""
    pdf_url = paper.get("pdf_url", "") or ""

    # 有 PMC PDF → 尝试抓取全文
    pmc_id = ""
    if "pmc" in pdf_url.lower() or "PMC" in pdf_url:
        m = re.search(r'(PMC\d+)', pdf_url, re.IGNORECASE)
        if m:
            pmc_id = m.group(1)

    if pmc_id:
        pdf_text = _fetch_pmc_pdf(pmc_id)
        if len(pdf_text) >= 800:
            print(f"[fulltext] PMC 全文: {pmc_id} ({len(pdf_text)} 字符)")
            return pdf_text

    # 兜底: 摘要 + 元数据
    parts = []
    if title:
        parts.append(f"标题: {title}")
    if journal:
        parts.append(f"期刊: {journal}")
    if doi:
        parts.append(f"DOI: {doi}")
    if abstract:
        parts.append(f"摘要: {abstract}")

    text = "\n\n".join(parts)
    print(f"[fulltext] 摘要模式 ({len(text)} 字符，无 PMC 全文)")
    return text
