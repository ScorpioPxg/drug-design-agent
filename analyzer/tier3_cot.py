"""Tier 3: 药物设计思维链（Chain of Thought）推理提取

从论文中提取问题→推理链→答案，作为药物设计的主要分析来源。
增量保存到 data/cot.json 文件。
"""

import json
import os
from typing import List, Dict, Optional
from pathlib import Path

from langchain_openai import ChatOpenAI
from config import LLM_CONFIG

COT_FILE = Path(__file__).parent.parent / "data" / "cot.json"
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


def _clean_coord_text(s: str) -> str:
    """清理 LLM 输出的 JSON 格式问题（与 tier2 共用逻辑）"""
    s = s.strip()
    for ch in ['{', '[']:
        idx = s.find(ch)
        if idx > 0:
            s = s[idx:]
    for ch in ['}', ']']:
        idx = s.rfind(ch)
        if idx >= 0 and idx < len(s) - 1:
            s = s[:idx + 1]
    return s


def _extract_cot(paper_text: str) -> Optional[Dict]:
    """从论文文本中提取药物设计推理链"""
    if not paper_text or len(paper_text) < 100:
        return None

    prompt = _load_prompt("cot_extract.txt").replace("{paper_text}", paper_text[:12000])
    llm = _get_llm()

    try:
        resp = llm.invoke(prompt)
        content = resp.content

        if not content:
            return None

        # 去掉 markdown 代码块
        if "```" in content:
            parts = content.split("```")
            for part in parts[1::2]:
                if "{" in part or "[" in part:
                    content = part.strip()
                    break

        # 清理格式
        content = _clean_coord_text(content)
        if not content:
            return None

        # 尝试直接解析
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            # 修复常见问题：{{}} → {}，单引号 → 双引号
            cleaned = content.replace("{{", "{").replace("}}", "}")
            cleaned = cleaned.replace("'", '"')
            try:
                data = json.loads(cleaned)
            except json.JSONDecodeError as e:
                print(f"[Tier3] JSON解析失败: {e}, 前200字符: {content[:200]}")
                return None

        if data and data.get("input") and data.get("cot"):
            return data

    except Exception as e:
        print(f"[Tier3] CoT提取失败: {e}")

    return None


def load_cot_entries() -> List[Dict]:
    """加载已有的 CoT 条目"""
    if not COT_FILE.exists():
        return []
    try:
        with open(COT_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, FileNotFoundError):
        return []


def save_cot_entry(entry: Dict) -> bool:
    """
    增量保存 CoT 条目到 cot.json。
    自动去重：如果相同的 input 已存在，则跳过。

    返回: True 表示新增，False 表示已存在（跳过）
    """
    os.makedirs(COT_FILE.parent, exist_ok=True)

    entries = load_cot_entries()

    # 去重：检查 input 是否已存在
    new_input = entry.get("input", "")
    for existing in entries:
        if existing.get("input", "") == new_input:
            return False

    entries.append(entry)

    with open(COT_FILE, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)

    return True


def analyze_paper_cot(paper: dict, full_text: str = "") -> Optional[Dict]:
    """
    对单篇论文进行 Tier3 CoT 提取。

    返回: CoT 条目（含 input/cot/output/...），或 None
    """
    text = full_text or paper.get("abstract", "")
    if not text or len(text) < 100:
        return None

    cot_data = _extract_cot(text)
    if not cot_data:
        return None

    return {
        "input": cot_data.get("input", ""),
        "cot": cot_data.get("cot", ""),
        "output": cot_data.get("output", ""),
    }


def analyze_papers_cot(papers: List[dict], full_texts: dict = None) -> Dict:
    """
    对多篇论文进行 Tier3 CoT 提取，增量保存。

    返回: {"extracted": 3, "skipped": 2, "saved": 5}
    """
    from analyzer.fulltext_fetcher import get_paper_fulltext

    full_texts = full_texts or {}
    extracted = 0
    skipped = 0
    saved = 0

    for paper in papers:
        pid = paper.get("id", paper.get("source_id", ""))
        text = full_texts.get(pid, "") or get_paper_fulltext(paper)
        if not text:
            text = paper.get("abstract", "")

        if len(text) < 100:
            skipped += 1
            continue

        cot = _extract_cot(text)
        if not cot:
            skipped += 1
            continue

        extracted += 1
        simplified = {
            "input": cot.get("input", ""),
            "cot": cot.get("cot", ""),
            "output": cot.get("output", ""),
        }

        if save_cot_entry(simplified):
            saved += 1
            print(f"[Tier3] 新增CoT: {cot.get('input', '')[:60]}...")

    return {"extracted": extracted, "skipped": skipped, "saved": saved}
