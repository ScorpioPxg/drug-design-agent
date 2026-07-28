# Drug Design Agent

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-009688.svg)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Agent-orange.svg)](https://langchain-ai.github.io/langgraph/)
[![DeepSeek](https://img.shields.io/badge/LLM-DeepSeek-green.svg)](https://platform.deepseek.com/)
[![Local LLM](https://img.shields.io/badge/LLM-Qwen2.5--7B--DPO-purple.svg)](https://www.modelscope.cn/models/Scorpio1314/qwen25-7b-dpo-mol-design)

> **药物化学领域的智能 Agent**：基于 LangGraph 的 ReAct Agent，配备 11 个专业工具，可与药物化学家自由对话，按需调用工具完成文献调研、知识图谱查询、SAR 规则分析、PDB 结构检索、新分子设计、四层漏斗打分、自迭代分子优化等任务。分子生成基于 ODesign 3D 扩散模型，并经 DDPO 强化学习微调（Vina 对接分数提升 5%-10%）。
>
> 支持两种 LLM 后端——**DeepSeek API**（默认）与**本地 Qwen2.5-7B 领域垂类模型**（经 DPO 药物设计 CoT 微调，右上角模型选择器一键切换，支持 4bit/8bit/fp16 量化）。详见 [本地垂类模型](#本地垂类模型可选)章节。

**核心定位**：**对话式 Agent**。
- 💬 **自由对话**：可以问任何药物化学相关的问题（如查询 SAR 规则、分析时间线、解释化合物机制）
- 🔧 **工具按需调用**：Agent 自主决策何时调用哪个工具
- 🚀 **完整工作流自动触发**：当用户提出"设计 xxx 抑制剂"等明确需求时，自动触发 9 步端到端工作流

**设计理念**：模拟资深药物化学家的研究过程——先调研文献、理解领域、总结设计策略，再有理有据地设计分子，最后用 ML 模型科学评估。

---

## 📸 系统截图

### 主界面

![主界面](docs/screenshots/01-home.png)

点击左上角图标可切换 **新对话 / 历史记录 / 知识图谱** 三个视图。

### 9 步工作流执行中

![工作流](docs/screenshots/02-workflow.png)

实时 SSE 流式输出工具调用与执行状态，从论文检索到分子打分全程可视化追踪。

### 知识图谱可视化

![知识图谱](docs/screenshots/03-graph.png)

Cytoscape.js 渲染的论文 - 化合物 - 靶点 - 骨架关系网络，支持时间线 / 深度检索 / 骨架演进 / 跨域关联多种查询模式。

### 新分子设计理由

![设计理由](docs/screenshots/04-design-rationale.png)

每个新分子均附带详细的设计理由，引用具体的 SAR 规则编号、思维链策略和文献证据，确保可解释、可溯源。

### 四层漏斗打分结果

![打分结果](docs/screenshots/05-scoring-result.png)

L1 分子质量 / L2 结合亲和力 / L3 ADMET 安全性 / L4 综合表征 完整分数，按 final_score 排序。

### 模型连通性测试

![连通性测试](docs/screenshots/06-connectivity-test.png)

右上角模型选择器切换 DeepSeek / 本地模型（4bit/8bit/fp16）时，自动进行连通性测试，返回正向提示（✓ 连通成功,耗时 Xs）或错误详情（✗）。

### 用户画像编辑

![用户画像](docs/screenshots/07-profile.png)

点击左上角用户画像图标，可**自定义编辑**跨会话记忆的键值对（如姓名、研究方向、所属机构等），保存后即时生效。

### 跨会话记忆测试

![记忆测试](docs/screenshots/08-memory-test.png)

直接问"我是谁"，Agent 从用户画像中读取姓名与研究领域并准确回答。

> 📄 **更多内容**：完整深度研究报告（含时间线分析、推理链、PDB 3D 结构分析、SAR 规则详解、可执行建议等）请参见 [完整报告示例](docs/full-report-example.md)。
> 📄 **自迭代分子优化报告示例**（每代生成->打分->因果推理->假设驱动，迭代直到收敛）请参见 [自迭代分子优化报告示例](docs/evolution-report-example.md)。

---

## 目录

- [核心特性](#核心特性)
- [系统架构](#系统架构)
- [两种使用模式](#两种使用模式)
- [9 步标准工作流](#9-步标准工作流)
- [四层漏斗打分系统](#四层漏斗打分系统)
- [本地垂类模型](#本地垂类模型可选)
- [记忆系统（双层架构）](#记忆系统双层架构)
- [自迭代分子优化（evolution_step）](#自迭代分子优化evolution_step)
- [安装与运行](#安装与运行)
- [项目结构](#项目结构)
- [工具 API 参考](#工具-api-参考)
- [知识图谱 Schema](#知识图谱-schema)
- [数据安全与可解释性](#数据安全与可解释性)

---

## 核心特性

| 模块 | 功能 |
|------|------|
| **🤖 ReAct Agent** | 基于 LangGraph，支持 DeepSeek API 与本地 Qwen2.5-7B DPO 双后端，右上角一键切换，自主决策工具调用 |
| **🔧 工具集** | 11 个专业工具：论文检索、Tier1+Tier2+Tier3 论文分析、知识图谱查询、PDB 检索、分子设计、四层漏斗打分、自迭代分子优化 |
| **📚 论文搜索** | PubMed E-utilities API（生物医药/药物化学论文主场），自动去重，增量更新 |
| **🧠 智能筛选** | LLM 语义排序，Top 5 深度分析，已入图谱论文自动跳过 |
| **🕸️ 知识图谱** | 13 实体 + 12 关系，支持 FTS5 全文搜索 / 时间线查询 / 骨架演进分析 / 跨域关联 |
| **🔗 思维链提取** | 从论文中提取药物设计推理链（问题 → 推理 → 答案） |
| **🧬 PDB 结构搜索** | RCSB GraphQL API，自动获取靶点蛋白序列 + 结合位点关键残基 |
| **🎯 有理有据设计** | 基于 SAR 规则 + 思维链 + 靶点 3D 结构 + 代表化合物综合设计新分子 |
| **🧬 ODesign DDPO 微调** | 3D 扩散模型生成分子，经 DDPO 强化学习微调（Vina 对接为奖励，对接分数提升 5%-10%） |
| **🏆 四层漏斗打分** | RDKit + DeepPurpose + DeepChem + UniMol 多模型互补评估 |
| **🧠 双层记忆** | 会话内 AsyncSqliteSaver 检查点 + 跨会话 ProfileStore 用户画像，服务重启不丢失 |
| **🧬 自迭代分子优化** | evolution_step 多代闭环:生成->四层漏斗打分->因果推理->假设驱动,迭代直到收敛,每代显式推理 |
| **🌐 Web 可视化** | 实时 SSE 流式输出 + Cytoscape.js 知识图谱可视化 |

---

## 系统架构

本质上是一个**对话式 ReAct Agent**：用户提问 → Agent 思考 → 选择工具 → 执行 → 综合结果 → 回答。

```
┌──────────────────────────────────────────────────────────────────┐
│              Web 前端 (FastAPI + SSE 流式输出)                    │
│         自由对话 │ 历史会话 │ 知识图谱可视化                        │
└─────────────────────────────────┬────────────────────────────────┘
                                  ▼
┌──────────────────────────────────────────────────────────────────┐
│      LangGraph ReAct Agent (DeepSeek / 本地 Qwen2.5-7B DPO)      │
│         自主决策何时调用哪个工具，多轮思考 + 工具调用             │
└─────────────────────────────────┬────────────────────────────────┘
                                  ▼
┌──────────────────────────────────────────────────────────────────┐
│                          工具集 (11 个)                           │
│  search_papers │ screen_and_analyze │ extract_cot │ search_pdb  │
│  query_knowledge │ query_knowledge_graph │ export_graph_data    │
│  design_molecules │ score_molecules_advanced │ evolution_step   │
│  fuse_knowledge                                                 │
└─────────────────────────────────┬────────────────────────────────┘
                                  ▼
┌──────────────────────────────────────────────────────────────────┐
│                          底层数据层                                │
│   SQLite 知识图谱 │ PubMed │ RCSB PDB │ ML 模型库                │
└──────────────────────────────────────────────────────────────────┘
```

### 两种使用模式

**1. 自由对话模式（基础能力）**
用户可以提任何问题，Agent 按需调用 1-N 个工具：
- "查询知识图谱中所有 EGFR 相关的 SAR 规则"
- "时间线上 HIV-1 protease 抑制剂从 2000 年到现在的研究演进"
- "这个 SMILES `CC(C)CC(N)...` 的 ADMET 安全性如何？"
- "PDB 中流感神经氨酸酶有哪些高分辨率结构？"

**2. 端到端工作流模式（自动触发）**
当用户明确提出 **"设计 xxx 靶点的抑制剂"** 时，Agent 自动触发 9 步标准工作流：

---

## 9 步标准工作流

Agent 严格按以下顺序执行，每步等待上一步完成：

| 步骤 | 工具 | 输出 | 关键参数 |
|------|------|------|---------|
| 1 | `search_papers` | 论文列表（按相关性排序，带 `in_graph` 标志） | `query` |
| 2 | `screen_and_analyze` | LLM 排序前 5 篇 + 实体写入图谱 | `papers_json`, `target_description` |
| 3 | `extract_cot` | 药物设计思维链（问题 → 推理 → 答案） | `paper_ids` |
| 4 | `query_knowledge` | SAR 规则 + 代表化合物 + 时间线 | `target` |
| 5 | `export_graph_data` | 前端可视化 JSON | — |
| 6 | `search_pdb` | **`target_sequence`、`binding_site`** | `target_name` |
| 7 | `design_molecules` | 新分子 SMILES + 设计理由 | `target`, `sar_rules_json`, `base_smiles`, `target_sequence`, `binding_site` |
| 8 | `score_molecules_advanced` | 四层漏斗分数 | `smiles_list`, `target_sequence` |
| 9 | 深度研究报告 | 9 节完整研究报告 | — |

**增量更新机制**：第 1 步返回的 `in_graph=True` 论文在第 2 步自动跳过，避免重复 LLM 调用。

---

## 四层漏斗打分系统

**核心技术亮点**：不是单一模型，而是四层互补打分，每层有明确权重。

| 层级 | 名称 | 方法 | 权重 | 内容 |
|------|------|------|------|------|
| **L1** | 分子质量 | RDKit | 0.20 | QED + SA 合成可及性 + Lipinski + MW/logP/TPSA/HBD/HBA + Tanimoto 多样性 |
| **L2** | 结合亲和力 | **DeepPurpose / Vina 对接** | 0.50 | DeepPurpose: BindingDB 92 万训练样本 CNN-CNN 模型；Vina: 使用 ODesign 3D 坐标进行真实分子对接，归一化 docking score |
| **L3** | ADMET 安全性 | **DeepChem** + RDKit | 0.20 | Tox21 / BBBP / ClinTox / SIDER 4 个模型 + 40+ 毒性 SMARTS 规则 |
| **L4** | 综合表征 | **UniMol** | 0.10 | UniMol 预训练分子模型的药物相似度 |

**综合分公式**：
```
final_score = L1 × 0.20 + L2 × 0.50 + L3 × 0.20 + L4 × 0.10
```

> ⚠️ L2 结合亲和力**必须**传入 `target_sequence`（来自 `search_pdb`），无序列时 L2 = 0。

---

## 本地垂类模型（可选）

除 DeepSeek API 外，系统支持**本地 Qwen2.5-7B-Instruct DPO 微调模型**（专为药物设计 CoT 推理微调），通过 Web 界面右上角模型选择器一键切换。

### 双 LLM 后端

| 模式 | 模型 | 优势 | 显存 |
|------|------|------|------|
| **DeepSeek API**（默认） | DeepSeek-V4-Flash | 快、tool-calling 强、不占本地算力 | 0（云端） |
| **本地 4bit** | Qwen2.5-7B DPO（NF4） | 离线、免费、药物设计 CoT 专精 | 模型~4G，跑 agent 需 **12G+** |
| **本地 8bit** | 同上（int8） | 质量略好 | 需 16G+ |
| **本地 fp16** | 同上（bf16 不量化） | 质量最佳 | 需 24G+ |

### 模型选择器

Web 界面右上角下拉切换模型，切换时**自动连通性测试**：返回 `✓ 连通成功,耗时 Xs` 或 `✗ 错误详情`，选择记忆到 localStorage。

### 配置

在 `.env` 中配置（参考 [`.env.example`](.env.example)）：

```bash
LOCAL_MODEL_PATH=<modelscope 下载的本地路径>           # 见下方"权重下载"
LOCAL_QUANTIZATION=4bit                                  # 4bit / 8bit / fp16
LOCAL_DEVICE=auto
LOCAL_MAX_NEW_TOKENS=2048
```

### 权重下载

模型权重托管在 ModelScope（阿里，国内快，15GB）：https://www.modelscope.cn/models/Scorpio1314/qwen25-7b-dpo-mol-design

```bash
pip install modelscope
python -c "from modelscope import snapshot_download; print(snapshot_download('Scorpio1314/qwen25-7b-dpo-mol-design'))"
```

把输出的本地路径填到 `.env` 的 `LOCAL_MODEL_PATH`。

### 显存需求

| 上下文长度 | 显存（4bit） | 8GB 显卡 |
|------------|------------|----------|
| 2k（单轮问答） | ~6 GB | ✅ 流畅 |
| 8k（单工具） | ~6.5 GB | ✅ 紧张 |
| 16k（agent 多步） | ~7.5 GB | ⚠️ 易 OOM |
| 32k（完整 9 步） | ~9-10 GB | ❌ OOM |

> 8GB 显卡建议：本地模型跑短上下文任务（单轮问答/单工具），完整 9 步工作流用 DeepSeek API。12GB+ 显存可跑完整 9 步。

### DPO 训练详情

本地模型基于 Qwen2.5-7B-Instruct，经多轮 DPO 微调（药物设计 CoT 推理 + 分子对接打分反馈）。训练逻辑、数据构造、多轮迭代与效果评估详见 [docs/dpo-training.md](docs/dpo-training.md)。

---

## 记忆系统（双层架构）

为了让 Agent 既记得"这次对话里说过什么"，又记得"这个用户是谁、关心什么"，系统设计了**双层记忆**，二者职责分离、持久化介质不同：

### Layer 1：会话内记忆（检查点）

- 基于 `AsyncSqliteSaver` 检查点，按会话（`thread_id`）隔离，记录完整的消息与工具调用中间状态。
- **服务重启不丢失**：进程退出后再启动，仍能读回历史消息，Agent 可无缝接续上次未完成的工作流。

### Layer 2：跨会话记忆（用户画像）

- [`core/memory.py`](core/memory.py) 的 `ProfileStore` 持久化用户画像，支持增量合并。
- **自动蒸馏**：每轮对话结束后，自动用 LLM 从对话中提取稳定事实（姓名 / 研究方向 / 偏好等），增量合并进画像。
- **手动编辑**：Web 界面右上角用户画像图标打开抽屉，可自由增删改键值对，保存即生效（`GET/POST/DELETE /api/profile`）。
- **注入方式**：画像经护栏文本注入系统提示词（明确标注为背景信息、非任务指令），每个会话共享，避免被误当命令执行。


---

## 自迭代分子优化（evolution_step）

`evolution_step` 是一个**假设驱动的自迭代分子优化闭环**工具，融合迭代搜索、外部验证、CoT、因果推理与自我改进。当用户要"深度进化优化""多轮迭代找更高分分子"时，Agent 跳过标准 9 步工作流，只需 `search_pdb` 拿序列 -> 循环调用 `evolution_step`（每代一次），直到收敛。

### 每代流程（5 步，含显式推理）

1. **生成（CoT）**：LLM 生成 N 个候选分子，带设计理由；注入累积经验 + 历史最优 + 上代假设
2. **外部验证**：四层漏斗打分（L1/L2/L3/L4 + final_score）
3. **因果推理**：LLM 分析 best/worst 的结构-活性因果链（为什么好/差），并检验上代假设
4. **假设生成**：基于因果，提出下代要验证的具体假设（在哪个分子上做什么修饰、预期、依据）；同时更新累积经验
5. **收敛判断**：连续 `patience` 代无提升或达 `max_generations` 即停

### 配置

| 参数 | 默认 | 说明 |
|------|------|------|
| `smiles_per_gen` | 6 | 每代生成分子数 |
| `patience` | 3 | 连续多少代无提升即收敛 |
| `max_generations` | 10 | 最大代数 |

收敛判据：连续 `patience` 代 best_final_score 无提升（容差 1e-4），或达 `max_generations`。

---

## 安装与运行

### 环境要求

- Python 3.10+
- conda（推荐隔离环境）
- DeepSeek API Key（[申请地址](https://platform.deepseek.com/)）

### 1. 克隆项目

```bash
git clone https://github.com/ScorpioPxg/drug-design-agent.git
cd drug-design-agent
```

### 2. 创建 conda 环境

```bash
conda create -n drug_design python=3.10 -y
conda activate drug_design
pip install -r requirements.txt
```

### 3. 四层漏斗模型依赖

`designer/models/` 下提供以下预训练模型（部分内置，部分需手动获取）：

| 模型 | 大小 | 仓库内 | 用途 |
|------|------|--------|------|
| `admet/*.pkl` | 54MB | ✅ 内置 | DeepChem ADMET 预测 (Tox21/BBBP/ClinTox/SIDER) |
| `deeppurpose/pretrained_models/model_cnn_cnn_bindingdb/` | 9.5MB | ✅ 内置 | BindingDB CNN-CNN 结合亲和力 |
| `unimol/.../mol.dict.txt` | 91B | ✅ 内置 | UniMol 词汇表 |
| `unimol/.../mol_pre_all_h_220816.pt` | 182MB | ❌ **不在 git** | UniMol 分子嵌入预训练权重（>100MB GitHub 限制） |

**UniMol 权重首次调用时会自动下载**

### 4. 配置 API Key

在项目根目录创建 `.env` 文件（参考 [`.env.example`](.env.example)）：

```bash
# DeepSeek API（默认模式必需）
DEEPSEEK_API_KEY=sk-your-deepseek-api-key-here

# 本地模型（可选，详见"本地垂类模型"章节）
LOCAL_MODEL_PATH=<modelscope 下载的本地路径>
LOCAL_QUANTIZATION=4bit
```

### 5. 启动服务

```bash
python server.py
```

浏览器访问 **http://localhost:8765**

### 6. 配置（可选）

所有配置统一在 [`config.py`](config.py) 中，可按需修改：

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `LLM_CONFIG.model` | `deepseek-v4-flash` | LLM 模型名称 |
| `SERVER_PORT` | `8765` | Web 服务端口 |
| `CRAWLER_CONFIG.max_per_source` | `30` | PubMed 单次最大检索数 |
| `ANALYZER_CONFIG.tier1_threshold` | `6` | Tier1 相关性筛选阈值 |
| `DESIGNER_CONFIG.num_molecules` | `1000` | 单次分子生成数量 |
| `DATABASE_PATH` | `data/db/kb.sqlite` | 知识图谱路径 |

### 预置数据

项目自带预填充的知识图谱：
- `data/db/kb.sqlite`：79 篇真实论文，含化合物、靶点、SAR 规则、活性数据
- `data/history/history.sqlite`：示例聊天历史

可直接启动后查询，也可清空重新构建。

---

## 项目结构

```
drug-design-agent/
├── agent/                          # LangGraph Agent
│   ├── prompts.py                 # 系统提示词，定义工作流和报告结构
│   ├── state.py                   # LangGraph State
│   ├── graph.py                   # ReAct 工作流定义
│   └── tools.py                   # 11 个核心工具函数
├── analyzer/                       # 三级论文分析
│   ├── tier1_abstract.py          # Tier1 摘要相关性筛选
│   ├── tier2_fulltext.py          # Tier2 全文实体提取（化合物/靶点/SAR/机制）
│   ├── tier3_cot.py               # Tier3 思维链提取
│   ├── fulltext_fetcher.py        # PMC PDF 抓取（pymupdf 解析）
│   ├── schema.py                  # Pydantic 提取 Schema
│   └── prompts/                   # LLM 提取提示词模板
├── designer/                       # 分子设计 + 四层漏斗打分（自包含）
│   ├── advanced_scorer.py         # 高层封装（暴露给 agent）
│   ├── four_layer_scorer.py       # 核心打分逻辑（MoleculeScorer + L1/L2/L3/L4）
│   ├── scorer.py                  # 简化版打分器
│   ├── filters.py                 # 分子过滤规则
│   ├── scripts/                   # 辅助模块
│   │   ├── esm2_protein_encoder.py
│   │   ├── unimol_embedding.py
│   │   ├── unimol_scorer.py
│   │   └── ...
│   └── models/                    # 预训练模型（54+9.5MB 内置，182MB 需手动放）
│       ├── admet/                 # 4 个 .pkl（tox21/bbbp/clintox/sider）
│       ├── deeppurpose/pretrained_models/
│       └── unimol/models--dptech--Uni-Mol-Models/snapshots/.../mol.dict.txt
├── knowledge/                      # 知识图谱
│   ├── schema.sql                 # SQLite 完整 Schema
│   ├── graph_store.py             # CRUD 操作
│   ├── queries.py                 # 高级查询（时间线/骨架演进/跨域关联）
│   └── fusion.py                  # 实体去重与融合
├── core/
│   ├── papers.py                  # PubMed E-utilities 客户端
│   ├── memory.py                  # 双层记忆：ProfileStore + 事实蒸馏 + 动态 prompt
│   └── history_store.py           # 会话历史存储
├── static/                         # Web 前端（HTML + CSS + JS）
├── data/
│   ├── db/kb.sqlite               # 知识图谱数据库（76 篇真实论文）
│   ├── history/history.sqlite     # 聊天历史
│   ├── memory/                    # 双层记忆持久化（checkpoints.sqlite + profiles.sqlite）
│   └── projects/                  # 项目数据
├── docs/                           # 文档
│   ├── full-report-example.md     # 完整深度研究报告示例
│   ├── evolution-report-example.md # 自主进化优化报告示例
│   └── screenshots/               # 8 张系统截图
├── server.py                      # FastAPI 入口
├── config.py                      # 统一配置
├── requirements.txt
└── .env                           # API Key（不上传 GitHub）
```

---

## 工具 API 参考

### 核心工具

| 工具 | 参数 | 返回 |
|------|------|------|
| `search_papers` | `query`, `max_results=30`, `sort_by="relevance"` | 论文列表 + `in_graph` 标志 |
| `screen_and_analyze` | `target_description`, `papers_json` | `analyzed_paper_ids` + 提取实体 |
| `extract_cot` | `paper_ids` | 思维链 JSON |
| `search_pdb` | `target_name` | `best_pdb_id` + `target_sequence` + `binding_site` |
| `design_molecules` | `target`, `sar_rules_json`, `base_smiles`, `target_sequence`, `binding_site` | 新分子 SMILES + 设计理由 |
| `score_molecules_advanced` | `smiles_list`, `target`, `target_sequence` | 四层漏斗分数 |
| `query_knowledge` | `query_type`, `target` | 化合物/SAR/论文/方法/疾病 综合查询 |
| `query_knowledge_graph` | `query_type` (timeline/deep_search/scaffold_evolution/cross_domain/fts) | 高级图查询 |
| `export_graph_data` | `target` | 前端可视化 JSON |
| `fuse_knowledge` | `auto` | 实体去重与融合 |
| `evolution_step` | `target`, `target_sequence`, `generation`, `best_smiles`, `best_score`, `experience`, `no_improve`, `hypothesis` | 本代最优 + 因果分析 + 下代假设 + `should_continue` |

### Python API 示例

```python
import json
from agent.tools import search_papers, score_molecules_advanced

# 1. 搜索论文
result = search_papers.invoke({
    "query": "HIV-1 protease inhibitor",
    "max_results": 30,
    "sort_by": "relevance"
})
data = json.loads(result)
print(f"找到 {data['total']} 篇，新增 {data['new_count']} 篇")

# 2. 四层漏斗打分
score_result = score_molecules_advanced.invoke({
    "smiles_list": "CC(C)CC(NC(=O)C(Cc1ccccc1)NC(=O)OCc1ccccc1)C(=O)NC1CCCCC1",
    "target": "HIV-1 protease",
    "target_sequence": "PQITLWQRPLVTIKIGGQLKEALLDTGADDTVLEEMSLPGRWKPKMIGGIGGFIKVRQYDQILIEICGHKAIGTVLVGPTPVNIIGRNLLTQIGCTLNF"
})
scores = json.loads(score_result)
print(f"最高分: {scores['top_molecules'][0]['final_score']}")
```

---

## 知识图谱 Schema

**13 种实体**：
`research_fields` · `papers` · `authors` · `compounds` · `targets` · `scaffolds` · `sar_rules` · `mechanisms` · `methods` · `activities` · `diseases` · `drug_resistances` · `patents`

**12 种关系**：
`paper_authors` · `paper_targets` · `paper_compounds` · `paper_citations` · `paper_methods` · `paper_diseases` · `compound_scaffolds` · `compound_similarities` · `target_relationships` · `target_diseases` · `compound_diseases` · `resistance_targets` · `resistance_compounds`

支持：FTS5 全文搜索 · 时间线查询 · 骨架演进分析 · 跨域关联挖掘 · 增量去重融合。

---

## 报告结构

Agent 输出的深度研究报告包含 9 节：

1. **研究背景与目标** — 靶点生物学意义 + 核心挑战
2. **论文检索与时间线演进** — 文献统计 + 研究趋势分析
3. **靶点蛋白 3D 结构与结构导向分析** — PDB 结构 + 关键残基 + 修饰方向
4. **核心化合物深度分析** — 活性排名 + Top 3 构效关系
5. **构效关系（SAR）总结** — 关键修饰策略 + 证据强度
6. **药物设计策略与推理** — 思维链总结的 2-3 条核心策略
7. **新分子设计与打分排名** — *核心章节，60% 篇幅*
8. **可执行建议** — 短期合成候选 + 中长期研究方向
9. **总结** — 核心建议 + 下一步动作

---

## 数据安全与可解释性

- **LLM 不可编造分数**：所有四层漏斗分数必须来自 `score_molecules_advanced` 真实返回，提示词明确禁止 LLM 估算
- **设计理由必须可溯源**：每个分子设计需引用具体 SAR 规则编号、思维链策略、文献证据
- **`in_graph` 透明机制**：用户可清晰知道哪些论文是旧的、哪些新增、哪些被跳过
- **完整 Schema 开源**：图谱数据可导出、可审计、可外部验证
- **本地模型数据不外发**：切换到本地 Qwen2.5-7B DPO 后端时，对话与分子数据全程在本机 GPU 推理，不外发云端，适合未公开化合物等敏感场景（DeepSeek API 模式则会将请求发往云端）
- **API Key 隔离**：通过 `.env` 文件管理，不会进入版本控制

---

## 技术栈

- **后端**：FastAPI · LangGraph · LangChain · DeepSeek API · 本地 Qwen2.5-7B DPO（transformers + bitsandbytes）· SQLite (FTS5)
- **化学/生信**：RDKit · DeepPurpose · DeepChem · UniMol · pymupdf · ODesign（3D 扩散模型 + DDPO 强化学习微调）· AutoDock Vina（分子对接）
- **数据源**：PubMed E-utilities · PubMed Central PDF · RCSB PDB GraphQL
- **前端**：原生 HTML/CSS/JS · Cytoscape.js · Server-Sent Events

---

## 致谢

- [Qwen](https://github.com/QwenLM/Qwen) — 本地垂类模型基座(Qwen2.5-7B-Instruct,经 12 轮 DPO 药物设计 CoT 微调)
- [ModelScope](https://www.modelscope.cn) — 模型托管与分发
- [transformers](https://huggingface.co/docs/transformers) + [bitsandbytes](https://github.com/bitsandbytes-foundation/bitsandbytes) + [TRL](https://huggingface.co/docs/trl) — 本地模型推理与 DPO 训练
- [DeepSeek](https://platform.deepseek.com/) — LLM 推理引擎
- [LangGraph](https://langchain-ai.github.io/langgraph/) — Agent 工作流框架
- [DeepPurpose](https://github.com/kexinhuang12345/DeepPurpose) — 药靶相互作用预测
- [DeepChem](https://deepchem.io/) — 分子 ADMET 预测
- [UniMol](https://github.com/dptech-corp/Uni-Mol) — 分子预训练模型
- [RDKit](https://www.rdkit.org/) — 化学信息学工具集
- [PubMed](https://pubmed.ncbi.nlm.nih.gov/) — 生物医药文献数据源
