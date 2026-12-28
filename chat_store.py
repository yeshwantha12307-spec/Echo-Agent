"""Persistent SQLite Chat History Store for EchoDriver (`data/echo_chats.db`).

Ensures refreshing the phone browser NEVER wipes chat history.
Stores sessions and messages with:
  session_id, title, timestamp, role, text, tool_used, action, action_status.
"""

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import threading
import uuid

DB_PATH: Path = Path(__file__).resolve().parent / "data" / "echo_chats.db"
_LOCK = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create sessions & messages tables if they do not exist."""
    with _LOCK:
        with _connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    tool_used TEXT,
                    action TEXT,
                    action_status TEXT,
                    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
                )
                """
            )
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.commit()


def create_session(title: str = "New Chat") -> dict:
    """Create and persist a new chat session."""
    init_db()
    session_id = uuid.uuid4().hex[:12]
    now = _now_iso()
    clean_title = (title or "New Chat").strip()[:80]
    with _LOCK:
        with _connect() as conn:
            conn.execute(
                "INSERT INTO sessions (session_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (session_id, clean_title, now, now),
            )
            conn.commit()
    return {
        "session_id": session_id,
        "title": clean_title,
        "created_at": now,
        "updated_at": now,
        "messages": [],
    }


def ensure_session(session_id: str | None = None) -> str:
    """Return a valid session_id, using latest session or creating one if needed."""
    init_db()
    with _LOCK:
        with _connect() as conn:
            if session_id:
                row = conn.execute(
                    "SELECT session_id FROM sessions WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                if row:
                    return row["session_id"]

            latest = conn.execute(
                "SELECT session_id FROM sessions ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            if latest:
                return latest["session_id"]

    return create_session("Echo Chat")["session_id"]


def list_sessions(limit: int = 50) -> list[dict]:
    """List saved chat sessions ordered by most recently updated."""
    init_db()
    with _LOCK:
        with _connect() as conn:
            rows = conn.execute(
                """
                SELECT s.session_id, s.title, s.created_at, s.updated_at,
                       COUNT(m.id) AS message_count
                FROM sessions s
                LEFT JOIN messages m ON m.session_id = s.session_id
                GROUP BY s.session_id
                ORDER BY s.updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    return [dict(r) for r in rows]


def get_session(session_id: str) -> dict | None:
    """Fetch a single session with all its ordered messages."""
    init_db()
    with _LOCK:
        with _connect() as conn:
            sess = conn.execute(
                "SELECT session_id, title, created_at, updated_at FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if not sess:
                return None
            msgs = conn.execute(
                """
                SELECT id, session_id, timestamp, role, text, tool_used, action, action_status
                FROM messages
                WHERE session_id = ?
                ORDER BY id ASC
                """,
                (session_id,),
            ).fetchall()
    result = dict(sess)
    result["messages"] = [dict(m) for m in msgs]
    return result


def delete_session(session_id: str) -> bool:
    """Delete a chat session and all its messages."""
    init_db()
    with _LOCK:
        with _connect() as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            cur = conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            conn.commit()
            return cur.rowcount > 0


def append_message(
    session_id: str,
    role: str,
    text: str,
    tool_used: str | None = None,
    action: str | None = None,
    action_status: str | None = None,
) -> dict:
    """Persist a single user or Echo message and auto-title untitled sessions."""
    sid = ensure_session(session_id)
    now = _now_iso()
    clean_text = (text or "").strip()

    with _LOCK:
        with _connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO messages (session_id, timestamp, role, text, tool_used, action, action_status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, now, role, clean_text, tool_used, action, action_status),
            )
            # Auto-title new session from first user message
            if role == "user" and clean_text:
                sess = conn.execute(
                    "SELECT title FROM sessions WHERE session_id = ?",
                    (sid,),
                ).fetchone()
                if sess and sess["title"] in ("New Chat", "Echo Chat"):
                    new_title = clean_text[:48] + ("…" if len(clean_text) > 48 else "")
                    conn.execute(
                        "UPDATE sessions SET title = ?, updated_at = ? WHERE session_id = ?",
                        (new_title, now, sid),
                    )
                else:
                    conn.execute(
                        "UPDATE sessions SET updated_at = ? WHERE session_id = ?",
                        (now, sid),
                    )
            else:
                conn.execute(
                    "UPDATE sessions SET updated_at = ? WHERE session_id = ?",
                    (now, sid),
                )
            conn.commit()
            msg_id = cur.lastrowid

    return {
        "id": msg_id,
        "session_id": sid,
        "timestamp": now,
        "role": role,
        "text": clean_text,
        "tool_used": tool_used,
        "action": action,
        "action_status": action_status,
    }


init_db()
