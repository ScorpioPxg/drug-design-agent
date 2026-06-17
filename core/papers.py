"""论文搜索 —— PubMed API（生物医药/药物化学论文主场）"""

import json
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import requests
from typing import List, Optional
from dataclasses import dataclass, field, asdict


@dataclass
class Paper:
    source: str
    source_id: str
    title: str
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    abstract: str = ""
    doi: str = ""
    journal: str = ""
    citation_count: int = 0
    pdf_url: str = ""
    url: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["authors"] = d["authors"][:5]
        return d


def _get_text_recursive(elem: ET.Element) -> str:
    """递归提取 XML 节点及其所有子节点的文本（处理 <b><i><sup> 等嵌套标签）"""
    text = ""
    if elem.text:
        text += elem.text
    for child in elem:
        text += _get_text_recursive(child)
        if child.tail:
            text += child.tail
    return text.strip()


def search_pubmed(query: str, max_results: int = 30, sort_by: str = "relevance") -> List[Paper]:
    """搜索 PubMed (NIH 免费学术 API，生物医药/药物化学论文主场)

    Args:
        query: 搜索关键词
        max_results: 最大结果数
        sort_by: "relevance"（按相关性，默认）或 "pub_date"（按发表日期）
    """
    papers = []
    # PubMed 限流非常宽松 (3 req/s)，加少量重试应对网络波动
    max_retries = 3
    for attempt in range(max_retries):
        try:
            base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"

            # Step 1: esearch 搜索 PMID 列表
            sort_param = "relevance" if sort_by == "relevance" else "pub_date"
            search_url = (
                f"{base}/esearch.fcgi?db=pubmed&term={requests.utils.quote(query)}"
                f"&retmax={max_results}&retmode=json&sort={sort_param}"
                f"&tool=MolForge&email=research@molforge.org"  # PubMed 要求
            )
            req = urllib.request.Request(
                search_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Accept": "application/json",
                },
            )
            resp = urllib.request.urlopen(req, timeout=30)
            data = json.loads(resp.read().decode("utf-8"))
            id_list = data.get("esearchresult", {}).get("idlist", [])
            if not id_list:
                break

            # Step 2: efetch 批量拉取元数据
            fetch_url = f"{base}/efetch.fcgi?db=pubmed&id={','.join(id_list)}&retmode=xml"
            req2 = urllib.request.Request(
                fetch_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Accept": "application/xml",
                },
            )
            resp2 = urllib.request.urlopen(req2, timeout=60)
            xml_str = resp2.read().decode("utf-8")
            root = ET.fromstring(xml_str)

            for article in root.findall(".//PubmedArticle"):
                # PMID
                pmid_elem = article.find(".//PMID")
                pmid = pmid_elem.text if pmid_elem is not None else ""
                if not pmid:
                    continue

                # 标题（递归提取所有子节点文本，处理加粗斜体等）
                title_elem = article.find(".//ArticleTitle")
                title = _get_text_recursive(title_elem) if title_elem is not None else ""

                # 年份
                year = None
                pub_date = article.find(".//ArticleDate")
                if pub_date is None:
                    pub_date = article.find(".//PubDate")
                if pub_date is not None:
                    year_elem = pub_date.find("Year")
                    if year_elem is not None and year_elem.text:
                        try:
                            year = int(year_elem.text)
                        except ValueError:
                            pass

                # 摘要（递归提取所有 AbstractText 子节点，处理分段、加粗斜体等）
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

                # 作者
                authors = []
                for au in article.findall(".//Author")[:10]:
                    last = au.find("LastName")
                    first = au.find("ForeName")
                    name_parts = []
                    if first is not None and first.text:
                        name_parts.append(first.text)
                    if last is not None and last.text:
                        name_parts.append(last.text)
                    if name_parts:
                        authors.append(" ".join(name_parts))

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

                # PMC ID（开放获取全文 PDF）
                pmc_id = ""
                for art_id in article.findall(".//ArticleId"):
                    if art_id.get("IdType") == "pmc" and art_id.text:
                        pmc_id = art_id.text
                        break

                papers.append(
                    Paper(
                        source="pubmed",
                        source_id=pmid,
                        title=title,
                        authors=authors,
                        year=year,
                        abstract=abstract,
                        doi=doi,
                        journal=journal,
                        citation_count=0,
                        pdf_url=f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc_id}/pdf/" if pmc_id else "",
                        url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                    )
                )
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                wait = 2 * (2 ** attempt)
                print(f"[PubMed] HTTP {e.code}，等待 {wait} 秒后重试 ({attempt+1}/{max_retries})")
                time.sleep(wait)
                continue
            print(f"[PubMed] HTTP 错误 {e.code}: {e.reason}")
            break
        except Exception as e:
            if attempt < max_retries - 1:
                wait = 2 * (2 ** attempt)
                print(f"[PubMed] 出错: {e}，等待 {wait} 秒后重试 ({attempt+1}/{max_retries})")
                time.sleep(wait)
            else:
                print(f"[PubMed] 搜索出错: {e}")
            break

    return papers


def search_papers(query: str, max_results: int = 30, sort_by: str = "relevance") -> List[Paper]:
    """搜索 PubMed 论文（生物医药/药物化学）

    Args:
        query: 搜索关键词
        max_results: 最大返回结果数
        sort_by: "relevance"（按相关性，默认）/ "pub_date"（按发表日期）

    Returns:
        Paper 列表
    """
    papers = search_pubmed(query, max_results, sort_by)
    print(f"[PubMed] 找到 {len(papers)} 篇")
    return papers
