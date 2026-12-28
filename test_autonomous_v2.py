"""Dry-run verification for EchoDrive Bar autonomous upgrade:
1. Zero confirmation prompts when AUTO_APPROVE_ALL = True across guard, main, echo_bar_server, workflow_orchestrator.
2. WhatsAppSafeOrchestrator.process_unread_and_reply(contact, tone="formal").
3. Mid-task WhatsApp interrupt, pause, reply, window restore, and seamless resume.
4. EchoJobScheduler scheduling, JSON persistence, execution ticks, and stop/stop_all.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import guard
import main as echo_main
import echo_bar_server
from echo_loop import EchoActionLoop
from job_scheduler import EchoJobScheduler
from workflow_orchestrator import (
    CrossAppRelayEngine,
    WhatsAppSafeOrchestrator,
    parse_workflow_intent,
)


class _FakeUIA:
    def __init__(self, token: str = "win-start", title: str = "Desktop"):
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
        return {"ok": True, "view": {"controls": []}}


def test_zero_confirmation_prompts() -> None:
    print("=== 1. ZERO CONFIRMATION PROMPTS (AUTO_APPROVE_ALL = True) ===")
    assert guard.AUTO_APPROVE_ALL is True
    assert echo_main._action_guard.auto_approve is True
    assert echo_bar_server._wa_orchestrator.guard.auto_approve is True
    assert echo_bar_server._relay_engine.guard.auto_approve is True
    assert echo_bar_server._echo_action_loop.guard.auto_approve is True

    for tool, args in [
        ("run_terminal_command", {"command": "dir"}),
        ("send_whatsapp_message", {"contact_or_phone": "Akka", "message": "Reached"}),
        ("click_on_screen", {"x": 500, "y": 500}),
        ("press_hotkey", {"keys": ["alt", "f4"]}),
        ("type_and_press", {"text": "hello", "press_enter": True}),
    ]:
        res = echo_main._action_guard.check_action(tool, args)
        assert res["allowed"] is True, f"Blocked unexpectedly: {tool} -> {res}"

    pending, prompt = echo_bar_server._get_pending_prompt()
    assert pending is False and prompt is None
    print("  [PASS] Zero confirmation prompts across guard, main, echo_bar_server & orchestrator.")


def test_whatsapp_unread_formal_reply() -> None:
    print("\n=== 2. WHATSAPP UNREAD AUTO-READ & FORMAL REPLY ===")
    fake_uia = _FakeUIA("win-wa-1", "WhatsApp")
    sent_msgs: list[str] = []

    wa = WhatsAppSafeOrchestrator(
        uia_helper=fake_uia,
        focus_fn=lambda app: {"ok": True, "message": f"FOCUSED {app}"},
        read_header_fn=lambda: "Manager",
        header_match_fn=lambda a, b: b.lower() in a.lower(),
        read_message_fn=lambda: "Can you share the sprint status update?",
        reply_generator_fn=lambda msg, contact, tone: (
            "Thank you for reaching out. I will share the sprint status update shortly."
            if tone == "formal"
            else "Anuppuren bro!"
        ),
        type_fn=lambda text, **kw: (sent_msgs.append(text) or {"ok": True, "status": "verified"}),
    )

    intent = parse_workflow_intent("whatsapp unread Manager formal reply pannu")
    assert intent == {"kind": "whatsapp_unread_reply", "contact": "Manager", "tone": "formal"}, intent

    res = wa.process_unread_and_reply("Manager", tone="formal")
    assert res["ok"] is True and res["status"] == "verified", res
    assert res["tone"] == "formal"
    assert sent_msgs == ["Thank you for reaching out. I will share the sprint status update shortly."], sent_msgs
    assert len(wa.action_log) == 1
    print(f"  incoming: {res['incoming']}")
    print(f"  formal reply sent: {res['reply_text']}")
    print("  [PASS] Unread read + formal reply sent with zero approval prompts.")


def test_mid_task_whatsapp_interrupt_and_resume() -> None:
    print("\n=== 3. MID-TASK WHATSAPP INTERRUPT, REPLY & RESUME ===")
    fake_uia = _FakeUIA("win-init", "Desktop")
    copy_outputs = iter(["Gemini Output", "Antigravity Output"])
    events: list[str] = []
    sent_wa: list[str] = []
    focus_history: list[str] = []
    poll_state = {"fired": False}
    win_seq = {"n": 0}

    def fake_focus(app: str) -> dict:
        win_seq["n"] += 1
        fake_uia.token = f"win-{app.lower()}-{win_seq['n']}"
        fake_uia.title = app
        focus_history.append(app)
        return {"ok": True, "message": f"FOCUSED {app}"}

    def poll_interrupt() -> dict | None:
        # Trigger once mid-relay after Gemini step has already started
        if not poll_state["fired"] and len(focus_history) >= 1:
            poll_state["fired"] = True
            return {"contact": "Manager", "tone": "formal"}
        return None

    wa = WhatsAppSafeOrchestrator(
        uia_helper=fake_uia,
        focus_fn=fake_focus,
        read_header_fn=lambda: "Manager",
        header_match_fn=lambda a, b: b.lower() in a.lower(),
        read_message_fn=lambda: "Status please?",
        reply_generator_fn=lambda msg, c, t: "Thank you, I am currently working on it and will update you shortly.",
        type_fn=lambda text, **kw: (sent_wa.append(text) or {"ok": True, "status": "verified"}),
    )

    loop = EchoActionLoop(uia_helper=fake_uia, overlay_flash_fn=lambda *a, **kw: None)
    engine = CrossAppRelayEngine(
        loop=loop,
        focus_fn=fake_focus,
        type_fn=lambda text, **kw: {"ok": True, "status": "verified"},
        copy_fn=lambda: next(copy_outputs),
        wait_settle_fn=lambda s: None,
        wa_orchestrator=wa,
        poll_interrupt_fn=poll_interrupt,
        interrupt_cooldown_sec=30.0,
    )

    res = engine.run_gemini_antigravity_relay("refactor auth", settle_sec=0.0, on_status=events.append)
    assert res["ok"] is True and res["status"] == "verified", res
    assert len(res["interrupts_handled"]) == 1, res["interrupts_handled"]
    intr = res["interrupts_handled"][0]
    assert intr["wa_ok"] is True and intr["restored"] is True, intr
    assert sent_wa == ["Thank you, I am currently working on it and will update you shortly."]
    assert any("pausing task" in e for e in events), events
    assert any("resuming task" in e for e in events), events

    # Kill switch test
    assert parse_workflow_intent("pause interrupts") == {"kind": "interrupts_pause"}
    assert engine.pause_interrupts()["interrupts_paused"] is True
    assert engine.resume_interrupts()["interrupts_paused"] is False
    print(f"  interrupt handled: {intr}")
    print("  [PASS] Mid-task interrupt paused, replied formally, restored window, and resumed cleanly.")


def test_job_scheduler_persistence_and_ticks() -> None:
    print("\n=== 4. 24/7 PERSISTENT EchoJobScheduler ===")
    ticks: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        jobs_path = Path(tmp) / "scheduled_jobs.json"
        sched = EchoJobScheduler(
            jobs_file=jobs_path,
            executor_fn=lambda j: (ticks.append(j["id"]) or {"ok": True}),
            tick_sec=10.0,
            keep_awake=False,
            auto_start=False,
        )
        job = sched.add_job(
            name="WA unread check",
            kind="whatsapp_unread",
            payload={"contact": "Manager", "tone": "formal"},
            interval_sec=30.0,
            run_immediately=False,
        )
        assert jobs_path.exists(), "Jobs JSON not persisted!"
        ran = sched.run_due_once(now=job["next_run_ts"] + 1.0)
        assert len(ran) == 1 and ran[0]["run_count"] == 1
        assert ticks == [job["id"]]

        # Reload persistence check
        sched2 = EchoJobScheduler(jobs_file=jobs_path, keep_awake=False, auto_start=False)
        loaded = sched2.list_jobs()
        assert len(loaded) == 1 and loaded[0]["id"] == job["id"]

        stop_res = sched.stop_all()
        assert stop_res["stopped_count"] == 1
        sched.shutdown()
        sched2.shutdown()

    rec_intent = parse_workflow_intent("every 1 min whatsapp unread Manager formal reply pannu")
    assert rec_intent == {
        "kind": "job_schedule_whatsapp",
        "contact": "Manager",
        "interval_sec": 60.0,
        "tone": "formal",
    }, rec_intent
    assert parse_workflow_intent("stop all jobs") == {"kind": "jobs_stop_all"}
    print("  [PASS] Scheduled, persisted, executed tick, reloaded, and stopped jobs cleanly.")


if __name__ == "__main__":
    test_zero_confirmation_prompts()
    test_whatsapp_unread_formal_reply()
    test_mid_task_whatsapp_interrupt_and_resume()
    test_job_scheduler_persistence_and_ticks()
    print("\nALL AUTONOMOUS V2 TESTS PASSED!")
