"""LangGraph Agent 图定义"""

from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver
from langchain_openai import ChatOpenAI

from agent.prompts import SYSTEM_PROMPT
from agent.tools import ALL_TOOLS
from config import LLM_CONFIG


def get_llm():
    """获取 DeepSeek LLM 实例"""
    return ChatOpenAI(
        model=LLM_CONFIG["model"],
        api_key=LLM_CONFIG["api_key"],
        base_url=LLM_CONFIG["base_url"],
        temperature=0.3,
        timeout=LLM_CONFIG["timeout"],
        streaming=True,
    )


def create_agent():
    """创建 LangGraph ReAct Agent"""
    llm = get_llm()
    memory = MemorySaver()
    return create_react_agent(
        model=llm,
        tools=ALL_TOOLS,
        prompt=SYSTEM_PROMPT,
        checkpointer=memory,
        # 增加递归限制以允许更多工具调用
    )
