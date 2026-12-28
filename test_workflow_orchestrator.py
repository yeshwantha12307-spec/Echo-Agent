"""Verification tests for `workflow_orchestrator.py`."""

from __future__ import annotations

from echo_loop import EchoActionLoop
from guard import ActionGuard
from workflow_orchestrator import (
    CrossAppRelayEngine,
    WhatsAppSafeOrchestrator,
    parse_workflow_intent,
    smart_type_text,
)


class _FakeUIA:
    def __init__(self, token: str = "win-100", title: str = "Notepad"):
        self.token = token
        self.title = title

    def get_focus_info(self) -> dict:
        return {
            "ok": True,
            "focus": {
                "window": self.token,
                "title": self.title,
                "frame": {"x": 0, "y": 0, "width": 800, "height": 600},
            },
        }

    def list_controls(self, named: bool = True) -> dict:
        return {
            "ok": True,
            "view": {
                "controls": [
                    {"name": "Input", "role": "edit", "x": 100, "y": 200, "width": 400, "height": 40}
                ]
            },
        }


def test_dictation_and_focus_verification() -> None:
    print("=== 1. DICTATION / SMART TYPING ===")
    intent = parse_workflow_intent("idha inga type pannu Vanakkam machi!")
    assert intent == {"kind": "dictate", "text": "Vanakkam machi!"}, f"Bad intent: {intent}"

    flashed: list[tuple] = []
    clip = {"val": "ORIGINAL_CLIP"}
    pasted: list[str] = []
    pressed: list[str] = []

    res = smart_type_text(
        "Vanakkam machi! 🚀",
        press_enter=True,
        target_rect=(120, 220, 300, 44),
        preserve_clipboard=True,
        expected_window_token="win-100",
        uia_helper=_FakeUIA("win-100", "Antigravity"),
        overlay_flash_fn=lambda x, y, w, h, **kw: flashed.append((x, y, w, h, kw.get("label"))),
        clipboard_get_fn=lambda: clip["val"],
        clipboard_set_fn=lambda v: clip.__setitem__("val", v),
        hotkey_fn=lambda *keys: pasted.append(f"{'+'.join(keys)}:{clip['val']}"),
        press_fn=lambda k: pressed.append(k),
    )
    assert res["ok"] is True and res["status"] == "verified", res
    assert flashed and flashed[0][:4] == (120, 220, 300, 44), flashed
    assert pasted == ["ctrl+v:Vanakkam machi! 🚀"], pasted
    assert clip["val"] == "ORIGINAL_CLIP", f"Clipboard not restored: {clip['val']}"
    assert pressed == ["enter"], pressed

    stale = smart_type_text(
        "hello",
        expected_window_token="win-OLD",
        uia_helper=_FakeUIA("win-NEW", "Chrome"),
    )
    assert stale["ok"] is False and stale["status"] == "stale_window", stale
    print("  [PASS] Focus verified, overlay flashed, Unicode pasted, clipboard restored, stale window blocked.")


def test_whatsapp_safe_orchestrator() -> None:
    print("\n=== 2. SAFE WHATSAPP REPLY + AUTO-REPLY KILL SWITCH ===")
    fake_uia = _FakeUIA("win-wa-1", "WhatsApp")
    sent_msgs: list[str] = []

    wa = WhatsAppSafeOrchestrator(
        guard=ActionGuard(auto_approve=False),
        uia_helper=fake_uia,
        focus_fn=lambda app: {"ok": True, "message": f"FOCUSED {app}"},
        read_header_fn=lambda: "Akka",
        header_match_fn=lambda a, b: b.lower() in a.lower(),
        type_fn=lambda text, **kw: (sent_msgs.append(text) or {"ok": True, "status": "verified"}),
    )

    # Header mismatch blocks immediately
    res_mismatch = wa.prepare_or_send("Naveen", "Hi bro")
    assert res_mismatch["ok"] is False and res_mismatch["status"] == "header_mismatch", res_mismatch
    assert not sent_msgs

    # Correct header still requires ActionGuard approval when not approved
    res_guard = wa.prepare_or_send("Akka", "I slept", approved=False)
    assert res_guard["ok"] is False and res_guard["status"] == "confirmation_required", res_guard
    assert "Mapla, idha pannalama?" in res_guard["prompt"], res_guard
    assert not sent_msgs

    # Stale window blocks even if approved=True
    res_stale = wa.prepare_or_send("Akka", "I slept", approved=True, expected_window_token="win-other")
    assert res_stale["ok"] is False and res_stale["status"] == "stale_window", res_stale
    assert not sent_msgs

    # Approved + matching header + fresh token sends cleanly
    res_ok = wa.prepare_or_send("Akka", "I slept", approved=True, expected_window_token="win-wa-1")
    assert res_ok["ok"] is True and res_ok["status"] == "verified", res_ok
    assert sent_msgs == ["I slept"], sent_msgs

    # Bounded auto-reply session + contact isolation + kill switch
    start_ar = wa.start_auto_reply_session("Akka", cooldown_sec=30.0, max_replies=2)
    assert start_ar["ok"] is True
    assert wa.can_auto_reply_now("Naveen")[0] is False  # isolated!
    assert wa.can_auto_reply_now("Akka")[0] is True
    stop_intent = parse_workflow_intent("stop auto reply")
    assert stop_intent == {"kind": "whatsapp_autoreply_stop"}
    stop_ar = wa.stop_auto_reply_session()
    assert stop_ar["ok"] is True
    assert wa.can_auto_reply_now("Akka")[0] is False
    print("  [PASS] Header check, ActionGuard gate, stale-window block, contact isolation & kill switch verified.")


def test_gemini_antigravity_relay() -> None:
    print("\n=== 3. GEMINI -> ANTIGRAVITY -> GEMINI RELAY ===")
    fake_uia = _FakeUIA("win-start", "Desktop")
    copy_outputs = iter(["Gemini Plan Output", "Antigravity Patch Result"])
    status_log: list[str] = []
    typed_log: list[tuple[str, bool]] = []
    counter = {"n": 0}

    def fake_focus(app: str) -> dict:
        counter["n"] += 1
        fake_uia.token = f"win-{app.lower()}-{counter['n']}"
        fake_uia.title = app
        return {"ok": True, "message": f"VERIFIED focus {app}"}

    def fake_type(text: str, press_enter: bool = False, **kw) -> dict:
        typed_log.append((text, press_enter))
        return {"ok": True, "status": "verified"}

    loop = EchoActionLoop(auto_approve=False, uia_helper=fake_uia, overlay_flash_fn=lambda *a, **kw: None)
    engine = CrossAppRelayEngine(
        loop=loop,
        focus_fn=fake_focus,
        type_fn=fake_type,
        copy_fn=lambda: next(copy_outputs),
        wait_settle_fn=lambda s: None,
    )

    relay_intent = parse_workflow_intent("relay gemini -> antigravity: optimize auth flow")
    assert relay_intent and relay_intent["kind"] == "relay_gemini_antigravity", relay_intent

    res = engine.run_gemini_antigravity_relay(
        prompt=relay_intent["prompt"],
        settle_sec=0.0,
        return_auto_submit=False,
        on_status=status_log.append,
    )
    assert res["ok"] is True and res["status"] == "verified", res
    assert len(res["pauses"]) >= 5, f"Expected up_to_next_look pauses, got: {res['pauses']}"
    assert typed_log == [
        ("optimize auth flow", True),
        ("Gemini Plan Output", True),
        ("Antigravity Patch Result", False),
    ], typed_log
    assert "Focusing Gemini..." in status_log and "Focusing Antigravity..." in status_log, status_log
    print(f"  events: {status_log}")
    print(f"  up_to_next_look pauses: {len(res['pauses'])}")
    print("  [PASS] Exact sequence, up_to_next_look pauses, and live status callbacks verified.")


if __name__ == "__main__":
    test_dictation_and_focus_verification()
    test_whatsapp_safe_orchestrator()
    test_gemini_antigravity_relay()
    print("\nALL WORKFLOW ORCHESTRATOR TESTS PASSED!")
