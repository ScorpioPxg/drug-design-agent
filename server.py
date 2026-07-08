"""FastAPI 服务入口"""
import os
import sys
import json
import uuid
import asyncio
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

logger = logging.getLogger("drug_pipeline.server")
logger.setLevel(logging.DEBUG)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter('[%(asctime)s] %(name)s %(levelname)s: %(message)s', datefmt='%H:%M:%S'))
    logger.addHandler(handler)
from fastapi.middleware.cors import CORSMiddleware

# 项目根目录
ROOT_DIR = Path(__file__).parent
sys.path.insert(0, str(ROOT_DIR))

# 加载配置（统一在 config.py 中管理）
from config import SERVER_HOST, SERVER_PORT


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    if not os.environ.get("DEEPSEEK_API_KEY"):
        print("警告: DEEPSEEK_API_KEY 环境变量未设置")
    app.state.sessions = {}
    app.state.tool_subscribers = {}
    app.state.cancel_events = {}  # 终止信号: session_id → asyncio.Event
    app.state.bg_tasks = set()    # 后台任务引用持有(记忆提取等),防 GC
    os.makedirs(ROOT_DIR / "data" / "projects", exist_ok=True)
    os.makedirs(ROOT_DIR / "data" / "db", exist_ok=True)

    # ===== 记忆系统初始化 =====
    from config import MEMORY_CONFIG
    from core.memory import ProfileStore
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    os.makedirs(Path(MEMORY_CONFIG["checkpoint_db"]).parent, exist_ok=True)
    app.state.profile_store = ProfileStore(MEMORY_CONFIG["profile_db"])
    app.state.user_id = MEMORY_CONFIG["user_id"]
    app.state.enable_fact_extraction = MEMORY_CONFIG["enable_fact_extraction"]
    app.state.agent_cache = {}  # (backend, quantization) -> agent 单例

    # AsyncSqliteSaver 单例:生命周期绑定到 lifespan,退出自动关闭
    async with AsyncSqliteSaver.from_conn_string(MEMORY_CONFIG["checkpoint_db"]) as saver:
        await saver.setup()
        app.state.checkpointer = saver
        yield


app = FastAPI(title="Drug Design Agent", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# ========== Session 管理 ==========

class Session:
    def __init__(self, session_id: str, target: str = ""):
        self.id = session_id
        self.target = target
        self.created_at = datetime.now().isoformat()
        self.messages = []
        self.phase = "init"
        self.tool_logs = []


# ========== Agent 单例 + 记忆提取 ==========

def get_or_create_agent(backend: str, quantization: str):
    """获取或创建 agent 单例(按 backend+quantization 缓存,复用 checkpointer)。

    checkpointer 必须复用同一实例,否则 thread_id 无法恢复历史状态——
    这是会话内记忆生效的前提(旧实现每次请求新建 MemorySaver 即此问题)。
    """
    key = (backend, quantization)
    agent = app.state.agent_cache.get(key)
    if agent is None:
        from agent.graph import create_agent
        agent = create_agent(
            backend=backend, quantization=quantization,
            checkpointer=app.state.checkpointer,
            profile_store=app.state.profile_store,
            user_id=app.state.user_id,
        )
        app.state.agent_cache[key] = agent
    return agent


async def _extract_and_save_facts(backend: str, quantization: str,
                                  user_message: str, ai_reply: str):
    """异步提取本轮用户事实并合并写入 ProfileStore(fire-and-forget)。

    在每轮对话 stream 结束后由 asyncio.create_task 触发,不阻塞 SSE 响应。
    失败仅记日志,不影响主对话流程。
    """
    if not getattr(app.state, "enable_fact_extraction", False):
        return
    if not user_message or not ai_reply:
        return
    try:
        from agent.graph import get_llm
        from core.memory import extract_facts
        llm = get_llm(backend, quantization)
        existing = app.state.profile_store.get(app.state.user_id)
        # extract_facts 内部为同步 llm.invoke,放线程池避免阻塞事件循环
        facts = await asyncio.to_thread(
            extract_facts, llm, user_message, ai_reply, existing
        )
        if facts:
            app.state.profile_store.merge(app.state.user_id, facts)
            logger.info(f"[memory] 用户画像已更新: {facts}")
    except Exception as e:
        logger.warning(f"[memory] 提取用户事实失败: {e}")


# ========== API 路由 ==========

@app.get("/", response_class=HTMLResponse)
async def index():
    return (ROOT_DIR / "static" / "index.html").read_text(encoding="utf-8")


@app.post("/api/session")
async def create_session(target: str = ""):
    session_id = uuid.uuid4().hex[:12]
    session = Session(session_id, target)
    app.state.sessions[session_id] = session
    return {"session_id": session_id, "target": target}


@app.get("/api/session/{session_id}")
async def get_session(session_id: str):
    session = app.state.sessions.get(session_id)
    if not session:
        raise HTTPException(404, "Session not found")
    return {
        "session_id": session.id,
        "target": session.target,
        "phase": session.phase,
        "messages": session.messages,
        "tool_logs": session.tool_logs,
    }


def _looks_like_tool_json(text: str) -> bool:
    """检测是否像工具输出的 JSON 数据而非对话文本"""
    t = text.lower()
    # Check for characteristic keys from our tool outputs
    patterns = [
        '"score"', '"reason"', '"uniprot_id"', '"binding_site"',
        '"key_residues"', '"inhibition_type"', '"binding_mode"',
        '"key_interactions"', '"scaffold_smiles"', '"activity_type"',
        '"activity_value"', '"compounds_found"', '"sar_rules_found"',
        '"tier1_total"', '"tier2_analyzed"', '"analyses_summary"',
    ]
    return any(p in t for p in patterns)


@app.post("/api/chat/{session_id}")
async def chat(session_id: str, request: Request):
    """SSE 流式对话接口"""
    # session 找不到时自动重建(服务重启后 app.state.sessions 丢失,但 checkpointer 仍有历史)
    session = app.state.sessions.get(session_id)
    if not session:
        session = Session(session_id)
        app.state.sessions[session_id] = session

    body = await request.json()
    user_message = body.get("message", "")
    # 模型选择: "deepseek" 或 "local:4bit" / "local:8bit" / "local:fp16"
    model_val = body.get("model", "deepseek")
    if ":" in model_val:
        backend, quantization = model_val.split(":", 1)
    else:
        backend, quantization = model_val, None

    async def event_stream():
        from langchain_core.messages import HumanMessage

        agent = get_or_create_agent(backend, quantization)
        config_dict = {
            "configurable": {"thread_id": session_id},
            "recursion_limit": 50,  # 增加递归限制
        }
        input_state = {"messages": [HumanMessage(content=user_message)]}

        # 注册进度推送通道(供 evolutionary_optimize 工具推送每代进展到前端 WebSocket)
        from agent.progress import register_pusher, unregister_pusher
        register_pusher(session_id, _notify_tools)

        ai_reply_parts = []  # 累积本轮 AI 文本,供记忆提取

        # 调试:打印即将注入 system prompt 的用户画像
        _profile = app.state.profile_store.get(app.state.user_id)
        if _profile:
            logger.info(f"[memory] 注入用户画像到 system prompt: {_profile}")

        # 创建该会话的终止信号
        cancel_evt = asyncio.Event()
        app.state.cancel_events[session_id] = cancel_evt

        # 总超时保护（1小时）
        TOTAL_TIMEOUT = 3600
        _start_time = datetime.now()

        def _check_timeout():
            return (datetime.now() - _start_time).total_seconds() > TOTAL_TIMEOUT

        try:
            _tool_depth = 0

            async for event in agent.astream_events(input_state, config=config_dict, version="v2"):
                # 总超时检查
                if _check_timeout():
                    logger.warning(f"[timeout] Agent 总执行时间超过 1 小时，强制终止")
                    for log in session.tool_logs:
                        if log["status"] == "running":
                            log["status"] = "done"
                            log["result_summary"] = "[总超时]"
                    yield f"event: error\ndata: {json.dumps({'error': f'执行超时({TOTAL_TIMEOUT}秒)，请重试或减少论文数量'}, ensure_ascii=False)}\n\n"
                    break

                # 终止信号检查
                if cancel_evt.is_set():
                    for log in session.tool_logs:
                        if log["status"] == "running":
                            log["status"] = "done"
                            log["result_summary"] = "[已终止]"
                    yield f"event: error\ndata: {json.dumps({'error': '任务已被用户终止'}, ensure_ascii=False)}\n\n"
                    break

                kind = event.get("event", "")

                if kind == "on_tool_start":
                    tool_name = event.get("name", "unknown")
                    tool_input = event.get("data", {}).get("input", {})
                    run_id = event.get("run_id", "")

                    # 关闭已运行超过 10 分钟的旧工具（防止 on_tool_end 丢失导致永远 running）
                    for log in session.tool_logs:
                        if log["status"] == "running":
                            try:
                                start = datetime.fromisoformat(log["start_time"])
                                if (datetime.now() - start).total_seconds() > 1800:  # 单工具30分钟超时
                                    logger.warning(f"[stale] 关闭超时工具: {log['tool']} (运行{(datetime.now() - start).total_seconds():.0f}秒)")
                                    log["status"] = "done"
                                    log["result_summary"] = "[超时自动关闭]"
                                    log["end_time"] = datetime.now().isoformat()
                                    yield f"event: tool_end\ndata: {json.dumps(log, ensure_ascii=False)}\n\n"
                            except:
                                pass

                    # 检测重复的 screen_and_analyze 调用（如果已有 running 的，跳过新的）
                    if tool_name == "screen_and_analyze":
                        already_running = any(
                            log["tool"] == "screen_and_analyze" and log["status"] == "running"
                            for log in session.tool_logs
                        )
                        if already_running:
                            logger.warning(f"[skip] screen_and_analyze 已在运行，跳过重复调用")
                            # 立即返回一个假的 tool_end，让 Agent 不会卡住
                            fake_log = {
                                "tool": tool_name,
                                "args": {k: str(v)[:200] for k, v in tool_input.items()},
                                "status": "done",
                                "result_summary": "[跳过：已有相同任务在运行]",
                                "start_time": datetime.now().isoformat(),
                                "end_time": datetime.now().isoformat(),
                                "run_id": run_id,
                            }
                            session.tool_logs.append(fake_log)
                            yield f"event: tool_start\ndata: {json.dumps(fake_log, ensure_ascii=False)}\n\n"
                            yield f"event: tool_end\ndata: {json.dumps(fake_log, ensure_ascii=False)}\n\n"
                            continue

                    logger.info(f"[tool_start] {tool_name} run_id={run_id[:8]} ({json.dumps(tool_input, ensure_ascii=False)[:200]})")
                    tool_log = {
                        "tool": tool_name,
                        "args": {k: str(v)[:200] for k, v in tool_input.items()},
                        "status": "running",
                        "start_time": datetime.now().isoformat(),
                        "run_id": run_id,
                    }
                    session.tool_logs.append(tool_log)
                    yield f"event: tool_start\ndata: {json.dumps(tool_log, ensure_ascii=False)}\n\n"
                    await _notify_tools(session_id, {"type": "tool_start", "data": tool_log})

                elif kind == "on_tool_end":
                    tool_name = event.get("name", "unknown")
                    run_id = event.get("run_id", "")
                    output = event.get("data", {}).get("output", "")
                    if hasattr(output, 'content'):
                        output = output.content
                    output = str(output) if output else ""
                    logger.info(f"[tool_end] {tool_name} run_id={run_id[:8]} 输出长度: {len(output)}")

                    # 用 run_id 精确匹配
                    closed = False
                    if run_id:
                        for log in reversed(session.tool_logs):
                            if log.get("run_id") == run_id and log["status"] == "running":
                                log["status"] = "done"
                                log["result_summary"] = output
                                log["end_time"] = datetime.now().isoformat()
                                yield f"event: tool_end\ndata: {json.dumps(log, ensure_ascii=False)}\n\n"
                                await _notify_tools(session_id, {"type": "tool_end", "data": log})
                                closed = True
                                break

                    # Fallback: 用名称匹配最近一个同名 running 工具
                    if not closed:
                        for log in reversed(session.tool_logs):
                            if log["tool"] == tool_name and log["status"] == "running":
                                log["status"] = "done"
                                log["result_summary"] = output
                                log["end_time"] = datetime.now().isoformat()
                                yield f"event: tool_end\ndata: {json.dumps(log, ensure_ascii=False)}\n\n"
                                await _notify_tools(session_id, {"type": "tool_end", "data": log})
                                closed = True
                                break

                    # 最后 fallback: 关闭最近一个 running 的工具
                    if not closed:
                        for log in reversed(session.tool_logs):
                            if log["status"] == "running":
                                log["status"] = "done"
                                log["result_summary"] = output
                                log["end_time"] = datetime.now().isoformat()
                                yield f"event: tool_end\ndata: {json.dumps(log, ensure_ascii=False)}\n\n"
                                await _notify_tools(session_id, {"type": "tool_end", "data": log})
                                break

                    # 超时检查：关闭运行超过 5 分钟的工具
                    for log in session.tool_logs:
                        if log["status"] == "running":
                            try:
                                start = datetime.fromisoformat(log["start_time"])
                                if (datetime.now() - start).total_seconds() > 1800:
                                    logger.warning(f"[timeout] 工具 {log['tool']} 运行超过30分钟，强制关闭")
                                    log["status"] = "done"
                                    log["result_summary"] = "[超时]"
                                    log["end_time"] = datetime.now().isoformat()
                                    yield f"event: tool_end\ndata: {json.dumps(log, ensure_ascii=False)}\n\n"
                                    await _notify_tools(session_id, {"type": "tool_end", "data": log})
                            except:
                                pass

                elif kind == "on_custom_event":
                    # 工具内 dispatch_custom_event(如 evolutionary_optimize 每代进展)转发给前端
                    ev_name = event.get("name", "")
                    ev_data = event.get("data", {})
                    if ev_name:
                        yield f"event: {ev_name}\ndata: {json.dumps(ev_data, ensure_ascii=False)}\n\n"

                elif kind == "on_chat_model_stream":
                    # 双重检查：depth 计数器 + session 实际状态
                    if _tool_depth > 0:
                        continue
                    running = any(log["status"] == "running" for log in session.tool_logs)
                    if running:
                        continue
                    chunk = event.get("data", {}).get("chunk")
                    if not chunk:
                        continue
                    if hasattr(chunk, "tool_calls") and chunk.tool_calls:
                        continue
                    content = getattr(chunk, "content", "")
                    if not content or not isinstance(content, str) or not content.strip():
                        continue
                    c = content.strip()
                    if _looks_like_tool_json(c):
                        continue
                    ai_reply_parts.append(content)
                    yield f"event: message\ndata: {json.dumps({'type': 'text', 'content': content}, ensure_ascii=False)}\n\n"

            # 对话结束:异步提取用户事实写入画像(跨会话记忆)
            ai_reply = "".join(ai_reply_parts)
            if ai_reply:
                task = asyncio.create_task(_extract_and_save_facts(
                    backend, quantization, user_message, ai_reply
                ))
                app.state.bg_tasks.add(task)
                task.add_done_callback(app.state.bg_tasks.discard)
            yield f"event: done\ndata: {json.dumps({'session_id': session_id})}\n\n"

        except Exception as e:
            yield f"event: error\ndata: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"
        finally:
            app.state.cancel_events.pop(session_id, None)
            unregister_pusher(session_id)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.post("/api/chat/{session_id}/stop")
async def stop_chat(session_id: str):
    """终止正在执行的 Agent 工作流"""
    cancel_evt = app.state.cancel_events.get(session_id)
    if cancel_evt:
        cancel_evt.set()
        return {"status": "stopped"}
    return {"status": "no_running_task"}


# ========== 模型选择与测试 ==========

@app.post("/api/models/test")
async def test_model(request: Request):
    """测试指定模型能否正常加载+推理,返回正向提示或错误"""
    body = await request.json()
    model_val = body.get("model", "deepseek")
    if ":" in model_val:
        backend, quantization = model_val.split(":", 1)
    else:
        backend, quantization = model_val, "4bit"
    return await asyncio.to_thread(_do_test_model, backend, quantization)


def _do_test_model(backend: str, quantization: str):
    """同步执行模型测试(在线程池跑,避免阻塞事件循环)"""
    import time, traceback
    try:
        from agent.graph import get_llm
        t0 = time.time()
        llm = get_llm(backend, quantization)
        resp = llm.invoke("回复OK两个字")
        elapsed = time.time() - t0
        reply = resp.content if hasattr(resp, "content") else str(resp)
        label = "DeepSeek API" if backend == "deepseek" else f"本地模型({quantization})"
        return {"success": True, "message": f"{label} 连通成功,耗时 {elapsed:.1f}s", "reply": str(reply).strip()[:80]}
    except Exception as e:
        return {"success": False, "error": str(e), "traceback": traceback.format_exc()[-800:]}


async def _notify_tools(session_id: str, data: dict):
    """通知 WebSocket 订阅者"""
    subs = app.state.tool_subscribers.get(session_id, [])
    dead = []
    for ws in subs:
        try:
            await ws.send_json(data)
        except Exception:
            dead.append(ws)
    for ws in dead:
        subs.remove(ws)


# ========== 聊天历史 API ==========

@app.get("/api/history")
async def list_history():
    """获取历史会话列表"""
    from core.history_store import list_all
    sessions = list_all()
    return [{"id": s["id"], "title": s["title"], "timestamp": s["updated_at"]} for s in sessions]


@app.get("/api/history/{session_id}")
async def get_history(session_id: str):
    """获取单个会话完整数据"""
    from core.history_store import load
    s = load(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    return {"id": s["id"], "title": s["title"], "timestamp": s["updated_at"], "sequence": s["sequence"]}


@app.post("/api/history/{session_id}")
async def save_history(session_id: str, request: Request):
    """保存会话到数据库"""
    from core.history_store import save
    body = await request.json()
    save(session_id, body.get("title", ""), body.get("sequence", []))
    return {"status": "ok"}


@app.delete("/api/history/{session_id}")
async def delete_history(session_id: str):
    """删除会话"""
    from core.history_store import delete
    delete(session_id)
    return {"status": "ok"}


# ========== 用户画像 API ==========

@app.get("/api/profile")
async def get_profile():
    """获取当前用户的跨会话画像"""
    return {
        "user_id": app.state.user_id,
        "profile": app.state.profile_store.get(app.state.user_id),
    }


@app.post("/api/profile")
async def save_profile(request: Request):
    """整体覆盖当前用户画像(前端编辑后保存)"""
    body = await request.json()
    profile = body.get("profile", {})
    if not isinstance(profile, dict):
        profile = {}
    app.state.profile_store.put(app.state.user_id, profile)
    return {"status": "ok", "profile": profile}


@app.delete("/api/profile")
async def clear_profile():
    """清空当前用户画像"""
    app.state.profile_store.put(app.state.user_id, {})
    return {"status": "ok"}


# ========== 知识图谱 API ==========

@app.get("/graph", response_class=HTMLResponse)
async def graph_page():
    """知识图谱独立页面"""
    return (ROOT_DIR / "static" / "graph.html").read_text(encoding="utf-8")


@app.get("/api/graph/summary")
async def graph_summary_api():
    """图谱统计概览"""
    from knowledge.graph_store import init_db, get_stats
    init_db()
    return {"overall": get_stats()}


@app.get("/api/graph/targets")
async def graph_targets_api():
    """获取所有靶点及化合物数量"""
    from knowledge.graph_store import init_db, get_conn
    init_db()
    conn = get_conn()
    rows = conn.execute("""
        SELECT t.id, t.name, t.protein_family,
               COUNT(DISTINCT a.compound_id) as compound_count
        FROM targets t
        LEFT JOIN activities a ON t.id = a.target_id
        GROUP BY t.id
        ORDER BY compound_count DESC
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/api/graph/search")
async def graph_search_api(q: str = ""):
    """FTS5 全文搜索论文"""
    if not q:
        return {"papers": []}
    from knowledge.graph_store import init_db
    from knowledge.queries import search_papers_fts
    init_db()
    return {"papers": search_papers_fts(q)}


@app.get("/api/graph/timeline")
async def graph_timeline_api(target: str = ""):
    """靶点研究时间线"""
    if not target:
        return {"years": []}
    from knowledge.graph_store import init_db
    from knowledge.queries import timeline
    init_db()
    return timeline(target)


@app.get("/api/graph/export")
async def graph_export_api(target: str = ""):
    """导出图谱 Cytoscape.js 格式"""
    from knowledge.graph_store import init_db
    from knowledge.queries import export_graph
    init_db()
    return export_graph(target or None)


@app.websocket("/ws/tools/{session_id}")
async def ws_tools(websocket: WebSocket, session_id: str):
    await websocket.accept()
    app.state.tool_subscribers.setdefault(session_id, []).append(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        app.state.tool_subscribers.get(session_id, []).remove(websocket)


# ========== 静态文件 ==========

static_path = ROOT_DIR / "static"
if static_path.exists():
    app.mount("/static", StaticFiles(directory=str(static_path)), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "server:app",
        host=SERVER_HOST,
        port=SERVER_PORT,
        reload=True,
    )
