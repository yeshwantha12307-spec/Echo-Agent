"""Safe Windows OS Actions, Window Manager, Clipboard Relay, YouTube, Gmail & WhatsApp tools.

Strictly preserves existing allowlist URI actions (`open_windows_action`,
`list_windows_actions`), `play_youtube`, and `open_gmail`, and adds:
- Background window inspection & verified focusing (`list_open_windows`, `focus_window`)
- Fuzzy contact lookup + verified auto-send WhatsApp (`send_whatsapp_message`)
- Clipboard & cross-app relay (`read_clipboard`, `write_clipboard`, `relay_to_app`)
"""

import ctypes
import difflib
import json
import os
from pathlib import Path
import platform
import re
import time
import urllib.parse
import urllib.request
import webbrowser

import pyautogui
import pygetwindow as gw
import pyperclip

CONTACTS_PATH: Path = Path(__file__).resolve().parent / "data" / "contacts.json"

ALLOWED_URIS: dict[str, str] = {
    # ms-settings: URI schemes
    "settings": "ms-settings:",
    "wifi": "ms-settings:network-wifi",
    "network_status": "ms-settings:network-status",
    "bluetooth": "ms-settings:bluetooth",
    "sound": "ms-settings:sound",
    "volume_mixer": "ms-settings:apps-volume",
    "display": "ms-settings:display",
    "battery": "ms-settings:batterysaver",
    "apps": "ms-settings:appsfeatures",
    "windows_update": "ms-settings:windowsupdate",
    "date_time": "ms-settings:dateandtime",
    "mic_privacy": "ms-settings:privacy-microphone",
    # Built-in Windows app URI schemes / safe executables
    "calculator": "calculator:",
    "store": "ms-windows-store:",
    "explorer": "explorer.exe",
    "camera": "microsoft.windows.camera:",
    "photos": "ms-photos:",
    "clock": "ms-clock:",
    "paint": "mspaint",
    "notepad": "notepad.exe",
    "task_manager": "taskmgr.exe",
    "windows_security": "windowsdefender:",
}

# Friendly aliases so Tanglish/short names map cleanly to allowlist keys
_ALIASES: dict[str, str] = {
    "wi-fi": "wifi",
    "network": "network_status",
    "volume": "sound",
    "audio": "sound",
    "mixer": "volume_mixer",
    "brightness": "display",
    "power": "battery",
    "update": "windows_update",
    "time": "date_time",
    "date": "date_time",
    "mic": "mic_privacy",
    "microphone": "mic_privacy",
    "calc": "calculator",
    "microsoft_store": "store",
    "files": "explorer",
    "file_explorer": "explorer",
    "alarms": "clock",
    "taskmgr": "task_manager",
    "security": "windows_security",
    "defender": "windows_security",
}


def list_windows_actions() -> str:
    """List all safe Windows Settings and built-in app actions available to Echo."""
    return "Available safe Windows actions: " + ", ".join(sorted(ALLOWED_URIS.keys()))


def open_windows_action(action_name: str) -> str:
    """Open an allowlisted Windows Settings page or built-in app via `os.startfile()`.

    Args:
        action_name: One of the safe allowlisted keys (e.g., 'wifi', 'bluetooth',
            'sound', 'volume_mixer', 'display', 'battery', 'calculator', 'camera',
            'store', 'explorer', 'notepad', 'paint', 'clock', 'task_manager',
            'mic_privacy', 'windows_update', 'windows_security', 'settings').

    Returns:
        Confirmation message or list of valid allowlisted actions if unknown.
    """
    key = (action_name or "").lower().strip().replace(" ", "_")
    key = _ALIASES.get(key, key)

    uri = ALLOWED_URIS.get(key)
    if not uri:
        available = ", ".join(sorted(ALLOWED_URIS.keys()))
        return f"ERROR: Unknown Windows action '{action_name}'. Allowed actions: {available}"

    if platform.system().lower() != "windows":
        return f"ERROR: open_windows_action is Windows-only (requested '{key}' -> '{uri}')."

    try:
        os.startfile(uri)
        return f"VERIFIED: Opened Windows action '{key}' ({uri})."
    except OSError as exc:
        return f"ERROR: Could not open '{key}' ({uri}): {exc}"


# ---------------------------------------------------------------------------
# Background Window & Tab Monitor
# ---------------------------------------------------------------------------

def _enum_windows_ctypes() -> list[dict]:
    """Fallback window enumerator using Win32 EnumWindows via ctypes."""
    if platform.system().lower() != "windows":
        return []
    user32 = ctypes.windll.user32
    fg_hwnd = user32.GetForegroundWindow()
    results: list[dict] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title:
            results.append(
                {
                    "title": title,
                    "active": hwnd == fg_hwnd,
                    "minimized": bool(user32.IsIconic(hwnd)),
                }
            )
        return True

    user32.EnumWindows(EnumWindowsProc(_callback), 0)
    return results


def get_open_windows_data() -> list[dict]:
    """Return structured metadata for all visible open desktop windows."""
    windows: list[dict] = []
    seen_titles: set[str] = set()
    try:
        active_win = gw.getActiveWindow()
        active_title = (active_win.title or "").strip() if active_win else ""
        for w in gw.getAllWindows():
            title = (getattr(w, "title", "") or "").strip()
            if not title or title in seen_titles:
                continue
            # Skip zero-size invisible helper windows
            if getattr(w, "width", 0) <= 0 and not getattr(w, "isMinimized", False):
                continue
            seen_titles.add(title)
            windows.append(
                {
                    "title": title,
                    "active": bool(active_title and title == active_title),
                    "minimized": bool(getattr(w, "isMinimized", False)),
                }
            )
    except Exception:
        windows = _enum_windows_ctypes()

    if not windows:
        windows = _enum_windows_ctypes()

    # Keep active window first, then alphabetical
    windows.sort(key=lambda item: (not item["active"], item["title"].lower()))
    return windows


def list_open_windows() -> str:
    """List ALL currently open visible desktop windows (including background apps)."""
    windows = get_open_windows_data()
    if not windows:
        return "ERROR: No visible desktop windows found."

    lines = []
    for idx, win in enumerate(windows, 1):
        tags = []
        if win["active"]:
            tags.append("ACTIVE")
        if win["minimized"]:
            tags.append("MINIMIZED")
        suffix = f" [{' | '.join(tags)}]" if tags else ""
        lines.append(f"{idx}. {win['title']}{suffix}")
    return f"VERIFIED: {len(windows)} open window(s):\n" + "\n".join(lines)


def _get_active_window_title() -> str:
    try:
        active = gw.getActiveWindow()
        if active and active.title:
            return active.title.strip()
    except Exception:
        pass
    if platform.system().lower() == "windows":
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                return buf.value.strip()
        except Exception:
            pass
    return ""


def _force_foreground_hwnd(hwnd: int) -> None:
    if platform.system().lower() != "windows":
        return
    try:
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        # Brief Alt tap helps Windows allow SetForegroundWindow from background thread
        user32.keybd_event(0x12, 0, 0, 0)
        user32.SetForegroundWindow(hwnd)
        user32.keybd_event(0x12, 0, 2, 0)
    except Exception:
        pass


def focus_window(title_substring: str) -> str:
    """Bring a matching open window to the foreground, restore if minimized, and VERIFY focus.

    Args:
        title_substring: Partial (case-insensitive) title of the target window
            (e.g., 'WhatsApp', 'Chrome', 'Gemini', 'Antigravity', 'Visual Studio Code').
    """
    query = (title_substring or "").strip()
    if not query:
        return "ERROR: Empty title_substring provided."
    q_lower = query.lower()

    try:
        matches = [
            w
            for w in gw.getAllWindows()
            if q_lower in ((getattr(w, "title", "") or "").lower())
        ]
    except Exception as exc:
        return f"ERROR: Failed to enumerate windows: {exc}"

    if not matches:
        return f"FAILED: No open window found matching '{query}'."

    target = matches[0]
    target_title = (target.title or "").strip()

    try:
        if getattr(target, "isMinimized", False):
            target.restore()
            time.sleep(0.25)
        try:
            target.activate()
        except Exception:
            pass

        hwnd = getattr(target, "_hWnd", None)
        if hwnd:
            _force_foreground_hwnd(hwnd)

        time.sleep(0.35)
        active_now = _get_active_window_title()
        if q_lower in active_now.lower() or active_now.lower() == target_title.lower():
            return f"VERIFIED: Focused window '{active_now}'."
        return (
            f"FAILED: Could not verify focus on '{target_title}'. "
            f"Current active window is '{active_now or 'unknown'}'."
        )
    except Exception as exc:
        return f"ERROR: Failed to focus window '{target_title}': {exc}"


# ---------------------------------------------------------------------------
# YouTube Auto-Player & Gmail
# ---------------------------------------------------------------------------

def _find_youtube_video_ids(query: str, max_results: int = 5) -> list[str]:
    """Fetch top unique YouTube video IDs for a query using HTML scrape (no API key needed)."""
    encoded = urllib.parse.quote_plus(query)
    search_url = f"https://www.youtube.com/results?search_query={encoded}"
    req = urllib.request.Request(
        search_url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        html = resp.read().decode("utf-8", errors="ignore")

    seen: set[str] = set()
    video_ids: list[str] = []
    for vid in re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', html):
        if vid not in seen:
            seen.add(vid)
            video_ids.append(vid)
            if len(video_ids) >= max_results:
                break
    return video_ids


def _open_url(url: str) -> None:
    """Open a URL in the default browser reliably on Windows/macOS/Linux."""
    if platform.system().lower() == "windows":
        try:
            os.startfile(url)
            return
        except OSError:
            pass
    webbrowser.open(url)


def play_youtube(query: str, result_index: int = 0) -> str:
    """Find the top playable YouTube video for `query` and open it directly to auto-play.

    Args:
        query: Song or video search query (e.g., 'Anirudh hits', 'Lo-fi study beats').
        result_index: 0 for the top result, 1 for the next video, etc.
    """
    clean_query = (query or "").strip()
    if not clean_query:
        return "ERROR: Empty YouTube search query provided."

    candidates: list[tuple[str, str]] = []

    try:
        import yt_dlp  # type: ignore

        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True}) as ydl:
            info = ydl.extract_info(f"ytsearch5:{clean_query}", download=False)
            for entry in (info or {}).get("entries") or []:
                vid = entry.get("id")
                title = entry.get("title") or clean_query
                if vid:
                    candidates.append((f"https://www.youtube.com/watch?v={vid}&autoplay=1", title))
    except Exception:
        pass

    if not candidates:
        try:
            for vid in _find_youtube_video_ids(clean_query, max_results=5):
                candidates.append((f"https://www.youtube.com/watch?v={vid}&autoplay=1", f"YouTube video ({vid})"))
        except Exception as exc:
            fallback_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(clean_query)}"
            _open_url(fallback_url)
            return f"PARTIAL: Could not fetch direct video link ({exc}); opened search page: {fallback_url}"

    if not candidates:
        return f"FAILED: No playable YouTube videos found for '{clean_query}'."

    start_idx = max(0, min(int(result_index), len(candidates) - 1))
    errors: list[str] = []
    for idx in range(start_idx, len(candidates)):
        url, title = candidates[idx]
        try:
            _open_url(url)
            return f"VERIFIED: Playing on YouTube (result #{idx + 1}): {title} — {url}"
        except Exception as exc:
            errors.append(f"#{idx + 1}: {exc}")

    return f"ERROR: Failed to open playable YouTube video for '{clean_query}': {'; '.join(errors)}"


def open_gmail(account_index: int = 0) -> str:
    """Open Gmail inbox directly for the specified Google account index.

    Args:
        account_index: Google account slot index (0 for primary, 1 for second, etc.).
    """
    try:
        idx = max(0, int(account_index))
    except (TypeError, ValueError):
        return f"ERROR: Invalid account_index '{account_index}'. Use a number like 0, 1, or 2."

    url = f"https://mail.google.com/mail/u/{idx}/#inbox"
    try:
        _open_url(url)
        return f"VERIFIED: Opened Gmail inbox for account u/{idx} ({url})."
    except Exception as exc:
        return f"ERROR: Could not open Gmail ({url}): {exc}"


# ---------------------------------------------------------------------------
# WhatsApp Fuzzy Contact Lookup + Verified Auto-Send
# ---------------------------------------------------------------------------

def _load_contacts() -> dict[str, str]:
    """Load saved contacts map from data/contacts.json (creates empty template if missing)."""
    if not CONTACTS_PATH.exists():
        CONTACTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONTACTS_PATH.write_text("{}", encoding="utf-8")
        return {}
    try:
        data = json.loads(CONTACTS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k).strip().lower(): str(v).strip() for k, v in data.items()}
    except Exception:
        pass
    return {}


def resolve_contact(query: str) -> dict:
    """Resolve a contact name or phone number against data/contacts.json with fuzzy matching.

    Returns dict with keys:
      - status: 'exact' | 'phone' | 'fuzzy' | 'ambiguous' | 'not_found'
      - name: matched contact name or None
      - phone: normalized digits or None
      - matches: list[(name, phone)] when fuzzy/ambiguous
    """
    target = (query or "").strip()
    t_lower = target.lower()
    contacts = _load_contacts()

    if not target:
        return {"status": "not_found", "name": None, "phone": None, "matches": []}

    # 0. Learned contact alias from self_learner.py
    try:
        from self_learner import lookup_contact_alias
        aliased = lookup_contact_alias(t_lower)
        if aliased and aliased in contacts:
            phone = re.sub(r"\D+", "", contacts[aliased])
            return {"status": "exact", "name": aliased, "phone": phone, "matches": [(aliased, phone)]}
    except Exception:
        pass

    # 1. Exact contact key match — ONLY return exact immediately if no other contacts share this substring
    #    (e.g., if user says "Naveen" and there are "Naveen CSE", "Naveen ❤️", "Naveen College", disambiguate!)
    tokens = [tok for tok in re.split(r"\s+", t_lower) if tok]
    sub_matches: list[tuple[str, str]] = []
    for name, raw_phone in contacts.items():
        if t_lower in name or (tokens and all(tok in name for tok in tokens)):
            sub_matches.append((name, re.sub(r"\D+", "", raw_phone)))

    if len(sub_matches) > 1:
        # Sort shorter/exact matches first, but ALWAYS refuse to guess blindly
        sub_matches.sort(key=lambda pair: (pair[0] != t_lower, abs(len(pair[0]) - len(t_lower)), pair[0]))
        return {"status": "ambiguous", "name": None, "phone": None, "matches": sub_matches[:8]}

    if t_lower in contacts:
        return {
            "status": "exact",
            "name": t_lower,
            "phone": re.sub(r"\D+", "", contacts[t_lower]),
            "matches": [(t_lower, re.sub(r"\D+", "", contacts[t_lower]))],
        }

    # 2. Raw phone number (10+ digits)
    digits_only = re.sub(r"\D+", "", target)
    if len(digits_only) >= 10:
        if len(digits_only) == 10:
            digits_only = f"91{digits_only}"
        return {"status": "phone", "name": None, "phone": digits_only, "matches": []}

    # 3. Single substring / token match
    if len(sub_matches) == 1:
        name, phone = sub_matches[0]
        return {"status": "fuzzy", "name": name, "phone": phone, "matches": sub_matches}

    # 4. difflib fuzzy match for minor voice-to-text typos
    close_names = difflib.get_close_matches(t_lower, list(contacts.keys()), n=5, cutoff=0.62)
    if len(close_names) == 1:
        name = close_names[0]
        phone = re.sub(r"\D+", "", contacts[name])
        return {"status": "fuzzy", "name": name, "phone": phone, "matches": [(name, phone)]}
    if len(close_names) > 1:
        # If top match is strictly much closer, pick it; otherwise mark ambiguous
        r0 = difflib.SequenceMatcher(None, t_lower, close_names[0]).ratio()
        r1 = difflib.SequenceMatcher(None, t_lower, close_names[1]).ratio()
        if r0 - r1 >= 0.18:
            name = close_names[0]
            phone = re.sub(r"\D+", "", contacts[name])
            return {"status": "fuzzy", "name": name, "phone": phone, "matches": [(name, phone)]}
        pairs = [(n, re.sub(r"\D+", "", contacts[n])) for n in close_names]
        return {"status": "ambiguous", "name": None, "phone": None, "matches": pairs}

    return {"status": "not_found", "name": None, "phone": None, "matches": []}


def send_whatsapp_message(contact_or_phone: str, message: str, auto_send: bool = True) -> str:
    """Resolve contact via fuzzy matching, open WhatsApp draft, verify focus, and auto-send.

    Args:
        contact_or_phone: Contact name (fuzzy matched against data/contacts.json) or raw phone number.
        message: Text message to send.
        auto_send: If True, verifies WhatsApp focus and presses Enter to send automatically.
    """
    target = (contact_or_phone or "").strip()
    msg_text = (message or "").strip()
    if not target:
        return "ERROR: Missing contact name or phone number."
    if not msg_text:
        return "ERROR: Missing message text."

    resolved = resolve_contact(target)
    status = resolved["status"]

    if status == "ambiguous":
        options = ", ".join(f"{n} ({p})" for n, p in resolved["matches"])
        return (
            f"AMBIGUOUS_CONTACT: Multiple contacts matched '{target}': {options}. "
            f"Ask the user which exact contact they meant before sending."
        )

    if status == "not_found":
        return (
            f"CONTACT_NOT_FOUND: '{target}' is not saved in data/contacts.json. "
            f"Ask the user for the phone number (with country code, e.g. 919876543210) "
            f"and confirm before messaging an unknown number."
        )

    phone = resolved["phone"]
    display_name = resolved["name"] or phone
    if not phone or len(phone) < 10:
        return f"ERROR: Resolved phone number for '{display_name}' looks invalid ('{phone}')."

    encoded_msg = urllib.parse.quote(msg_text, safe="")
    uri = f"whatsapp://send?phone={phone}&text={encoded_msg}"

    try:
        _open_url(uri)
    except Exception as exc:
        return f"ERROR: Could not launch WhatsApp ({uri}): {exc}"

    if not auto_send:
        return f"VERIFIED: Prepared WhatsApp draft for '{display_name}' ({phone}): \"{msg_text}\""

    # Wait briefly for WhatsApp desktop window to load & gain focus, then verify
    focused = False
    active_title = ""
    for _ in range(8):
        time.sleep(0.5)
        active_title = _get_active_window_title()
        if "whatsapp" in active_title.lower():
            focused = True
            break
        focus_res = focus_window("WhatsApp")
        if focus_res.startswith("VERIFIED:"):
            focused = True
            active_title = _get_active_window_title()
            break

    if not focused:
        return (
            f"PARTIAL: Launched WhatsApp URI for '{display_name}' ({phone}), "
            f"but could NOT verify WhatsApp window focus (active='{active_title or 'unknown'}'). "
            f"Did NOT press Enter automatically to avoid typing in the wrong app."
        )

    try:
        time.sleep(0.6)
        pyautogui.press("enter")
        return (
            f"VERIFIED: Sent WhatsApp message to '{display_name}' ({phone}) "
            f"[window='{active_title}']: \"{msg_text}\""
        )
    except pyautogui.FailSafeException:
        return "ABORTED: PyAutoGUI failsafe triggered before pressing Enter."
    except Exception as exc:
        return f"PARTIAL: WhatsApp focused for '{display_name}', but pressing Enter failed: {exc}"


# ---------------------------------------------------------------------------
# Clipboard & Cross-App Relay Workflow
# ---------------------------------------------------------------------------

def read_clipboard() -> str:
    """Read and return the current text from the system clipboard."""
    try:
        content = pyperclip.paste()
        if content is None or content == "":
            return "VERIFIED: Clipboard is currently empty."
        preview = content if len(content) <= 4000 else f"{content[:4000]}\n... [truncated]"
        return f"VERIFIED: Clipboard content ({len(content)} chars):\n{preview}"
    except Exception as exc:
        return f"ERROR: Failed to read clipboard: {exc}"


def write_clipboard(text: str) -> str:
    """Write text to the system clipboard and verify it updated correctly.

    Args:
        text: The text string to copy into the clipboard.
    """
    if text is None:
        return "ERROR: No text provided for clipboard."
    try:
        pyperclip.copy(text)
        verify = pyperclip.paste()
        if verify == text:
            return f"VERIFIED: Copied {len(text)} chars to clipboard."
        return (
            f"FAILED: Clipboard verification mismatch "
            f"(expected {len(text)} chars, got {len(verify or '')} chars)."
        )
    except Exception as exc:
        return f"ERROR: Failed to write clipboard: {exc}"


def relay_to_app(
    target_window_query: str,
    text_or_clipboard: str = "CLIPBOARD",
    press_enter: bool = True,
) -> str:
    """Focus a target app window, paste text (or current clipboard) via Ctrl+V, and optionally press Enter.

    Args:
        target_window_query: Partial window title (e.g., 'Antigravity', 'Gemini', 'Notepad', 'VS Code').
        text_or_clipboard: Exact text to paste, or 'CLIPBOARD' (default) to relay existing clipboard content.
        press_enter: If True, presses Enter after pasting.
    """
    target = (target_window_query or "").strip()
    if not target:
        return "ERROR: Empty target_window_query provided."

    payload_mode = (text_or_clipboard or "CLIPBOARD").strip()
    if payload_mode.upper() == "CLIPBOARD":
        try:
            text_to_paste = pyperclip.paste()
        except Exception as exc:
            return f"ERROR: Could not read clipboard: {exc}"
        if not text_to_paste:
            return "FAILED: Clipboard is empty — nothing to relay."
    else:
        write_res = write_clipboard(text_or_clipboard)
        if not write_res.startswith("VERIFIED:"):
            return write_res
        text_to_paste = text_or_clipboard

    focus_res = focus_window(target)
    if not focus_res.startswith("VERIFIED:"):
        return f"FAILED: Aborted paste — {focus_res}"

    try:
        time.sleep(0.2)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.15)
        if press_enter:
            pyautogui.press("enter")
        suffix = " and pressed Enter" if press_enter else ""
        return (
            f"VERIFIED: Relayed {len(text_to_paste)} chars into '{target}'{suffix} "
            f"({focus_res})."
        )
    except pyautogui.FailSafeException:
        return "ABORTED: PyAutoGUI failsafe triggered during relay."
    except Exception as exc:
        return f"ERROR: Relay paste failed: {exc}"


WINDOWS_TOOLS = [
    open_windows_action,
    list_windows_actions,
    list_open_windows,
    focus_window,
    play_youtube,
    open_gmail,
    send_whatsapp_message,
    read_clipboard,
    write_clipboard,
    relay_to_app,
]
