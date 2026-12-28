"""JARVIS Proactive Voice Briefing (`jarvis_briefing.py`).

Gathers live IST time/greeting, active scheduled jobs count, recent command
history count, wake-word status, and optional unread summary into a crisp
2–3 sentence Tanglish/English summary ready for `edge-tts` voice playback.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from config import WAKE_WORD_ENABLED, WAKE_WORD_PHRASE

_IST = timezone(timedelta(hours=5, minutes=30))


def _time_greeting(hour: int) -> str:
    if 5 <= hour < 12:
        return "Good morning mapla"
    if 12 <= hour < 17:
        return "Good afternoon mapla"
    if 17 <= hour < 22:
        return "Good evening mapla"
    return "Vanakkam mapla"


def generate_briefing(
    active_jobs_count: int = 0,
    recent_commands_count: int = 0,
    unread_note: str | None = None,
    wake_word_enabled: bool = WAKE_WORD_ENABLED,
    wake_word_phrase: str = WAKE_WORD_PHRASE,
) -> dict[str, Any]:
    """Build a concise 2–3 sentence Tanglish/English JARVIS status briefing."""
    now_ist = datetime.now(_IST)
    time_str = now_ist.strftime("%I:%M %p").lstrip("0")
    date_str = now_ist.strftime("%A, %d %B")
    greeting = _time_greeting(now_ist.hour)

    ww_status = f'wake-word "{wake_word_phrase}" active-ah irukku' if wake_word_enabled else "wake-word off-la irukku"
    parts = [
        f"{greeting}! Ippo time {time_str} ({date_str}).",
        f"{int(active_jobs_count)} scheduled jobs active-ah irukku, {int(recent_commands_count)} commands logged today, and {ww_status}.",
    ]
    if unread_note and unread_note.strip():
        parts.append(f"Unread update: {unread_note.strip()}.")
    else:
        parts.append("All systems ready — sollunga enna pannanum!")

    summary = " ".join(parts)
    return {
        "ok": True,
        "time_ist": time_str,
        "date_ist": date_str,
        "active_jobs": int(active_jobs_count),
        "recent_commands": int(recent_commands_count),
        "wake_word_enabled": bool(wake_word_enabled),
        "wake_word_phrase": wake_word_phrase,
        "briefing": summary,
    }
