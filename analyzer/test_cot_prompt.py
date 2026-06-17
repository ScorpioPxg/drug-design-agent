"""测试新的CoT提取prompt效果"""

from pathlib import Path
import sys
sys.path.append(str(Path(__file__).parent.parent))
sys.stdout.reconfigure(encoding='utf-8')

import json
import requests
from config import LLM_CONFIG

PROMPT_FILE = Path(__file__).parent / "prompts" / "cot_extract.txt"


def call_llm(prompt: str) -> str:
    """调用DeepSeek API"""
    headers = {
        "Authorization": f"Bearer {LLM_CONFIG['api_key']}",
        "Content-Type": "application/json"
    }

    data = {
        "model": LLM_CONFIG["model"],
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 2000
    }

    response = requests.post(
        f"{LLM_CONFIG['base_url']}/chat/completions",
        headers=headers,
        json=data,
        timeout=LLM_CONFIG["timeout"]
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


def load_prompt() -> str:
    with open(PROMPT_FILE, "r", encoding="utf-8") as f:
        return f.read()


def clean_coord_text(s: str) -> str:
    """清理LLM输出的JSON格式问题"""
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


def extract_cot(paper_text: str) -> dict:
    """从论文文本提取CoT"""
    prompt = load_prompt().replace("{paper_text}", paper_text[:12000])

    print("=" * 80)
    print("发送到LLM的prompt（前500字）:")
    print("=" * 80)
    print(prompt[:500] + "...")
    print()

    content = call_llm(prompt)

    print("=" * 80)
    print("LLM原始输出:")
    print("=" * 80)
    print(content)
    print()

    # 解析JSON
    if "```" in content:
        parts = content.split("```")
        for part in parts[1::2]:
            if "{" in part or "[" in part:
                content = part.strip()
                break

    content = clean_coord_text(content)

    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        cleaned = content.replace("{{", "{").replace("}}", "}")
        cleaned = cleaned.replace("'", '"')
        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError as e:
            print(f"JSON解析失败: {e}")
            print(f"内容: {content[:300]}")
            return {}

    print("=" * 80)
    print("解析后的CoT:")
    print("=" * 80)
    print(f"\nInput (问题):")
    print(f"  {data.get('input', 'N/A')}")
    print(f"\nCoT (推理链):")
    print(f"  {data.get('cot', 'N/A')}")
    print(f"\nOutput (答案):")
    print(f"  {data.get('output', 'N/A')}")
    print()

    return data


if __name__ == "__main__":
    # 示例论文摘要（EGFR第四代抑制剂相关）
    test_paper = """
    奥希替尼是第三代EGFR酪氨酸激酶抑制剂，对EGFR T790M突变具有显著疗效。然而，随着临床应用的增加，
    出现了C797S耐药突变。该突变导致奥希替尼无法与EGFR形成共价键，使其活性下降超过300倍。

    为了克服C797S耐药突变，我们设计并合成了一系列新型非共价EGFR抑制剂。首先，我们分析了EGFR
    L858R/T790M/C797S三重突变体的晶体结构，发现ATP结合口袋的构象发生了显著变化。与野生型相比，
    铰链区的氢键网络保持完整，但守门残基T790M的空间位阻增大了约20%。

    最初，我们尝试开发变构抑制剂，但变构口袋的亲和力普遍不足（IC50 > 1 μM），因此转而优化非共价
    抑制剂。我们以吉非替尼为先导化合物，在苯胺环的4位引入了吡啶酰胺基团，旨在与S797位点附近的
    水分子形成稳定的氢键网络。同时，我们移除了苯胺环上的甲基以避免空间位阻。

    通过分子动力学模拟验证，新引入的吡啶酰胺基团确实能够与Gln791和Lys745形成额外的氢键相互作用。
    在酶水平测试中，最优化合物BPI-002对EGFR L858R/T790M/C797S三重突变体的IC50达到了12 nM，
    相比先导化合物吉非替尼（IC50 = 2.3 μM）活性提升了约190倍。

    此外，我们评估了该化合物对野生型EGFR的选择性，发现其选择性指数超过50倍。细胞水平实验显示，
    BPI-002对携带三重突变的PC9细胞的增殖抑制IC50为45 nM。该化合物在大鼠体内的口服生物利用度
    为32%，半衰期为4.2小时，显示出良好的成药性。
    """

    print("测试论文摘要:")
    print("-" * 80)
    print(test_paper)
    print()

    result = extract_cot(test_paper)

    print("=" * 80)
    print("质量评估:")
    print("=" * 80)

    cot = result.get("cot", "")
    output = result.get("output", "")

    # 检查模板化
    template_count = sum(1 for i in range(1, 7) if f"第{i}步" in cot)
    status = "模板化" if template_count >= 3 else "自然"
    print(f"  第X步标记数量: {template_count}  {status}")

    # 检查是否包含活性数据
    has_ic50 = "IC50" in output or "nM" in output or "μM" in output
    print(f"  包含活性数据(IC50/nM/μM): {'是' if has_ic50 else '否'}")

    # 检查是否有空泛词
    vague_words = ["提供理论基础", "为后续研究", "铺平道路", "提供指导"]
    has_vague = any(w in output for w in vague_words)
    print(f"  空泛表述: {'存在 (需要改进)' if has_vague else '无'}")

    # 检查推理深度
    has_contradiction = "但是" in cot or "然而" in cot or "因此" in cot
    print(f"  推理深度(逻辑转折): {'有' if has_contradiction else '较浅'}")

    print()
    print("=" * 80)
