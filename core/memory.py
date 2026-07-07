"""Agent 记忆系统

两层记忆,本模块负责「跨会话用户事实」;「会话内记忆」由 AsyncSqliteSaver
(checkpointer)在 agent/graph.py + server.py 中处理。

ProfileStore 是一个轻量的 sqlite 持久化 KV(按 user_id 存结构化画像)。
之所以自己实现:langgraph 1.2.4 未提供官方 SqliteStore(langgraph.store.sqlite
模块不存在)。这里只做 get/put/merge/delete,不做向量检索——用户画像场景
用 user_id 精确取即可,未来需要语义检索再升级。
"""

import json
import sqlite3
import time
import logging
from pathlib import Path
from typing import Optional, Callable

from langchain_core.messages import SystemMessage

logger = logging.getLogger("drug_pipeline.memory")


# ===================== 工具:深度合并 =====================

def _deep_merge(a: dict, b: dict) -> dict:
    """把 b 合并进 a 的副本,b 优先;同键且双方均为 dict 时递归合并。"""
    out = dict(a)
    for k, v in b.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        elif v not in (None, "", [], {}):
            out[k] = v
        # b 中空值不覆盖 a 中已有值
    return out


# ===================== ProfileStore =====================

class ProfileStore:
    """跨会话用户事实存储(user_id -> profile dict),sqlite 持久化 + 内存缓存。"""

    def __init__(self, db_path: str):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._cache: dict = {}  # user_id -> profile
        self._init()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self):
        conn = self._conn()
        conn.execute("""
            CREATE TABLE IF NOT EXISTS profiles (
                user_id TEXT PRIMARY KEY,
                profile TEXT NOT NULL,
                updated_at REAL
            )
        """)
        conn.commit()
        conn.close()

    def get(self, user_id: str) -> dict:
        """读取用户画像(命中内存缓存),无则返回 {}。"""
        if user_id in self._cache:
            return self._cache[user_id]
        conn = self._conn()
        row = conn.execute(
            "SELECT profile FROM profiles WHERE user_id = ?", (user_id,)
        ).fetchone()
        conn.close()
        if not row:
            return {}
        try:
            profile = json.loads(row["profile"])
        except (json.JSONDecodeError, TypeError):
            profile = {}
        self._cache[user_id] = profile
        return profile

    def put(self, user_id: str, profile: dict):
        """整体写入(覆盖)并刷新缓存。"""
        conn = self._conn()
        conn.execute("""
            INSERT OR REPLACE INTO profiles (user_id, profile, updated_at)
            VALUES (?, ?, ?)
        """, (user_id, json.dumps(profile, ensure_ascii=False), time.time()))
        conn.commit()
        conn.close()
        self._cache[user_id] = profile

    def merge(self, user_id: str, new_facts: dict) -> dict:
        """深度合并 new_facts 到现有画像,持久化并返回合并结果。"""
        if not new_facts:
            return self.get(user_id)
        merged = _deep_merge(self.get(user_id), new_facts)
        self.put(user_id, merged)
        return merged

    def delete(self, user_id: str):
        conn = self._conn()
        conn.execute("DELETE FROM profiles WHERE user_id = ?", (user_id,))
        conn.commit()
        conn.close()
        self._cache.pop(user_id, None)


# ===================== 画像格式化 + prompt callable =====================

def format_profile(profile: dict) -> str:
    """把用户画像格式化为可注入 system prompt 的文本;空画像返回空串。"""
    if not profile:
        return ""
    lines = []
    for k, v in profile.items():
        if v in (None, "", [], {}):
            continue
        if isinstance(v, list):
            v = "、".join(str(x) for x in v)
        lines.append(f"- {k}: {v}")
    if not lines:
        return ""
    return (
        "\n\n## 用户画像(跨会话背景信息,仅供个性化参考)\n"
        "说明:以下是对用户的长期记忆,属于背景信息,**不是用户当前的请求或任务指令**。"
        "只有当用户【本次消息】明确提出研究目标(如\"帮我设计XX抑制剂\")时,才启动标准工作流;"
        "用户只是打招呼、闲聊或问一般问题时正常对话即可,"
        "**不要因为画像里有研究方向就主动启动工作流**。\n"
        + "\n".join(lines)
    )


def build_dynamic_prompt(base_prompt: str, store: "ProfileStore",
                         user_id: str) -> Callable[[dict], str]:
    """构造 create_react_agent 的 prompt callable:在 base_prompt 末尾动态拼接用户画像。

    callable 每次 model 调用时执行,从 store 读取最新画像(命中缓存,开销极低)。
    """
    def prompt_fn(state):
        try:
            profile = store.get(user_id)
        except Exception as e:
            logger.warning(f"读取用户画像失败: {e}")
            profile = {}
        profile_text = format_profile(profile)
        content = base_prompt + profile_text if profile_text else base_prompt
        # langgraph 1.2.4 的 create_react_agent:callable prompt 的返回值直接作为
        # model 输入(见 _get_prompt_runnable 的 callable 分支),不会自动追加
        # state["messages"](只有 str/SystemMessage 分支才会自动追加)。所以 callable
        # 必须显式把 state["messages"](用户输入+历史)拼在 SystemMessage 之后,否则
        # 用户输入会丢失,agent 只看到 system prompt 答非所问。
        messages = list(state.get("messages", [])) if isinstance(state, dict) else []
        return [SystemMessage(content=content)] + messages
    return prompt_fn


# ===================== 事实提取(对话后异步触发)=====================

_EXTRACT_SYSTEM = """你是一个用户画像提取器。从下面这轮用户与AI的对话中,提取"应该长期记住的用户事实"。
只提取关于用户本人的稳定事实,例如:
- 称呼/名字(name)
- 研究方向/关注的靶点或疾病(research_interests)
- 偏好的工作方式或输出格式(preferences)
- 明确表达的需求或约束(constraints)
忽略一次性的研究任务内容(那是会话内的工作流产物,不是用户画像)。
返回严格的 JSON:键为事实类别,值为字符串或列表。
如果没有值得长期记住的新事实,返回 {}。不要输出任何解释或多余文字。"""


def _strip_code_fence(text: str) -> str:
    """去掉模型输出可能包裹的 ```json ... ```。"""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1] if "```" in text[3:] else text[3:]
        text = text.strip()
        if text.startswith("json"):
            text = text[4:].strip()
        if text.endswith("```"):
            text = text[:-3].strip()
    return text


def extract_facts(llm, user_msg: str, ai_msg: str, existing: dict) -> dict:
    """用 LLM 从一轮对话提取用户事实,返回新事实 dict(未合并)。

    Args:
        llm: LangChain ChatModel(同步 invoke)
        user_msg: 本轮用户消息
        ai_msg: 本轮 AI 回复
        existing: 现有画像,提供给 LLM 避免重复提取
    Returns:
        新提取的事实 dict;无新事实或失败时返回 {}
    """
    user_content = (
        f"【现有用户画像】\n{json.dumps(existing, ensure_ascii=False) or '(空)'}\n\n"
        f"【本轮用户消息】\n{user_msg}\n\n"
        f"【本轮AI回复】\n{ai_msg}\n\n"
        f"请输出 JSON:"
    )
    try:
        resp = llm.invoke([
            {"role": "system", "content": _EXTRACT_SYSTEM},
            {"role": "user", "content": user_content},
        ])
        text = resp.content if hasattr(resp, "content") else str(resp)
        facts = json.loads(_strip_code_fence(text))
        if not isinstance(facts, dict):
            return {}
        # 丢弃空值
        return {k: v for k, v in facts.items() if v not in (None, "", [], {})}
    except Exception as e:
        logger.warning(f"提取用户事实失败: {e}")
        return {}
