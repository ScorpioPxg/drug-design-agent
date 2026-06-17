"""CoT数据质量检查器

检查现有cot.json数据的质量问题，生成报告。
"""

import json
import re
from pathlib import Path
from collections import Counter
from typing import List, Dict, Tuple

COT_FILE = Path(__file__).parent.parent / "data" / "cot.json"

# 空泛的关键词，输出中应该尽量避免
VAGUE_KEYWORDS = [
    "提供理论基础", "提供理论依据", "为后续研究", "铺平道路",
    "提供指导", "提供参考", "提供了一种策略", "提出了一种方法",
    "未给出具体", "没有提供具体", "具体结构", "未报告具体数值"
]

# 推理链模板化的关键词
TEMPLATE_KEYWORDS = [
    r"第一步[，,]", r"第二步[，,]", r"第三步[，,]", r"第四步[，,]",
    r"第五步[，,]", r"第六步[，,]"
]

# 好的输出应该包含的关键词（至少一个）
GOOD_OUTPUT_KEYWORDS = [
    "IC50", "Ki", "nM", "μM", "结合能", "SMILES", "kcal/mol",
    "提升", "下降", "倍", "化合物", "衍生物", "骨架"
]


def load_cot_entries() -> List[Dict]:
    """加载CoT数据"""
    if not COT_FILE.exists():
        return []
    try:
        with open(COT_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, FileNotFoundError):
        return []


def check_input_quality(entry: Dict) -> Tuple[bool, List[str]]:
    """检查input字段质量"""
    issues = []
    input_text = entry.get("input", "").strip()

    if not input_text:
        issues.append("input为空")
        return False, issues

    if len(input_text) < 10:
        issues.append(f"input过短 ({len(input_text)}字)")

    # 检查是否包含靶点信息
    target_keywords = ["HIV", "EGFR", "Mpro", "蛋白酶", "激酶", "靶点"]
    if not any(k in input_text for k in target_keywords):
        issues.append("可能缺少明确靶点")

    # 检查是否包含问题描述
    if not any(k in input_text for k in ["如何", "怎么", "怎样", "针对", "解决"]):
        issues.append("问题描述不够明确")

    return len(issues) == 0, issues


def check_cot_quality(entry: Dict) -> Tuple[bool, List[str]]:
    """检查cot（推理链）字段质量"""
    issues = []
    cot_text = entry.get("cot", "").strip()

    if not cot_text:
        issues.append("cot为空")
        return False, issues

    if len(cot_text) < 50:
        issues.append(f"cot过短 ({len(cot_text)}字)")

    # 检查模板化程度
    template_count = 0
    for pattern in TEMPLATE_KEYWORDS:
        if re.search(pattern, cot_text):
            template_count += 1
    if template_count >= 3:
        issues.append(f"模板化严重（{template_count}个'第X步'标记）")

    # 检查推理深度
    if "但是" not in cot_text and "然而" not in cot_text and "因此" not in cot_text:
        issues.append("可能缺少逻辑转折，推理深度不足")

    return len(issues) == 0, issues


def check_output_quality(entry: Dict) -> Tuple[bool, List[str]]:
    """检查output字段质量"""
    issues = []
    output_text = entry.get("output", "").strip()

    if not output_text:
        issues.append("output为空")
        return False, issues

    if len(output_text) < 30:
        issues.append(f"output过短 ({len(output_text)}字)")

    # 检查空泛关键词
    vague_count = 0
    for kw in VAGUE_KEYWORDS:
        if kw in output_text:
            vague_count += 1
    if vague_count >= 2:
        issues.append(f"输出偏空泛（包含{vague_count}个空泛关键词）")

    # 检查是否包含具体信息
    good_count = 0
    for kw in GOOD_OUTPUT_KEYWORDS:
        if kw in output_text:
            good_count += 1
    if good_count == 0:
        issues.append("缺少具体的活性数据、结构描述或量化指标")

    return len(issues) == 0, issues


def check_duplicates(entries: List[Dict]) -> Dict:
    """检查重复条目"""
    inputs = [e.get("input", "").strip() for e in entries]
    input_counter = Counter(inputs)
    duplicates = {k: v for k, v in input_counter.items() if v > 1}

    # 检查相似度高的input
    similar_pairs = []
    for i, e1 in enumerate(entries):
        for j, e2 in enumerate(entries[i+1:], i+1):
            in1 = e1.get("input", "")
            in2 = e2.get("input", "")
            if len(in1) > 20 and len(in2) > 20:
                # 简单的相似度检查：前30字重叠超过80%
                overlap = len(set(in1[:30]) & set(in2[:30])) / len(set(in1[:30]))
                if overlap > 0.8:
                    similar_pairs.append((i, j, in1[:50] + "...", in2[:50] + "..."))

    return {
        "exact_duplicates": duplicates,
        "similar_pairs": similar_pairs[:10]  # 只返回前10个
    }


def analyze_domains(entries: List[Dict]) -> Dict:
    """分析领域分布"""
    domain_keywords = {
        "HIV-1蛋白酶": ["HIV", "HIV-1", "艾滋病", "蛋白酶"],
        "EGFR激酶": ["EGFR", "激酶", "T790M", "C797S", "奥希替尼"],
        "SARS-CoV-2 Mpro": ["SARS", "Mpro", "主蛋白酶", "新冠", "冠状病毒"],
        "虚拟筛选": ["虚拟筛选", "对接", "分子动力学", "MD"],
    }

    domain_counts = Counter()
    unclassified = 0

    for entry in entries:
        text = entry.get("input", "") + " " + entry.get("cot", "")
        classified = False
        for domain, keywords in domain_keywords.items():
            if any(k in text for k in keywords):
                domain_counts[domain] += 1
                classified = True
                break
        if not classified:
            unclassified += 1

    domain_counts["其他/未分类"] = unclassified
    return dict(domain_counts)


def generate_report() -> str:
    """生成完整的质量检查报告"""
    entries = load_cot_entries()
    total = len(entries)

    if total == 0:
        return "CoT数据文件为空或不存在"

    report = []
    report.append("=" * 60)
    report.append("CoT数据质量检查报告")
    report.append("=" * 60)
    report.append(f"总条目数: {total}")
    report.append("")

    # 逐条检查
    all_issues = []
    good_count = 0
    for idx, entry in enumerate(entries):
        _, input_issues = check_input_quality(entry)
        _, cot_issues = check_cot_quality(entry)
        _, output_issues = check_output_quality(entry)

        issues = input_issues + cot_issues + output_issues
        if issues:
            all_issues.append((idx, entry.get("input", "")[:50] + "...", issues))
        else:
            good_count += 1

    report.append(f"✅ 优质条目: {good_count} ({good_count/total*100:.1f}%)")
    report.append(f"❌ 存在问题: {len(all_issues)} ({len(all_issues)/total*100:.1f}%)")
    report.append("")

    # 问题详情
    if all_issues:
        report.append("-" * 60)
        report.append("问题条目详情:")
        report.append("-" * 60)
        for idx, title, issues in all_issues:
            report.append(f"\n[{idx}] {title}")
            for issue in issues:
                report.append(f"   - {issue}")

    # 重复检查
    report.append("\n" + "-" * 60)
    report.append("重复检查")
    report.append("-" * 60)
    dup_info = check_duplicates(entries)
    if dup_info["exact_duplicates"]:
        report.append(f"精确重复的问题: {len(dup_info['exact_duplicates'])}个")
        for input_text, count in dup_info["exact_duplicates"].items():
            report.append(f"  - '{input_text[:60]}...' 重复 {count} 次")
    else:
        report.append("无精确重复")

    if dup_info["similar_pairs"]:
        report.append(f"\n高度相似的条目对: {len(dup_info['similar_pairs'])}组")
        for i, j, t1, t2 in dup_info["similar_pairs"]:
            report.append(f"  - 条目{i} vs 条目{j}")
            report.append(f"    '{t1}'")
            report.append(f"    '{t2}'")

    # 领域分布
    report.append("\n" + "-" * 60)
    report.append("领域分布")
    report.append("-" * 60)
    domains = analyze_domains(entries)
    for domain, count in sorted(domains.items(), key=lambda x: -x[1]):
        report.append(f"  {domain}: {count} ({count/total*100:.1f}%)")

    # 统计摘要
    report.append("\n" + "=" * 60)
    report.append("总结建议")
    report.append("=" * 60)

    suggestions = []
    if good_count / total < 0.5:
        suggestions.append("⚠️  优质条目占比低于50%，建议全面优化prompt或人工审核现有数据")

    if len(dup_info["exact_duplicates"]) > 5:
        suggestions.append("⚠️  重复条目过多，建议增加去重逻辑（基于语义相似度，而不是精确匹配）")

    if domains.get("HIV-1蛋白酶", 0) / total > 0.5:
        suggestions.append("⚠️  HIV-1蛋白酶领域占比过高，建议补充EGFR、KRAS、ADC、PROTAC等其他方向的数据")

    if not suggestions:
        suggestions.append("✅ 数据质量基本良好，可继续扩充数据量至1000条以上")

    for s in suggestions:
        report.append(s)

    return "\n".join(report)


def deduplicate_cot():
    """去重现有CoT数据（基于精确input匹配）"""
    entries = load_cot_entries()
    original_count = len(entries)

    unique_entries = []
    seen_inputs = set()

    for entry in entries:
        input_text = entry.get("input", "").strip()
        if input_text and input_text not in seen_inputs:
            seen_inputs.add(input_text)
            unique_entries.append(entry)

    if len(unique_entries) < original_count:
        with open(COT_FILE, "w", encoding="utf-8") as f:
            json.dump(unique_entries, f, ensure_ascii=False, indent=2)
        print(f"去重完成: {original_count} → {len(unique_entries)} 条 (移除了{original_count - len(unique_entries)}条重复)")
    else:
        print("没有发现重复条目")


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding='utf-8')

    import argparse
    parser = argparse.ArgumentParser(description="CoT数据质量检查工具")
    parser.add_argument("--deduplicate", action="store_true", help="去重现有CoT数据")
    args = parser.parse_args()

    if args.deduplicate:
        deduplicate_cot()
    else:
        print(generate_report())
        print("\n" + "=" * 60)
        print("如需自动去重，运行: python cot_quality_checker.py --deduplicate")
