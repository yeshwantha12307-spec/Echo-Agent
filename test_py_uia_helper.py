"""Read-only verification script for EchoDriver `py_uia_helper.py`."""

from py_uia_helper import PyUIAHelper


def main() -> None:
    helper = PyUIAHelper()

    print("1. Calling get_focus_info() (read-only) ...")
    focus = helper.get_focus_info()
    print("   -> ok:", focus.get("ok"))
    if focus.get("ok"):
        f = focus["focus"]
        print("   -> title:", repr(f.get("title")))
        print("   -> class_name:", repr(f.get("class_name")))
        print("   -> handle:", f.get("handle"), "| pid:", f.get("pid"))
        print("   -> window token:", f.get("window", "")[:20] + "...")
        print("   -> frame:", f.get("frame"))
    else:
        print("   -> error:", focus.get("error"))

    print("\n2. Calling list_controls(named=True) (read-only) ...")
    ctrl_res = helper.list_controls(named=True)
    print("   -> ok:", ctrl_res.get("ok"))
    if ctrl_res.get("ok"):
        view = ctrl_res["view"]
        controls = view.get("controls") or []
        print(f"   -> window title: {view.get('title')!r}")
        print(f"   -> controls found: {len(controls)} (truncated={view.get('truncated')})")
        for c in controls[:8]:
            print(f"      - [{c['role']}] {c['name']!r} @ ({c['x']}, {c['y']}, {c['width']}x{c['height']})")
    else:
        print("   -> error:", ctrl_res.get("error"))

    assert focus.get("ok") and ctrl_res.get("ok"), "One or more UIA checks failed!"
    print("\nPY_UIA_HELPER VERIFICATION PASSED (zero WinError 4551, zero destructive actions).")


if __name__ == "__main__":
    main()
