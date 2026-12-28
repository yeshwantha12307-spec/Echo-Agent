"""Visual Verification & Optional Proactive Background Window Watcher for EchoDriver.

Provides:
- `verify_screen_state(expected_description)` — captures a live screenshot and
  asks Gemini Vision to confirm whether an expected UI state actually appeared.
- Toggleable background `WindowWatcher` thread logging active window switches
  and error keywords without blocking the FastAPI server.
"""

from collections import deque
from datetime import datetime, timezone
import threading
import time

from google.genai import types

from automation_tools import _capture_screen_png, _get_vision_client
from config import GEMINI_MODEL, WATCHER_ENABLED, WATCHER_INTERVAL_SECONDS
from tools_windows import _get_active_window_title

_ERROR_KEYWORDS = ("error", "exception", "failed", "crash", "not responding", "traceback")
_EVENT_LOG: deque[dict] = deque(maxlen=40)
_STOP_EVENT = threading.Event()
_WATCHER_THREAD: threading.Thread | None = None
_LOCK = threading.Lock()
_watcher_enabled: bool = WATCHER_ENABLED


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def verify_screen_state(expected_description: str) -> str:
    """Capture a live screenshot and ask Gemini Vision to verify an expected screen state.

    Args:
        expected_description: What should be visible on screen right now
            (e.g., 'WhatsApp chat showing sent message', 'prompt pasted inside Gemini tab').
    """
    expected = (expected_description or "").strip()
    if not expected:
        return "ERROR: Empty expected_description provided."

    try:
        png_bytes, width, height = _capture_screen_png()
        client = _get_vision_client()
        prompt = (
            f"You are verifying a desktop automation action on a {width}x{height} screen.\n"
            f"Expected state: {expected}\n\n"
            f"Reply starting with EITHER 'VERIFIED:' (if clearly visible) or 'NOT_VERIFIED:' "
            f"(if missing, wrong window, or unclear), followed by 1 concise sentence explaining what you see."
        )
        image_part = types.Part.from_bytes(data=png_bytes, mime_type="image/png")
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[prompt, image_part],
            config=types.GenerateContentConfig(temperature=0.0),
        )
        return (response.text or "").strip() or "NOT_VERIFIED: Empty vision response."
    except Exception as exc:
        return f"ERROR: Visual verification failed: {exc}"


def _watch_loop() -> None:
    last_title = ""
    while not _STOP_EVENT.is_set():
        try:
            title = _get_active_window_title()
            if title and title != last_title:
                last_title = title
                lower = title.lower()
                is_alert = any(kw in lower for kw in _ERROR_KEYWORDS)
                with _LOCK:
                    _EVENT_LOG.append(
                        {
                            "time": _now_iso(),
                            "window": title,
                            "alert": is_alert,
                        }
                    )
        except Exception:
            pass
        _STOP_EVENT.wait(max(1.0, WATCHER_INTERVAL_SECONDS))


def start_watcher(force: bool = False) -> bool:
    """Start the lightweight background watcher if enabled or forced."""
    global _WATCHER_THREAD, _watcher_enabled
    if force:
        _watcher_enabled = True
    if not _watcher_enabled:
        return False
    with _LOCK:
        if _WATCHER_THREAD and _WATCHER_THREAD.is_alive():
            return True
        _STOP_EVENT.clear()
        _WATCHER_THREAD = threading.Thread(target=_watch_loop, name="EchoWindowWatcher", daemon=True)
        _WATCHER_THREAD.start()
        print("[EchoWatcher] Background window watcher started.")
        return True


def stop_watcher() -> None:
    """Stop the background window watcher cleanly."""
    global _watcher_enabled
    _watcher_enabled = False
    _STOP_EVENT.set()


def get_watcher_status() -> dict:
    running = bool(_WATCHER_THREAD and _WATCHER_THREAD.is_alive())
    with _LOCK:
        events = list(_EVENT_LOG)[-10:]
    return {
        "enabled": _watcher_enabled,
        "running": running,
        "interval_seconds": WATCHER_INTERVAL_SECONDS,
        "recent_events": events,
    }


WATCHER_TOOLS = [verify_screen_state]
