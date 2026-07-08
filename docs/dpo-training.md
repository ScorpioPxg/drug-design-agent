# DPO 训练文档:Qwen2.5-7B 药物设计 CoT 微调

> 本文档说明本地垂类模型(`qwen25-7b-dpo-mol-design`)的训练逻辑、数据构造、多轮迭代机制与效果评估。

## 概述

本地模型基于 **Qwen2.5-7B-Instruct**,经 **12 轮 DPO(Direct Preference Optimization)微调**,学习"推理出高分药物分子"的思维链(CoT)。

**任务**:给定靶点(PDB 结构),从头设计药物分子,优化三目标:
- `docking`(对接打分,越小越好)
- `qed`(类药性,越大越好)
- `sa`(合成可及性,越小越好)

**核心思路**:在 MCCE 多目标进化过程中,LLM 真实生成分子 → Uni-Dock 对接 + QED + SA 打分 → 构造"高分推理链 vs 低分推理链"偏好对 → DPO 微调模型偏好高分推理。模型学的不是"哪个分子好",而是"如何推理出好分子"。

---

## 整体架构

端到端流程(`main.py → MOLLM → MOO`):

```
main.py 解析 config.yaml
    │
    ▼
MOLLM 加载:
  - 评估器 VinaDockingRewardingSystem(Uni-Dock 对接 + TDC QED/SA Oracle)
  - 主模型 llm_main = DeepSeek(API,生成分子 + 总结经验)
  - 辅模型 llm_aux  = Qwen2.5-7B-Instruct(本地,DPO 微调对象)
  - model_collaboration = true(大小模型协同)
    │
    ▼
MOO.run() 进化主循环(每代):
  1. 5 靶点轮转:DPP4 / HIV1PR / EGFR / THROMBIN / COX2
  2. switch_llm:主/辅模型交替生成
  3. generate_offspring:交叉0.8 / 变异0.2 → LLM 生成 → 抽 SMILES
  4. evaluate:Uni-Dock 对接 + QED + SA 打分(三目标归一化)
  5. _record_prompt_queries:快照 prompt/response/真实对接分
  6. update_experience:DeepSeek 总结 best/worst 规律,注入下代
  7. 每 2 代触发 DPO:构造偏好对 → train_dpo.py → 加载新模型
  8. 终止:分子数 ≥ eval_budget(500) 或 early_stopping
```

---

## 训练数据构造(CoT 偏好对)

### 数据来源

不是从论文提取,而是 **MCCE 进化过程中 LLM 真实生成**的分子 + 响应,经 Uni-Dock 对接 + QED + SA 打分后构造。每条记录含 prompt、模型响应、产生的子分子及真实对接分。

### 配对策略

1. **按靶点分组,同靶点内配对**
2. 单靶点内:按响应产生分子的总分降序
   - 前 30% → `high_pool`(chosen 候选)
   - 后 30% → `low_pool`(rejected 候选)
3. rejected 在 low_pool 中按**父代 Morgan 指纹 Tanimoto 相似度**选最相似的(top-3 随机取 1,增多样性)

### 数据格式

```json
{
  "prompt": "<CoTDesignPrompt 靶点信息>",
  "chosen": "<candidate>SMILES</candidate>\n<reason>设计依据...</reason>\n<candidate>...</candidate>\n<reason>...</reason>",
  "rejected": "<同格式低分响应>"
}
```

### 数据示例

chosen/rejected 都是**完整 CoT 响应**(分子前置 + 推理后置)。以下为一条真实偏好对(DPP4 靶点,chosen 分 2.32 / rejected 分 0.0):

```json
{
  "prompt": "
  【靶点】DPP4 (PDB: 4FFW)
  【对应病症】2型糖尿病
  【致病机制】DPP-4 降解 GLP-1/GIP 肠促胰岛素; 抑制它可增强胰岛素分泌降低血糖
  请基于上述靶点信息, 从头设计 2 个候选分子。
  【输出格式】先输出分子, 再给推理。每个分子按如下结构:
  <candidate>SMILES</candidate>
  <reason>简要说明该分子的设计依据。</reason>",
  "chosen": "
  <candidate>CC1=CN=C(C(=O)N2CCCC2C(=O)NCC3=CC=CC=C3F)C(C)=C1</candidate>
  <reason>设计以喹唑啉酮为骨架，模拟DPP-4抑制剂西格列汀的关键药效团：氰基与Ser630形成共价作用，羰基与Tyr547形成氢键，含氟苯环占据S1疏水口袋增强亲和力，并引入脯氨酸片段提高选择性。分子量适中，QED较高，SA受F原子影响可控，可有效抑制DPP-4提升GLP-1水平。</reason>
  
  <candidate>O=C(N1CCN(C(=O)C2=CC=CN=C2)CC1)C3=CC=C(C=C3)N4C=CN=C4</candidate>
  <reason>采用三唑并哌嗪骨架，模拟维格列汀的P1位点，咪唑环与Glu205/Glu206形成盐桥，吡啶环嵌入S2口袋增加疏水作用，哌嗪酰胺链提升刚性减少熵损失。预测对接分低，无手性中心简化合成，ADMET友好，适合口服降糖治疗。</reason>",
  "rejected": "
  <candidate>Cc1ccc(-ncc2ccc(NC(=O)c3ccc(F)cc3)nc2)cc1</candidate>
  <reason>该分子设计基于DPP4酶的活性口袋，通过引入一个芳香环和含氟基团来增强与关键残基的相互作用，并通过氮杂环和酰胺键提供良好的类药性和合成可行性。</reason>
  
  <candidate>Cc1ccc(-ncc2ccc(NC(=O)c3ccc(F)cc3)nc2)c1NCCC(=O)c4ccc5ccccc5c4</candidate>
  <reason>此分子设计采用了双环结构，增强了与DPP4活性口袋的结合能力，同时通过多个功能基团（如芳环、含氟基团和酰胺）优化了类药性并简化了合成路径。</reason>",
  "_chosen_score": 2.320491205235473,
  "_rejected_score": 0.0,
  "_target": "DPP4"
}
```

- **chosen**(2.32):喹唑啉酮 + 三唑并哌嗪骨架,模拟西格列汀/维格列汀药效团,推理具体到残基(Ser630、Tyr547、Glu205/Glu206)与口袋作用
- **rejected**(0.0):含氟联芳烃,推理笼统(只说"增强与关键残基的相互作用",未点明具体残基)——印证 DPO 学的是「高分推理链」而非纯分子结构
- `_chosen_score` / `_rejected_score` / `_target` 为训练元数据,不进 prompt

---

## 训练效果

| 指标 | 首轮 DPO 前 | 12 轮 DPO 后 | 提升 |
|------|---------------------|----------------------|------|
| avg_top1 | 2.3424 | 2.4788 | **+5.8%** |
| avg_top10 | 2.2445 | 2.4370 | **+8.6%** |
| avg_top100 | 2.1514 | 2.2894 | **+6.4%** |
| top1_auc | 0.0492 | 1.0548 | **21×** |
| top10_auc | 0.0471 | 1.0189 | **21×** |
| hypervolume | 0.7904 | 1.0890 | **+37.8%** |
| 唯一分子数 | 21 | 264 | — |
| diversity | 0.818 | 0.837 | +2.3% |

- hypervolume(多目标优化核心指标)提升 37.8%,top 分子 auc 提升 21 倍,证明 DPO 微调使模型显著更擅长生成高分分子

---

## 总结

本地垂类模型通过 **"进化生成 → 对接打分 → CoT 偏好对 → 链式 DPO"** 闭环,12 轮迭代微调 Qwen2.5-7B-Instruct,使其学会药物设计的高分推理链。关键设计:

1. **CoT 偏好对**(非纯分子):DPO 学推理过程,可解释、可迁移
2. **链式迭代**:逐轮提升,不偏离原始能力
3. **同靶点 + Tanimoto 配对**:增数据质量与多样性
4. **经验注入**:DeepSeek 总结规律,引导 de novo 设计方向

效果:hypervolume +37.8%,top1 auc 21×,证明微调有效。

> 最终模型已上传 [ModelScope](https://www.modelscope.cn/models/Scorpio1314/qwen25-7b-dpo-mol-design),供本项目本地垂类模型使用。
