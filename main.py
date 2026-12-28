"""EchoDriver (Echo) — Autonomous Multi-Window FastAPI Backend.

Endpoints:
- GET  /                : Health check + capabilities flags.
- GET  /app             : Installable dark glassmorphic Command-Center PWA UI.
- GET  /windows         : Live open desktop windows list (X-Echo-Pin protected).
- GET  /watcher         : Background watcher status & recent events (X-Echo-Pin protected).
- POST /watcher/toggle  : Toggle background watcher on/off (X-Echo-Pin protected).
- POST /reset           : Clear rolling conversation history (keeps echo_memory.json intact).
- POST /ask             : Text command -> multi-turn Gemini + ALL_TOOLS -> Tanglish reply + status.
- POST /voice-ask       : Audio upload -> Gemini Tanglish STT -> agent -> Edge TTS MP3 reply.
"""

import base64
from contextlib import asynccontextmanager
import functools
import inspect
from pathlib import Path
import secrets
import threading

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from agent_core import get_live_world_state, publish_event
from chat_store import (
    append_message,
    create_session,
    delete_session,
    ensure_session,
    get_session,
    list_sessions,
)
from config import (
    ECHO_PIN,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    IS_API_KEY_CONFIGURED,
    OLLAMA_MODEL,
    OLLAMA_URL,
    OS_NAME,
    TTS_VOICE,
)
from guard import UI_MUTATING_TOOLS, format_stale_window_message, is_window_token_stale
from hybrid_router import HybridRouter
from py_uia_helper import PyUIAHelper
from offline_brain import (
    handle_offline_command,
    is_network_error,
    is_ollama_available,
    is_online,
)
from offline_queue import get_offline_queue_count
from power_tools import scheduler, shutdown_scheduler, start_scheduler
from prompts import build_system_instruction
from self_learner import apply_tanglish_fixes, load_learned_rules, run_daily_learning_cycle
from tools import ALL_TOOLS
from tools_windows import focus_window, get_open_windows_data
from voice import infer_mime_type, synthesize_speech_mp3, transcribe_tanglish_audio
from watcher import get_watcher_status, start_watcher, stop_watcher
from whatsapp_monitor import (
    get_whatsapp_monitor_status,
    start_whatsapp_monitor,
    stop_whatsapp_monitor,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(exist_ok=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    start_scheduler()
    # Register daily auto-learning job (runs every 24h)
    if not scheduler.get_job("echo_daily_self_learn"):
        scheduler.add_job(
            run_daily_learning_cycle,
            trigger="interval",
            hours=24,
            id="echo_daily_self_learn",
            name="Echo Daily Auto-Learning Cycle",
            replace_existing=True,
        )
    start_watcher()
    yield
    stop_whatsapp_monitor()
    stop_watcher()
    shutdown_scheduler()


app = FastAPI(
    title="EchoDriver (Echo Skydive v5.0) API",
    description="Fast, verified, Skydive-style desktop + voice + vision + self-learning Tanglish AI companion.",
    version="5.0.0",
    lifespan=lifespan,
)


def verify_echo_pin(x_echo_pin: str | None = Header(default=None, alias="X-Echo-Pin")) -> None:
    """Protect action endpoints with X-Echo-Pin when ECHO_PIN is configured."""
    if not ECHO_PIN:
        return
    if not x_echo_pin or not secrets.compare_digest(x_echo_pin.strip(), ECHO_PIN):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing Echo PIN machi! Correct PIN enter pannu.",
        )


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_client: genai.Client | None = (
    genai.Client(api_key=GEMINI_API_KEY) if IS_API_KEY_CONFIGURED else None
)


class AskRequest(BaseModel):
    text: str = Field(
        ...,
        min_length=1,
        description="Natural language command in Tanglish or English.",
        examples=["laptop-la calculator open pannu da"],
    )
    session_id: str | None = Field(
        default=None,
        description="Optional chat session ID to persist messages into.",
    )


class AskResponse(BaseModel):
    reply: str = Field(..., description="Echo's casual, friendly Tanglish response.")
    session_id: str | None = Field(default=None, description="Persisted chat session ID.")
    tool_used: str | None = Field(default=None, description="Tool(s) invoked during this turn.")
    action: str | None = Field(default=None, description="Human-readable action summary.")
    action_status: str | None = Field(
        default=None,
        description="'verified' | 'partial' | 'failed' | None",
    )


class VoiceAskResponse(BaseModel):
    transcript: str = Field(..., description="Tanglish transcript recognized from audio.")
    reply: str = Field(..., description="Echo's casual, friendly Tanglish response.")
    audio_base64: str = Field(..., description="Base64-encoded MP3 audio of Echo's spoken reply.")
    audio_mime: str = Field(default="audio/mpeg", description="MIME type of the returned audio.")
    session_id: str | None = Field(default=None, description="Persisted chat session ID.")
    tool_used: str | None = Field(default=None, description="Tool(s) invoked during this turn.")
    action: str | None = Field(default=None, description="Human-readable action summary.")
    action_status: str | None = Field(
        default=None,
        description="'verified' | 'partial' | 'failed' | None",
    )


_WINDOWS_ACTION_LABELS = {
    "wifi": "Opened Wi-Fi Settings",
    "bluetooth": "Opened Bluetooth Settings",
    "sound": "Opened Sound Settings",
    "volume_mixer": "Opened Volume Mixer",
    "display": "Opened Display Settings",
    "battery": "Opened Battery Settings",
    "calculator": "Opened Calculator",
    "camera": "Opened Camera",
    "store": "Opened Microsoft Store",
    "explorer": "Opened File Explorer",
    "photos": "Opened Photos",
    "clock": "Opened Clock",
    "paint": "Opened Paint",
    "notepad": "Opened Notepad",
    "task_manager": "Opened Task Manager",
    "mic_privacy": "Opened Mic Privacy Settings",
    "windows_update": "Opened Windows Update",
    "windows_security": "Opened Windows Security",
    "settings": "Opened Settings",
}


def _format_tool_action(name: str, args: dict) -> str:
    if name == "open_windows_action":
        key = str(args.get("action_name", "")).lower().strip().replace(" ", "_")
        return _WINDOWS_ACTION_LABELS.get(key, f"Opened {args.get('action_name', 'Windows action')}")
    if name == "list_open_windows":
        return "Listed Open Windows"
    if name == "focus_window":
        return f"Focused '{args.get('title_substring', 'window')}'"
    if name == "open_app":
        return f"Launched {args.get('app_name', 'App')}"
    if name == "take_screenshot_and_analyze":
        return "Analyzed Screen Vision"
    if name == "verify_screen_state":
        return "Verified Screen State"
    if name == "browser_open_and_extract":
        return f"Browsed {args.get('url', 'webpage')}"
    if name == "run_terminal_command":
        return f"Ran terminal: {str(args.get('command', ''))[:32]}"
    if name == "type_text":
        return "Typed text on screen"
    if name == "click_on_screen":
        return f"Clicked ({args.get('x', '?')}, {args.get('y', '?')})"
    if name == "press_hotkey":
        keys = args.get("keys") or []
        return f"Pressed {'+'.join(str(k) for k in keys)}"
    if name == "play_youtube":
        return f"Playing on YouTube: {args.get('query', '')}".strip(": ")
    if name == "open_gmail":
        idx = args.get("account_index", 0)
        return f"Opened Gmail (u/{idx})"
    if name == "send_whatsapp_message":
        return f"WhatsApp: {args.get('contact_or_phone', '')}".strip()
    if name == "read_clipboard":
        return "Read Clipboard"
    if name == "write_clipboard":
        return "Updated Clipboard"
    if name == "relay_to_app":
        return f"Relayed to {args.get('target_window_query', 'app')}"
    if name == "search_knowledge":
        return f"Searched Knowledge: {str(args.get('query', ''))[:24]}"
    if name == "generate_and_save_image":
        return "Generated Image"
    if name == "send_email_now":
        return f"Sent email to {args.get('to_email', '')}"
    if name == "schedule_email":
        return f"Scheduled email to {args.get('to_email', '')}"
    if name == "schedule_echo_task":
        return "Scheduled Task"
    if name == "list_scheduled_tasks":
        return "Listed Scheduled Tasks"
    if name == "cancel_scheduled_task":
        return "Cancelled Scheduled Task"
    if name == "remember_fact":
        return f"Remembered '{args.get('key', 'fact')}'"
    if name == "recall_facts":
        return "Checked Echo Memory"
    if name == "log_correction":
        return "Logged Correction"
    if name == "click_on_screen_element":
        return f"Vision-Clicked: {str(args.get('description', ''))[:26]}"
    if name == "click_whatsapp_chat_row":
        return f"Opened WhatsApp Row #{args.get('row_index', '?')}"
    if name == "type_and_press":
        return "Pasted & Sent Text"
    return f"Used {name}"


def _classify_response_status(text: str) -> str | None:
    upper = (text or "").upper()
    if any(
        tag in upper
        for tag in ("ERROR:", "FAILED:", "ABORTED:", "NOT_VERIFIED:", "CONTACT_NOT_FOUND:", "MISMATCH_ERROR:")
    ):
        return "failed"
    if any(tag in upper for tag in ("PARTIAL:", "AMBIGUOUS_CONTACT:", "FALLBACK:", "CONFIRMATION_REQUIRED:")):
        return "partial"
    if "VERIFIED:" in upper:
        return "verified"
    return None


def _extract_tool_trace(response) -> tuple[str | None, str | None, str | None]:
    """Read Gemini automatic_function_calling_history for tool names, labels, and verification status."""
    history = getattr(response, "automatic_function_calling_history", None) or []
    calls: list[tuple[str, dict]] = []
    statuses: list[str] = []

    for content in history:
        parts = getattr(content, "parts", None) or []
        for part in parts:
            fc = getattr(part, "function_call", None)
            if fc and getattr(fc, "name", None):
                calls.append((fc.name, dict(getattr(fc, "args", None) or {})))
            fr = getattr(part, "function_response", None)
            if fr is not None:
                resp_obj = getattr(fr, "response", None)
                st = _classify_response_status(str(resp_obj or ""))
                if st:
                    statuses.append(st)

    if not calls:
        return None, None, None

    tool_names: list[str] = []
    labels: list[str] = []
    for name, args in calls:
        if name not in tool_names:
            tool_names.append(name)
        label = _format_tool_action(name, args)
        if label not in labels:
            labels.append(label)

    # Worst status wins for honest badge reporting
    final_status = "verified"
    if "failed" in statuses:
        final_status = "failed"
    elif "partial" in statuses:
        final_status = "partial"
    elif not statuses:
        final_status = "verified"

    return ", ".join(tool_names), " · ".join(labels), final_status


# Rolling multi-turn conversation history (in-memory, max 12 turns = 24 messages)
MAX_HISTORY_TURNS = 12
_HISTORY_LOCK = threading.Lock()
_conversation_history: list[types.Content] = []


def _build_contents_with_history(user_text: str) -> list[types.Content]:
    with _HISTORY_LOCK:
        history_copy = list(_conversation_history)
    history_copy.append(
        types.Content(role="user", parts=[types.Part.from_text(text=user_text)])
    )
    return history_copy


def _append_history_turn(user_text: str, reply_text: str) -> None:
    with _HISTORY_LOCK:
        _conversation_history.append(
            types.Content(role="user", parts=[types.Part.from_text(text=user_text)])
        )
        _conversation_history.append(
            types.Content(role="model", parts=[types.Part.from_text(text=reply_text)])
        )
        max_messages = MAX_HISTORY_TURNS * 2
        if len(_conversation_history) > max_messages:
            del _conversation_history[:-max_messages]


# Phase 4: OpenSky ActionGuard + HybridRouter wired cleanly at execution boundary
_hybrid_router = HybridRouter(
    auto_approve=None,
    ollama_url=OLLAMA_URL,
    ollama_model=OLLAMA_MODEL,
)
_action_guard = _hybrid_router.guard
_uia_helper = PyUIAHelper()
_PENDING_LOCK = threading.Lock()
_PENDING_ACTION: dict | None = None


def _current_window_token() -> str | None:
    """Safely capture opaque foreground window token via pure-Python UIA."""
    try:
        res = _uia_helper.get_focus_info()
        if res.get("ok"):
            return (res.get("focus") or {}).get("window")
    except Exception:
        pass
    return None

_YES_WORDS = {"yes", "y", "ok", "okay", "confirm", "approved", "approve", "sari", "pannu", "yes pannu", "ok pannu"}
_NO_WORDS = {"no", "n", "cancel", "stop", "vendam", "venam", "don't", "dont", "abort"}

_PURE_CHAT_PHRASES = {
    "hi", "hey", "hello", "vanakkam", "hi echo", "hey echo", "good morning", "good night",
    "enna da pandra", "enna panra", "saptiya", "saaptiya", "thanks", "thanks machi",
    "thank you", "epdi irukka", "eppadi irukka", "bye", "bye echo", "super", "nice",
}


def _is_pure_local_chat(text: str) -> bool:
    low = (text or "").strip().lower().rstrip("?!.")
    if low in _PURE_CHAT_PHRASES:
        return True
    if any(k in low for k in ("joke sollu", "tired ah irukku", "boring ah irukku")):
        return True
    return False


def _wrap_tool_with_guard(fn):
    """Wrap a tool so ActionGuard inspects every invocation BEFORE execution."""
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def _guarded(*args, **kwargs):
        global _PENDING_ACTION
        bound = sig.bind_partial(*args, **kwargs)
        bound.apply_defaults()
        check = _action_guard.check_action(fn.__name__, dict(bound.arguments))
        if not check["allowed"]:
            prompt = _action_guard.format_confirmation_prompt(check["summary"])
            with _PENDING_LOCK:
                _PENDING_ACTION = {
                    "fn": fn,
                    "name": fn.__name__,
                    "args": args,
                    "kwargs": kwargs,
                    "summary": check["summary"],
                    "window_token": _current_window_token(),
                }
            publish_event("guard", "blocked_risky", check["summary"], status="partial")
            return f"CONFIRMATION_REQUIRED: {prompt}"
        return fn(*args, **kwargs)

    return _guarded


_GUARDED_TOOLS = [_wrap_tool_with_guard(fn) for fn in ALL_TOOLS]


def _check_pending_confirmation(user_text: str) -> tuple[str, str | None, str | None, str | None] | None:
    """If a RISKY tool is paused awaiting confirmation, handle yes/no cleanly."""
    global _PENDING_ACTION
    low = (user_text or "").strip().lower().rstrip("!.?")
    with _PENDING_LOCK:
        pending = _PENDING_ACTION
        if pending is None:
            return None
        if low in _YES_WORDS:
            _PENDING_ACTION = None
            # OpenSky stale-window guard for UI-mutating actions
            if pending["name"] in UI_MUTATING_TOOLS:
                current_token = _current_window_token()
                if is_window_token_stale(pending.get("window_token"), current_token):
                    publish_event("guard", "stale_window_abort", pending["summary"], status="failed")
                    return (
                        format_stale_window_message(),
                        pending["name"],
                        "Stale Window Cancelled",
                        "failed",
                    )
            try:
                result = pending["fn"](*pending["args"], **pending["kwargs"])
                st = _classify_response_status(str(result)) or "verified"
                publish_event("guard", "confirmed_exec", pending["summary"], status=st)
                return (f"Done machi! {result}", pending["name"], pending["summary"], st)
            except Exception as exc:
                return (f"Aiyo machi, fail aagiduchu: {exc}", pending["name"], pending["summary"], "failed")
        if low in _NO_WORDS:
            _PENDING_ACTION = None
            publish_event("guard", "cancelled_risky", pending["summary"], status="info")
            return (f"Sari machi, cancel panniten ({pending['summary']}).", pending["name"], "Cancelled", "partial")
    return None


def _run_echo_agent(user_text: str) -> tuple[str, str | None, str | None, str | None]:
    """Shared Echo agent runner using HybridRouter + ActionGuard-wrapped tools + multi-turn history."""
    # 1. Handle pending yes/no confirmation for paused RISKY action
    pending_res = _check_pending_confirmation(user_text)
    if pending_res is not None:
        _append_history_turn(user_text, pending_res[0])
        return pending_res

    # 2. Classify via HybridRouter
    decision = _hybrid_router.route_request(text=user_text)
    if decision["route"] == "LOCAL_CHAT" and _is_pure_local_chat(user_text) and is_ollama_available():
        local_res = _hybrid_router.call_local_chat(user_text)
        if local_res.get("ok") and local_res.get("reply"):
            reply_text = local_res["reply"]
            _append_history_turn(user_text, reply_text)
            publish_event("hybrid_router", "local_chat", f"echo-tanglish: {user_text[:40]}", status="verified")
            return reply_text, "echo-tanglish", "Local Chat (echo-tanglish)", "verified"

    assert _client is not None
    contents = _build_contents_with_history(user_text)
    response = _client.models.generate_content(
        model=GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=build_system_instruction(user_text),
            tools=_GUARDED_TOOLS,
            temperature=0.25,
            max_output_tokens=320,
        ),
    )
    tool_used, action_label, action_status = _extract_tool_trace(response)
    reply_text = (response.text or "").strip() or "Done mapla! Task mudichitten, vera edhavadhu venuma?"
    _append_history_turn(user_text, reply_text)
    if action_label:
        publish_event("agent", "tool_action", action_label, status=action_status or "verified")
    return reply_text, tool_used, action_label, action_status


@app.get("/", tags=["Health"])
def health_check() -> dict:
    """Health check returning a friendly Tanglish status message."""
    return {
        "status": "online",
        "assistant": "EchoDriver (Echo Skydive)",
        "version": "5.0.0",
        "model": GEMINI_MODEL,
        "tts_voice": TTS_VOICE,
        "os": OS_NAME,
        "tools_count": len(ALL_TOOLS),
        "gemini_ready": IS_API_KEY_CONFIGURED,
        "pin_required": bool(ECHO_PIN),
        "ui_url": "/app",
        "message": (
            "Vanakkam mapla! Echo ready-a irukken, sollu enna pannanum?"
            if IS_API_KEY_CONFIGURED
            else "Echo online-la irukken machi, aana .env file-la valid GEMINI_API_KEY set pannunga!"
        ),
    }


@app.get("/app", include_in_schema=False)
def serve_mobile_ui() -> FileResponse:
    """Serve the mobile-first Echo Command-Center PWA UI."""
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="static/index.html not found.")
    return FileResponse(str(index_path))


@app.get("/windows", tags=["Windows"], dependencies=[Depends(verify_echo_pin)])
def list_windows_endpoint() -> dict:
    """Return all currently open visible desktop windows (including background apps)."""
    windows = get_open_windows_data()
    return {"count": len(windows), "windows": windows}


class FocusWindowRequest(BaseModel):
    title: str = Field(..., min_length=1, description="Substring of the window title to focus.")


@app.post("/windows/focus", tags=["Windows"], dependencies=[Depends(verify_echo_pin)])
def focus_window_endpoint(request: FocusWindowRequest) -> dict:
    """Bring a matching open window to the foreground and verify focus."""
    result = focus_window(request.title)
    ok = result.startswith("VERIFIED:")
    return {"ok": ok, "result": result}


def _build_live_control_status() -> dict:
    windows = get_open_windows_data()
    active_win = next((w["title"] for w in windows if w.get("active")), "")
    watcher_st = get_watcher_status()
    wa_st = get_whatsapp_monitor_status()
    wa_logs = wa_st.get("recent_logs") or []
    last_wa_action = wa_logs[-1]["detail"] if wa_logs else "Idle"
    active = bool(watcher_st.get("enabled") and wa_st.get("enabled"))
    online = is_online()
    return {
        "active": active,
        "network_mode": "online" if online else "offline",
        "ollama_available": is_ollama_available(),
        "offline_queue_count": get_offline_queue_count(),
        "active_window": active_win or "(none)",
        "window_count": len(windows),
        "scheduler_running": bool(scheduler.running),
        "watcher": watcher_st,
        "whatsapp_monitor": wa_st,
        "last_wa_action": last_wa_action,
    }


@app.get("/live-control/status", tags=["Live Control"], dependencies=[Depends(verify_echo_pin)])
def live_control_status_endpoint() -> dict:
    """Return unified status for Full Live Control mode."""
    return _build_live_control_status()


@app.get("/world-state", tags=["Live Control"], dependencies=[Depends(verify_echo_pin)])
def world_state_endpoint() -> dict:
    """Return Echo unified Event Bus & live world-state snapshot."""
    return get_live_world_state()


@app.post("/self-learn/run", tags=["Learning"], dependencies=[Depends(verify_echo_pin)])
def self_learn_run_endpoint() -> dict:
    """Run the daily auto-learning cycle on demand and update data/learned_rules.json."""
    result = run_daily_learning_cycle()
    publish_event("self_learner", "daily_run", f"Reviewed {result['messages_reviewed']} msgs, +{result['new_rules_added']} rules", status="verified")
    return result


@app.get("/self-learn/rules", tags=["Learning"], dependencies=[Depends(verify_echo_pin)])
def self_learn_rules_endpoint() -> dict:
    """Return currently saved learned rules & contact aliases."""
    return load_learned_rules()


@app.post("/live-control/start", tags=["Live Control"], dependencies=[Depends(verify_echo_pin)])
def live_control_start_endpoint() -> dict:
    """Atomically enable WindowWatcher, WhatsAppMonitor, and Scheduler."""
    start_scheduler()
    start_watcher(force=True)
    start_whatsapp_monitor()
    publish_event("live_control", "start", "Full Live Control enabled", status="verified")
    return _build_live_control_status()


@app.post("/live-control/stop", tags=["Live Control"], dependencies=[Depends(verify_echo_pin)])
def live_control_stop_endpoint() -> dict:
    """Atomically stop WindowWatcher and WhatsAppMonitor."""
    stop_watcher()
    stop_whatsapp_monitor()
    publish_event("live_control", "stop", "Full Live Control stopped", status="info")
    return _build_live_control_status()


@app.get("/watcher", tags=["Watcher"], dependencies=[Depends(verify_echo_pin)])
def watcher_status_endpoint() -> dict:
    """Return background window watcher status and recent notable events."""
    return get_watcher_status()


@app.post("/watcher/toggle", tags=["Watcher"], dependencies=[Depends(verify_echo_pin)])
def watcher_toggle_endpoint(enable: bool = True) -> dict:
    """Enable or disable the lightweight background window watcher."""
    if enable:
        start_watcher(force=True)
    else:
        stop_watcher()
    return get_watcher_status()


@app.get("/sessions", tags=["Sessions"], dependencies=[Depends(verify_echo_pin)])
def get_sessions_endpoint() -> dict:
    """List saved persistent chat sessions ordered by most recent."""
    sessions = list_sessions()
    return {"count": len(sessions), "sessions": sessions}


@app.post("/sessions/new", tags=["Sessions"], dependencies=[Depends(verify_echo_pin)])
def create_session_endpoint() -> dict:
    """Create a fresh persistent chat session and clear rolling model history."""
    with _HISTORY_LOCK:
        _conversation_history.clear()
    return create_session("New Chat")


@app.get("/sessions/{session_id}", tags=["Sessions"], dependencies=[Depends(verify_echo_pin)])
def get_session_endpoint(session_id: str) -> dict:
    """Fetch a saved chat session and all its persisted messages."""
    sess = get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
    return sess


@app.delete("/sessions/{session_id}", tags=["Sessions"], dependencies=[Depends(verify_echo_pin)])
def delete_session_endpoint(session_id: str) -> dict:
    """Delete a saved chat session and its messages."""
    deleted = delete_session(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
    return {"status": "deleted", "session_id": session_id}


@app.get("/whatsapp-monitor/status", tags=["WhatsApp"], dependencies=[Depends(verify_echo_pin)])
def wa_monitor_status_endpoint() -> dict:
    """Return strict-isolation WhatsApp auto-reply monitor status."""
    return get_whatsapp_monitor_status()


@app.post("/whatsapp-monitor/toggle", tags=["WhatsApp"], dependencies=[Depends(verify_echo_pin)])
def wa_monitor_toggle_endpoint(enable: bool = True) -> dict:
    """Toggle the strict-isolation WhatsApp auto-reply monitor ON/OFF."""
    if enable:
        return start_whatsapp_monitor()
    return stop_whatsapp_monitor()


@app.post("/reset", tags=["Assistant"], dependencies=[Depends(verify_echo_pin)])
def reset_conversation() -> dict:
    """Clear the rolling in-memory conversation history (keeps data/echo_memory.json intact)."""
    with _HISTORY_LOCK:
        cleared = len(_conversation_history) // 2
        _conversation_history.clear()
    return {
        "status": "ok",
        "cleared_turns": cleared,
        "reply": "Fresh start machi! Old chat history clear panniten, persistent memory safe-a irukku.",
    }


@app.post(
    "/ask",
    response_model=AskResponse,
    tags=["Assistant"],
    dependencies=[Depends(verify_echo_pin)],
)
def ask_echo(request: AskRequest) -> AskResponse:
    """Process a Tanglish/English text command through Gemini with ALL_TOOLS."""
    if _client is None:
        raise HTTPException(
            status_code=503,
            detail="GEMINI_API_KEY not configured. Copy .env.example to .env and add your real API key, machi!",
        )

    user_text = request.text.strip()
    if not user_text:
        raise HTTPException(status_code=400, detail="Empty command anupadha machi, edhavadhu sollu!")

    sid = ensure_session(request.session_id)
    append_message(sid, "user", user_text)

    if _client is None or not is_online():
        reply_text, tool_used, action_label, action_status = handle_offline_command(user_text)
        append_message(sid, "echo", reply_text, tool_used, action_label, action_status)
        return AskResponse(
            reply=reply_text,
            session_id=sid,
            tool_used=tool_used,
            action=action_label,
            action_status=action_status,
        )

    try:
        reply_text, tool_used, action_label, action_status = _run_echo_agent(user_text)
        append_message(sid, "echo", reply_text, tool_used, action_label, action_status)
        return AskResponse(
            reply=reply_text,
            session_id=sid,
            tool_used=tool_used,
            action=action_label,
            action_status=action_status,
        )
    except Exception as exc:
        if is_network_error(exc):
            reply_text, tool_used, action_label, action_status = handle_offline_command(user_text)
            append_message(sid, "echo", reply_text, tool_used, action_label, action_status)
            return AskResponse(
                reply=reply_text,
                session_id=sid,
                tool_used=tool_used,
                action=action_label,
                action_status=action_status,
            )
        raise HTTPException(
            status_code=500,
            detail=f"Aiyo machi, oru chinna issue: {exc}",
        ) from exc


@app.post(
    "/voice-ask",
    response_model=VoiceAskResponse,
    tags=["Voice"],
    dependencies=[Depends(verify_echo_pin)],
)
async def voice_ask_echo(
    audio: UploadFile = File(...),
    session_id: str | None = Form(default=None),
) -> VoiceAskResponse:
    """Accept Tanglish audio, transcribe via Gemini, run Echo agent, and return MP3 voice reply."""
    if _client is None:
        raise HTTPException(
            status_code=503,
            detail="GEMINI_API_KEY not configured. Copy .env.example to .env and add your real API key, machi!",
        )

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Audio file empty-a irukku machi, thirumba pesu!")

    mime_type = infer_mime_type(audio.filename, audio.content_type)
    sid = ensure_session(session_id)

    if _client is None or not is_online():
        reply_text = (
            "Internet offline-la irukku machi — voice transcription-ku online venum. "
            "Text box-la local commands (Calculator/Wi-Fi/Windows/Knowledge) use pannu!"
        )
        return VoiceAskResponse(
            transcript="(offline mode)",
            reply=reply_text,
            audio_base64="",
            audio_mime="audio/mpeg",
            session_id=sid,
            tool_used="offline_brain",
            action="Offline • Local Mode",
            action_status="partial",
        )

    try:
        transcript = apply_tanglish_fixes(
            transcribe_tanglish_audio(_client, audio_bytes, mime_type)
        )
        if not transcript:
            reply_text = "Sari-a kekkala mapla, konjam satham-a thirumba sollu!"
            mp3_bytes = await synthesize_speech_mp3(reply_text)
            return VoiceAskResponse(
                transcript="(unclear audio)",
                reply=reply_text,
                audio_base64=base64.b64encode(mp3_bytes).decode("ascii"),
                session_id=sid,
            )

        append_message(sid, "user", transcript)
        reply_text, tool_used, action_label, action_status = _run_echo_agent(transcript)
        append_message(sid, "echo", reply_text, tool_used, action_label, action_status)
        mp3_bytes = await synthesize_speech_mp3(reply_text)
        audio_b64 = base64.b64encode(mp3_bytes).decode("ascii") if mp3_bytes else ""

        return VoiceAskResponse(
            transcript=transcript,
            reply=reply_text,
            audio_base64=audio_b64,
            audio_mime="audio/mpeg",
            session_id=sid,
            tool_used=tool_used,
            action=action_label,
            action_status=action_status,
        )
    except Exception as exc:
        if is_network_error(exc):
            reply_text, tool_used, action_label, action_status = handle_offline_command("")
            return VoiceAskResponse(
                transcript="(network drop)",
                reply="Internet drop aagiduchu machi — Offline Local Mode active!",
                audio_base64="",
                audio_mime="audio/mpeg",
                session_id=sid,
                tool_used="offline_brain",
                action="Offline • Local Mode",
                action_status="partial",
            )
        raise HTTPException(
            status_code=500,
            detail=f"Aiyo machi, voice process panna mudiyala: {exc}",
        ) from exc
