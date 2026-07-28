"""项目统一配置管理

所有配置都在这里，不需要额外的 yaml 文件。
优先读取顺序:
1. .env 文件（开发环境，只存 API Key）
2. 环境变量（生产环境）
"""
import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).parent

# 加载 .env 文件
env_file = ROOT_DIR / ".env"
if env_file.exists():
    load_dotenv(env_file)

# ──────────────────────────────────────────────────────
# API Key（从 .env 或环境变量读取）
# ──────────────────────────────────────────────────────
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY")

if not DEEPSEEK_API_KEY:
    print(
        "⚠️ 未设置 DEEPSEEK_API_KEY。\n"
        "   若使用 DeepSeek API 模式,请在 .env 文件中填写: DEEPSEEK_API_KEY=sk-your-key-here\n"
        "   若仅使用本地垂类模型,可忽略此提示。"
    )

# ──────────────────────────────────────────────────────
# LLM 配置
# ──────────────────────────────────────────────────────
LLM_CONFIG = {
    "api_key": DEEPSEEK_API_KEY,
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-v4-flash",
    "timeout": 120,
}

# ──────────────────────────────────────────────────────
# 服务器配置
# ──────────────────────────────────────────────────────
SERVER_HOST = "0.0.0.0"
SERVER_PORT = 8765

# ──────────────────────────────────────────────────────
# 爬虫配置
# ──────────────────────────────────────────────────────
CRAWLER_CONFIG = {
    "max_per_source": 200,
    "years_back": 5,
    "sources": ["pubmed"],
}

# ──────────────────────────────────────────────────────
# 分析器配置
# ──────────────────────────────────────────────────────
ANALYZER_CONFIG = {
    "tier1_threshold": 6,
    "tier1_batch_size": 50,
    "max_papers_tier2": 50,
}

# ──────────────────────────────────────────────────────
# 分子设计配置
# ──────────────────────────────────────────────────────
DESIGNER_CONFIG = {
    "num_molecules": 1000,
    "top_k": 20,
    "max_iterations": 3,
}

# ──────────────────────────────────────────────────────
# ODesign 分子生成配置（3D 结构生成，替代 LLM 出 SMILES）
# ──────────────────────────────────────────────────────
USE_ODESIGN = True   # True 用 ODesign 3D 生成，False 回退原 LLM 出 SMILES
ODESIGN_CONFIG = {
    "modality": "ligand",      # ligand / protein / protein_flex / na
    "binder_len": 25,          # binder 长度（小分子原子数 / 蛋白残基数）
    "num_molecules": 2,        # 生成个数
    "ligand_code": "",         # PDB 配体三字母码（提取 hotspot 用，空则自动取所有 HETATM）
}

# ──────────────────────────────────────────────────────
# 数据库路径
# ──────────────────────────────────────────────────────
DATABASE_PATH = str(ROOT_DIR / "data" / "db" / "kb.sqlite")

# ──────────────────────────────────────────────────────
# 记忆系统配置
# ──────────────────────────────────────────────────────
# checkpoint_db: AsyncSqliteSaver 持久化路径(会话内记忆 + 工作流状态)
# profile_db:   ProfileStore 持久化路径(跨会话用户事实)
# user_id:      用户标识(单机工具默认 default;多用户时从登录态注入)
# enable_fact_extraction: 是否在每轮对话后异步提取用户事实写入画像
MEMORY_CONFIG = {
    "checkpoint_db": str(ROOT_DIR / "data" / "memory" / "checkpoints.sqlite"),
    "profile_db": str(ROOT_DIR / "data" / "memory" / "profiles.sqlite"),
    "user_id": os.environ.get("DRUG_AGENT_USER_ID", "default"),
    "enable_fact_extraction": True,
    "extraction_temperature": 0.1,
}
