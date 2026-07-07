"""LangGraph Agent 图定义"""

import time
from pathlib import Path
from langgraph.prebuilt import create_react_agent
from langchain_openai import ChatOpenAI
from langchain_core.callbacks import BaseCallbackHandler

from agent.prompts import SYSTEM_PROMPT
from agent.tools import ALL_TOOLS
from config import LLM_CONFIG

# 调试:把每次 LLM 调用的完整 messages 写入 tmp/llm_prompt_log.txt
PROMPT_LOG = Path(__file__).parent.parent / "tmp" / "llm_prompt_log.txt"


class PromptLogger(BaseCallbackHandler):
    """记录每次 LLM 调用的完整 messages(即发给大模型的具体 prompt)"""

    def on_chat_model_start(self, serialized, messages, **kwargs):
        try:
            msgs = messages[0] if messages else []
            lines = [f"========== LLM 调用 {time.strftime('%H:%M:%S')} · 共 {len(msgs)} 条消息 =========="]
            for m in msgs:
                role = type(m).__name__.replace("Message", "") or "Message"
                content = getattr(m, "content", str(m))
                lines.append(f"\n--- [{role}] ---\n{content}")
            PROMPT_LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(PROMPT_LOG, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except Exception as e:
            import logging
            logging.getLogger("drug_pipeline").warning(f"PromptLogger 写入失败: {e}")


def get_llm(backend: str = "deepseek", quantization: str = None):
    """获取 LLM 实例

    Args:
        backend: "deepseek"(API)或 "local"(本地 Qwen DPO 模型)
        quantization: 本地模型量化档位 "4bit"/"8bit"/"fp16",仅 local 生效
    """
    if backend == "local":
        from core.local_llm import get_local_chat_model
        return get_local_chat_model(quantization=quantization)

    # DeepSeek API(默认)
    return ChatOpenAI(
        model=LLM_CONFIG["model"],
        api_key=LLM_CONFIG["api_key"],
        base_url=LLM_CONFIG["base_url"],
        temperature=0.3,
        timeout=LLM_CONFIG["timeout"],
        streaming=True,
        callbacks=[PromptLogger()],
    )


def create_agent(backend: str = "deepseek", quantization: str = None,
                 checkpointer=None, profile_store=None, user_id: str = "default"):
    """创建 LangGraph ReAct Agent

    记忆由外部注入的单例承载(由 server.py 在 lifespan 中初始化并复用):
    - checkpointer: AsyncSqliteSaver 单例,负责会话内记忆(messages + AgentState 全字段),
      按 thread_id=session_id 自动跨轮/跨重启恢复。
    - profile_store: ProfileStore 单例,负责跨会话用户事实;通过动态 prompt 注入。

    Args:
        backend: "deepseek" 或 "local"
        quantization: 本地模型量化档位
        checkpointer: 持久化 checkpointer 单例(必须复用,否则 thread_id 失效)
        profile_store: ProfileStore 单例,用于动态注入用户画像
        user_id: 用户标识,ProfileStore 命名空间
    """
    llm = get_llm(backend, quantization)

    # 动态 prompt:在 SYSTEM_PROMPT 末尾拼接用户画像(跨会话记忆注入)
    prompt = SYSTEM_PROMPT
    if profile_store is not None:
        from core.memory import build_dynamic_prompt
        prompt = build_dynamic_prompt(SYSTEM_PROMPT, profile_store, user_id)

    return create_react_agent(
        model=llm,
        tools=ALL_TOOLS,
        prompt=prompt,
        checkpointer=checkpointer,
    )
