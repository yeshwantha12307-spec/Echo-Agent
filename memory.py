"""Lightweight persistent JSON memory for EchoDriver.

Stores user preferences, ongoing project facts, and corrections across server
restarts inside `data/echo_memory.json`.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import threading

MEMORY_PATH: Path = Path(__file__).resolve().parent / "data" / "echo_memory.json"
_LOCK = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_store() -> dict:
    if not MEMORY_PATH.exists():
        return {"facts": [], "corrections": []}
    try:
        data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"facts": [], "corrections": []}
        data.setdefault("facts", [])
        data.setdefault("corrections", [])
        return data
    except Exception:
        return {"facts": [], "corrections": []}


def _save_store(data: dict) -> None:
    MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = MEMORY_PATH.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(MEMORY_PATH)


def remember_fact(key: str, value: str, category: str = "preference") -> str:
    """Save or update a persistent fact about the user, preferences, or ongoing projects.

    Args:
        key: Short identifier for the fact (e.g., 'preferred_editor', 'active_project').
        value: The fact value to remember.
        category: Category label such as 'preference', 'project', 'workflow', or 'contact'.
    """
    k = (key or "").strip()
    v = (value or "").strip()
    cat = (category or "preference").strip().lower()
    if not k or not v:
        return "ERROR: Both 'key' and 'value' are required to remember a fact."

    with _LOCK:
        store = _load_store()
        facts = store["facts"]
        now = _now_iso()

        for entry in facts:
            if str(entry.get("key", "")).lower() == k.lower():
                entry["value"] = v
                entry["category"] = cat
                entry["updated_at"] = now
                _save_store(store)
                return f"Updated memory fact '{k}' ({cat}) = '{v}'."

        facts.append(
            {
                "key": k,
                "value": v,
                "category": cat,
                "updated_at": now,
            }
        )
        _save_store(store)
        return f"Saved memory fact '{k}' ({cat}) = '{v}'."


def recall_facts(query: str = "") -> str:
    """Search and recall saved facts and logged corrections from Echo's persistent memory.

    Args:
        query: Optional keyword to filter facts/corrections (leave empty to show all).
    """
    q = (query or "").strip().lower()
    with _LOCK:
        store = _load_store()

    matched_facts = [
        f
        for f in store["facts"]
        if not q
        or q in str(f.get("key", "")).lower()
        or q in str(f.get("value", "")).lower()
        or q in str(f.get("category", "")).lower()
    ]
    matched_corrections = [
        c
        for c in store["corrections"]
        if not q
        or q in str(c.get("mistake", "")).lower()
        or q in str(c.get("correction", "")).lower()
    ]

    if not matched_facts and not matched_corrections:
        return "No matching memory facts or corrections found."

    lines: list[str] = []
    if matched_facts:
        lines.append("Facts:")
        for f in matched_facts:
            lines.append(f"- [{f.get('category', 'general')}] {f.get('key')}: {f.get('value')}")
    if matched_corrections:
        lines.append("Corrections:")
        for c in matched_corrections:
            lines.append(f"- Avoid: {c.get('mistake')} -> Do instead: {c.get('correction')}")
    return "\n".join(lines)


def log_correction(mistake: str, correction: str) -> str:
    """Log a user correction so Echo avoids repeating the same mistake in future turns.

    Args:
        mistake: What Echo misunderstood or did wrong.
        correction: The exact behavior or preference the user wants instead.
    """
    m = (mistake or "").strip()
    c = (correction or "").strip()
    if not m or not c:
        return "ERROR: Both 'mistake' and 'correction' are required."

    with _LOCK:
        store = _load_store()
        store["corrections"].append(
            {
                "mistake": m,
                "correction": c,
                "logged_at": _now_iso(),
            }
        )
        _save_store(store)
    return f"Logged correction: avoid '{m}', do '{c}' instead."


def format_memory_for_prompt(max_facts: int = 20, max_corrections: int = 10) -> str:
    """Format recent memory facts and corrections cleanly for system prompt injection."""
    with _LOCK:
        store = _load_store()

    facts = store.get("facts", [])[-max_facts:]
    corrections = store.get("corrections", [])[-max_corrections:]

    if not facts and not corrections:
        return "(No saved memory facts yet.)"

    lines: list[str] = []
    for f in facts:
        lines.append(f"- [{f.get('category', 'general')}] {f.get('key')}: {f.get('value')}")
    for c in corrections:
        lines.append(f"- [correction] Avoid: {c.get('mistake')} -> Do instead: {c.get('correction')}")
    return "\n".join(lines)


MEMORY_TOOLS = [
    remember_fact,
    recall_facts,
    log_correction,
]
