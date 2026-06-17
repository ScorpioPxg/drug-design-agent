"""用真实论文测试CoT提取prompt"""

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
    prompt = load_prompt().replace("{paper_text}", paper_text[:12000])
    content = call_llm(prompt)

    print("=" * 80)
    print("LLM原始输出:")
    print("=" * 80)
    print(content)
    print()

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
    # 真实论文：Darunavir (TMC114) 相关论文摘要
    # 来源：PubMed PMCID: PMC1892624
    real_paper = """
    Design of Potent HIV-1 Protease Inhibitors with Broad-Spectrum Activity against Drug-Resistant Viruses

    The development of HIV-1 protease inhibitors has been a major success in antiviral therapy. However, the rapid emergence
    of drug-resistant variants remains a significant challenge. Here, we report the design and synthesis of a new series of
    nonpeptidic protease inhibitors that exhibit exceptional potency against both wild-type HIV-1 and a panel of clinically
    relevant multidrug-resistant variants.

    Our design strategy focused on maximizing interactions with the protease backbone, particularly the hydrogen-bond donor
    and acceptor sites that are less prone to mutation. We began with the structure of amprenavir as a starting point and
    systematically modified the P1' and P2' positions. Initial attempts at introducing hydrophobic groups at P1' increased
    potency against wild-type virus (IC50 improved from 15 nM to 3 nM) but showed only marginal activity against resistant
    strains.

    We then explored various P2 ligands, aiming to form strong hydrogen bonds with the Asp29/Asp30 backbone residues. A
    tetrahydrofuran (THF) urethane group was identified as optimal, providing a 10-fold improvement in activity against the
    multi-drug resistant strain MDR-769 (IC50 improved from 450 nM to 42 nM). Crystal structure analysis confirmed that the
    THF group forms two direct hydrogen bonds with the backbone NH groups of both Asp29 and Asp30.

    Further optimization led to the bis-THF derivative, which showed an additional 5-fold improvement. The most promising
    compound, TMC114 (darunavir), demonstrated an IC50 of 1.2 nM against wild-type HIV-1 and 4.4 nM against the MDR-769
    strain, representing a >100-fold improvement compared to amprenavir against resistant virus. X-ray crystallography at
    1.5A resolution revealed that darunavir forms an extensive network of hydrogen bonds with the protease backbone,
    including six direct hydrogen bonds with backbone atoms.

    In vitro selection experiments showed that darunavir has a high genetic barrier to resistance, requiring multiple
    simultaneous mutations for significant loss of susceptibility. In pharmacokinetic studies, darunavir showed good oral
    bioavailability in rats (48%) and a half-life of 3.2 hours. These results support the clinical development of darunavir
    as a new treatment option for drug-resistant HIV infection.
    """

    print("=" * 80)
    print("真实论文摘要 (英文):")
    print("=" * 80)
    print(real_paper)
    print()

    result = extract_cot(real_paper)

    cot = result.get("cot", "")
    output = result.get("output", "")

    print("=" * 80)
    print("质量评估:")
    print("=" * 80)

    # 检查模板化
    template_count = sum(1 for i in range(1, 7) if f"第{i}步" in cot or f"Step {i}" in cot)
    status = "模板化" if template_count >= 3 else "自然"
    print(f"  第X步/Step X标记数量: {template_count}  {status}")

    # 检查是否包含活性数据
    has_ic50 = "IC50" in output or "nM" in output or "μM" in output
    print(f"  包含活性数据(IC50/nM/μM): {'是' if has_ic50 else '否'}")

    # 检查是否有空泛词
    vague_words = ["提供理论基础", "为后续研究", "铺平道路", "提供指导"]
    has_vague = any(w in output for w in vague_words)
    print(f"  空泛表述: {'存在 (需要改进)' if has_vague else '无'}")

    # 检查推理深度
    has_contradiction = "但是" in cot or "然而" in cot or "因此" in cot or "but" in cot or "however" in cot
    print(f"  推理深度(逻辑转折): {'有' if has_contradiction else '较浅'}")

    # 检查是否有幻觉（提到原文没有的内容）
    print(f"\n幻觉检查:")
    print(f"  - 是否提到原文没有的SMILES: {'是' if 'SMILES' in output else '否'}")
    print(f"  - 是否提到原文没有的代谢数据: {'是' if '肝微粒体' in output or '代谢稳定性' in output else '否'}")
    print(f"  - 原文提到的化合物: amprenavir, TMC114, darunavir")

    print()
    print("=" * 80)
