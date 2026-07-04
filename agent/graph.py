"""LangGraph Agent 图定义"""

from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver
from langchain_openai import ChatOpenAI

from agent.prompts import SYSTEM_PROMPT
from agent.tools import ALL_TOOLS
from config import LLM_CONFIG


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
    )


def create_agent(backend: str = "deepseek", quantization: str = None):
    """创建 LangGraph ReAct Agent

    Args:
        backend: "deepseek" 或 "local"
        quantization: 本地模型量化档位
    """
    llm = get_llm(backend, quantization)
    memory = MemorySaver()
    return create_react_agent(
        model=llm,
        tools=ALL_TOOLS,
        prompt=SYSTEM_PROMPT,
        checkpointer=memory,
    )
