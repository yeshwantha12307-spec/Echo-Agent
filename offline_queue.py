"""Persistent Offline Action Queue (`data/offline_queue.json`).

Stores internet-dependent requests (e.g., emails, YouTube/web lookups) while
EchoDriver is offline so nothing is lost when connectivity drops.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import uuid

QUEUE_PATH: Path = Path(__file__).resolve().parent / "data" / "offline_queue.json"
_LOCK = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_queue() -> list[dict]:
    if not QUEUE_PATH.exists():
        return []
    try:
        data = json.loads(QUEUE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_queue(items: list[dict]) -> None:
    QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = QUEUE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(QUEUE_PATH)


def enqueue_offline_task(kind: str, text: str, reason: str = "offline") -> dict:
    """Queue an internet-dependent request safely for replay once back online."""
    item = {
        "id": f"oq_{uuid.uuid4().hex[:8]}",
        "kind": (kind or "cloud_command").strip().lower(),
        "text": (text or "").strip(),
        "reason": reason,
        "queued_at": _now_iso(),
        "status": "pending",
    }
    with _LOCK:
        items = _load_queue()
        items.append(item)
        _save_queue(items)
    return item


def list_offline_queue() -> list[dict]:
    with _LOCK:
        return [item for item in _load_queue() if item.get("status") == "pending"]


def get_offline_queue_count() -> int:
    return len(list_offline_queue())


def pop_all_pending() -> list[dict]:
    with _LOCK:
        items = _load_queue()
        pending = [i for i in items if i.get("status") == "pending"]
        if pending:
            _save_queue([i for i in items if i.get("status") != "pending"])
        return pending
