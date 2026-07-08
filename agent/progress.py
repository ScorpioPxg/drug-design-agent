"""进化优化工具的进度推送注册表。

工具(agent/tools.py)需要把每代进展推给前端,但不能直接 import server.py
(会循环依赖:server -> agent.graph -> agent.tools)。这里用模块级注册表解耦:
server.py 在每次会话开始时注册推送函数(_notify_tools),工具内按 session_id
取出并调用,消息经现有 WebSocket 通道 /ws/tools/{session_id} 推给前端。
"""
import logging
from typing import Any, Awaitable, Callable, Dict

logger = logging.getLogger("drug_pipeline")

# session_id -> async 推送函数 (session_id, data) -> None
_pushers: Dict[str, Callable[[str, Dict[str, Any]], Awaitable[None]]] = {}


def register_pusher(session_id: str, fn: Callable[[str, Dict[str, Any]], Awaitable[None]]) -> None:
    """注册某会话的进度推送函数(由 server.py 在会话开始时调用)"""
    _pushers[session_id] = fn


def unregister_pusher(session_id: str) -> None:
    """注销推送函数(由 server.py 在会话结束时调用)"""
    _pushers.pop(session_id, None)


async def push_progress(session_id: str, data: Dict[str, Any]) -> None:
    """工具内调用:把一条进度消息推给该会话的前端订阅者。

    若该 session 未注册推送函数(如直接在脚本里调工具),静默跳过,不影响工具主流程。
    """
    fn = _pushers.get(session_id)
    if fn is None:
        return
    try:
        await fn(session_id, data)
    except Exception as e:
        logger.warning(f"[progress] 推送失败 (session={session_id}): {e}")
