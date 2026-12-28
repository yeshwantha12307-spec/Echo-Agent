"""Pure-Python Windows UI Automation (UIA) helper for EchoDriver (`py_uia_helper.py`).

Replaces the unsigned `bin/windows-helper.exe` blocked by Smart App Control /
Application Control policy (`WinError 4551`) using the signed Python runtime
and the `uiautomation` package.

Mirrors the exact read-only + invoke contract of `windows_helper.py`:
- `get_focus_info()` -> active foreground window title, handle/opaque token, class name, bounding rect.
- `list_controls(named=True)` -> walks foreground window UIA tree (Button, Hyperlink,
  CheckBox, TabItem, RadioButton, MenuItem, ListItem) returning name, type, and bounding boxes.
- `invoke_button(name_or_point)` -> locates and invokes a button cleanly via UIA `InvokePattern`.
"""

from __future__ import annotations

import hashlib
import os
import platform
import time

try:
    import uiautomation as auto  # type: ignore
except ImportError:
    auto = None

_SUPPORTED_TYPES = {
    "ButtonControl": "button",
    "HyperlinkControl": "link",
    "CheckBoxControl": "checkbox",
    "TabItemControl": "tab",
    "RadioButtonControl": "radio",
    "MenuItemControl": "menuitem",
    "ListItemControl": "listitem",
}


def _rect_dict(rect) -> dict | None:
    if rect is None:
        return None
    try:
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        if w < 1 or h < 1:
            return None
        return {"x": int(rect.left), "y": int(rect.top), "width": w, "height": h}
    except Exception:
        return None


def _opaque_token(hwnd: int, pid: int, name: str = "") -> str:
    raw = f"{pid}:{hwnd}:{name}".encode("utf-8", errors="ignore")
    return hashlib.sha256(raw).hexdigest()


class PyUIAHelper:
    """Pure-Python UIA helper using `uiautomation` (safe under Windows Smart App Control)."""

    def __init__(self, max_controls: int = 96, max_depth: int = 10, walk_timeout_sec: float = 2.0) -> None:
        self.max_controls = int(max_controls)
        self.max_depth = int(max_depth)
        self.walk_timeout_sec = float(walk_timeout_sec)
        self._self_pid = os.getpid()

    def _ready(self) -> tuple[bool, str | None]:
        if platform.system().lower() != "windows":
            return False, "py_uia_helper is Windows-only."
        if auto is None:
            return False, "uiautomation package not installed. Run: pip install uiautomation"
        return True, None

    def get_focus_info(self) -> dict:
        """Return active foreground window title, handle, opaque token, class name, and bounding rect."""
        ok, err = self._ready()
        if not ok:
            return {"ok": False, "error": err}

        try:
            with auto.UIAutomationInitializerInThread():
                win = auto.GetForegroundControl()
                if win is None:
                    return {"ok": False, "error": "No foreground window detected."}

                hwnd = int(win.NativeWindowHandle or 0)
                pid = int(win.ProcessId or 0)
                title = (win.Name or "").strip()
                class_name = (win.ClassName or "").strip()
                rect = _rect_dict(win.BoundingRectangle)

                focused = None
                try:
                    fe = auto.GetFocusedControl()
                    if fe is not None and fe.ControlTypeName:
                        f_rect = _rect_dict(fe.BoundingRectangle)
                        if f_rect:
                            focused = {
                                "type": fe.ControlTypeName,
                                "name": (fe.Name or "")[:80],
                                "bounds": f_rect,
                            }
                except Exception:
                    focused = None

                return {
                    "ok": True,
                    "focus": {
                        "window": _opaque_token(hwnd, pid, class_name),
                        "handle": hwnd,
                        "pid": pid,
                        "title": title,
                        "class_name": class_name,
                        "frame": rect,
                        "field": focused,
                    },
                }
        except Exception as exc:
            return {"ok": False, "error": f"get_focus_info failed: {exc}"}

    def list_controls(self, named: bool = True) -> dict:
        """Walk the active foreground window's UIA control tree and return matching controls."""
        ok, err = self._ready()
        if not ok:
            return {"ok": False, "error": err}

        try:
            with auto.UIAutomationInitializerInThread():
                root = auto.GetForegroundControl()
                if root is None:
                    return {"ok": False, "error": "No foreground window detected."}

                hwnd = int(root.NativeWindowHandle or 0)
                pid = int(root.ProcessId or 0)
                title = (root.Name or "").strip()
                class_name = (root.ClassName or "").strip()
                controls: list[dict] = []
                truncated = False
                deadline = time.monotonic() + self.walk_timeout_sec

                def _walk(node, depth: int) -> None:
                    nonlocal truncated
                    if truncated or depth > self.max_depth or time.monotonic() >= deadline:
                        if time.monotonic() >= deadline:
                            truncated = True
                        return

                    try:
                        children = node.GetChildren()
                    except Exception:
                        return

                    for child in children:
                        if len(controls) >= self.max_controls or time.monotonic() >= deadline:
                            truncated = True
                            return
                        try:
                            ctype = child.ControlTypeName or ""
                            role = _SUPPORTED_TYPES.get(ctype)
                            if role is not None and child.IsEnabled and not child.IsOffscreen:
                                cname = (child.Name or "").strip()
                                if (not named or cname) and len(cname) <= 120:
                                    box = _rect_dict(child.BoundingRectangle)
                                    if box is not None:
                                        controls.append(
                                            {
                                                "role": role,
                                                "control_type": ctype,
                                                "name": cname,
                                                **box,
                                            }
                                        )
                        except Exception:
                            pass
                        _walk(child, depth + 1)

                _walk(root, 0)
                return {
                    "ok": True,
                    "view": {
                        "window": _opaque_token(hwnd, pid, class_name),
                        "title": title,
                        "controls": controls,
                        "truncated": truncated,
                    },
                }
        except Exception as exc:
            return {"ok": False, "error": f"list_controls failed: {exc}"}

    def invoke_button(self, name_or_point: str | tuple[int, int]) -> dict:
        """Find a button by name or `(x, y)` coordinate and invoke it via UIA `InvokePattern`."""
        ok, err = self._ready()
        if not ok:
            return {"ok": False, "invoked": False, "error": err}

        try:
            with auto.UIAutomationInitializerInThread():
                target = None
                if isinstance(name_or_point, (tuple, list)) and len(name_or_point) == 2:
                    x, y = int(name_or_point[0]), int(name_or_point[1])
                    target = auto.ControlFromPoint(x, y)
                else:
                    target_name = str(name_or_point or "").strip()
                    if not target_name:
                        return {"ok": False, "invoked": False, "error": "Empty button name provided."}
                    root = auto.GetForegroundControl()
                    if root is None:
                        return {"ok": False, "invoked": False, "error": "No foreground window detected."}
                    btn = root.ButtonControl(searchDepth=self.max_depth, Name=target_name)
                    if btn.Exists(maxSearchSeconds=1.5):
                        target = btn

                if target is None:
                    return {"ok": False, "invoked": False, "error": f"Button not found: {name_or_point!r}"}

                pattern = target.GetInvokePattern()
                if pattern is None:
                    return {
                        "ok": False,
                        "invoked": False,
                        "error": f"Control '{target.Name}' does not support InvokePattern.",
                    }
                pattern.Invoke()
                return {
                    "ok": True,
                    "invoked": True,
                    "name": (target.Name or "").strip(),
                    "control_type": target.ControlTypeName,
                }
        except Exception as exc:
            return {"ok": False, "invoked": False, "error": f"invoke_button failed: {exc}"}
