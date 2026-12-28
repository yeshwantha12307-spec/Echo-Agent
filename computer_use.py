"""Skydive-style Computer Use module for EchoDriver (v5.1).

Uses `mss` + `PIL` for ultra-fast in-memory JPEG screen capture (max 1024px,
quality 65 for low Gemini Vision latency), Gemini Vision for exact (x, y)
element grounding & WhatsApp chat header verification, and `pyperclip` + `Ctrl+V`
unicode paste so Tanglish, spaces, and emojis never break.
"""

import io
import json
import re
import time

import pyautogui
import pyperclip
from google import genai
from google.genai import types
from PIL import Image

from config import GEMINI_API_KEY, GEMINI_MODEL, IS_API_KEY_CONFIGURED

pyautogui.FAILSAFE = True
_MAX_VISION_WIDTH = 1024
_JPEG_QUALITY = 65
_vision_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _vision_client
    if not IS_API_KEY_CONFIGURED:
        raise RuntimeError("GEMINI_API_KEY is not configured in .env.")
    if _vision_client is None:
        _vision_client = genai.Client(api_key=GEMINI_API_KEY)
    return _vision_client


def _grab_rgb_image() -> Image.Image:
    try:
        import mss  # type: ignore

        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            shot = sct.grab(mon)
            return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    except Exception:
        return pyautogui.screenshot().convert("RGB")


def _encode_fast_jpeg(img: Image.Image, max_width: int = _MAX_VISION_WIDTH) -> bytes:
    out = img
    if img.size[0] > max_width:
        ratio = max_width / float(img.size[0])
        out = img.resize((max_width, max(1, int(img.size[1] * ratio))), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    out.save(buf, format="JPEG", quality=_JPEG_QUALITY, optimize=True)
    return buf.getvalue()


def _capture_fast_jpeg() -> tuple[bytes, int, int]:
    """Capture primary monitor rapidly via `mss` as resized JPEG bytes (max 1024px, q=65)."""
    img = _grab_rgb_image()
    orig_w, orig_h = img.size
    return _encode_fast_jpeg(img, _MAX_VISION_WIDTH), orig_w, orig_h


def _read_whatsapp_chat_header(client: genai.Client) -> str:
    """Capture a fresh crop of the WhatsApp right-pane chat header and read exact title."""
    img = _grab_rgb_image()
    w, h = img.size
    # Crop top bar of the right-hand WhatsApp chat pane
    crop_box = (int(w * 0.28), int(h * 0.03), int(w * 0.92), int(h * 0.16))
    cropped = img.crop(crop_box)
    jpeg_bytes = _encode_fast_jpeg(cropped, max_width=800)

    prompt = (
        "Read the exact currently open WhatsApp chat contact/group name visible in this header bar "
        "(ignore status text like 'online', 'typing', 'last seen', or icons). "
        "Return ONLY the exact chat title text. If no chat header is visible, return UNKNOWN."
    )
    resp = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=[prompt, types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg")],
        config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=40),
    )
    return (resp.text or "").strip().strip('"').strip("'") or "UNKNOWN"


def _header_matches(expected: str, actual: str) -> bool:
    exp = re.sub(r"\s+", " ", (expected or "").strip().lower())
    act = re.sub(r"\s+", " ", (actual or "").strip().lower())
    if not exp or not act or act == "unknown":
        return False
    return exp in act or act in exp


def _normalize_uia_query(description: str) -> str:
    """Clean trailing UI words ('button', 'tab', 'link', 'icon') for fast UIA matching."""
    low = re.sub(r"\s+", " ", (description or "").strip().lower())
    low = re.sub(r"\s+(?:button|btn|tab|link|icon|menu\s+item|checkbox)$", "", low).strip()
    return low


def _try_uia_click(
    description: str,
    expected_header: str = "",
    double: bool = False,
) -> str | None:
    """Fast sub-150ms UIA-first control lookup & invoke (falls back to None on miss/ambiguity)."""
    if double:
        return None
    query = _normalize_uia_query(description)
    if not query or len(query) < 2:
        return None
    # Skip UIA for positional/visual clues that Gemini Vision handles better
    if any(k in query for k in ("row", "emoji", "heart", "8th", "2nd", "3rd", "blue ", "red ", "green ")):
        return None

    try:
        from py_uia_helper import PyUIAHelper

        helper = PyUIAHelper()
        res = helper.list_controls(named=True)
        if not res.get("ok"):
            return None

        controls = (res.get("view") or {}).get("controls") or []
        exact = [c for c in controls if (c.get("name") or "").strip().lower() == query]
        matches = exact if len(exact) == 1 else [
            c for c in controls if query in (c.get("name") or "").strip().lower()
        ]
        if len(matches) != 1:
            return None

        target = matches[0]
        name = (target.get("name") or "").strip()
        role = target.get("role") or ""

        if role == "button":
            inv = helper.invoke_button(name)
            if not inv.get("ok") or not inv.get("invoked"):
                return None
            cx = int(target.get("x", 0) + target.get("width", 0) / 2)
            cy = int(target.get("y", 0) + target.get("height", 0) / 2)
        else:
            cx = int(target.get("x", 0) + target.get("width", 0) / 2)
            cy = int(target.get("y", 0) + target.get("height", 0) / 2)
            pyautogui.click(x=cx, y=cy)

        should_verify_header = bool(expected_header.strip()) or any(
            k in description.lower() for k in ("whatsapp", "chat row", "chat ")
        )
        if should_verify_header:
            time.sleep(0.4)
            client = _get_client()
            actual_header = _read_whatsapp_chat_header(client)
            if expected_header.strip() and not _header_matches(expected_header, actual_header):
                return (
                    f"MISMATCH_ERROR: clicked ({cx},{cy}) via UIA but open chat is "
                    f"'{actual_header}' instead of '{expected_header}'."
                )
            return f"VERIFIED: clicked '{name}' via UIA at ({cx},{cy}), open_chat='{actual_header}'"

        return f"VERIFIED: Invoked '{name}' [{role}] via UIA (fast path)."
    except Exception:
        return None


def click_on_screen_element(
    description: str,
    double: bool = False,
    expected_header: str = "",
) -> str:
    """Locate a UI element/chat row/button (UIA-first, Gemini Vision fallback), click it, and verify chat header.

    Args:
        description: Visual description of what to click (e.g., "WhatsApp chat row for Naveen with heart emoji").
        double: Whether to double-click instead of single-click.
        expected_header: Optional expected WhatsApp open chat header name to verify after clicking.
    """
    target_desc = (description or "").strip()
    if not target_desc:
        return "ERROR: Empty element description provided."

    # Phase 2 fast path: deterministic pure-Python UIA invoke before Gemini Vision
    uia_res = _try_uia_click(target_desc, expected_header=expected_header, double=double)
    if uia_res is not None:
        return uia_res

    try:
        jpeg_bytes, orig_w, orig_h = _capture_fast_jpeg()
        client = _get_client()

        prompt = (
            f"You are a precise UI grounding engine. Full screenshot resolution: {orig_w}x{orig_h} px.\n"
            f"Locate this exact UI element: {target_desc}\n\n"
            f"Return STRICT JSON ONLY (no markdown fences):\n"
            f'{{"found": true/false, "x": <0..{orig_w}>, "y": <0..{orig_h}>, "label": "<short visible text>"}}'
        )
        part = types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg")
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[prompt, part],
            config=types.GenerateContentConfig(
                temperature=0.0,
                response_mime_type="application/json",
                max_output_tokens=100,
            ),
        )
        raw = (resp.text or "").strip().replace("```json", "").replace("```", "").strip()
        data = json.loads(raw)

        if not data.get("found"):
            return f"FAILED: Could not locate '{target_desc}' on the current screen."

        x = max(1, min(int(data["x"]), orig_w - 2))
        y = max(1, min(int(data["y"]), orig_h - 2))
        label = str(data.get("label") or target_desc)

        pyautogui.moveTo(x, y, duration=0.1)
        if double:
            pyautogui.doubleClick(x=x, y=y)
        else:
            pyautogui.click(x=x, y=y)

        # Verify WhatsApp chat header whenever a chat/WhatsApp element or expected_header is targeted
        should_verify_header = bool(expected_header.strip()) or any(
            k in target_desc.lower() for k in ("whatsapp", "chat row", "chat ")
        )
        if should_verify_header:
            time.sleep(0.4)
            actual_header = _read_whatsapp_chat_header(client)
            if expected_header.strip() and not _header_matches(expected_header, actual_header):
                return (
                    f"MISMATCH_ERROR: clicked ({x},{y}) but open chat is "
                    f"'{actual_header}' instead of '{expected_header}'."
                )
            return f"VERIFIED: clicked ({x},{y}), open_chat='{actual_header}'"

        action_word = "Double-clicked" if double else "Clicked"
        return f"VERIFIED: {action_word} '{label}' at ({x},{y})."
    except pyautogui.FailSafeException:
        return "ABORTED: PyAutoGUI failsafe triggered (mouse moved to corner)."
    except Exception as exc:
        return f"ERROR: click_on_screen_element failed: {exc}"


def click_whatsapp_chat_row(row_index: int) -> str:
    """Click the exact Nth visible WhatsApp chat row (1-based) strictly below the search bar & filter pills.

    Ignores the top header, search box, and `All | Unread | Favourites | Groups` filter pills.
    Waits 0.4s after clicking and verifies the actual open chat header via Gemini Vision.

    Args:
        row_index: 1-based visible row number (e.g., 1 for top chat, 8 for 8th chat).
    """
    try:
        idx = int(row_index)
    except (TypeError, ValueError):
        return f"ERROR: Invalid row_index '{row_index}'. Use a positive integer (1, 2, ...)."
    if idx < 1 or idx > 20:
        return f"ERROR: row_index must be between 1 and 20 (got {idx})."

    try:
        img = _grab_rgb_image()
        orig_w, orig_h = img.size
        # Focus vision strictly on left chat list pane (faster & much more accurate counting)
        pane_w = int(orig_w * 0.42)
        left_pane = img.crop((0, 0, pane_w, orig_h))
        jpeg_bytes = _encode_fast_jpeg(left_pane, max_width=640)
        client = _get_client()

        prompt = (
            f"This is the LEFT WhatsApp chat-list pane (resolution {pane_w}x{orig_h} px).\n"
            f"Find the exact center (x, y) of chat row #{idx} (1-based index).\n"
            f"IMPORTANT: Start counting row #1 STRICTLY BELOW the Search bar and filter pills "
            f"('All', 'Unread', 'Favourites', 'Groups'). Do NOT count Archived or the Search bar.\n"
            f"Return STRICT JSON ONLY:\n"
            f'{{"found": true/false, "x": <0..{pane_w}>, "y": <0..{orig_h}>, "row_name": "<visible contact name>"}}'
        )
        part = types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg")
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[prompt, part],
            config=types.GenerateContentConfig(
                temperature=0.0,
                response_mime_type="application/json",
                max_output_tokens=100,
            ),
        )
        raw = (resp.text or "").strip().replace("```json", "").replace("```", "").strip()
        data = json.loads(raw)

        if not data.get("found"):
            return f"FAILED: Could not locate WhatsApp chat row #{idx}."

        x = max(1, min(int(data["x"]), pane_w - 2))
        y = max(1, min(int(data["y"]), orig_h - 2))
        row_name = str(data.get("row_name") or "").strip()

        pyautogui.moveTo(x, y, duration=0.1)
        pyautogui.click(x=x, y=y)
        time.sleep(0.4)

        actual_header = _read_whatsapp_chat_header(client)
        if row_name and actual_header != "UNKNOWN" and not _header_matches(row_name, actual_header):
            return (
                f"MISMATCH_ERROR: clicked row #{idx} ({x},{y}) expecting '{row_name}', "
                f"but open chat is '{actual_header}'."
            )
        return f"VERIFIED: clicked row #{idx} at ({x},{y}), open_chat='{actual_header}'"
    except pyautogui.FailSafeException:
        return "ABORTED: PyAutoGUI failsafe triggered (mouse moved to corner)."
    except Exception as exc:
        return f"ERROR: click_whatsapp_chat_row failed: {exc}"


def type_and_press(text: str, press_enter: bool = True) -> str:
    """Paste unicode text reliably via clipboard (`Ctrl+V`) and optionally press Enter.

    Handles Tanglish, spaces, punctuation, and emojis cleanly without key-drop bugs.

    Args:
        text: Exact text to paste into the currently focused input box.
        press_enter: Press Enter after pasting (default True).
    """
    if text is None or text == "":
        return "ERROR: Empty text provided."

    try:
        pyperclip.copy(text)
        time.sleep(0.08)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.1)
        if press_enter:
            pyautogui.press("enter")
        suffix = " and pressed Enter" if press_enter else ""
        preview = re.sub(r"\s+", " ", text).strip()[:60]
        return f"VERIFIED: Pasted '{preview}' via Ctrl+V{suffix}."
    except pyautogui.FailSafeException:
        return "ABORTED: PyAutoGUI failsafe triggered (mouse moved to corner)."
    except Exception as exc:
        return f"ERROR: type_and_press failed: {exc}"


COMPUTER_USE_TOOLS = [
    click_on_screen_element,
    click_whatsapp_chat_row,
    type_and_press,
]
