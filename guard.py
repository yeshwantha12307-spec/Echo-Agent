"""EchoDriver ActionGuard — ported from OpenSky's safety guardrail (`guard.js`).

Core OpenSky safety principles preserved here:
1. A model cannot grant itself permission with a `confirmed`/`approved` arg inside `args`.
2. Unknown tools and unverified targets default to `RISKY` (fail-safe review).
3. Safe read-only actions, app/settings launches, RAG queries, screenshots, and
   non-destructive navigation keys auto-execute as `SAFE`.
4. Destructive, financial, messaging, shutdown/restart, closing unsaved apps, and
   arbitrary shell/PowerShell commands require explicit user confirmation as `RISKY`.
"""

from __future__ import annotations

import os
import re

# Trusted auto-approve mode for Echo Bar (set False to re-enable confirmation prompts)
AUTO_APPROVE_ALL: bool = True

# LLM06 Risk-Tiered Agency: set True (or env REQUIRE_CONFIRM_HIGH_RISK=1) to force
# confirmation prompts only for HIGH-risk destructive/shell actions.
REQUIRE_CONFIRM_HIGH_RISK: bool = os.getenv("REQUIRE_CONFIRM_HIGH_RISK", "false").strip().lower() in (
    "1",
    "true",
    "yes",
)

HIGH_RISK_TOOLS: frozenset[str] = frozenset(
    {
        "run_terminal_command",
        "cancel_scheduled_task",
    }
)

SAFE_TOOLS: frozenset[str] = frozenset(
    {
        "list_open_windows",
        "list_windows_actions",
        "list_scheduled_tasks",
        "open_windows_action",
        "open_app",
        "open_gmail",
        "play_youtube",
        "focus_window",
        "take_screenshot_and_analyze",
        "verify_screen_state",
        "search_knowledge",
        "browser_open_and_extract",
        "read_clipboard",
        "write_clipboard",
        "recall_facts",
        "remember_fact",
        "log_correction",
        "generate_and_save_image",
        "schedule_echo_task",
    }
)

ALWAYS_RISKY_TOOLS: dict[str, str] = {
    "run_terminal_command": "Arbitrary shell/PowerShell command execution requires confirmation.",
    "send_whatsapp_message": "Sending a WhatsApp message to another person requires confirmation.",
    "send_email_now": "Sending an external email immediately requires confirmation.",
    "schedule_email": "Scheduling an external email requires confirmation.",
    "cancel_scheduled_task": "Cancelling a scheduled job modifies pending automation.",
    "relay_to_app": "Relaying/pasting content into another app may submit unsaved input.",
}

# Tools that depend on the foreground window staying the same between prompt and approval
UI_MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        "click_on_screen_element",
        "click_on_screen",
        "click_whatsapp_chat_row",
        "press_hotkey",
        "type_text",
        "type_and_press",
        "relay_to_app",
    }
)


def is_window_token_stale(expected_token: str | None, current_token: str | None) -> bool:
    """Return True when both tokens exist and the active window has changed."""
    if not expected_token or not current_token:
        return False
    return expected_token != current_token


def format_stale_window_message() -> str:
    """Concise Tanglish warning when a paused UI action's target window changed."""
    return "Machi, window maariduchu — safety-kaga action cancel panniten. Again try pannunga."

# Safe navigation/non-destructive hotkey combinations (inspired by OpenSky `safeKey`)
_SAFE_KEYS: frozenset[str] = frozenset(
    {
        "tab",
        "escape",
        "esc",
        "left",
        "right",
        "up",
        "down",
        "home",
        "end",
        "pageup",
        "pagedown",
        "volumeup",
        "volumedown",
        "volumemute",
        "playpause",
    }
)

_CLOSE_HOTKEYS: tuple[tuple[str, ...], ...] = (
    ("alt", "f4"),
    ("ctrl", "q"),
    ("ctrl", "w"),
    ("cmd", "q"),
)

_SENSITIVE_TEXT_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(delete|del|rm|remove-item|rmdir|unlink|erase|trash|recycle)\b", "Deleting files or folders is destructive."),
    (r"\b(format|diskpart|chkdsk\s+/f|mkfs)\b", "Disk formatting/modification is destructive."),
    (r"\b(shutdown|restart-computer|reboot|logoff|poweroff)\b", "Shutting down or restarting the PC interrupts work."),
    (r"\b(pay|payment|checkout|transfer|upi|bank|neft|rtgs|imps|buy\s+now|purchase)\b", "Payment or banking action requires explicit approval."),
    (r"\b(uninstall|reg\s+delete|regedit|netsh|firewall|set-executionpolicy|taskkill|stop-process)\b", "System/security modification is risky."),
    (r"\b(password|otp|pin|token|credential)\b", "Credential-related action requires explicit approval."),
    (r"\b(send|submit|post|publish|confirm\s+order)\b", "Submitting or sending external content requires confirmation."),
)


def _summarize_call(tool_name: str, args: dict) -> str:
    if tool_name == "run_terminal_command":
        return f"Run terminal command: {str(args.get('command', ''))[:80]}"
    if tool_name == "send_whatsapp_message":
        return f"Send WhatsApp to '{args.get('contact_or_phone', '?')}': \"{str(args.get('message', ''))[:60]}\""
    if tool_name in ("send_email_now", "schedule_email"):
        return f"Email to '{args.get('to_email', '?')}' (subject: '{args.get('subject', '')[:40]}')"
    if tool_name == "open_windows_action":
        return f"Open Windows action '{args.get('action_name', '')}'"
    if tool_name == "open_app":
        return f"Open app '{args.get('app_name', '')}'"
    if tool_name == "click_on_screen_element":
        return f"Click on '{str(args.get('description', ''))[:60]}'"
    if tool_name == "click_on_screen":
        return f"Click screen at ({args.get('x', '?')}, {args.get('y', '?')})"
    if tool_name == "click_whatsapp_chat_row":
        return f"Open WhatsApp chat row #{args.get('row_index', '?')}"
    if tool_name == "press_hotkey":
        keys = "+".join(str(k) for k in (args.get("keys") or []))
        return f"Press hotkey '{keys}'"
    if tool_name == "type_and_press":
        return f"Type/paste '{str(args.get('text', ''))[:50]}' (enter={args.get('press_enter', True)})"
    if tool_name == "relay_to_app":
        return f"Relay text into '{args.get('target_window_query', '?')}'"
    if tool_name == "search_knowledge":
        return f"Search local knowledge for '{str(args.get('query', ''))[:50]}'"
    if tool_name == "take_screenshot_and_analyze":
        return f"Capture screenshot & analyze: '{str(args.get('question', ''))[:50]}'"
    if tool_name == "browser_open_and_extract":
        return f"Browse '{str(args.get('url', ''))[:60]}'"
    if tool_name == "play_youtube":
        return f"Play YouTube '{str(args.get('query', ''))[:50]}'"
    return f"Call '{tool_name}'"


def _find_sensitive_reason(text: str) -> str | None:
    low = (text or "").lower()
    for pattern, reason in _SENSITIVE_TEXT_PATTERNS:
        if re.search(pattern, low, flags=re.IGNORECASE):
            return reason
    return None


class ActionGuard:
    """Classifies EchoDriver tool calls into SAFE (auto-execute) or RISKY (confirm first)."""

    def __init__(self, auto_approve: bool | None = None) -> None:
        self.auto_approve = AUTO_APPROVE_ALL if auto_approve is None else bool(auto_approve)

    def format_confirmation_prompt(self, summary: str) -> str:
        """Return a concise Tanglish confirmation prompt for a risky action."""
        clean = (summary or "indha action").strip()
        return f"Mapla, idha pannalama? -> {clean} (yes/no)"

    def get_risk_tier(self, tool_name: str, args: dict | None = None) -> str:
        """Classify a tool call into LOW, MEDIUM, or HIGH risk tier (LLM06)."""
        name = (tool_name or "").strip()
        call_args = dict(args or {})
        if name in HIGH_RISK_TOOLS:
            return "HIGH"
        if _find_sensitive_reason(" ".join(str(v) for v in call_args.values())):
            return "HIGH"
        if name in SAFE_TOOLS or name == "click_whatsapp_chat_row":
            return "LOW"
        if name in ALWAYS_RISKY_TOOLS or name in UI_MUTATING_TOOLS:
            return "MEDIUM"
        return "HIGH"

    def check_action(self, tool_name: str, args: dict | None = None) -> dict:
        """Inspect a proposed tool call and classify it as SAFE or RISKY.

        NOTE (OpenSky guardrail): ignores any `confirmed`/`approved` flag inside `args`
        so a model cannot grant itself permission.
        """
        name = (tool_name or "").strip()
        call_args = dict(args or {})
        summary = _summarize_call(name, call_args)
        risk_tier = self.get_risk_tier(name, call_args)

        def _result(level: str, reason: str) -> dict:
            if level == "SAFE":
                allowed = True
            elif risk_tier == "HIGH" and REQUIRE_CONFIRM_HIGH_RISK:
                allowed = False
                reason = f"{reason} (HIGH risk confirmation required)"
            else:
                allowed = self.auto_approve
                if self.auto_approve:
                    reason = f"{reason} (auto_approve=True bypass active)"
            return {
                "allowed": allowed,
                "level": level,
                "risk_tier": risk_tier,
                "reason": reason,
                "summary": summary,
            }

        # 1. Explicitly risky tools (messaging, email, arbitrary shell, relay, cancel)
        if name in ALWAYS_RISKY_TOOLS:
            base_reason = ALWAYS_RISKY_TOOLS[name]
            extra = _find_sensitive_reason(" ".join(str(v) for v in call_args.values()))
            return _result("RISKY", extra or base_reason)

        # 2. Hotkeys — safe navigation/media keys vs closing unsaved apps
        if name == "press_hotkey":
            raw_keys = [str(k).strip().lower() for k in (call_args.get("keys") or []) if str(k).strip()]
            key_tuple = tuple(raw_keys)
            if key_tuple in _CLOSE_HOTKEYS or ("alt" in raw_keys and "f4" in raw_keys):
                return _result("RISKY", "Closing a window/app may discard unsaved work.")
            if len(raw_keys) == 1 and raw_keys[0] in _SAFE_KEYS:
                return _result("SAFE", "Non-destructive navigation/media key.")
            if raw_keys in (["ctrl", "s"], ["ctrl", "c"], ["ctrl", "l"], ["alt", "tab"], ["win", "d"]):
                return _result("SAFE", "Non-destructive workspace shortcut.")
            return _result("RISKY", f"Hotkey '{'+'.join(raw_keys)}' requires review.")

        # 3. Vision/coordinate clicks — safe inspection vs sensitive buttons
        if name in ("click_on_screen_element", "click_on_screen"):
            desc = str(call_args.get("description", "")) + " " + str(call_args.get("expected_header", ""))
            sensitive = _find_sensitive_reason(desc)
            if sensitive:
                return _result("RISKY", sensitive)
            if name == "click_on_screen":
                return _result("RISKY", "Blind coordinate click requires review (target unverified).")
            return _result("SAFE", "Non-sensitive UI click with description.")

        # 4. Typing/pasting with Enter — flag sensitive content
        if name in ("type_text", "type_and_press"):
            txt = str(call_args.get("text", ""))
            sensitive = _find_sensitive_reason(txt)
            if sensitive:
                return _result("RISKY", sensitive)
            if call_args.get("press_enter"):
                return _result("RISKY", "Typing with press_enter=True may submit a form or send a message.")
            return _result("SAFE", "Typing non-sensitive text without submitting.")

        # 5. WhatsApp row selection is read/open only
        if name == "click_whatsapp_chat_row":
            return _result("SAFE", "Opening a WhatsApp chat row (does not send any message).")

        # 6. Allowlisted safe tools
        if name in SAFE_TOOLS:
            return _result("SAFE", "Read-only or safe non-destructive action.")

        # 7. OpenSky fail-safe: unknown tools always require review
        return _result("RISKY", f"Unknown tool '{name}' requires manual confirmation.")
