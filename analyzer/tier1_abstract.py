"""Tier 1: 摘要级快速相关性筛选"""

import json
from typing import List
from pathlib import Path
from langchain_openai import ChatOpenAI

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


def screen_papers(
    papers: List[dict],
    target_description: str,
    threshold: float = 6.0,
    batch_size: int = 10,
) -> List[dict]:
    """
    对论文按摘要进行相关性筛选。

    Args:
        papers: 论文列表，每篇含 title, abstract
        target_description: 靶点/疾病描述
        threshold: 相关性阈值 (0-10)，≥此值进入Tier2
        batch_size: 每批处理的论文数

    Returns:
        高相关论文列表，含 relevance_score 和 relevance_reason
    """
    if not papers:
        return []

    llm = _get_llm()
    with open(PROMPT_DIR / "relevance.txt", "r", encoding="utf-8") as f:
        template = f.read()

    high_relevance = []

    for i in range(0, len(papers), batch_size):
        batch = papers[i:i + batch_size]
        # 批量打分（为减少API调用，将每批论文合并为一个prompt）
        batch_text = ""
        for j, p in enumerate(batch):
            batch_text += f"[{i+j}] 标题: {p.get('title', '')}\n摘要: {p.get('abstract', '')[:600]}\n\n"

        prompt = template.replace("{target_description}", target_description)
        prompt += f"\n\n以下是要评估的论文列表，对每篇分别评分，输出JSON数组:\n{batch_text}"

        try:
            resp = llm.invoke(prompt)
            # 解析JSON
            content = resp.content
            # 处理可能的markdown包裹
            if "```" in content:
                content = content.split("```")[1]
                if content.startswith("json"):
                    content = content[4:]

            scores = json.loads(content)
            if isinstance(scores, dict):
                scores = [scores]
            if isinstance(scores, list):
                for k, item in enumerate(scores):
                    if isinstance(item, dict) and item.get("score", 0) >= threshold:
                        paper = batch[k] if k < len(batch) else batch[0]
                        paper["relevance_score"] = item["score"]
                        paper["relevance_reason"] = item.get("reason", "")
                        high_relevance.append(paper)
        except Exception as e:
            print(f"[Tier1] 批次 {i} 评估失败: {e}")
            # 放宽条件：解析失败时整批算低分
            for p in batch:
                p["relevance_score"] = 0
                p["relevance_reason"] = f"解析错误: {e}"

    # 按相关性排序
    high_relevance.sort(key=lambda x: x.get("relevance_score", 0), reverse=True)
    print(f"[Tier1] {len(papers)} 篇 → {len(high_relevance)} 篇高相关 (≥{threshold})")
    return high_relevance
