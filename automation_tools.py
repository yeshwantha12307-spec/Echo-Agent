"""Universal Laptop Control tools for EchoDriver (Phase 3).

Provides:
- Screen Vision: `take_screenshot_and_analyze` (Pillow/PyAutoGUI + Gemini 2.5 Flash)
- GUI Control: `click_on_screen`, `type_text`, `press_hotkey`, `open_app`
- Browser Automation: `browser_open_and_extract` (Playwright Chromium)

Safety:
- `pyautogui.FAILSAFE = True` — moving the mouse to the top-left corner (0, 0)
  immediately aborts any PyAutoGUI action.
- Short pause (`PYAUTOGUI_PAUSE`) between GUI actions.
"""

import io
import os
import platform
import re
import subprocess
import time

import pyautogui
from google import genai
from google.genai import types
from PIL import ImageGrab

from config import (
    GEMINI_API_KEY,
    GEMINI_MODEL,
    IS_API_KEY_CONFIGURED,
    PLAYWRIGHT_HEADLESS,
    PYAUTOGUI_PAUSE,
)

# Safety guardrails for GUI automation
pyautogui.FAILSAFE = True
pyautogui.PAUSE = PYAUTOGUI_PAUSE

_MAX_PAGE_TEXT_CHARS = 3500
_vision_client: genai.Client | None = None

_WINDOWS_APP_MAP = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "terminal": "wt.exe",
    "powershell": "powershell.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "task manager": "taskmgr.exe",
    "chrome": "chrome",
    "edge": "msedge",
    "vscode": "code",
    "vs code": "code",
    "code": "code",
}


def _get_vision_client() -> genai.Client:
    global _vision_client
    if not IS_API_KEY_CONFIGURED:
        raise RuntimeError("GEMINI_API_KEY is not configured in .env.")
    if _vision_client is None:
        _vision_client = genai.Client(api_key=GEMINI_API_KEY)
    return _vision_client


def _capture_screen_png() -> tuple[bytes, int, int]:
    """Capture current primary screen as PNG bytes and return (bytes, width, height)."""
    try:
        image = ImageGrab.grab()
    except Exception:
        image = pyautogui.screenshot()
    width, height = image.size
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue(), width, height


def take_screenshot_and_analyze(question: str) -> str:
    """Capture the current laptop screen and analyze what is visible using Gemini Vision.

    Args:
        question: What to inspect on the screen (active window, errors, buttons, text, coordinates, etc.).

    Returns:
        A concise description answering the question based on the live screenshot.
    """
    try:
        png_bytes, width, height = _capture_screen_png()
        client = _get_vision_client()
        prompt = (
            f"This is a live screenshot of the user's laptop ({width}x{height} px). "
            f"Answer the following question accurately and concisely. "
            f"Mention visible windows, text, errors, or approximate pixel coordinates (x, y) if relevant.\n\n"
            f"Question: {question}"
        )
        image_part = types.Part.from_bytes(data=png_bytes, mime_type="image/png")
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[prompt, image_part],
            config=types.GenerateContentConfig(temperature=0.2),
        )
        return (response.text or "").strip() or "Screenshot edukka mudinchudhu, aana analysis empty-a irukku."
    except pyautogui.FailSafeException:
        return "ABORTED: PyAutoGUI failsafe triggered (mouse moved to top-left corner)."
    except Exception as exc:
        return f"ERROR: Screenshot analysis failed: {exc}"


def click_on_screen(x: int, y: int, button: str = "left", double: bool = False) -> str:
    """Move the mouse to (x, y) and click on the laptop screen.

    Args:
        x: Horizontal pixel coordinate.
        y: Vertical pixel coordinate.
        button: Mouse button ('left', 'right', or 'middle').
        double: If True, performs a double-click.
    """
    btn = (button or "left").strip().lower()
    if btn not in ("left", "right", "middle"):
        return f"ERROR: Unsupported mouse button '{button}'. Use 'left', 'right', or 'middle'."

    try:
        pyautogui.moveTo(x, y, duration=0.15)
        if double:
            pyautogui.doubleClick(x=x, y=y, button=btn)
            return f"Double-clicked ({btn}) at ({x}, {y})."
        pyautogui.click(x=x, y=y, button=btn)
        return f"Clicked ({btn}) at ({x}, {y})."
    except pyautogui.FailSafeException:
        return "ABORTED: PyAutoGUI failsafe triggered (mouse moved to top-left corner)."
    except Exception as exc:
        return f"ERROR: Click failed: {exc}"


def type_text(text: str, press_enter: bool = False) -> str:
    """Type text into the currently focused desktop window.

    Args:
        text: The text string to type.
        press_enter: Whether to press Enter after typing.
    """
    if text is None:
        return "ERROR: No text provided."
    try:
        pyautogui.write(text, interval=0.02)
        if press_enter:
            pyautogui.press("enter")
        suffix = " and pressed Enter" if press_enter else ""
        return f"Typed text ({len(text)} chars){suffix}."
    except pyautogui.FailSafeException:
        return "ABORTED: PyAutoGUI failsafe triggered (mouse moved to top-left corner)."
    except Exception as exc:
        return f"ERROR: Typing failed: {exc}"


def press_hotkey(keys: list[str]) -> str:
    """Press a keyboard shortcut / hotkey combination on the laptop.

    Args:
        keys: Ordered list of keys, e.g. ["ctrl", "s"], ["alt", "tab"], ["win", "d"].
    """
    if not keys:
        return "ERROR: Empty key list provided."
    cleaned = [k.strip().lower() for k in keys if k and k.strip()]
    if not cleaned:
        return "ERROR: No valid keys provided."
    try:
        if len(cleaned) == 1:
            pyautogui.press(cleaned[0])
        else:
            pyautogui.hotkey(*cleaned)
        return f"Pressed hotkey: {' + '.join(cleaned)}."
    except pyautogui.FailSafeException:
        return "ABORTED: PyAutoGUI failsafe triggered (mouse moved to top-left corner)."
    except Exception as exc:
        return f"ERROR: Hotkey failed: {exc}"


def open_app(app_name: str) -> str:
    """Open a desktop application on the host laptop (Windows-friendly with fallbacks).

    Args:
        app_name: Name of the app to launch (e.g., 'Notepad', 'Chrome', 'Calculator', 'VS Code').
    """
    raw = (app_name or "").strip()
    if not raw:
        return "ERROR: Empty app_name provided."

    key = raw.lower()
    system = platform.system().lower()

    try:
        if system == "windows":
            mapped = _WINDOWS_APP_MAP.get(key)
            if mapped:
                try:
                    os.startfile(mapped)
                    return f"Launched '{raw}' ({mapped})."
                except OSError:
                    subprocess.Popen(["cmd", "/c", "start", "", mapped], shell=False)
                    return f"Launched '{raw}' via start command ({mapped})."

            # Try direct os.startfile (works for installed protocols/aliases/paths)
            try:
                os.startfile(raw)
                return f"Launched '{raw}'."
            except OSError:
                pass

            # Fallback: Windows Start menu search
            pyautogui.press("win")
            time.sleep(0.35)
            pyautogui.write(raw, interval=0.02)
            time.sleep(0.35)
            pyautogui.press("enter")
            return f"Triggered Start menu launch for '{raw}'."

        if system == "darwin":
            subprocess.Popen(["open", "-a", raw])
            return f"Launched '{raw}' on macOS."

        subprocess.Popen([raw.lower()])
        return f"Launched '{raw}' on Linux."

    except pyautogui.FailSafeException:
        return "ABORTED: PyAutoGUI failsafe triggered (mouse moved to top-left corner)."
    except Exception as exc:
        return f"ERROR: Could not open '{raw}': {exc}"


def _extract_search_query(instruction: str) -> str | None:
    """Extract a search query from a simple instruction like 'search for Python FastAPI'."""
    if not instruction:
        return None
    match = re.search(
        r"(?:search(?:\s+for)?|find|look\s+up)\s+['\"]?(.+?)['\"]?$",
        instruction.strip(),
        flags=re.IGNORECASE,
    )
    return match.group(1).strip() if match else None


def browser_open_and_extract(url: str, instruction: str = "") -> str:
    """Open a webpage in Playwright Chromium, optionally perform a search, and return title + text summary.

    Args:
        url: The full URL to open (https:// will be added if missing).
        instruction: Optional simple instruction (e.g., "search for Gemini API docs").
    """
    target_url = (url or "").strip()
    if not target_url:
        return "ERROR: Empty URL provided."
    if not re.match(r"^https?://", target_url, flags=re.IGNORECASE):
        target_url = f"https://{target_url}"

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "ERROR: Playwright is not installed. Run: pip install playwright && playwright install chromium"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=PLAYWRIGHT_HEADLESS)
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1200)

            search_query = _extract_search_query(instruction)
            if search_query:
                search_selectors = [
                    "input[type='search']",
                    "input[name='q']",
                    "input[name='search_query']",
                    "textarea[name='q']",
                    "input[placeholder*='Search' i]",
                ]
                for selector in search_selectors:
                    loc = page.locator(selector).first
                    if loc.count() > 0 and loc.is_visible():
                        loc.fill(search_query)
                        loc.press("Enter")
                        page.wait_for_load_state("domcontentloaded", timeout=15000)
                        page.wait_for_timeout(1500)
                        break

            title = page.title() or "(no title)"
            final_url = page.url
            body_text = page.inner_text("body") if page.locator("body").count() > 0 else ""
            cleaned_text = re.sub(r"\s+", " ", body_text).strip()
            if len(cleaned_text) > _MAX_PAGE_TEXT_CHARS:
                cleaned_text = f"{cleaned_text[:_MAX_PAGE_TEXT_CHARS]}... [truncated]"

            browser.close()
            return (
                f"title: {title}\n"
                f"url: {final_url}\n"
                f"content_summary:\n{cleaned_text}"
            )
    except Exception as exc:
        return f"ERROR: Browser automation failed: {exc}"


AUTOMATION_TOOLS = [
    take_screenshot_and_analyze,
    click_on_screen,
    type_text,
    press_hotkey,
    open_app,
    browser_open_and_extract,
]
