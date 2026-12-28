"""Echo AGI v4.0 — Astra-Style Continuous Context & Event Bus (`agent_core.py`).

Unifies live system awareness into one compact, thread-safe snapshot injected
into Echo's system prompt on every turn:
- Active foreground window & background window count (`tools_windows`)
- WindowWatcher status & notable events (`watcher`)
- WhatsApp auto-reply monitor queue & replied hashes (`whatsapp_monitor`)
- Network mode (`online` / `offline`), Ollama availability & `offline_queue.json` count
- Recent Echo Event Bus activity (last actions, errors, mode switches)
"""

from collections import deque
from datetime import datetime, timezone
import threading

from offline_brain import is_ollama_available, is_online
from offline_queue import get_offline_queue_count
from tools_windows import get_open_windows_data
from watcher import get_watcher_status
from whatsapp_monitor import get_whatsapp_monitor_status

_LOCK = threading.Lock()
_EVENT_BUS: deque[dict] = deque(maxlen=50)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def publish_event(source: str, event_type: str, summary: str, status: str = "info") -> dict:
    """Publish a lightweight structured event to Echo's central Event Bus."""
    entry = {
        "time": _now_iso(),
        "source": (source or "system").strip(),
        "type": (event_type or "event").strip(),
        "summary": (summary or "").strip()[:200],
        "status": (status or "info").strip().lower(),
    }
    with _LOCK:
        _EVENT_BUS.append(entry)
    return entry


def get_recent_events(limit: int = 8) -> list[dict]:
    with _LOCK:
        return list(_EVENT_BUS)[-max(1, limit):]


def get_live_world_state() -> dict:
    """Return a unified real-time snapshot of Echo's desktop, network, and agent state."""
    windows = get_open_windows_data()
    active_win = next((w["title"] for w in windows if w.get("active")), "(none)")
    watcher_st = get_watcher_status()
    wa_st = get_whatsapp_monitor_status()
    online = is_online()
    ollama_ok = is_ollama_available() if not online else False
    queue_count = get_offline_queue_count()
    events = get_recent_events(limit=6)

    return {
        "timestamp": _now_iso(),
        "network_mode": "online" if online else "offline",
        "ollama_available": ollama_ok,
        "offline_queue_count": queue_count,
        "active_window": active_win,
        "window_count": len(windows),
        "watcher_enabled": bool(watcher_st.get("enabled")),
        "watcher_running": bool(watcher_st.get("running")),
        "wa_monitor_enabled": bool(wa_st.get("enabled")),
        "wa_queue_length": int(wa_st.get("queue_length") or 0),
        "wa_replied_hashes_count": int(wa_st.get("replied_hashes_count") or 0),
        "recent_events": events,
    }


def format_world_state_for_prompt() -> str:
    """Format a compact, token-efficient world-state block for system prompt injection."""
    st = get_live_world_state()
    lines = [
        f"- Network: {st['network_mode'].upper()}"
        + (f" (Ollama local ready)" if st["ollama_available"] else "")
        + (f" | Offline queue: {st['offline_queue_count']} pending" if st["offline_queue_count"] else ""),
        f"- Active window: {st['active_window']} ({st['window_count']} open windows total)",
        f"- Watcher: {'ON' if st['watcher_enabled'] else 'OFF'} | "
        f"WhatsApp Monitor: {'ON' if st['wa_monitor_enabled'] else 'OFF'} "
        f"(queue={st['wa_queue_length']}, replied={st['wa_replied_hashes_count']})",
    ]
    events = st.get("recent_events") or []
    if events:
        lines.append("- Recent events:")
        for ev in events[-4:]:
            lines.append(f"  * [{ev['source']}] {ev['summary']} ({ev['status']})")
    return "\n".join(lines)
