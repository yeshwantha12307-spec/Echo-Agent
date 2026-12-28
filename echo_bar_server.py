"""Lightweight local HTTP/JSON bridge server for the OpenSky-style Echo Bar UI.

Binds strictly to `127.0.0.1:8765` and connects directly to the unified `main.py`
execution pipeline (`HybridRouter` + `_GUARDED_TOOLS` + `_check_pending_confirmation`).

Endpoints:
  - GET  /            -> serves `echo_bar_ui/index.html`
  - GET  /api/health  -> backend readiness (`ollama`, `echo-tanglish`, `guarded_tools_count`)
  - POST /api/query   -> runs `_check_pending_confirmation()` then `_run_echo_agent()`
  - POST /api/confirm -> approves/cancels paused `_PENDING_ACTION` (`{"decision": "yes"|"no"}`)
  - POST /api/step    -> runs EchoActionLoop (`echo_loop.py` + `echo_overlay.py`) numbered UIA snapshot / `up_to_next_look` step execution
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
import time
from typing import Any, Literal

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import guard as echo_guard
import main as echo_main
from config import (
    GROQ_API_KEY,
    GROQ_LLM_MODEL,
    GROQ_STT_LANGUAGE,
    GROQ_STT_MODEL,
    OLLAMA_MODEL,
    WAKE_WORD_ENABLED,
    WAKE_WORD_PHRASE,
    mask_secrets,
)
from echo_loop import EchoActionLoop, up_to_next_look
from jarvis_briefing import generate_briefing
from jarvis_memory import get_memory
from jarvis_vision import describe_screen, is_vision_configured
from job_scheduler import EchoJobScheduler
from offline_brain import is_ollama_available, is_online
from self_learner import apply_tanglish_fixes
from voice import infer_mime_type, transcribe_tanglish_audio
from workflow_orchestrator import (
    CrossAppRelayEngine,
    WhatsAppSafeOrchestrator,
    parse_workflow_intent,
    smart_type_text,
)

BASE_DIR = Path(__file__).resolve().parent
UI_DIR = BASE_DIR / "echo_bar_ui"
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Echo Bar Bridge", version="1.0.0")

# Local-only CORS for the Echo Bar UI
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8765",
        "http://localhost:8765",
        "null",
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

app.mount("/ui", StaticFiles(directory=str(UI_DIR)), name="ui")
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


TOKEN_FILE = BASE_DIR / "logs" / ".bar_session_token"
_ALLOWED_HOSTS = frozenset({"127.0.0.1:8765", "localhost:8765", "127.0.0.1", "localhost"})
_ALLOWED_ORIGINS = frozenset({"http://127.0.0.1:8765", "http://localhost:8765", ""})


def _init_session_token() -> str:
    token = os.getenv("ECHO_BAR_TOKEN", "").strip()
    if not token:
        token = secrets.token_urlsafe(32)
        os.environ["ECHO_BAR_TOKEN"] = token
    try:
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(token, encoding="utf-8")
    except Exception:
        pass
    return token


SESSION_TOKEN = _init_session_token()


@app.middleware("http")
async def _security_and_no_cache_middleware(request: Request, call_next):
    """Enforce localhost Host/Origin CSRF guard, per-session Bearer auth on POST /api/*, and security headers."""
    path = request.url.path
    host = (request.headers.get("host") or "").strip().lower()
    origin = (request.headers.get("origin") or "").strip().lower()

    if host and host not in _ALLOWED_HOSTS:
        return JSONResponse({"status": "error", "detail": "Invalid Host header."}, status_code=403)
    if origin and origin not in _ALLOWED_ORIGINS:
        return JSONResponse({"status": "error", "detail": "Forbidden Origin."}, status_code=403)

    if request.method == "POST" and path.startswith("/api/"):
        auth_hdr = (request.headers.get("authorization") or "").strip()
        expected = f"Bearer {SESSION_TOKEN}"
        same_origin_ui = origin in ("http://127.0.0.1:8765", "http://localhost:8765")
        if not same_origin_ui and auth_hdr != expected:
            return JSONResponse({"status": "error", "detail": "Unauthorized: invalid or missing Bearer token."}, status_code=401)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    if path in ("/", "/dashboard") or path.startswith("/ui/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


class QueryRequest(BaseModel):
    text: str = Field(..., min_length=1)


class ConfirmRequest(BaseModel):
    decision: Literal["yes", "no"]


class StepRequest(BaseModel):
    mode: Literal["snapshot", "plan", "execute"] = "snapshot"
    steps: list[dict[str, Any]] = Field(default_factory=list)
    include_screenshot: bool = True
    show_overlay: bool = True
    verify_wait_sec: float = 0.35


class JobAddRequest(BaseModel):
    name: str = Field(..., min_length=1)
    kind: Literal["whatsapp_unread", "command", "relay"] = "whatsapp_unread"
    payload: dict[str, Any] = Field(default_factory=dict)
    interval_sec: float = Field(default=60.0, ge=5.0)
    run_immediately: bool = False


class JobStopRequest(BaseModel):
    job_id: str = Field(..., min_length=1)


_echo_action_loop = EchoActionLoop()
_last_loop_snapshot: dict[str, Any] | None = None
_wa_orchestrator = WhatsAppSafeOrchestrator(guard=echo_main._action_guard)
_relay_engine = CrossAppRelayEngine(
    loop=_echo_action_loop,
    guard=echo_main._action_guard,
    wa_orchestrator=_wa_orchestrator,
)
_workflow_events: list[str] = []


def _execute_scheduled_job(job: dict[str, Any]) -> dict[str, Any]:
    kind = str(job.get("kind") or "")
    payload = job.get("payload") or {}
    if kind == "whatsapp_unread":
        return _wa_orchestrator.process_unread_and_reply(
            contact=str(payload.get("contact") or ""),
            tone=str(payload.get("tone") or "formal"),
            on_status=_record_workflow_status,
        )
    if kind == "relay":
        return _relay_engine.run_gemini_antigravity_relay(
            prompt=str(payload.get("prompt") or ""),
            on_status=_record_workflow_status,
        )
    if kind == "command":
        cmd = str(payload.get("text") or "")
        reply, tool, label, status = echo_main._run_echo_agent(cmd)
        return {"ok": status != "error", "reply": reply, "tool": tool, "status": status}
    return {"ok": False, "error": f"Unknown job kind '{kind}'"}


_job_scheduler = EchoJobScheduler(
    executor_fn=_execute_scheduled_job,
    tick_sec=1.0,
    keep_awake=True,
    auto_start=False,
)


def _record_workflow_status(msg: str) -> None:
    _workflow_events.append(msg)
    if len(_workflow_events) > 40:
        del _workflow_events[:-40]


_jarvis_mem = get_memory()

_JARVIS_BRIEFING_RE = re.compile(
    r"\b(?:morning\s+briefing|status\s+report|jarvis\s+briefing|daily\s+briefing)\b",
    re.IGNORECASE,
)
_JARVIS_VISION_RE = re.compile(
    r"(?:\bscreen(?:-la|\s+la)\s+enna\s+iruk+\w*|\blook\s+at\s+(?:my\s+)?screen\b|\bread\s+this\s+error\b|\bdescribe\s+(?:my\s+)?screen\b)",
    re.IGNORECASE,
)
_JARVIS_REMEMBER_RE = re.compile(
    r"^(?:remember\s+(?:that\s+)?|nyabagam\s+vachiko\s*[:\-]?\s*)(.+)$",
    re.IGNORECASE,
)
_JARVIS_RECALL_RE = re.compile(
    r"(?:what\s+did\s+i\s+tell\s+you\s+about\s+|recall\s+|nyabagam\s+iruk+\w*\s+)(.+)$",
    re.IGNORECASE,
)


def _maybe_run_jarvis_intent(user_text: str) -> dict[str, Any] | None:
    """Handle natural JARVIS Memory, Vision, and Briefing intents."""
    clean = (user_text or "").strip()
    if not clean:
        return None

    if _JARVIS_BRIEFING_RE.search(clean):
        active_jobs = sum(1 for j in _job_scheduler.list_jobs() if j.get("active"))
        res = generate_briefing(
            active_jobs_count=active_jobs,
            recent_commands_count=len(_dashboard_history),
            wake_word_enabled=bool(WAKE_WORD_ENABLED),
            wake_word_phrase=WAKE_WORD_PHRASE,
        )
        return {
            "status": "verified",
            "reply": res["briefing"],
            "tool": "jarvis_briefing",
            "label": "JARVIS Briefing",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": ["Generated IST proactive briefing"],
        }

    if _JARVIS_VISION_RE.search(clean):
        res = describe_screen(clean)
        return {
            "status": res.get("status", "verified"),
            "reply": res.get("reply", "Screen checked."),
            "tool": "jarvis_vision",
            "label": "JARVIS Vision",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": [f"Vision: {res.get('provider') or 'local capture'}"],
        }

    m_rem = _JARVIS_REMEMBER_RE.match(clean)
    if m_rem:
        body = m_rem.group(1).strip()
        if " is " in body:
            k, v = body.split(" is ", 1)
        elif "=" in body:
            k, v = body.split("=", 1)
        elif ":" in body:
            k, v = body.split(":", 1)
        else:
            k, v = f"note_{int(time.time())}", body
        saved = _jarvis_mem.remember(k.strip(), v.strip())
        reply = (
            f'Done mapla! "{saved["key"]}" -> "{saved["value"]}" nyabagam vachikitten.'
            if saved.get("ok")
            else saved.get("error", "Could not save memory.")
        )
        return {
            "status": "verified" if saved.get("ok") else "failed",
            "reply": reply,
            "tool": "jarvis_memory",
            "label": "Memory Saved",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": [reply],
        }

    m_rec = _JARVIS_RECALL_RE.search(clean)
    if m_rec:
        query = m_rec.group(1).strip(" ?.!")
        hits = _jarvis_mem.recall(query)
        if not hits:
            reply = f'"{query}" pathi saved memory-la onnum illa mapla.'
        else:
            lines = [f"{h['key']}: {h['value']}" for h in hits[:3]]
            reply = "Idhaan nyabagam irukku mapla: " + " | ".join(lines)
        return {
            "status": "verified",
            "reply": reply,
            "tool": "jarvis_memory",
            "label": "Memory Recall",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": [f"Found {len(hits)} memory item(s)"],
        }

    return None


def _maybe_run_workflow_intent(user_text: str) -> dict[str, Any] | None:
    """Intercept dictation, safe WhatsApp reply/auto-reply, and cross-app relay intents."""
    intent = parse_workflow_intent(user_text)
    if intent is None:
        return None

    kind = intent["kind"]
    _workflow_events.clear()

    if kind == "dictate":
        res = smart_type_text(intent["text"], on_status=_record_workflow_status)
        if res.get("ok"):
            return {
                "status": "verified",
                "reply": f"Done machi! '{res.get('title') or 'active window'}'-la type panniten.",
                "tool": "smart_type_text",
                "label": "Dictated",
                "needs_confirmation": False,
                "pending_summary": None,
                "events": list(_workflow_events),
            }
        return {
            "status": res.get("status", "failed"),
            "reply": res.get("error", "Typing failed machi."),
            "tool": "smart_type_text",
            "label": "Dictation Error",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": list(_workflow_events),
        }

    if kind == "jobs_stop_all":
        res = _job_scheduler.stop_all()
        msg = f"Stopped {res['stopped_count']} background job(s)."
        return {
            "status": "verified",
            "reply": msg,
            "tool": "job_scheduler",
            "label": "Jobs Stopped",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": [msg],
        }

    if kind == "interrupts_pause":
        res = _relay_engine.pause_interrupts()
        return {
            "status": "verified",
            "reply": res["message"],
            "tool": "interrupt_watcher",
            "label": "Interrupts Paused",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": [res["message"]],
        }

    if kind == "interrupts_resume":
        res = _relay_engine.resume_interrupts()
        return {
            "status": "verified",
            "reply": res["message"],
            "tool": "interrupt_watcher",
            "label": "Interrupts ON",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": [res["message"]],
        }

    if kind == "job_schedule_whatsapp":
        job = _job_scheduler.add_job(
            name=f"WA unread ({intent['contact']}, {intent['tone']})",
            kind="whatsapp_unread",
            payload={"contact": intent["contact"], "tone": intent["tone"]},
            interval_sec=intent["interval_sec"],
        )
        msg = (
            f"Scheduled 24/7 job '{job['id']}': every {int(job['interval_sec'])}s check "
            f"WhatsApp unread for '{intent['contact']}' ({intent['tone']} reply)."
        )
        return {
            "status": "verified",
            "reply": msg,
            "tool": "job_scheduler",
            "label": "Job Scheduled",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": [msg],
        }

    if kind == "whatsapp_unread_reply":
        res = _wa_orchestrator.process_unread_and_reply(
            contact=intent.get("contact"),
            tone=intent.get("tone", "formal"),
            on_status=_record_workflow_status,
        )
        return {
            "status": res.get("status", "failed"),
            "reply": (
                f"Replied ({res.get('tone')}) to '{res.get('verified_header')}': \"{res.get('reply_text')}\""
                if res.get("ok")
                else res.get("error", "Unread reply failed.")
            ),
            "tool": "whatsapp_unread_reply",
            "label": "WA Formal Reply" if res.get("ok") else "Blocked",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": list(_workflow_events),
        }

    if kind == "whatsapp_autoreply_stop":
        res = _wa_orchestrator.stop_auto_reply_session()
        return {
            "status": "verified",
            "reply": res["message"],
            "tool": "whatsapp_autoreply_stop",
            "label": "Auto-Reply Stopped",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": [res["message"]],
        }

    if kind == "whatsapp_autoreply_start":
        res = _wa_orchestrator.start_auto_reply_session(intent["contact"])
        return {
            "status": "verified" if res.get("ok") else "failed",
            "reply": res.get("message") or res.get("error", ""),
            "tool": "whatsapp_autoreply_start",
            "label": "Auto-Reply ON",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": [res.get("message") or res.get("error", "")],
        }

    if kind == "whatsapp_send":
        res = _wa_orchestrator.prepare_or_send(
            contact=intent["contact"],
            message=intent["message"],
            approved=False,
            on_status=_record_workflow_status,
        )
        if res.get("status") == "confirmation_required" and not echo_guard.AUTO_APPROVE_ALL:
            with echo_main._PENDING_LOCK:
                echo_main._PENDING_ACTION = {
                    "tool": "send_whatsapp_message",
                    "args": {"contact_or_phone": intent["contact"], "message": intent["message"]},
                    "summary": res["summary"],
                    "window_token": res.get("window_token"),
                }
            return {
                "status": "partial",
                "reply": res["prompt"],
                "tool": "send_whatsapp_message",
                "label": "ActionGuard",
                "needs_confirmation": True,
                "pending_summary": res["prompt"],
                "events": list(_workflow_events),
            }
        return {
            "status": res.get("status", "failed"),
            "reply": (
                f"Done machi! Verified chat '{res.get('verified_header')}'-ku anuppiten."
                if res.get("ok")
                else res.get("error", "WhatsApp send failed.")
            ),
            "tool": "send_whatsapp_message",
            "label": "WhatsApp" if res.get("ok") else "Blocked",
            "needs_confirmation": False,
            "pending_summary": None,
            "events": list(_workflow_events),
        }

    if kind == "relay_gemini_antigravity":
        res = _relay_engine.run_gemini_antigravity_relay(
            prompt=intent["prompt"],
            on_status=_record_workflow_status,
        )
        return {
            "status": res.get("status", "failed"),
            "reply": (
                "Done machi! Gemini -> Antigravity -> Gemini relay mudinjiduchu."
                if res.get("ok")
                else res.get("prompt") or res.get("error", "Relay stopped.")
            ),
            "tool": "cross_app_relay",
            "label": "Relay Complete" if res.get("ok") else "Relay Paused",
            "needs_confirmation": bool(res.get("status") == "confirmation_required" and not echo_guard.AUTO_APPROVE_ALL),
            "pending_summary": res.get("prompt"),
            "events": list(res.get("events") or _workflow_events),
        }

    return None


def run_echo_loop_step(
    mode: str = "snapshot",
    steps: list[dict[str, Any]] | None = None,
    include_screenshot: bool = True,
    show_overlay: bool = True,
    verify_wait_sec: float = 0.35,
) -> dict[str, Any]:
    """Callable entry point for `EchoActionLoop` + `echo_overlay.py`."""
    global _last_loop_snapshot
    if mode == "snapshot":
        snap = _echo_action_loop.capture_snapshot(include_screenshot=include_screenshot)
        _last_loop_snapshot = snap
        return {
            "status": "ok",
            "mode": "snapshot",
            "window_token": snap.get("window_token"),
            "title": snap.get("title"),
            "frame_tag": snap.get("frame_tag"),
            "controls_count": len(snap.get("ref_map") or {}),
            "control_map_text": snap.get("control_map_text"),
            "has_screenshot": bool(snap.get("screenshot_jpeg")),
            "screen_size": snap.get("screen_size"),
        }

    gate = up_to_next_look(steps or [])
    if mode == "plan":
        return {"status": "ok", "mode": "plan", **gate}

    if not gate["execute"]:
        return {"status": "idle", "mode": "execute", "results": [], **gate}

    snap = _last_loop_snapshot or _echo_action_loop.capture_snapshot(
        include_screenshot=include_screenshot
    )
    results: list[dict[str, Any]] = []
    for step in gate["execute"]:
        action = str((step or {}).get("action", "")).strip().lower()
        if action == "inspect":
            snap = _echo_action_loop.capture_snapshot(include_screenshot=include_screenshot)
            _last_loop_snapshot = snap
            results.append(
                {
                    "ok": True,
                    "status": "inspected",
                    "frame_tag": snap.get("frame_tag"),
                    "controls_count": len(snap.get("ref_map") or {}),
                    "control_map_text": snap.get("control_map_text"),
                }
            )
            continue

        res = _echo_action_loop.execute_step(
            step,
            snap,
            verify_wait_sec=verify_wait_sec,
            show_overlay=show_overlay,
        )
        if res.get("after"):
            snap = res["after"]
            _last_loop_snapshot = snap
        compact = {k: v for k, v in res.items() if k != "after"}
        results.append(compact)
        if not res.get("ok"):
            break

    return {
        "status": results[-1].get("status", "ok") if results else "ok",
        "mode": "execute",
        "results": results,
        "deferred": gate["deferred"],
        "paused": gate["paused"],
        "note": gate["note"],
    }


def _get_pending_prompt() -> tuple[bool, str | None]:
    if echo_guard.AUTO_APPROVE_ALL:
        with echo_main._PENDING_LOCK:
            echo_main._PENDING_ACTION = None
        return False, None
    with echo_main._PENDING_LOCK:
        pending = echo_main._PENDING_ACTION
    if pending is None:
        return False, None
    summary = pending.get("summary") or "indha action"
    prompt = echo_main._action_guard.format_confirmation_prompt(summary)
    return True, prompt


@app.get("/", include_in_schema=False)
def serve_bar() -> FileResponse:
    index_path = UI_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="echo_bar_ui/index.html not found.")
    return FileResponse(str(index_path))


def _tail_masked_log(path: Path, max_lines: int = 35) -> str:
    if not path.exists():
        return "(log file not created yet)"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return mask_secrets("\n".join(lines[-max_lines:]))
    except Exception as exc:
        return f"(failed to read log: {mask_secrets(exc)})"


@app.get("/dashboard", include_in_schema=False)
def serve_dashboard() -> FileResponse:
    dash_path = UI_DIR / "dashboard.html"
    if not dash_path.exists():
        raise HTTPException(status_code=404, detail="echo_bar_ui/dashboard.html not found.")
    return FileResponse(str(dash_path))


_dashboard_history: list[dict[str, Any]] = []


def _record_dashboard_history(
    kind: str,
    command: str,
    intent: str,
    status: str,
    accuracy: str = "—",
    duration_ms: int = 0,
) -> None:
    _dashboard_history.append(
        {
            "time": time.strftime("%H:%M:%S"),
            "type": kind.upper(),
            "command": mask_secrets(command)[:160],
            "intent": intent or "chat",
            "status": status or "ok",
            "accuracy": accuracy,
            "duration": f"{duration_ms}ms" if duration_ms > 0 else "—",
        }
    )
    if len(_dashboard_history) > 50:
        del _dashboard_history[:-50]


def _seed_history_from_log(log_path: Path) -> None:
    if _dashboard_history or not log_path.exists():
        return
    pat = re.compile(r"\[(\d{4}-\d{2}-\d{2} (\d{2}:\d{2}:\d{2}))\].*Groq HTTP 200.*text=(.+)$")
    try:
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]:
            m = pat.search(line)
            if m:
                txt = m.group(3).strip().strip("'\"")
                _dashboard_history.append(
                    {
                        "time": m.group(2),
                        "type": "VOICE",
                        "command": mask_secrets(txt)[:160],
                        "intent": "stt_transcript",
                        "status": "verified",
                        "accuracy": "STT",
                        "duration": "—",
                    }
                )
    except Exception:
        pass


def _default_mic_name() -> str:
    try:
        import sounddevice as sd

        d = sd.query_devices(sd.default.device[0])
        return str(d.get("name") or "Default Microphone")
    except Exception:
        return "Default Microphone"


@app.get("/api/dashboard/status")
def api_dashboard_status() -> dict:
    logs_dir = BASE_DIR / "logs"
    return {
        "status": "ok",
        "groq_configured": bool(GROQ_API_KEY),
        "groq_llm_model": GROQ_LLM_MODEL,
        "groq_stt_model": GROQ_STT_MODEL,
        "groq_stt_language": GROQ_STT_LANGUAGE,
        "ollama_model": OLLAMA_MODEL,
        "auto_approve_all": bool(echo_guard.AUTO_APPROVE_ALL),
        "require_confirm_high_risk": bool(echo_guard.REQUIRE_CONFIRM_HIGH_RISK),
        "mic_name": _default_mic_name(),
        "silence_cutoff": "5.0s",
        "rms_threshold": "0.012",
        "wake_word_enabled": bool(WAKE_WORD_ENABLED),
        "wake_word_phrase": WAKE_WORD_PHRASE,
        "jarvis_modules": {
            "memory": True,
            "vision": is_vision_configured(),
            "briefing": True,
        },
        "native_log": _tail_masked_log(logs_dir / "echo_bar_native.log"),
        "server_log": _tail_masked_log(logs_dir / "echo_bar_server.log"),
    }


@app.get("/api/dashboard/history")
def api_dashboard_history() -> dict:
    _seed_history_from_log(BASE_DIR / "logs" / "echo_bar_server.log")
    return {"status": "ok", "items": list(reversed(_dashboard_history))}


@app.get("/api/jarvis/briefing")
def api_jarvis_briefing() -> dict:
    active_jobs = sum(1 for j in _job_scheduler.list_jobs() if j.get("active"))
    return generate_briefing(
        active_jobs_count=active_jobs,
        recent_commands_count=len(_dashboard_history),
        wake_word_enabled=bool(WAKE_WORD_ENABLED),
        wake_word_phrase=WAKE_WORD_PHRASE,
    )


@app.get("/api/jarvis/memory")
def api_jarvis_memory(q: str = "", limit: int = 10) -> dict:
    return {
        "status": "ok",
        "recent_context": _jarvis_mem.get_recent_context(limit=limit),
        "facts": _jarvis_mem.recall(q) if q else _jarvis_mem.list_facts(limit=20),
    }


@app.get("/api/health")
def api_health() -> dict:
    ollama_ok = is_ollama_available(force_refresh=False)
    online_ok = is_online(force_refresh=False)
    pending, pending_prompt = _get_pending_prompt()
    return {
        "status": "ok",
        "online": online_ok,
        "ollama": ollama_ok,
        "echo-tanglish": OLLAMA_MODEL,
        "guarded_tools_count": len(echo_main._GUARDED_TOOLS),
        "auto_approve_all": bool(echo_guard.AUTO_APPROVE_ALL),
        "needs_confirmation": pending,
        "pending_summary": pending_prompt,
    }


@app.post("/api/query")
def api_query(req: QueryRequest) -> dict:
    t0 = time.monotonic()
    user_text = req.text.strip()
    if not user_text:
        raise HTTPException(status_code=400, detail="Empty query.")

    # 1. Always check pending confirmation first
    pending_res = echo_main._check_pending_confirmation(user_text)
    if pending_res is not None:
        reply, tool, label, status = pending_res
        echo_main._append_history_turn(user_text, reply)
        _record_dashboard_history("TEXT", user_text, tool or "confirm", status or "verified", "—", int((time.monotonic() - t0) * 1000))
        return {
            "status": status or "verified",
            "reply": reply,
            "tool": tool,
            "label": label,
            "needs_confirmation": False,
            "pending_summary": None,
        }

    # 1.5. Check JARVIS Memory / Vision / Briefing intents
    _jarvis_mem.add_turn("user", user_text)
    jv_res = _maybe_run_jarvis_intent(user_text)
    if jv_res is not None:
        _jarvis_mem.add_turn("assistant", jv_res["reply"], intent=jv_res.get("tool") or "")
        echo_main._append_history_turn(user_text, jv_res["reply"])
        _record_dashboard_history("TEXT", user_text, jv_res.get("tool") or "jarvis", jv_res.get("status") or "verified", "100%", int((time.monotonic() - t0) * 1000))
        return jv_res

    # 2. Check structured Echo Bar workflow intents (dictation / safe WA / relay)
    wf_res = _maybe_run_workflow_intent(user_text)
    if wf_res is not None:
        _jarvis_mem.add_turn("assistant", wf_res["reply"], intent=wf_res.get("tool") or "")
        echo_main._append_history_turn(user_text, wf_res["reply"])
        _record_dashboard_history("TEXT", user_text, wf_res.get("tool") or "workflow", wf_res.get("status") or "verified", "100%", int((time.monotonic() - t0) * 1000))
        return wf_res

    # 3. Dispatch through unified main.py pipeline (HybridRouter + _GUARDED_TOOLS)
    try:
        reply, tool, label, status = echo_main._run_echo_agent(user_text)
    except Exception as exc:
        _record_dashboard_history("TEXT", user_text, "error", "error", "—", int((time.monotonic() - t0) * 1000))
        return {
            "status": "error",
            "reply": f"Aiyo machi, error vandhuduchu: {exc}",
            "tool": None,
            "label": "Error",
            "needs_confirmation": False,
            "pending_summary": None,
        }

    needs_conf, pending_prompt = _get_pending_prompt()
    _jarvis_mem.add_turn("assistant", reply, intent=tool or label or "chat")
    _record_dashboard_history("TEXT", user_text, tool or label or "chat", status or "verified", "—", int((time.monotonic() - t0) * 1000))
    return {
        "status": status or ("partial" if needs_conf else "verified"),
        "reply": reply,
        "tool": tool,
        "label": label,
        "needs_confirmation": needs_conf,
        "pending_summary": pending_prompt,
    }


@app.post("/api/confirm")
def api_confirm(req: ConfirmRequest) -> dict:
    res = echo_main._check_pending_confirmation(req.decision)
    if res is None:
        return {
            "status": "partial",
            "reply": "No pending action waiting for confirmation.",
            "tool": None,
            "label": "Idle",
            "needs_confirmation": False,
            "pending_summary": None,
        }

    reply, tool, label, status = res
    echo_main._append_history_turn(req.decision, reply)
    return {
        "status": status or "verified",
        "reply": reply,
        "tool": tool,
        "label": label,
        "needs_confirmation": False,
        "pending_summary": None,
    }


@app.post("/api/voice-ask")
async def api_voice_ask(audio: UploadFile = File(...)) -> dict:
    """Reuse existing voice.py STT + unified main.py pipeline for Echo Bar mic input."""
    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Audio empty-a irukku machi!")

    if echo_main._client is None or not is_online(force_refresh=False):
        return {
            "status": "partial",
            "transcript": "(offline)",
            "reply": "Internet offline-la irukku machi — voice STT-ku online venum. Text command try pannu!",
            "tool": "offline_brain",
            "label": "Offline",
            "needs_confirmation": False,
            "pending_summary": None,
        }

    mime_type = infer_mime_type(audio.filename, audio.content_type)
    try:
        raw_transcript = transcribe_tanglish_audio(echo_main._client, audio_bytes, mime_type)
        transcript = apply_tanglish_fixes(raw_transcript)
        if not transcript:
            return {
                "status": "partial",
                "transcript": "(unclear audio)",
                "reply": "Sari-a kekkala machi, konjam satham-a thirumba sollu!",
                "tool": None,
                "label": "Unclear",
                "needs_confirmation": False,
                "pending_summary": None,
            }

        _jarvis_mem.add_turn("user", transcript, intent="voice")
        jv_res = _maybe_run_jarvis_intent(transcript)
        if jv_res is not None:
            jv_res["transcript"] = transcript
            _jarvis_mem.add_turn("assistant", jv_res["reply"], intent=jv_res.get("tool") or "")
            echo_main._append_history_turn(transcript, jv_res["reply"])
            return jv_res

        wf_res = _maybe_run_workflow_intent(transcript)
        if wf_res is not None:
            wf_res["transcript"] = transcript
            echo_main._append_history_turn(transcript, wf_res["reply"])
            return wf_res

        reply, tool, label, status = echo_main._run_echo_agent(transcript)
        needs_conf, pending_prompt = _get_pending_prompt()
        return {
            "status": status or ("partial" if needs_conf else "verified"),
            "transcript": transcript,
            "reply": reply,
            "tool": tool,
            "label": label,
            "needs_confirmation": needs_conf,
            "pending_summary": pending_prompt,
        }
    except Exception as exc:
        return {
            "status": "error",
            "transcript": "",
            "reply": f"Aiyo machi, voice process error: {exc}",
            "tool": None,
            "label": "Error",
            "needs_confirmation": False,
            "pending_summary": None,
        }


@app.get("/api/workflow/status")
def api_workflow_status() -> dict:
    return {
        "status": "ok",
        "events": list(_workflow_events),
        "latest_event": _workflow_events[-1] if _workflow_events else None,
        "whatsapp_auto_reply": _wa_orchestrator.get_session_status(),
    }


@app.post("/api/workflow/stop")
def api_workflow_stop() -> dict:
    res = _wa_orchestrator.stop_auto_reply_session()
    _record_workflow_status(res["message"])
    return res


@app.get("/api/jobs")
def api_jobs_list() -> dict:
    return {"status": "ok", "jobs": _job_scheduler.list_jobs()}


@app.post("/api/jobs/add")
def api_jobs_add(req: JobAddRequest) -> dict:
    job = _job_scheduler.add_job(
        name=req.name,
        kind=req.kind,
        payload=req.payload,
        interval_sec=req.interval_sec,
        run_immediately=req.run_immediately,
    )
    return {"status": "ok", "job": job}


@app.post("/api/jobs/stop")
def api_jobs_stop(req: JobStopRequest) -> dict:
    return _job_scheduler.stop_job(req.job_id)


@app.post("/api/jobs/stop-all")
def api_jobs_stop_all() -> dict:
    return _job_scheduler.stop_all()


@app.post("/api/step")
def api_step(req: StepRequest) -> dict:
    """Invoke `EchoActionLoop` (numbered UIA map + `up_to_next_look` + `echo_overlay`)."""
    try:
        return run_echo_loop_step(
            mode=req.mode,
            steps=req.steps,
            include_screenshot=req.include_screenshot,
            show_overlay=req.show_overlay,
            verify_wait_sec=req.verify_wait_sec,
        )
    except Exception as exc:
        return {
            "status": "error",
            "mode": req.mode,
            "error": str(exc),
        }


if __name__ == "__main__":
    import sys
    import uvicorn

    logs_dir = BASE_DIR / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "echo_bar_server.log"

    # Under pythonw.exe, sys.stdout/sys.stderr are None — redirect safely to file
    if sys.stdout is None or sys.stderr is None:
        log_file = log_path.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_file
        if sys.stderr is None:
            sys.stderr = log_file

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=8765,
        log_config=None,
        use_colors=False,
        access_log=False,
    )
