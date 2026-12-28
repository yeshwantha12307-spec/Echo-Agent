"""JARVIS Short-Term + SQLite Long-Term Memory (`jarvis_memory.py`).

Stores:
- `conversations(id, role, content, intent, ts)` — rolling context window (default last 10 turns)
- `facts(id, key, value, updated_at)` — persistent user preferences and notes

All stored text is passed through `config.mask_secrets()` so API keys or Bearer
tokens are never persisted on disk.
"""

from __future__ import annotations

from contextlib import contextmanager
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from config import BASE_DIR, mask_secrets

DEFAULT_DB_PATH = BASE_DIR / "data" / "jarvis_memory.db"


class JarvisMemory:
    """Thread-safe SQLite memory store for EchoDrive JARVIS."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    intent TEXT DEFAULT '',
                    ts REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS facts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    key TEXT NOT NULL UNIQUE,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def add_turn(self, role: str, content: str, intent: str = "") -> None:
        safe_role = str(role or "user").strip().lower()
        safe_content = mask_secrets(str(content or "").strip())
        safe_intent = mask_secrets(str(intent or "").strip())
        if not safe_content:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO conversations (role, content, intent, ts) VALUES (?, ?, ?, ?)",
                (safe_role, safe_content, safe_intent, time.time()),
            )
            conn.commit()

    def get_recent_context(self, limit: int = 10) -> list[dict[str, Any]]:
        lim = max(1, min(50, int(limit)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, role, content, intent, ts FROM conversations ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def format_context_block(self, limit: int = 10) -> str:
        turns = self.get_recent_context(limit=limit)
        if not turns:
            return ""
        lines = [f"{t['role'].capitalize()}: {t['content']}" for t in turns]
        return "Recent conversation context:\n" + "\n".join(lines)

    def remember(self, key: str, value: str) -> dict[str, Any]:
        clean_key = mask_secrets(str(key or "").strip().lower())
        clean_val = mask_secrets(str(value or "").strip())
        if not clean_key or not clean_val:
            return {"ok": False, "error": "Both key and value are required."}
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO facts (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (clean_key, clean_val, now),
            )
            conn.commit()
        return {"ok": True, "key": clean_key, "value": clean_val}

    def recall(self, query: str) -> list[dict[str, Any]]:
        q = (query or "").strip().lower()
        with self._lock, self._connect() as conn:
            if not q:
                rows = conn.execute(
                    "SELECT id, key, value, updated_at FROM facts ORDER BY updated_at DESC LIMIT 20"
                ).fetchall()
            else:
                like = f"%{q}%"
                rows = conn.execute(
                    "SELECT id, key, value, updated_at FROM facts WHERE lower(key) LIKE ? OR lower(value) LIKE ? ORDER BY updated_at DESC LIMIT 10",
                    (like, like),
                ).fetchall()
        return [dict(r) for r in rows]

    def list_facts(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, key, value, updated_at FROM facts ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(100, int(limit))),),
            ).fetchall()
        return [dict(r) for r in rows]

    def clear_session(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM conversations")
            conn.commit()
            return {"ok": True, "cleared_turns": cur.rowcount}


_default_memory: JarvisMemory | None = None


def get_memory() -> JarvisMemory:
    global _default_memory
    if _default_memory is None:
        _default_memory = JarvisMemory()
    return _default_memory
