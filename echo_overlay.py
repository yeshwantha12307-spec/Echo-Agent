"""EchoDriver Click-Through Target Highlight Overlay (`echo_overlay.py`).

Lightweight, frameless, always-on-top, click-through `tkinter` overlay using
EchoDrive's signature cyan (`#06b6d4`) and indigo (`#6366f1`) palette.
Flashes a crisp target ring around a button/region for ~350ms right before
clicking so the user visually sees and trusts every move live.
"""

from __future__ import annotations

import ctypes
import platform
import threading
import tkinter as tk

TRANSPARENT_KEY = "#010203"
ECHO_CYAN = "#06b6d4"
ECHO_INDIGO = "#6366f1"


def _make_click_through(hwnd: int) -> None:
    """Apply Win32 WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW flags."""
    if platform.system().lower() != "windows" or not hwnd:
        return
    try:
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000
        user32 = ctypes.windll.user32
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd,
            GWL_EXSTYLE,
            ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
        )
    except Exception:
        pass


def flash_target(
    x: int,
    y: int,
    width: int = 44,
    height: int = 44,
    duration_ms: int = 350,
    label: str = "",
    blocking: bool = False,
) -> None:
    """Flash an Echo cyan/indigo rounded target ring around `(x, y, width, height)`.

    Runs safely on a daemon thread by default so it never freezes callers.
    """
    pad = 8
    rx = max(0, int(x) - pad)
    ry = max(0, int(y) - pad)
    rw = max(28, int(width) + pad * 2)
    rh = max(28, int(height) + pad * 2)
    win_h = rh + (22 if label else 0)

    def _draw() -> None:
        try:
            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.configure(bg=TRANSPARENT_KEY)
            try:
                root.wm_attributes("-transparentcolor", TRANSPARENT_KEY)
            except tk.TclError:
                pass
            root.geometry(f"{rw}x{win_h}+{rx}+{ry}")

            canvas = tk.Canvas(
                root,
                width=rw,
                height=win_h,
                bg=TRANSPARENT_KEY,
                highlightthickness=0,
                bd=0,
            )
            canvas.pack()

            # Outer indigo glow ring + crisp inner cyan ring
            canvas.create_rectangle(2, 2, rw - 2, rh - 2, outline=ECHO_INDIGO, width=4)
            canvas.create_rectangle(5, 5, rw - 5, rh - 5, outline=ECHO_CYAN, width=2)

            if label:
                short = label[:28]
                canvas.create_rectangle(
                    4, rh + 2, min(rw - 4, max(60, len(short) * 7 + 14)), win_h - 2,
                    fill="#090d16",
                    outline=ECHO_CYAN,
                    width=1,
                )
                canvas.create_text(
                    10, rh + 11, text=short, fill="#e0f2fe", anchor="w", font=("Segoe UI", 8, "bold")
                )

            root.update_idletasks()
            _make_click_through(root.winfo_id())
            root.after(max(120, int(duration_ms)), root.destroy)
            root.mainloop()
        except Exception:
            pass

    if blocking:
        _draw()
    else:
        threading.Thread(target=_draw, name="EchoTargetOverlay", daemon=True).start()
