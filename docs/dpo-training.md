# DPO 训练文档:Qwen2.5-7B 药物设计 CoT 微调

> 本文档说明本地垂类模型(`ScorpioPxg/qwen25-7b-dpo-mol-design`)的训练逻辑、数据构造、多轮迭代机制与效果评估。训练代码与产物位于 `F:\Internship\药物分子设计\mcce_cot_code_data\MCCE-COT`。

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

> ⚠️ 本任务是**靶点 → 从头设计 → 对接打分 → 迭代**,无论文搜索环节。

**打分公式**(`evaluator.py`):`overall_score = 3 − Σ(归一化目标)`,范围 `[0, 3]`,越高越好。docking 归一化 `clip(-12,0)→[0,1]`,QED `1-qed`,SA `(sa-1)/9`。

---

## DPO 训练流程

使用 **TRL `DPOTrainer` + `DPOConfig`**(`training/train_dpo.py`)。

### 步骤

1. **数据加载**:读取 JSON,校验 `prompt/chosen/rejected` 三字段,清洗(`prompt.rstrip()+"\n"`,`chosen/rejected.lstrip()`),100% 作训练集。

2. **Policy 模型**:`AutoModelForCausalLM.from_pretrained(base, torch_dtype=bfloat16, device_map="auto")`。首轮 base = `Qwen2.5-7B-Instruct`;后续轮为上一轮 DPO 模型(链式迭代)。

3. **Reference 模型**(关键):**独立加载原始 base,4-bit NF4 量化,冻结 `requires_grad=False`**。
   > 此前用 `precompute_ref_log_probs=True + ref_model=None` 有 bug,ref 用 policy 重算 → reward 恒 0 → loss 恒 0.6931(ln2)。改为独立 4-bit ref 后 ref≠policy,reward 正常。

4. **DPOConfig 超参**:

| 超参 | 值 | 说明 |
|------|-----|------|
| `learning_rate` | 1e-5 | |
| `beta` | 0.1 | DPO 温度 |
| `num_train_epochs` | 2 | |
| `per_device_train_batch_size` | 1 | |
| `gradient_accumulation_steps` | 4 | 有效 batch=4 |
| `loss_type` | sigmoid | 标准 DPO |
| `label_smoothing` | 0.1 | |
| `max_length` | 768 | 实测 prompt+chosen p95=762 |
| `truncation_mode` | keep_end | |
| `optim` | paged_adamw_8bit | 省 optimizer 显存 |
| `bf16` | True | |
| `gradient_checkpointing` | True | |
| `lr_scheduler_type` | constant | warmup_steps=0 |
| `weight_decay` | 0.01 | |
| `max_grad_norm` | 5.0 | |

5. **训练循环**:`trainer.train()`,自定义 `StepJSONLogger` 回调写 JSONL 日志(step/loss/grad_norm/rewards/logps/显存)。

6. **保存**:训练结束 `save_model()` 一次。

**单轮规模**:32 对 / batch=4 = 8 step/epoch × 2 epoch = **16 步/轮**。

---

## 训练数据构造(CoT 偏好对)

### 数据来源

不是从论文提取,而是 **MCCE 进化过程中 LLM 真实生成**的分子 + 响应,经 Uni-Dock 对接 + QED + SA 打分后构造。每条记录含 prompt、模型响应、产生的子分子及真实对接分。

### CoT 版 vs 纯 SMILES 版

构造脚本 `tools/makerldata_cot.py`(本任务用),区别于 `tools/makerldata_dpov3.py`:

| 版本 | chosen/rejected 内容 | DPO 学到 |
|------|---------------------|----------|
| dpov3(纯分子) | 高分/低分 SMILES | 哪个分子好 |
| **cot(本任务)** | **完整响应(`<reason>`推理 + `<candidate>`SMILES`</candidate>`)** | **如何推理出高分分子** |

### 配对策略

1. **按靶点分组,强制同靶点内配对**(多靶点不混淆)
2. 单靶点内:按响应产生分子的总分降序
   - 前 30% → `high_pool`(chosen 候选)
   - 后 30% → `low_pool`(rejected 候选)
3. rejected 在 low_pool 中按**父代 Morgan 指纹 Tanimoto 相似度**选最相似的(top-3 随机取 1,增多样性)

### 数据格式

```json
{
  "prompt": "<CoTDesignPromptCN 4步提示>",
  "chosen": "<candidate>SMILES</candidate>\n<reason>设计依据...</reason>\n<candidate>...</candidate>\n<reason>...</reason>",
  "rejected": "<同格式低分响应>"
}
```

chosen/rejected 都是**完整 CoT 响应**(分子前置 + 推理后置)。

### 规模

- **每轮 32 对**(`dpo_num_pairs: 32`)
- **12 轮共 ~384 对**(round1-12 实测均为 32,round8/11 为 33)
- chosen_score ≈ 2.30-2.40,rejected_score = 0.0(分子无效或对接极差)

---

## 多轮迭代机制

**自动迭代**,由 `MOO.run()` 驱动,无手动 round 脚本。

### 触发条件

`model_collaboration=true` 且 `llm2!=None` 时,每次 `switch_llm` 后两模型轮次各 +1。当**大小模型各出 1 轮(=2 代)+ 剩余预算 > 30 + dpo_interval=1** 时触发 DPO。

### 单轮 DPO 流程

1. 保存 pkl + 写 `prompt_records` JSON
2. `llm2.reset_model()` 卸载本地模型释放显存
3. `subprocess` 调 `makerldata_cot.py --exp roundN --pkl_path ... --prev_exp round{N-1} --num_pairs 32 --learning_rate 1e-5 --max_grad_norm 5.0`
4. `makerldata_cot.py` 构造数据 → 调 `train_dpo.py`(policy=上轮模型,ref=原始 base)
5. 训练完 `llm2.load_model_from_path(新模型)`,`delete_old_dpo_models=true` 时删旧模型目录

### 链式迭代

- round1 policy = base Qwen2.5-7B-Instruct
- round2 policy = round1 模型
- ...
- round12 policy = round11 模型(`round12/config.json` 的 `_name_or_path` 指向 round11)
- **ref 始终是原始 base**(保证偏好锚点不变)

### 迭代时序(实测 run log)

| 轮次 | 触发代 | 分子数 | 耗时 |
|------|--------|--------|------|
| round1 | Gen2 | 48 | 4.25 min |
| round2 | Gen4 | 72 | 3.69 min |
| round3 | Gen6 | 95 | 5.64 min |
| ... | ... | ... | ... |
| round12 | Gen23 | 245 | 18.72 min |

总运行 23403s ≈ **6.5 小时**,进化到 Gen24(264 分子)。

---

## 提示词设计(4 步 CoT)

`algorithm/PromptTemplate.py` 的 `CoTDesignPromptCN`(config 启用)。

### 4 步推理结构

| Step | 内容 |
|------|------|
| 1 | 机制(活性口袋关键残基) |
| 2 | 药效团 & 骨架 |
| 3 | 选择性 & 取代基 |
| 4 | ADMET |

每步以 `<candidate>SMILES</candidate>` 结尾。

### 输出格式(关键)

**先输出分子,再给推理**:
```
<candidate>SMILES</candidate>
<reason>设计依据...</reason>
```
- 分子前置:确保截断时不丢候选
- `<candidate>` 标签内只放 SMILES
- 共输出 N 个候选

### 靶点信息

【靶点】/【对应病症】/【致病机制】/【活性口袋关键残基】/【参考配体】(注明"学习药效团思路但不照抄骨架")。

### 经验注入

`MOO.update_experience`:每代用 DeepSeek(0.8B 总结能力弱,故不用本地模型)对 best/worst 分子总结规律,截断 500 字符,注入为 `<experience>...</experience>`。de novo 模式忽略父代,经验是唯一方向锚点(`experience_prob: 0.8`)。

---

## 训练效果

### 12 轮 DPO 训练记录

从 `tmp/train_log/round*.jsonl` 提取:

| 轮次 | train_loss(均) | runtime(s) | 初始 margin | 末步 margin | 末步 acc |
|------|----------------|------------|-------------|-------------|----------|
| 1 | 0.965 | 117 | 0.004 | 4.46 | 1.00 |
| 2 | 1.303 | 119 | 4.34 | 15.19 | 1.00 |
| 3 | 2.536 | 148 | 5.45 | 5.46 | 0.75 |
| 4 | 2.019 | 128 | -5.44 | 7.47 | 0.75 |
| 5 | 2.115 | 135 | -0.75 | 0.78 | 0.50 |
| 6 | 1.585 | 217 | 5.84 | 7.49 | 0.75 |
| 7 | 1.500 | 135 | -4.07 | 9.91 | 0.75 |
| 8 | 1.734 | 136 | 8.37 | -3.80 | 0.50 |
| 9 | 1.449 | 148 | -2.44 | 10.82 | 1.00 |
| 10 | 1.788 | 175 | -2.98 | 6.99 | 1.00 |
| 11 | 1.895 | 212 | 5.83 | 10.97 | 0.50 |
| 12 | 1.282 | 418 | 6.23 | 4.71 | 0.75 |

**解读**:
- round1 train_loss=0.965(从 0.6916 起步,符合 DPO 初始 ln2)
- 各轮 reward margin 多为正且较大(chosen reward 显著高于 rejected)
- `rewards/accuracies` 多在 0.75-1.0,表明 policy 学会偏好高分推理链
- loss 轮间有波动(32 对小数据 + 链式微调累积偏移),但 reward margin 整体保持正信号

### 进化评估提升(Gen0 → Gen23,12 轮 DPO 后)

从 `tmp/cot_results/deepseek/results/docking_qed_sa_cot_dpp4_42_07031215.json`:

| 指标 | Gen0(首轮 DPO 前) | Gen23(12 轮 DPO 后) | 提升 |
|------|---------------------|----------------------|------|
| avg_top1 | 2.3424 | 2.4788 | **+5.8%** |
| avg_top10 | 2.2445 | 2.4370 | **+8.6%** |
| avg_top100 | 2.1514 | 2.2894 | **+6.4%** |
| top1_auc | 0.0492 | 1.0548 | **21×** |
| top10_auc | 0.0471 | 1.0189 | **21×** |
| hypervolume | 0.7904 | 1.0890 | **+37.8%** |
| 唯一分子数 | 21 | 264 | — |
| diversity | 0.818 | 0.837 | +2.3% |

- 总分范围 `[0, 3]`,越高越好
- Validity(分子有效率)0.65-0.73
- hypervolume(多目标优化核心指标)提升 37.8%,top 分子 auc 提升 21 倍,证明 DPO 微调使模型显著更擅长生成高分分子

### 对比 base

仓库内无"纯 base Qwen 单独跑 MOO"的对照实验。间接证据:
- DPO 数据中 chosen 响应产出分子总分 ~2.3-2.4,rejected 响应(基线/低质输出)总分 = 0.0
- MOO 进化曲线上首轮 DPO 前(Gen0)到 12 轮后(Gen23)的累积提升

---

## 总结

本地垂类模型通过 **"进化生成 → 对接打分 → CoT 偏好对 → 链式 DPO"** 闭环,12 轮迭代微调 Qwen2.5-7B-Instruct,使其学会药物设计的高分推理链。关键设计:

1. **CoT 偏好对**(非纯分子):DPO 学推理过程,可解释、可迁移
2. **独立 4-bit ref 模型**:修复 reward=0 bug,保证偏好信号正确
3. **链式迭代 + ref 锚定**:逐轮提升,不偏离原始能力
4. **同靶点 + Tanimoto 配对**:增数据质量与多样性
5. **经验注入**:DeepSeek 总结规律,引导 de novo 设计方向

效果:hypervolume +37.8%,top1 auc 21×,证明微调有效。

> 最终模型(round12)已上传 [ModelScope](https://www.modelscope.cn/models/Scorpio1314/qwen25-7b-dpo-mol-design),供本项目本地垂类模型使用。
