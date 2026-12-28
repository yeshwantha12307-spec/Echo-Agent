"""Python wrapper for OpenSky's native Windows UI Automation helper (`windows-helper.cs`).

Compiles `opensky-main/opensky-main/app/controls/windows-helper.cs` automatically
into `bin/windows-helper.exe` using Windows built-in .NET Framework `csc.exe` (when
not already built), and communicates over line-delimited JSON stdin/stdout IPC.

Supported native UIA operations from `windows-helper.cs`:
- `get_focus_info()` — active foreground window opaque token, frame bounds, focused field bounds, DWM visible bounds.
- `list_controls(named=True)` — walks the foreground window's UIA control tree (buttons, links, checkboxes, tabs, radios, menu items, list items) with bounding boxes & toggle/selection states.
- `probe_control(window_token, x, y)` — probes the exact UIA control at physical screen pixel `(x, y)`.
- `invoke_button(window_token, x, y)` — invokes a verified button via UIA `InvokePattern` (uses Once mode with `"press": true` + `"invoke"` confirmation).

All errors return clean structured dicts (`{"ok": False, "error": ...}`) so callers never crash.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import subprocess
import threading

BASE_DIR = Path(__file__).resolve().parent
SOURCE_CS = BASE_DIR / "opensky-main" / "opensky-main" / "app" / "controls" / "windows-helper.cs"
BIN_DIR = BASE_DIR / "bin"
HELPER_EXE = BIN_DIR / "windows-helper.exe"


def _find_csc_and_refs() -> tuple[Path | None, list[str]]:
    """Locate Windows .NET Framework 4.x `csc.exe` and WPF/UIA assembly references."""
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    candidates = [
        windir / "Microsoft.NET" / "Framework64" / "v4.0.30319",
        windir / "Microsoft.NET" / "Framework" / "v4.0.30319",
    ]
    for fw_dir in candidates:
        csc = fw_dir / "csc.exe"
        if not csc.exists():
            continue
        wpf_dir = fw_dir / "WPF"
        refs: list[str] = []
        for dll in (
            fw_dir / "System.Web.Extensions.dll",
            wpf_dir / "UIAutomationClient.dll",
            wpf_dir / "UIAutomationTypes.dll",
            wpf_dir / "WindowsBase.dll",
        ):
            if dll.exists():
                refs.append(f"/r:{dll}")
        if len(refs) == 4:
            return csc, refs
    return None, []


class WindowsHelper:
    """Clean subprocess JSON IPC wrapper for OpenSky's `windows-helper.exe`."""

    def __init__(
        self,
        source_cs: Path = SOURCE_CS,
        exe_path: Path = HELPER_EXE,
        timeout_seconds: float = 8.0,
    ) -> None:
        self.source_cs = Path(source_cs)
        self.exe_path = Path(exe_path)
        self.timeout_seconds = float(timeout_seconds)
        self._lock = threading.Lock()
        self._self_pid = os.getpid()

    def ensure_compiled(self, force: bool = False) -> dict:
        """Locate existing `windows-helper.exe` or compile it using built-in `csc.exe`."""
        if platform.system().lower() != "windows":
            return {"ok": False, "error": "windows-helper is Windows-only."}

        if self.exe_path.exists() and not force:
            return {"ok": True, "exe": str(self.exe_path), "compiled_now": False}

        if not self.source_cs.exists():
            return {"ok": False, "error": f"Source file not found: {self.source_cs}"}

        csc, refs = _find_csc_and_refs()
        if csc is None:
            return {
                "ok": False,
                "error": "Could not locate .NET Framework 4.x csc.exe or required UIA/WPF DLLs.",
            }

        self.exe_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(csc),
            "/nologo",
            "/optimize+",
            "/target:exe",
            f"/out:{self.exe_path}",
            *refs,
            str(self.source_cs),
        ]

        try:
            completed = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                creationflags=0x08000000,  # CREATE_NO_WINDOW
            )
            if completed.returncode != 0 or not self.exe_path.exists():
                details = (completed.stdout + "\n" + completed.stderr).strip()
                return {
                    "ok": False,
                    "error": f"csc.exe failed (exit {completed.returncode}): {details[:500]}",
                }
            return {"ok": True, "exe": str(self.exe_path), "compiled_now": True, "csc": str(csc)}
        except Exception as exc:
            return {"ok": False, "error": f"Compilation failed: {exc}"}

    def _run_follow_request(self, payload: dict) -> dict:
        """Send a single JSON request in Follow mode and return parsed reply."""
        comp = self.ensure_compiled()
        if not comp.get("ok"):
            return comp

        req_obj = {"follow": True, "id": 1, "self": self._self_pid, **payload}
        line = json.dumps(req_obj) + "\n"

        with self._lock:
            try:
                proc = subprocess.Popen(
                    [str(self.exe_path)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=0x08000000,
                )
                stdout, stderr = proc.communicate(input=line, timeout=self.timeout_seconds)
                if proc.returncode != 0:
                    return {
                        "ok": False,
                        "error": f"windows-helper exited with code {proc.returncode}: {(stderr or '').strip()}",
                    }
                raw_lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
                if not raw_lines:
                    return {"ok": False, "error": "Empty output from windows-helper."}
                return {"ok": True, "data": json.loads(raw_lines[-1])}
            except subprocess.TimeoutExpired:
                proc.kill()
                return {"ok": False, "error": f"windows-helper timed out after {self.timeout_seconds}s."}
            except Exception as exc:
                return {"ok": False, "error": f"windows-helper IPC error: {exc}"}

    def get_focus_info(self) -> dict:
        """Return active foreground window opaque token, frame bounds, and focused control bounds."""
        res = self._run_follow_request({})
        if not res.get("ok"):
            return res
        focus = (res["data"] or {}).get("focus")
        if focus is None:
            return {"ok": False, "error": "No readable foreground window (self, password, or protected window)."}
        return {"ok": True, "focus": focus}

    def list_controls(self, named: bool = True) -> dict:
        """Walk the active foreground window's UIA control tree and return controls + bounding boxes."""
        res = self._run_follow_request({"named": bool(named)})
        if not res.get("ok"):
            return res
        view = (res["data"] or {}).get("view")
        if view is None:
            return {"ok": False, "error": "Could not walk foreground window controls."}
        return {"ok": True, "view": view}

    def probe_control(self, window_token: str, x: int, y: int) -> dict:
        """Probe the exact UIA control at physical screen coordinate `(x, y)`."""
        res = self._run_follow_request({"window": window_token, "x": int(x), "y": int(y)})
        if not res.get("ok"):
            return res
        view = (res["data"] or {}).get("view")
        if view is None:
            return {"ok": False, "error": "Window changed or no readable control at point."}
        return {"ok": True, "view": view}

    def invoke_button(self, window_token: str, x: int, y: int) -> dict:
        """Verify and invoke a UIA button via `InvokePattern` using Once mode."""
        comp = self.ensure_compiled()
        if not comp.get("ok"):
            return comp

        req_obj = {
            "self": self._self_pid,
            "window": window_token,
            "x": int(x),
            "y": int(y),
            "press": True,
        }
        stdin_payload = json.dumps(req_obj) + "\ninvoke\n"
        with self._lock:
            try:
                proc = subprocess.Popen(
                    [str(self.exe_path)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=0x08000000,
                )
                stdout, _ = proc.communicate(input=stdin_payload, timeout=self.timeout_seconds)
                lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
                if proc.returncode != 0 or len(lines) < 2:
                    return {"ok": False, "invoked": False, "error": "Target button could not be verified or invoked."}
                view = json.loads(lines[1])
                invoked = bool(json.loads(lines[2])) if len(lines) >= 3 else False
                return {"ok": True, "invoked": invoked, "view": view}
            except Exception as exc:
                return {"ok": False, "invoked": False, "error": f"invoke_button failed: {exc}"}
