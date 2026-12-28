"""Native truly-transparent floating Robo Hub (`echo_bar_native.py`).

Uses built-in `tkinter` with Win32 `-transparentcolor` (`#010203`) — zero
Chromium/WebView2 GPU compositing conflicts, zero white/black boxes, instant
startup, and crisp floating Robo logo + status dot + hover controls + rounded
pill input box directly over the Windows desktop.

Preserved features:
- Single-instance Win32 mutex (`Local\\EchoDriveBarNativeSingleInstance`).
- Auto-starts `echo_bar_server.py` on `127.0.0.1:8765` in a daemon thread if
  `/api/health` is not already responding.
- Global Windows hotkeys via Win32 `RegisterHotKey`:
    * `Ctrl+Shift+E` -> Toggle show/hide + focus input pill from any app
    * `Ctrl+Shift+M` -> Show hub (if hidden) & toggle Mic recording
      (fallback to `Alt+Shift+M` / `Ctrl+Alt+M` if reserved)
- Voice recording via `sounddevice` + built-in `wave` uploaded directly to
  `POST http://127.0.0.1:8765/api/voice-ask`.
- Live Voice mode with RMS onset gate (`>= 0.055` for 4 consecutive chunks) and
  `5.0s` post-speech silence cutoff.
"""

from __future__ import annotations

from collections import deque
import ctypes
from collections import deque
import ctypes.wintypes as wintypes
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import secrets
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
import wave
import webbrowser
from pathlib import Path

from PIL import Image, ImageDraw, ImageTk

from config import (
    JARVIS_FOLLOWUP_SEC,
    JARVIS_GREETING,
    WAKE_WORD_ENABLED,
    WAKE_WORD_PHRASE,
    mask_secrets,
)
from wake_word import WakeWordListener

BASE_DIR = Path(__file__).resolve().parent
LOGO_PATH = BASE_DIR / "static" / "echo_logo.png"
TOKEN_FILE = BASE_DIR / "logs" / ".bar_session_token"


def _get_session_token() -> str:
    """Return shared per-session Bearer token for local bridge POST /api/* calls."""
    tok = os.getenv("ECHO_BAR_TOKEN", "").strip()
    if tok:
        return tok
    if TOKEN_FILE.exists():
        try:
            tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
            if tok:
                os.environ["ECHO_BAR_TOKEN"] = tok
                return tok
        except Exception:
            pass
    tok = secrets.token_urlsafe(32)
    os.environ["ECHO_BAR_TOKEN"] = tok
    return tok

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8765
SERVER_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"
HEALTH_URL = f"{SERVER_URL}/api/health"
QUERY_URL = f"{SERVER_URL}/api/query"
VOICE_URL = f"{SERVER_URL}/api/voice-ask"

# Chroma key punched out natively by tkinter `-transparentcolor` on Windows
TRANSPARENT_KEY = "#010203"
PANEL_BG = "#0f172a"
PANEL_BORDER = "#334155"
PANEL_FOCUS = "#6366f1"
TEXT_COLOR = "#f8fafc"
MUTED_COLOR = "#94a3b8"
BTN_BG = "#1e293b"
BTN_ACTIVE = "#334155"
GREEN_DOT = "#10b981"
RED_DOT = "#ef4444"
CYAN_DOT = "#06b6d4"

# Hub canvas dimensions
HUB_WIDTH = 470
LOGO_SIZE = 68

# Single-instance mutex
SINGLE_INSTANCE_MUTEX_NAME = "Local\\EchoDriveBarNativeSingleInstance"
_single_instance_handle = None
ERROR_ALREADY_EXISTS = 183

# Win32 hotkey constants
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20
VK_E = 0x45
VK_M = 0x4D
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
HOTKEY_TOGGLE_ID = 0xEC01      # Ctrl+Shift+E (secondary toggle)
HOTKEY_MIC_ID = 0xEC02         # Ctrl+Shift+M (mic / live)
HOTKEY_TOGGLE_ALT_ID = 0xEC03  # Ctrl+Alt+Space (primary zero-conflict toggle)

# Voice / Live mode settings (tuned for AirBass Earbuds / Bluetooth HFP ambient ~0.008)
SAMPLE_RATE = 16000
LIVE_RMS_THRESHOLD = 0.028
LIVE_ONSET_CHUNKS = 3
LIVE_PREROLL_CHUNKS = 5  # ~0.5s pre-roll so word onset is never clipped
LIVE_SILENCE_SEC = 5.0
MIN_CLIP_RMS = 0.012
MIN_CLIP_DURATION_SEC = 0.35


class _RotatingMaskingStream:
    """Redirect pythonw stdout/stderr to a 2MB x 3 rotating log file with secret masking."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._logger = logging.getLogger("echo.bar_native")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        if not self._logger.handlers:
            h = RotatingFileHandler(str(path), maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(h)

    def write(self, data: str) -> int:
        if not data:
            return 0
        for line in data.splitlines():
            if line.strip():
                self._logger.info(mask_secrets(line))
        return len(data)

    def flush(self) -> None:
        for h in self._logger.handlers:
            try:
                h.flush()
            except Exception:
                pass


def _ensure_pythonw_logging() -> None:
    if sys.stdout is not None and sys.stderr is not None:
        return
    stream = _RotatingMaskingStream(BASE_DIR / "logs" / "echo_bar_native.log")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def _acquire_single_instance_mutex() -> bool:
    global _single_instance_handle
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX_NAME)
        if not handle:
            return True
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        _single_instance_handle = handle
        return True
    except Exception:
        return True


def is_server_healthy(timeout: float = 0.8) -> bool:
    try:
        req = urllib.request.Request(HEALTH_URL, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _start_server_in_thread() -> threading.Thread:
    def _run() -> None:
        import uvicorn
        import echo_bar_server

        uvicorn.run(
            echo_bar_server.app,
            host=SERVER_HOST,
            port=SERVER_PORT,
            log_config=None,
            use_colors=False,
            access_log=False,
        )

    t = threading.Thread(target=_run, name="EchoBarServerThread", daemon=True)
    t.start()
    return t


def ensure_backend_ready(max_wait_sec: float = 15.0) -> bool:
    if is_server_healthy(timeout=0.5):
        return True
    _start_server_in_thread()
    deadline = time.monotonic() + max_wait_sec
    while time.monotonic() < deadline:
        if is_server_healthy(timeout=0.6):
            return True
        time.sleep(0.25)
    return False


class GlobalHotkeyListener:
    """Win32 `RegisterHotKey` listener for `Ctrl+Alt+Space`, `Ctrl+Shift+E`, and `Ctrl+Shift+M`."""

    def __init__(self, on_toggle, on_mic):
        self._on_toggle = on_toggle
        self._on_mic = on_mic
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self.alt_space_registered = False
        self.toggle_registered = False
        self.mic_registered = False
        self.mic_label = "Ctrl+Shift+M"
        self._ready = threading.Event()

    def start(self, timeout: float = 1.5) -> dict[str, bool | str]:
        if self._thread and self._thread.is_alive():
            return {
                "ctrl_alt_space": self.alt_space_registered,
                "ctrl_shift_e": self.toggle_registered,
                "mic_registered": self.mic_registered,
                "mic_hotkey": self.mic_label,
            }
        self._ready.clear()
        self._thread = threading.Thread(target=self._loop, name="EchoBarHotkeyThread", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=timeout)
        return {
            "ctrl_alt_space": self.alt_space_registered,
            "ctrl_shift_e": self.toggle_registered,
            "mic_registered": self.mic_registered,
            "mic_hotkey": self.mic_label,
        }

    def _loop(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        self.alt_space_registered = bool(
            user32.RegisterHotKey(
                None, HOTKEY_TOGGLE_ALT_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE
            )
        )
        self.toggle_registered = bool(
            user32.RegisterHotKey(
                None, HOTKEY_TOGGLE_ID, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_E
            )
        )
        for label, mods in (
            ("Ctrl+Shift+M", MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT),
            ("Alt+Shift+M", MOD_ALT | MOD_SHIFT | MOD_NOREPEAT),
            ("Ctrl+Alt+M", MOD_CONTROL | MOD_ALT | MOD_NOREPEAT),
        ):
            if user32.RegisterHotKey(None, HOTKEY_MIC_ID, mods, VK_M):
                self.mic_registered = True
                self.mic_label = label
                break
        self._ready.set()

        if not self.alt_space_registered and not self.toggle_registered and not self.mic_registered:
            return

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY:
                    try:
                        if msg.wParam in (HOTKEY_TOGGLE_ALT_ID, HOTKEY_TOGGLE_ID):
                            self._on_toggle()
                        elif msg.wParam == HOTKEY_MIC_ID:
                            self._on_mic()
                    except Exception:
                        pass
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self.alt_space_registered:
                user32.UnregisterHotKey(None, HOTKEY_TOGGLE_ALT_ID)
            if self.toggle_registered:
                user32.UnregisterHotKey(None, HOTKEY_TOGGLE_ID)
            if self.mic_registered:
                user32.UnregisterHotKey(None, HOTKEY_MIC_ID)
            self.alt_space_registered = False
            self.toggle_registered = False
            self.mic_registered = False

    def stop(self) -> None:
        if self._thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass


def _post_json(url: str, payload: dict, timeout: float = 120.0) -> dict:
    data = json.dumps(payload).encode("utf-8")
    token = _get_session_token()
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post_audio_wav(wav_bytes: bytes, timeout: float = 120.0) -> dict:
    boundary = "----EchoDriveBoundary7MA4YWxkTrZu0gW"
    token = _get_session_token()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="audio"; filename="echo_voice.wav"\r\n'
        f"Content-Type: audio/wav\r\n\r\n"
    ).encode("utf-8") + wav_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(
        VOICE_URL,
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _load_logo_photo(size: int) -> ImageTk.PhotoImage:
    """Load EchoDrive Robo logo PNG with crisp circular composite against #010203."""
    if LOGO_PATH.exists():
        img = Image.open(LOGO_PATH).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    else:
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((2, 2, size - 2, size - 2), fill=(99, 102, 241, 255))
        d.text((size // 3, size // 3), "E", fill=(255, 255, 255, 255))

    # Threshold alpha slightly so edge pixels don't halo over the chroma key
    r, g, b, a = img.split()
    a_bin = a.point(lambda p: 255 if p >= 110 else 0)
    bg = Image.new("RGB", (size, size), (1, 2, 3))
    bg.paste(img.convert("RGB"), (0, 0), mask=a_bin)
    return ImageTk.PhotoImage(bg)


def _make_rounded_rect(canvas: tk.Canvas, x1, y1, x2, y2, r, **kwargs):
    pts = [
        x1 + r, y1, x2 - r, y1,
        x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2,
        x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r,
        x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, **kwargs)


class EchoRoboHubApp:
    """Truly transparent floating tkinter Robo Hub."""

    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("EchoDrive Robo Hub")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=TRANSPARENT_KEY)
        self.root.attributes("-transparentcolor", TRANSPARENT_KEY)

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - HUB_WIDTH) // 2)
        y = max(40, int(sh * 0.20))
        self.root.geometry(f"{HUB_WIDTH}x220+{x}+{y}")

        self._visible = True
        self._busy = False
        self._recording = False
        self._live_mode = False
        self._hover = False
        self._drag_offset = (0, 0)
        self._audio_frames: list = []
        self._audio_stream = None
        self._stop_live_evt = threading.Event()
        self.hotkey: GlobalHotkeyListener | None = None

        self._build_ui()
        self._bind_events()

        self.hotkey = GlobalHotkeyListener(
            on_toggle=lambda: self.root.after(0, self.toggle_visibility),
            on_mic=lambda: self.root.after(0, self.toggle_mic_from_hotkey),
        )
        hk = self.hotkey.start()
        print(
            f"[EchoBarNative] Transparent tk Robo Hub ready | "
            f"Ctrl+Alt+Space={hk['ctrl_alt_space']} | "
            f"Ctrl+Shift+E={hk['ctrl_shift_e']} | "
            f"{hk['mic_hotkey']}={hk['mic_registered']}",
            flush=True,
        )

        self.wake_listener = WakeWordListener(
            on_wake=lambda phrase: self.root.after(0, lambda: self.on_wake_triggered(phrase)),
            phrase=WAKE_WORD_PHRASE,
            is_busy_fn=lambda: bool(self._busy or self._recording or self._live_mode),
            enabled=WAKE_WORD_ENABLED,
        )
        if WAKE_WORD_ENABLED:
            self.wake_listener.start()

        self._poll_health()

    def _build_ui(self) -> None:
        # Top row: Robo logo centerpiece + hover-reveal controls beside it
        self.top_frame = tk.Frame(self.root, bg=TRANSPARENT_KEY)
        self.top_frame.pack(pady=(6, 4))

        self.logo_photo = _load_logo_photo(LOGO_SIZE)
        self.logo_canvas = tk.Canvas(
            self.top_frame,
            width=LOGO_SIZE + 8,
            height=LOGO_SIZE + 8,
            bg=TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
            cursor="fleur",
        )
        self.logo_canvas.pack(side=tk.LEFT)
        self.logo_canvas.create_image(4, 4, image=self.logo_photo, anchor="nw")
        # Corner glowing status dot (green = Online/Ready, red = Offline/Error, cyan = Active)
        self.dot_id = self.logo_canvas.create_oval(
            LOGO_SIZE - 10, LOGO_SIZE - 10, LOGO_SIZE + 4, LOGO_SIZE + 4,
            fill=GREEN_DOT, outline=PANEL_BG, width=2,
        )

        # Hover-reveal compact controls strip
        self.ctrl_frame = tk.Frame(self.top_frame, bg=PANEL_BG, padx=6, pady=4,
                                   highlightbackground=PANEL_BORDER, highlightthickness=1)
        self.mic_btn = tk.Button(
            self.ctrl_frame, text="🎤", bg=BTN_BG, fg=CYAN_DOT, activebackground=BTN_ACTIVE,
            activeforeground="#ffffff", relief="flat", bd=0, padx=8, pady=3,
            font=("Segoe UI Emoji", 9), cursor="hand2", command=self.toggle_mic,
        )
        self.mic_btn.pack(side=tk.LEFT, padx=2)

        self.live_btn = tk.Button(
            self.ctrl_frame, text="Live", bg=BTN_BG, fg=MUTED_COLOR, activebackground=BTN_ACTIVE,
            activeforeground="#ffffff", relief="flat", bd=0, padx=8, pady=3,
            font=("Segoe UI", 9, "bold"), cursor="hand2", command=self.toggle_live_mode,
        )
        self.live_btn.pack(side=tk.LEFT, padx=2)

        self.send_btn = tk.Button(
            self.ctrl_frame, text="Send", bg=PANEL_FOCUS, fg="#ffffff", activebackground="#4f46e5",
            activeforeground="#ffffff", relief="flat", bd=0, padx=9, pady=3,
            font=("Segoe UI", 9, "bold"), cursor="hand2", command=self.submit_text,
        )
        self.send_btn.pack(side=tk.LEFT, padx=2)

        self.dash_btn = tk.Button(
            self.ctrl_frame, text="Dash", bg=BTN_BG, fg=CYAN_DOT, activebackground=BTN_ACTIVE,
            activeforeground="#ffffff", relief="flat", bd=0, padx=8, pady=3,
            font=("Segoe UI", 9, "bold"), cursor="hand2", command=self.open_dashboard,
        )
        self.dash_btn.pack(side=tk.LEFT, padx=2)

        self.quit_btn = tk.Button(
            self.ctrl_frame, text="×", bg=BTN_BG, fg=MUTED_COLOR, activebackground="#7f1d1d",
            activeforeground="#fca5a5", relief="flat", bd=0, padx=7, pady=2,
            font=("Segoe UI", 10, "bold"), cursor="hand2", command=self.quit,
        )
        self.quit_btn.pack(side=tk.LEFT, padx=(4, 0))
        # Hidden by default — revealed on hover / focus / recording / live mode

        # Slim rounded pill input box directly below the Robo logo
        self.pill_canvas = tk.Canvas(
            self.root, width=340, height=40, bg=TRANSPARENT_KEY, highlightthickness=0, bd=0
        )
        self.pill_canvas.pack(pady=(2, 4))
        self.pill_bg = _make_rounded_rect(
            self.pill_canvas, 2, 2, 338, 38, 18, fill=PANEL_BG, outline=PANEL_BORDER, width=1.5
        )
        self.entry_var = tk.StringVar()
        self.placeholder = "Ask Echo in Tanglish..."
        self.entry = tk.Entry(
            self.pill_canvas,
            textvariable=self.entry_var,
            bg=PANEL_BG,
            fg=MUTED_COLOR,
            insertbackground=TEXT_COLOR,
            relief="flat",
            bd=0,
            justify="center",
            font=("Segoe UI", 10),
        )
        self.entry.insert(0, self.placeholder)
        self.pill_canvas.create_window(170, 20, window=self.entry, width=308, height=24)

        # Reply drawer (hidden when empty)
        self.reply_frame = tk.Frame(
            self.root, bg=PANEL_BG, padx=12, pady=8,
            highlightbackground=PANEL_BORDER, highlightthickness=1,
        )
        self.reply_header = tk.Frame(self.reply_frame, bg=PANEL_BG)
        self.reply_header.pack(fill="x")
        self.reply_tag = tk.Label(
            self.reply_header, text="Echo", bg=PANEL_BG, fg=CYAN_DOT, font=("Segoe UI", 8, "bold")
        )
        self.reply_tag.pack(side=tk.LEFT)
        self.reply_close = tk.Button(
            self.reply_header, text="✕", bg=PANEL_BG, fg=MUTED_COLOR, bd=0,
            activebackground=BTN_ACTIVE, activeforeground=TEXT_COLOR,
            font=("Segoe UI", 8), cursor="hand2", command=self.hide_reply,
        )
        self.reply_close.pack(side=tk.RIGHT)
        self.reply_label = tk.Label(
            self.reply_frame, text="", bg=PANEL_BG, fg=TEXT_COLOR,
            justify="left", wraplength=350, font=("Segoe UI", 9),
        )
        self.reply_label.pack(anchor="w", pady=(4, 0))

    def _bind_events(self) -> None:
        # Drag via Robo logo
        self.logo_canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.logo_canvas.bind("<B1-Motion>", self._on_drag_move)

        # Hover reveal controls
        for w in (self.top_frame, self.logo_canvas, self.ctrl_frame, self.pill_canvas, self.entry):
            w.bind("<Enter>", lambda e: self._set_hover(True), add="+")
            w.bind("<Leave>", lambda e: self.root.after(180, self._maybe_hide_controls), add="+")

        # Placeholder + Enter / Escape
        self.entry.bind("<FocusIn>", self._on_entry_focus_in)
        self.entry.bind("<FocusOut>", self._on_entry_focus_out)
        self.entry.bind("<Return>", lambda e: self.submit_text())
        self.root.bind("<Escape>", lambda e: self.hide())

    def _on_drag_start(self, event) -> None:
        self._drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _on_drag_move(self, event) -> None:
        nx = event.x_root - self._drag_offset[0]
        ny = event.y_root - self._drag_offset[1]
        self.root.geometry(f"+{nx}+{ny}")

    def _set_hover(self, state: bool) -> None:
        self._hover = state
        self._sync_controls_visibility()

    def _maybe_hide_controls(self) -> None:
        try:
            px, py = self.root.winfo_pointerx(), self.root.winfo_pointery()
            wx, wy = self.root.winfo_rootx(), self.root.winfo_rooty()
            ww, wh = self.root.winfo_width(), self.root.winfo_height()
            if wx <= px <= wx + ww and wy <= py <= wy + wh:
                return
        except Exception:
            pass
        self._hover = False
        self._sync_controls_visibility()

    def _sync_controls_visibility(self) -> None:
        show = self._hover or self._recording or self._live_mode or self._busy
        if show and not self.ctrl_frame.winfo_ismapped():
            self.ctrl_frame.pack(side=tk.LEFT, padx=(10, 0))
        elif not show and self.ctrl_frame.winfo_ismapped():
            self.ctrl_frame.pack_forget()

    def _on_entry_focus_in(self, _event=None) -> None:
        self.pill_canvas.itemconfig(self.pill_bg, outline=PANEL_FOCUS)
        if self.entry_var.get() == self.placeholder:
            self.entry.delete(0, tk.END)
            self.entry.config(fg=TEXT_COLOR)
        self._set_hover(True)

    def _on_entry_focus_out(self, _event=None) -> None:
        self.pill_canvas.itemconfig(self.pill_bg, outline=PANEL_BORDER)
        if not self.entry_var.get().strip():
            self.entry.delete(0, tk.END)
            self.entry.insert(0, self.placeholder)
            self.entry.config(fg=MUTED_COLOR)

    def _set_dot(self, color: str) -> None:
        self.logo_canvas.itemconfig(self.dot_id, fill=color)

    def _show_reply(self, text: str, tag: str = "Echo") -> None:
        self.reply_tag.config(text=tag)
        self.reply_label.config(text=text)
        if not self.reply_frame.winfo_ismapped():
            self.reply_frame.pack(pady=(2, 6))
        self.root.update_idletasks()
        req_h = max(145, self.top_frame.winfo_reqheight() + self.pill_canvas.winfo_reqheight() + self.reply_frame.winfo_reqheight() + 30)
        self.root.geometry(f"{HUB_WIDTH}x{min(req_h, 360)}")

    def hide_reply(self) -> None:
        if self.reply_frame.winfo_ismapped():
            self.reply_frame.pack_forget()
        self.root.geometry(f"{HUB_WIDTH}x145")

    def show(self) -> None:
        self.root.deiconify()
        self.root.attributes("-topmost", False)
        self.root.attributes("-topmost", True)
        self.root.lift()
        self.root.focus_force()
        self.entry.focus_force()
        self._visible = True

    def hide(self) -> None:
        self.root.withdraw()
        self._visible = False

    def toggle_visibility(self) -> None:
        if self._visible:
            self.hide()
        else:
            self.show()

    def toggle_mic_from_hotkey(self) -> None:
        if not self._visible:
            self.show()
        self.toggle_mic()

    def _speak_brief_blocking(self, text: str) -> None:
        """Speak short JARVIS greeting/reply via edge-tts + Win32 MCI playback (no extra deps)."""
        clean = (text or "").strip()
        if not clean:
            return
        tmp_path = None
        try:
            import asyncio
            import tempfile
            from voice import synthesize_speech_mp3

            mp3_bytes = asyncio.run(synthesize_speech_mp3(clean))
            if not mp3_bytes:
                return
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf:
                tf.write(mp3_bytes)
                tmp_path = tf.name
            alias = f"echo_tts_{int(time.monotonic() * 1000)}"
            winmm = ctypes.windll.winmm
            winmm.mciSendStringW(f'open "{tmp_path}" type mpegvideo alias {alias}', None, 0, None)
            winmm.mciSendStringW(f"play {alias} wait", None, 0, None)
            winmm.mciSendStringW(f"close {alias}", None, 0, None)
        except Exception:
            pass
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _pulse_crimson(self, steps: int = 4) -> None:
        colors = ("#ef4444", "#7a1616", "#ff6b6b", "#ef4444")
        for i in range(steps):
            c = colors[i % len(colors)]
            self.root.after(i * 110, lambda col=c: self._set_dot(col))

    def on_wake_triggered(self, phrase: str = WAKE_WORD_PHRASE) -> None:
        """JARVIS activation: raise hub, crimson pulse, 2-tone chime, greeting, then Live Voice."""
        print(f'[WakeWord] Triggered: "{phrase}"', flush=True)
        self.show()
        self._pulse_crimson(4)
        self._show_reply(JARVIS_GREETING, tag="JARVIS")

        def _greet_and_listen() -> None:
            try:
                import winsound

                winsound.Beep(660, 55)
                winsound.Beep(990, 75)
            except Exception:
                pass
            self._speak_brief_blocking(JARVIS_GREETING)
            time.sleep(0.30)  # prevent mic from hearing own greeting
            if not self._live_mode and not self._recording:
                self.root.after(0, lambda: self.toggle_live_mode(followup_mode=True))

        threading.Thread(target=_greet_and_listen, daemon=True).start()

    def _poll_health(self) -> None:
        def _check() -> None:
            ok = is_server_healthy(timeout=1.2)
            if not self._busy and not self._recording and not self._live_mode:
                self.root.after(0, lambda: self._set_dot(GREEN_DOT if ok else RED_DOT))
        threading.Thread(target=_check, daemon=True).start()
        self.root.after(15000, self._poll_health)

    def submit_text(self) -> None:
        text = self.entry_var.get().strip()
        if not text or text == self.placeholder or self._busy:
            return
        self.entry.delete(0, tk.END)
        self._busy = True
        self._set_dot(CYAN_DOT)
        self._sync_controls_visibility()
        self._show_reply("Thinking…", tag="Echo")

        def _worker() -> None:
            try:
                res = _post_json(QUERY_URL, {"text": text})
                reply = res.get("reply") or "(no reply)"
                tag = res.get("label") or res.get("tool") or "Echo"
                dot = RED_DOT if res.get("status") in ("error", "failed") else GREEN_DOT
            except Exception as exc:
                reply = f"Aiyo machi, error: {exc}"
                tag = "Error"
                dot = RED_DOT
            finally:
                self._busy = False

            def _done() -> None:
                self._set_dot(dot)
                self._show_reply(reply, tag=tag)
                self._sync_controls_visibility()

            self.root.after(0, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _upload_audio_frames(self, frames: list) -> None:
        if not frames:
            return
        import numpy as np

        pcm = np.concatenate(frames, axis=0)
        rms = float(np.sqrt(np.mean(pcm * pcm)))
        peak = float(np.max(np.abs(pcm)))
        duration_sec = float(len(pcm)) / float(SAMPLE_RATE)

        dev_name = "unknown"
        dev_sr = SAMPLE_RATE
        try:
            import sounddevice as sd

            d_in = sd.default.device[0]
            dev_info = sd.query_devices(d_in)
            dev_name = str(dev_info.get("name") or "unknown")
            dev_sr = int(dev_info.get("default_samplerate") or SAMPLE_RATE)
        except Exception:
            pass

        pcm_i16 = (np.clip(pcm, -1.0, 1.0) * 32767.0).astype(np.int16)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm_i16.tobytes())
        wav_bytes = buf.getvalue()
        print(
            f"[EchoBarNative] Mic='{dev_name}' (native_sr={dev_sr}, rec_sr={SAMPLE_RATE}) | "
            f"dur={duration_sec:.2f}s | bytes={len(wav_bytes)} | rms={rms:.4f} | peak={peak:.4f}",
            flush=True,
        )
        if duration_sec < MIN_CLIP_DURATION_SEC or rms < MIN_CLIP_RMS:
            print(
                f"[EchoBarNative] Skipping quiet/short clip (dur={duration_sec:.2f}s, rms={rms:.4f})",
                flush=True,
            )
            self._set_dot(GREEN_DOT)
            self._show_reply("Konjam satham-a pesu machi (clip too quiet/short).", tag="Mic")
            self._sync_controls_visibility()
            return

        self._busy = True
        self._set_dot(CYAN_DOT)
        self._show_reply("Transcribing voice…", tag="Voice")

        def _worker() -> None:
            try:
                res = _post_audio_wav(wav_bytes)
                tr = res.get("transcript") or ""
                rep = res.get("reply") or ""
                display = f'You: "{tr}"\n{rep}' if tr else rep
                tag = res.get("label") or "Voice"
                dot = RED_DOT if res.get("status") in ("error", "failed") else GREEN_DOT
            except Exception as exc:
                display = f"Voice error: {exc}"
                tag = "Error"
                dot = RED_DOT
            finally:
                self._busy = False

            def _done() -> None:
                self._set_dot(dot)
                self._show_reply(display, tag=tag)
                self._sync_controls_visibility()

            self.root.after(0, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def toggle_mic(self) -> None:
        if self._live_mode:
            self.toggle_live_mode()
            return
        if self._recording:
            self._stop_manual_mic()
            return
        self._start_manual_mic()

    def _start_manual_mic(self) -> None:
        try:
            import sounddevice as sd
        except Exception as exc:
            self._show_reply(f"Mic unavailable: {exc}", tag="Mic")
            return
        self._audio_frames = []
        self._recording = True
        self.mic_btn.config(bg="#ef4444", fg="#ffffff")
        self._set_dot(CYAN_DOT)
        self._sync_controls_visibility()

        def _cb(indata, frames, time_info, status):
            if self._recording:
                self._audio_frames.append(indata.copy())

        self._audio_stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, callback=_cb)
        self._audio_stream.start()

    def _stop_manual_mic(self) -> None:
        self._recording = False
        self.mic_btn.config(bg=BTN_BG, fg=CYAN_DOT)
        if self._audio_stream is not None:
            try:
                self._audio_stream.stop()
                self._audio_stream.close()
            except Exception:
                pass
            self._audio_stream = None
        frames = list(self._audio_frames)
        self._audio_frames = []
        self._upload_audio_frames(frames)

    def toggle_live_mode(self, followup_mode: bool = False) -> None:
        if self._live_mode:
            self._live_mode = False
            self._stop_live_evt.set()
            self.live_btn.config(bg=BTN_BG, fg=MUTED_COLOR)
            self._set_dot(GREEN_DOT)
            self._sync_controls_visibility()
            return

        self._live_mode = True
        self._live_followup = bool(followup_mode)
        self._stop_live_evt.clear()
        self.live_btn.config(bg="#064e3b", fg="#34d399")
        self._set_dot(CYAN_DOT)
        self._sync_controls_visibility()
        threading.Thread(target=self._live_loop, daemon=True).start()

    def _live_loop(self) -> None:
        try:
            import numpy as np
            import sounddevice as sd
        except Exception:
            self.root.after(0, self.toggle_live_mode)
            return

        chunk_samples = int(SAMPLE_RATE * 0.1)
        with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, blocksize=chunk_samples) as stream:
            while self._live_mode and not self._stop_live_evt.is_set():
                if self._busy:
                    time.sleep(0.15)
                    continue
                onset = 0
                speech = False
                silence_start = 0.0
                wait_start = time.monotonic()
                preroll: deque = deque(maxlen=LIVE_PREROLL_CHUNKS)
                buf: list = []
                while self._live_mode and not self._stop_live_evt.is_set() and not self._busy:
                    data, _ = stream.read(chunk_samples)
                    rms = float(np.sqrt(np.mean(data * data)))
                    now = time.monotonic()
                    if not speech:
                        preroll.append(data.copy())
                        # Follow-up window: return cleanly to passive wake-word listening if silent
                        if getattr(self, "_live_followup", False) and (now - wait_start) >= JARVIS_FOLLOWUP_SEC:
                            print(f"[WakeWord] Follow-up timeout ({JARVIS_FOLLOWUP_SEC}s) — returning to passive.", flush=True)
                            self.root.after(0, self.toggle_live_mode)
                            return
                    if rms >= LIVE_RMS_THRESHOLD:
                        onset += 1
                        silence_start = 0.0
                        if not speech and onset >= LIVE_ONSET_CHUNKS:
                            speech = True
                            buf.extend(preroll)
                            preroll.clear()
                            self.root.after(0, lambda: self.mic_btn.config(bg="#ef4444", fg="#ffffff"))
                    else:
                        if not speech:
                            onset = 0
                        else:
                            if silence_start == 0.0:
                                silence_start = now
                            elif now - silence_start >= LIVE_SILENCE_SEC:
                                break
                    if speech:
                        buf.append(data.copy())
                self.root.after(0, lambda: self.mic_btn.config(bg=BTN_BG, fg=CYAN_DOT))
                if speech and buf and self._live_mode:
                    self._upload_audio_frames(buf)

    def open_dashboard(self) -> None:
        """Open EchoDrive Dashboard in Edge/Chrome `--app=` mode (fallback to default browser)."""
        url = f"{SERVER_URL}/dashboard"
        candidates = (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        )
        for exe in candidates:
            if os.path.exists(exe):
                try:
                    subprocess.Popen([exe, f"--app={url}", "--window-size=1100,760"], shell=False)
                    return
                except Exception:
                    pass
        webbrowser.open(url)

    def quit(self) -> None:
        self._live_mode = False
        self._stop_live_evt.set()
        if getattr(self, "wake_listener", None) is not None:
            try:
                self.wake_listener.stop()
            except Exception:
                pass
        if self._audio_stream is not None:
            try:
                self._audio_stream.stop()
                self._audio_stream.close()
            except Exception:
                pass
        if self.hotkey is not None:
            try:
                self.hotkey.stop()
            except Exception:
                pass
        try:
            self.root.destroy()
        except Exception:
            pass
        os._exit(0)

    def run(self) -> int:
        self.root.mainloop()
        return 0


def main() -> int:
    _ensure_pythonw_logging()
    if not _acquire_single_instance_mutex():
        print("[EchoBarNative] Another instance is already running — exiting.")
        return 0
    _get_session_token()
    if not ensure_backend_ready(max_wait_sec=15.0):
        print("[EchoBarNative] ERROR: echo_bar_server failed to respond on /api/health.")
        return 1
    app = EchoRoboHubApp()
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
