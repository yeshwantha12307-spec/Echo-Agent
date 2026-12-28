"""Verification tests for EchoDriver ActionGuard (`guard.py`)."""

from guard import ActionGuard


def run_tests() -> None:
    guard = ActionGuard(auto_approve=False)

    safe_cases = [
        ("open_windows_action", {"action_name": "wifi"}),
        ("list_open_windows", {}),
        ("take_screenshot_and_analyze", {"question": "What errors are visible?"}),
        ("search_knowledge", {"query": "windows ms-settings wifi"}),
        ("play_youtube", {"query": "Anirudh lo-fi"}),
        ("press_hotkey", {"keys": ["volumeup"]}),
    ]

    risky_cases = [
        ("run_terminal_command", {"command": "Remove-Item -Recurse temp_folder"}),
        ("send_whatsapp_message", {"contact_or_phone": "Naveen CSE", "message": "Hi machi", "confirmed": True}),
        ("send_email_now", {"to_email": "boss@example.com", "subject": "Report", "body": "Attached"}),
        ("press_hotkey", {"keys": ["alt", "f4"]}),
        ("click_on_screen_element", {"description": "Pay Now button on banking page"}),
        ("run_terminal_command", {"command": "shutdown /s /t 0"}),
        ("unknown_future_tool", {"foo": "bar"}),
    ]

    print("=== SAFE CASES (expect allowed=True, level='SAFE') ===")
    for tool_name, args in safe_cases:
        res = guard.check_action(tool_name, args)
        print(f"  [PASS] {tool_name} -> {res}")
        assert res["level"] == "SAFE" and res["allowed"] is True, f"Expected SAFE: {tool_name} -> {res}"

    print("\n=== RISKY CASES (expect allowed=False, level='RISKY') ===")
    for tool_name, args in risky_cases:
        res = guard.check_action(tool_name, args)
        prompt = guard.format_confirmation_prompt(res["summary"])
        print(f"  [PASS] {tool_name} -> {res}")
        print(f"         Prompt: {prompt}")
        assert res["level"] == "RISKY" and res["allowed"] is False, f"Expected RISKY: {tool_name} -> {res}"

    print("\n=== AUTO-APPROVE BYPASS CHECK (auto_approve=True) ===")
    bypass_guard = ActionGuard(auto_approve=True)
    res_bypass = bypass_guard.check_action("run_terminal_command", {"command": "del temp.txt"})
    print(f"  [PASS] auto_approve=True -> {res_bypass}")
    assert res_bypass["level"] == "RISKY" and res_bypass["allowed"] is True

    print(f"\nALL TESTS PASSED: {len(safe_cases)} SAFE + {len(risky_cases)} RISKY + 1 auto_approve bypass verified.")


if __name__ == "__main__":
    run_tests()
