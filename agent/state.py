"""LangGraph Agent 状态定义"""

from typing import Annotated, List, Optional, Any
from typing_extensions import TypedDict
from langgraph.graph.message import add_messages
from langchain_core.messages import BaseMessage


class AgentState(TypedDict):
    messages: Annotated[List[BaseMessage], add_messages]
    target: str
    target_seq: str
    search_queries: List[str]
    papers: List[dict]
    high_relevance_papers: List[dict]
    extracted_knowledge: dict
    compounds: List[dict]
    sar_rules: List[dict]
    candidate_molecules: List[dict]
    scoring_results: List[dict]
    iteration: int
    report: str
    phase: str
