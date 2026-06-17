"""聊天历史 —— 独立 SQLite 存储，与知识库分离"""

import json
import os
import time
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "history" / "history.sqlite"


def _get_conn():
    os.makedirs(DB_PATH.parent, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _init():
    conn = _get_conn()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            title TEXT,
            created_at REAL,
            updated_at REAL,
            sequence TEXT
        )
    """)
    conn.commit()
    conn.close()


def save(session_id: str, title: str, sequence: list):
    _init()
    conn = _get_conn()
    now = time.time()
    conn.execute("""
        INSERT OR REPLACE INTO sessions (id, title, created_at, updated_at, sequence)
        VALUES (?, ?, COALESCE((SELECT created_at FROM sessions WHERE id=?), ?), ?, ?)
    """, (session_id, title, session_id, now, now, json.dumps(sequence, ensure_ascii=False)))
    conn.commit()
    conn.close()


def list_all(limit: int = 50) -> list:
    _init()
    conn = _get_conn()
    rows = conn.execute(
        "SELECT id, title, created_at, updated_at FROM sessions ORDER BY updated_at DESC LIMIT ?",
        (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def load(session_id: str) -> dict:
    _init()
    conn = _get_conn()
    row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    try:
        d["sequence"] = json.loads(d.get("sequence", "[]"))
    except (json.JSONDecodeError, TypeError):
        d["sequence"] = []
    return d


def delete(session_id: str):
    _init()
    conn = _get_conn()
    conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    conn.commit()
    conn.close()
