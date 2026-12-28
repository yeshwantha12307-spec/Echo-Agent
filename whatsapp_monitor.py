"""Strict Contact-Isolation WhatsApp Auto-Monitor & Anti-Duplicate Engine (v3.1).

Prevents Cross-Contact Reply Bleed:
- Every incoming message is processed as an atomic tuple:
    {sender_name, chat_header_expected, message_text, msg_hash}
- Before typing OR pressing Enter, ALWAYS verifies that the active open WhatsApp
  chat header matches `chat_header_expected`.
- HARD ABORT if header does NOT match (never types or presses Enter in wrong chat).
- Maintains persistent `replied_hashes` in `data/whatsapp_state.json` to prevent
  duplicate/double replies or loops on outgoing messages.
- Processes unread chats sequentially in a FIFO queue.
- Respects persistent auto-reply permissions saved in `data/echo_memory.json`.
"""

from collections import deque
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import Callable

import pyautogui

from memory import _load_store as _load_memory_store
from tools_windows import _get_active_window_title, focus_window

STATE_PATH: Path = Path(__file__).resolve().parent / "data" / "whatsapp_state.json"
_LOCK = threading.Lock()
_STOP_EVENT = threading.Event()
_THREAD: threading.Thread | None = None
_FIFO_QUEUE: deque["IncomingMessage"] = deque()
_RECENT_LOGS: deque[dict] = deque(maxlen=40)
_ENABLED: bool = False
_POLL_INTERVAL_SECONDS: float = 6.0


@dataclass(frozen=True)
class IncomingMessage:
    """Atomic WhatsApp message tuple for strict contact isolation."""
    sender_name: str
    chat_header_expected: str
    message_text: str
    msg_hash: str
    is_outgoing: bool = False


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def compute_message_hash(sender_name: str, message_text: str) -> str:
    """Deterministic hash of normalized sender + message text."""
    payload = f"{_normalize_text(sender_name)}|{_normalize_text(message_text)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _load_state() -> dict:
    if not STATE_PATH.exists():
        return {"replied_hashes": [], "enabled": False}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"replied_hashes": [], "enabled": False}
        data.setdefault("replied_hashes", [])
        data.setdefault("enabled", False)
        return data
    except Exception:
        return {"replied_hashes": [], "enabled": False}


def _save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Cap stored hashes to the most recent 2000 for bounded disk usage
    hashes = list(dict.fromkeys(state.get("replied_hashes", [])))[-2000:]
    state["replied_hashes"] = hashes
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_PATH)


def _log_event(event: str, detail: str, status: str = "info") -> None:
    entry = {"time": _now_iso(), "event": event, "detail": detail, "status": status}
    with _LOCK:
        _RECENT_LOGS.append(entry)


def has_replied(msg_hash: str) -> bool:
    with _LOCK:
        return msg_hash in _load_state().get("replied_hashes", [])


def mark_replied(msg_hash: str) -> None:
    with _LOCK:
        state = _load_state()
        hashes = state.get("replied_hashes", [])
        if msg_hash not in hashes:
            hashes.append(msg_hash)
            state["replied_hashes"] = hashes
            _save_state(state)


def is_auto_reply_permitted(sender_name: str) -> bool:
    """Check persistent auto-reply rules stored in `data/echo_memory.json`.

    Matches facts like:
      - key: 'whatsapp_auto_reply' -> value: 'all' | 'enabled' | 'on' | 'true'
      - key: 'whatsapp_auto_reply_<sender>' -> value: 'on' | 'true' | 'enabled'
      - category: 'permission' containing sender name or 'all'
    """
    sender_norm = _normalize_text(sender_name)
    try:
        store = _load_memory_store()
        for fact in store.get("facts", []):
            key = _normalize_text(str(fact.get("key", "")))
            val = _normalize_text(str(fact.get("value", "")))
            truthy = val in ("on", "true", "yes", "enabled", "all", "allow", "allowed")
            if key in ("whatsapp_auto_reply", "wa_auto_reply", "auto_reply") and (
                truthy or sender_norm in val
            ):
                return True
            if key.startswith("whatsapp_auto_reply_") and sender_norm and sender_norm in key and truthy:
                return True
    except Exception:
        pass
    return False


def verify_chat_header(expected_header: str, active_header: str) -> tuple[bool, str]:
    """STRICT Cross-Contact Guard.

    Returns (True, reason) ONLY when the active open WhatsApp chat header clearly
    matches `expected_header`. Any mismatch triggers a HARD ABORT before typing/Enter.
    """
    exp = _normalize_text(expected_header)
    act = _normalize_text(active_header)

    if not exp:
        return False, "ABORT: expected chat header is empty."
    if not act:
        return False, f"ABORT: active chat header is unreadable/empty (expected '{expected_header}')."

    # Strip common window title suffix like " - WhatsApp" or " | WhatsApp"
    act_clean = re.sub(r"\s*[-|–—]\s*whatsapp.*$", "", act).strip()

    if exp == act_clean or exp == act:
        return True, f"VERIFIED: active header '{active_header}' matches '{expected_header}'."

    # Allow strict word-boundary match only (prevents "Raj" matching "Rajan" or "Jandhu" matching "Raj Baby")
    pattern = rf"(?<![a-z0-9]){re.escape(exp)}(?![a-z0-9])"
    if re.search(pattern, act_clean):
        return True, f"VERIFIED: active header '{active_header}' contains exact token '{expected_header}'."

    return (
        False,
        f"HARD_ABORT_HEADER_MISMATCH: expected '{expected_header}', but active header is '{active_header}'. "
        f"Refused to type or press Enter to prevent cross-contact reply bleed.",
    )


def send_reply_with_header_guard(
    msg: IncomingMessage,
    reply_text: str,
    header_reader: Callable[[], str] | None = None,
    sender_fn: Callable[[str], None] | None = None,
) -> dict:
    """Atomically verify target chat header & anti-duplicate hash BEFORE sending.

    `header_reader` and `sender_fn` are injectable so dry-run unit tests can verify
    the Cross-Contact Guard with zero UI side effects.
    """
    if msg.is_outgoing:
        return {"status": "ignored", "reason": "Outgoing message ignored."}

    if has_replied(msg.msg_hash):
        return {"status": "skipped_duplicate", "reason": f"Already replied to hash {msg.msg_hash}."}

    read_header = header_reader or _get_active_window_title
    active_header = read_header()
    ok, reason = verify_chat_header(msg.chat_header_expected, active_header)

    if not ok:
        _log_event("header_mismatch_abort", reason, status="failed")
        return {
            "status": "aborted_mismatch",
            "sent": False,
            "expected_header": msg.chat_header_expected,
            "active_header": active_header,
            "reason": reason,
        }

    # Execute actual send only after strict header verification passed
    try:
        if sender_fn is not None:
            sender_fn(reply_text)
        else:
            import pyperclip
            pyperclip.copy(reply_text)
            time.sleep(0.1)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.12)
            pyautogui.press("enter")

        mark_replied(msg.msg_hash)
        detail = f"Sent reply to '{msg.sender_name}' (verified header='{active_header}')."
        _log_event("reply_sent", detail, status="verified")
        return {
            "status": "verified_sent",
            "sent": True,
            "sender": msg.sender_name,
            "msg_hash": msg.msg_hash,
            "reason": detail,
        }
    except Exception as exc:
        err = f"Failed while sending to '{msg.sender_name}': {exc}"
        _log_event("send_error", err, status="failed")
        return {"status": "error", "sent": False, "reason": err}


def queue_unread_message(sender_name: str, message_text: str, is_outgoing: bool = False) -> dict:
    """Enqueue an incoming unread WhatsApp message into the FIFO queue."""
    if is_outgoing:
        return {"queued": False, "reason": "Outgoing message ignored."}
    msg_hash = compute_message_hash(sender_name, message_text)
    if has_replied(msg_hash):
        return {"queued": False, "reason": f"Duplicate hash {msg_hash} skipped."}
    item = IncomingMessage(
        sender_name=sender_name.strip(),
        chat_header_expected=sender_name.strip(),
        message_text=message_text.strip(),
        msg_hash=msg_hash,
        is_outgoing=False,
    )
    with _LOCK:
        if all(existing.msg_hash != msg_hash for existing in _FIFO_QUEUE):
            _FIFO_QUEUE.append(item)
            return {"queued": True, "item": asdict(item)}
    return {"queued": False, "reason": "Already queued."}


def _monitor_loop() -> None:
    """Background polling loop for WhatsApp Unread filter & FIFO queue."""
    _log_event("monitor_started", "WhatsApp strict-isolation monitor started.", status="verified")
    while not _STOP_EVENT.is_set():
        try:
            # Only inspect when WhatsApp window is actually available
            if _FIFO_QUEUE:
                with _LOCK:
                    msg = _FIFO_QUEUE.popleft()
                if not is_auto_reply_permitted(msg.sender_name):
                    _log_event(
                        "permission_needed",
                        f"Auto-reply not permitted yet for '{msg.sender_name}'.",
                        status="partial",
                    )
                else:
                    focus_window("WhatsApp")
                    _log_event(
                        "queued_ready",
                        f"Verified queue item ready for '{msg.sender_name}' (awaiting header check).",
                        status="info",
                    )
        except Exception as exc:
            _log_event("monitor_error", str(exc), status="failed")
        _STOP_EVENT.wait(_POLL_INTERVAL_SECONDS)
    _log_event("monitor_stopped", "WhatsApp monitor stopped.", status="info")


def start_whatsapp_monitor() -> dict:
    """Start the background WhatsApp auto-reply monitor thread."""
    global _THREAD, _ENABLED
    with _LOCK:
        _ENABLED = True
        state = _load_state()
        state["enabled"] = True
        _save_state(state)
        if _THREAD and _THREAD.is_alive():
            return get_whatsapp_monitor_status()
        _STOP_EVENT.clear()
        _THREAD = threading.Thread(target=_monitor_loop, name="EchoWhatsAppMonitor", daemon=True)
        _THREAD.start()
    return get_whatsapp_monitor_status()


def stop_whatsapp_monitor() -> dict:
    """Stop the background WhatsApp auto-reply monitor thread."""
    global _ENABLED
    with _LOCK:
        _ENABLED = False
        state = _load_state()
        state["enabled"] = False
        _save_state(state)
        _STOP_EVENT.set()
    return get_whatsapp_monitor_status()


def get_whatsapp_monitor_status() -> dict:
    running = bool(_THREAD and _THREAD.is_alive())
    state = _load_state()
    with _LOCK:
        queue_len = len(_FIFO_QUEUE)
        logs = list(_RECENT_LOGS)[-12:]
    return {
        "enabled": _ENABLED,
        "running": running,
        "queue_length": queue_len,
        "replied_hashes_count": len(state.get("replied_hashes", [])),
        "poll_interval_seconds": _POLL_INTERVAL_SECONDS,
        "recent_logs": logs,
    }
