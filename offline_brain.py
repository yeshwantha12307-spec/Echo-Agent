"""Hybrid Online/Offline Brain & Connectivity Probe for EchoDriver.

- `is_online()` — fast cached TCP check (~1.5s timeout, cached ~10s).
- `is_ollama_available()` — optional local LLM probe (`http://127.0.0.1:11434`).
- `handle_offline_command(text)` — executes local OS actions, window focus/list,
  clipboard relay, persistent memory, and BM25 `knowledge/` RAG with ZERO internet.
"""

import json
import re
import socket
import threading
import time
import urllib.request

from config import OLLAMA_MODEL, OLLAMA_URL, ONLINE_CHECK_CACHE_SECONDS
from knowledge_rag import search_knowledge
from memory import recall_facts, remember_fact
from offline_queue import enqueue_offline_task
from tools_windows import (
    ALLOWED_URIS,
    _ALIASES,
    focus_window,
    list_open_windows,
    open_windows_action,
    read_clipboard,
    relay_to_app,
    write_clipboard,
)

_PROBE_LOCK = threading.Lock()
_ONLINE_CACHE: tuple[float, bool] = (0.0, True)
_OLLAMA_CACHE: tuple[float, bool] = (0.0, False)
_fail_count: int = 0
_ONLINE_CACHE_TTL: float = 30.0
_OFFLINE_CACHE_TTL: float = 8.0
_FAIL_THRESHOLD: int = 3

_NETWORK_ERROR_HINTS = (
    "connection",
    "timeout",
    "timed out",
    "name or service not known",
    "getaddrinfo",
    "network is unreachable",
    "nodename nor servname",
    "dns",
    "offline",
    "unavailable",
)


def is_online(force_refresh: bool = False) -> bool:
    """TCP-first multi-probe connectivity check with 3-strike hysteresis & sticky cache.

    - Caches True for 30s and False for 8s (fast recovery when internet returns).
    - Requires 3 consecutive full probe failures before flipping True -> False.
    """
    global _ONLINE_CACHE, _fail_count
    now = time.monotonic()
    with _PROBE_LOCK:
        ts, cached_val = _ONLINE_CACHE
        ttl = _ONLINE_CACHE_TTL if cached_val else _OFFLINE_CACHE_TTL
        if not force_refresh and (now - ts) < ttl:
            return cached_val

    probe_ok = False
    # 1. Fast raw TCP socket probes first (zero DNS overhead)
    for host, port in (("8.8.8.8", 53), ("1.1.1.1", 443)):
        try:
            with socket.create_connection((host, port), timeout=2.5):
                probe_ok = True
                break
        except OSError:
            continue

    # 2. HTTP HEAD fallback
    if not probe_ok:
        try:
            req = urllib.request.Request("https://www.google.com/generate_204", method="HEAD")
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                if resp.status < 500:
                    probe_ok = True
        except Exception:
            pass

    with _PROBE_LOCK:
        if probe_ok:
            _fail_count = 0
            result = True
        else:
            _fail_count += 1
            # Hysteresis: only flip online -> offline after 3 consecutive full failures
            result = False if _fail_count >= _FAIL_THRESHOLD else _ONLINE_CACHE[1]
        _ONLINE_CACHE = (time.monotonic(), result)
        return result


def is_ollama_available(force_refresh: bool = False) -> bool:
    """Check if local Ollama LLM server is reachable at OLLAMA_URL."""
    global _OLLAMA_CACHE
    now = time.monotonic()
    with _PROBE_LOCK:
        ts, cached_val = _OLLAMA_CACHE
        if not force_refresh and (now - ts) < 15.0:
            return cached_val

    available = False
    try:
        req = urllib.request.Request(f"{OLLAMA_URL}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            available = resp.status == 200
    except Exception:
        available = False

    with _PROBE_LOCK:
        _OLLAMA_CACHE = (time.monotonic(), available)
    return available


def is_network_error(exc: Exception) -> bool:
    """Heuristic check for network/timeout exceptions from Gemini SDK."""
    msg = str(exc).lower()
    return any(hint in msg for hint in _NETWORK_ERROR_HINTS)


def _ask_ollama(prompt: str) -> str | None:
    if not is_ollama_available():
        return None
    # Query /api/chat first with our fine-tuned `echo-tanglish` model, falling back to /api/generate
    chat_payload = json.dumps(
        {
            "model": OLLAMA_MODEL or "echo-tanglish",
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are Echo (EchoDriver), a fast, friendly Tamil Nadu Tanglish desktop AI assistant. "
                        "Reply in 1-2 short, casual Roman-script Tanglish sentences."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            "stream": False,
        }
    ).encode("utf-8")
    try:
        req = urllib.request.Request(
            f"{OLLAMA_URL}/api/chat",
            data=chat_payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            text = ((data.get("message") or {}).get("content") or "").strip()
            if text:
                return text
    except Exception:
        pass

    gen_payload = json.dumps(
        {
            "model": OLLAMA_MODEL or "echo-tanglish",
            "prompt": (
                "You are Echo, a friendly Tanglish AI assistant running offline on Windows. "
                "Reply in 1-2 short, casual Tanglish sentences.\n\n"
                f"User: {prompt}\nEcho:"
            ),
            "stream": False,
        }
    ).encode("utf-8")
    try:
        req = urllib.request.Request(
            f"{OLLAMA_URL}/api/generate",
            data=gen_payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            text = (data.get("response") or "").strip()
            return text or None
    except Exception:
        return None


def _match_windows_action(lower: str) -> str | None:
    # Check aliases first (longer phrases before shorter words)
    for alias in sorted(_ALIASES.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(alias)}\b", lower):
            return _ALIASES[alias]
    for key in sorted(ALLOWED_URIS.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(key.replace('_', ' '))}\b", lower) or re.search(
            rf"\b{re.escape(key)}\b", lower
        ):
            return key
    return None


def _status_from_tool_result(result: str) -> str:
    upper = (result or "").upper()
    if any(t in upper for t in ("ERROR:", "FAILED:", "ABORTED:")):
        return "failed"
    if any(t in upper for t in ("PARTIAL:", "FALLBACK:")):
        return "partial"
    return "verified"


def handle_offline_command(text: str) -> tuple[str, str | None, str | None, str]:
    """Execute supported commands locally with ZERO internet.

    Returns (reply_text, tool_used, action_label, action_status).
    """
    raw = (text or "").strip()
    lower = raw.lower()

    if not raw:
        return ("Command empty-a irukku machi! (Offline Mode)", None, None, "partial")

    # 1. List open windows
    if any(p in lower for p in ("open windows", "enna windows", "list windows", "background apps")):
        res = list_open_windows()
        return (f"{res}\n(Offline Mode)", "list_open_windows", "Listed Open Windows", _status_from_tool_result(res))

    # 2. Focus window
    focus_match = re.search(r"focus\s+(?:window\s+)?([a-z0-9 _.-]+)", lower)
    if focus_match:
        target = focus_match.group(1).strip()
        res = focus_window(target)
        return (f"{res} (Offline Mode)", "focus_window", f"Focused '{target}'", _status_from_tool_result(res))

    # 3. Clipboard read / write / relay
    if "read clipboard" in lower or "clipboard-la enna" in lower or "clipboard enna" in lower:
        res = read_clipboard()
        return (f"{res} (Offline Mode)", "read_clipboard", "Read Clipboard", _status_from_tool_result(res))

    copy_match = re.search(r"(?:copy|write clipboard)\s+['\"]?(.+?)['\"]?$", raw, flags=re.IGNORECASE)
    if copy_match and "relay" not in lower and "paste" not in lower:
        val = copy_match.group(1).strip()
        res = write_clipboard(val)
        return (f"{res} (Offline Mode)", "write_clipboard", "Updated Clipboard", _status_from_tool_result(res))

    if "relay" in lower or "paste in " in lower:
        m = re.search(r"(?:relay|paste)\s+(?:to|in)\s+([a-z0-9 _.-]+)", lower)
        if m:
            target = m.group(1).strip()
            res = relay_to_app(target, "CLIPBOARD", press_enter=True)
            return (f"{res} (Offline Mode)", "relay_to_app", f"Relayed to {target}", _status_from_tool_result(res))

    # 4. Persistent memory recall / remember
    if any(p in lower for p in ("recall", "remembered", "memory-la", "enna save pannirukka")):
        res = recall_facts("")
        return (f"{res}\n(Offline Mode)", "recall_facts", "Checked Echo Memory", "verified")

    rem_match = re.search(r"remember\s+([a-z0-9_ -]+?)\s*(?:is|=|:)\s*(.+)$", raw, flags=re.IGNORECASE)
    if rem_match:
        k, v = rem_match.group(1).strip().replace(" ", "_"), rem_match.group(2).strip()
        res = remember_fact(k, v, "offline")
        return (f"{res} (Offline Mode)", "remember_fact", f"Remembered '{k}'", "verified")

    # 5. Local Windows Settings & Built-in Apps
    matched_action = _match_windows_action(lower)
    if matched_action and any(
        verb in lower for verb in ("open", "thira", "thandhu", "launch", "start", "show", "kaattu", "podu")
    ):
        res = open_windows_action(matched_action)
        st = _status_from_tool_result(res)
        reply = (
            f"Done machi! '{matched_action}' local-a open panniten. (Offline Mode)"
            if st == "verified"
            else f"{res} (Offline Mode)"
        )
        return (reply, "open_windows_action", f"Opened {matched_action}", st)

    # 6. Local BM25 Knowledge Search
    if any(p in lower for p in ("search knowledge", "knowledge", "docs", "reference", "search ")):
        query = re.sub(r"\b(search|knowledge|docs|local|machi|da|konjam|la|pathi|sollu)\b", "", lower).strip()
        res = search_knowledge(query or raw, top_k=3)
        return (f"{res}\n(Offline Mode)", "search_knowledge", f"Searched Knowledge: {(query or raw)[:22]}", "verified")

    # 7. Internet-dependent requests -> Queue safely
    if any(p in lower for p in ("email", "gmail", "youtube", "song", "generate image", "browse", "whatsapp")):
        item = enqueue_offline_task("cloud_command", raw, reason="no_internet")
        return (
            f"Internet illa machi, aana indha task save panniten (id={item['id']}). "
            f"Connection vandhadhum replay pannalam! (Offline Mode)",
            "offline_queue",
            "Queued for Online",
            "partial",
        )

    # 8. Optional local Ollama LLM fallback
    ollama_reply = _ask_ollama(raw)
    if ollama_reply:
        return (f"{ollama_reply} (Offline Mode • Ollama)", "ollama_local", "Local Ollama Reply", "verified")

    # 9. Clean rule-based fallback
    return (
        "Internet connect illa machi — naan ippo Offline Mode-la irukken. "
        "Calculator/Wi-Fi/Sound/Display open pannalam, open windows paakkalam, "
        "clipboard relay pannalam, illana local knowledge search pannalam!",
        "offline_brain",
        "Offline Local Mode",
        "partial",
    )
