"""Verification tests for `echo_loop.py` and `echo_overlay.py`."""

from echo_loop import EchoActionLoop, outcome_changed, serialize_controls, up_to_next_look


def run_tests() -> None:
    print("=== 1. NUMBERED UIA CONTROL SERIALIZATION ===")
    sample_controls = [
        {"role": "button", "name": "Refresh", "x": 50, "y": 55, "width": 40, "height": 40},
        {"role": "button", "name": "Save", "x": 120, "y": 55, "width": 52, "height": 40},
        {"role": "button", "name": "Refresh", "x": 50, "y": 55, "width": 40, "height": 40},  # duplicate
        {"role": "tab", "name": "Inbox", "x": 200, "y": 100, "width": 90, "height": 34},
    ]
    text, ref_map, frame_tag = serialize_controls(sample_controls)
    print(text)
    assert "[1] Refresh [button]" in text
    assert "[2] Save [button]" in text
    assert "[3] Inbox [tab]" in text
    assert len(ref_map) == 3, f"Expected deduped 3 controls, got {len(ref_map)}"
    assert frame_tag.startswith("e")
    print("  [PASS] Numbered serialization + dedupe + ephemeral frame_tag verified.")

    print("\n=== 2. up_to_next_look() BOUNDARY TEST ===")
    plan = [
        {"action": "inspect"},
        {"action": "click_ref", "ref_id": 1},
        {"action": "type", "text": "hello"},
        {"action": "click_ref", "ref_id": 2},
    ]
    split = up_to_next_look(plan)
    print("  execute:", split["execute"])
    print("  deferred:", split["deferred"])
    print("  paused:", split["paused"], "| note:", split["note"])
    assert split["paused"] is True
    assert len(split["execute"]) == 2 and split["execute"][-1]["action"] == "click_ref"
    assert len(split["deferred"]) == 2
    print("  [PASS] Halted right after first mutating action and deferred remaining steps.")

    print("\n=== 3. outcome_changed() VERIFICATION ===")
    before = {"window_token": "tok_1", "title": "Edge", "controls_sig": "aaa111"}
    same = outcome_changed(before, {"window_token": "tok_1", "title": "Edge", "controls_sig": "aaa111"})
    diff = outcome_changed(before, {"window_token": "tok_1", "title": "Edge - Saved", "controls_sig": "bbb222"})
    print("  same ->", same)
    print("  diff ->", diff)
    assert same["changed"] is False and diff["changed"] is True
    print("  [PASS] outcome_changed() distinguishes unchanged vs changed state.")

    print("\n=== 4. ActionGuard GATE INSIDE EchoActionLoop ===")
    class FakeUIA:
        def get_focus_info(self):
            return {"ok": True, "focus": {"window": "tok_1", "title": "Notepad"}}
        def list_controls(self, named=True):
            return {"ok": True, "view": {"controls": sample_controls}}

    loop = EchoActionLoop(auto_approve=False, uia_helper=FakeUIA(), overlay_flash_fn=lambda *a, **kw: None)
    snap = loop.capture_snapshot(include_screenshot=False)
    risky = loop.execute_step({"action": "hotkey", "keys": ["alt", "f4"]}, snap, show_overlay=False)
    print("  risky step ->", risky)
    assert risky["ok"] is False and risky["status"] == "confirmation_required"
    assert "Mapla, idha pannalama?" in risky["prompt"]
    print("  [PASS] Risky action blocked inside EchoActionLoop via ActionGuard.")

    print("\nALL ECHO_LOOP TESTS PASSED!")


if __name__ == "__main__":
    run_tests()
