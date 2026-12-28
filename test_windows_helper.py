"""Verification script for EchoDriver `windows_helper.py` (read-only checks only)."""

from windows_helper import WindowsHelper


def main() -> None:
    helper = WindowsHelper()

    print("1. Compiling / locating windows-helper.exe ...")
    comp = helper.ensure_compiled()
    print("   ->", comp)
    assert comp.get("ok"), f"Compilation failed: {comp}"

    print("\n2. Calling get_focus_info() (read-only) ...")
    focus = helper.get_focus_info()
    print("   -> ok:", focus.get("ok"))
    if focus.get("ok"):
        f = focus["focus"]
        print("   -> window token:", f.get("window", "")[:20] + "...")
        print("   -> frame:", f.get("frame"))
        print("   -> has focused field:", f.get("field") is not None)
    else:
        print("   -> note:", focus.get("error"))

    print("\n3. Calling list_controls(named=True) (read-only) ...")
    ctrl_res = helper.list_controls(named=True)
    print("   -> ok:", ctrl_res.get("ok"))
    if ctrl_res.get("ok"):
        view = ctrl_res["view"]
        controls = view.get("controls") or []
        print(f"   -> controls found: {len(controls)} (truncated={view.get('truncated')})")
        for c in controls[:5]:
            print(f"      - [{c.get('role')}] {c.get('name')!r} @ ({int(c.get('x', 0))}, {int(c.get('y', 0))})")
    else:
        print("   -> note:", ctrl_res.get("error"))

    print("\nVerification finished cleanly (zero destructive actions performed).")


if __name__ == "__main__":
    main()
