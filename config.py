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
    raise RuntimeError(
        "未找到 DEEPSEEK_API_KEY！\n"
        "请在 .env 文件中填写: DEEPSEEK_API_KEY=sk-your-key-here"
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
# 数据库路径
# ──────────────────────────────────────────────────────
DATABASE_PATH = str(ROOT_DIR / "data" / "db" / "kb.sqlite")
