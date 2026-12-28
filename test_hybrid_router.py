"""Verification tests for EchoDriver `hybrid_router.py`."""

from hybrid_router import HybridRouter


def run_tests() -> None:
    router = HybridRouter(auto_approve=False)

    print("=== LOCAL_CHAT CASES ===")
    local_queries = [
        "enna da pandra",
        "saptiya",
        "thanks machi",
    ]
    for q in local_queries:
        res = router.route_request(text=q)
        print(f"  [PASS] {q!r} -> {res}")
        assert res["route"] == "LOCAL_CHAT" and res["model"] == "echo-tanglish"

    print("\n=== VISION_ACTION CASES ===")
    vision_queries = [
        "screen la enna error iruku paar",
        "click the blue submit button",
    ]
    for q in vision_queries:
        res = router.route_request(text=q)
        print(f"  [PASS] {q!r} -> {res}")
        assert res["route"] == "VISION_ACTION"

    print("\n=== GUARDED_TOOL CASES ===")
    tool_cases = [
        ("open_windows_action", {"action_name": "wifi"}, "SAFE", True),
        ("send_whatsapp_message", {"contact_or_phone": "Naveen CSE", "message": "Hi machi"}, "RISKY", False),
        ("run_terminal_command", {"command": "Remove-Item -Recurse temp_folder"}, "RISKY", False),
    ]
    for tool_name, args, exp_level, exp_allowed in tool_cases:
        res = router.route_request(tool_name=tool_name, args=args)
        print(f"  [PASS] {tool_name} -> {res}")
        assert res["route"] == "GUARDED_TOOL"
        assert res["level"] == exp_level and res["allowed"] is exp_allowed
        if exp_level == "RISKY":
            assert res["prompt"] is not None and res["prompt"].startswith("Mapla, idha pannalama?")
        else:
            assert res["prompt"] is None

    print(
        f"\nALL TESTS PASSED: {len(local_queries)} LOCAL_CHAT + "
        f"{len(vision_queries)} VISION_ACTION + {len(tool_cases)} GUARDED_TOOL verified."
    )


if __name__ == "__main__":
    run_tests()
