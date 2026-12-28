"""24/7 Persistent Background Job Scheduler (`job_scheduler.py`).

Features:
- Lightweight daemon thread scheduler (`EchoJobScheduler`) that executes
  recurring jobs (e.g., WhatsApp unread formal auto-reply checks, Echo commands,
  relay workflows) continuously as long as the laptop is on.
- Persists active job definitions to `logs/scheduled_jobs.json` so they survive
  restarts.
- Optionally keeps Windows awake while at least one active job exists via
  `ctypes.windll.kernel32.SetThreadExecutionState` (released cleanly on stop).
"""

from __future__ import annotations

import ctypes
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_JOBS_FILE = BASE_DIR / "logs" / "scheduled_jobs.json"

# Win32 SetThreadExecutionState flags
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _set_windows_keep_awake(enabled: bool) -> bool:
    """Keep Windows awake while background jobs are active; release cleanly when off."""
    try:
        flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED if enabled else ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
        return True
    except Exception:
        return False


class EchoJobScheduler:
    """Persistent recurring job scheduler for EchoDrive."""

    def __init__(
        self,
        jobs_file: Path | str = DEFAULT_JOBS_FILE,
        executor_fn: Callable[[dict[str, Any]], Any] | None = None,
        tick_sec: float = 1.0,
        keep_awake: bool = True,
        auto_start: bool = False,
    ) -> None:
        self.jobs_file = Path(jobs_file)
        self.executor_fn = executor_fn
        self.tick_sec = max(0.05, float(tick_sec))
        self.keep_awake = bool(keep_awake)

        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._awake_active = False

        self._load_jobs()
        if auto_start:
            self.start()

    def _load_jobs(self) -> None:
        if not self.jobs_file.exists():
            return
        try:
            raw = json.loads(self.jobs_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                now = time.time()
                for item in raw:
                    if not isinstance(item, dict) or not item.get("id"):
                        continue
                    job = dict(item)
                    job.setdefault("active", True)
                    job.setdefault("run_count", 0)
                    job.setdefault("last_run_ts", 0.0)
                    job.setdefault("last_result", None)
                    job["next_run_ts"] = now + float(job.get("interval_sec", 60.0))
                    self._jobs[job["id"]] = job
        except Exception:
            pass

    def _save_jobs(self) -> None:
        try:
            self.jobs_file.parent.mkdir(parents=True, exist_ok=True)
            data = [
                {
                    "id": j["id"],
                    "name": j["name"],
                    "kind": j["kind"],
                    "payload": j["payload"],
                    "interval_sec": j["interval_sec"],
                    "active": j["active"],
                    "run_count": j["run_count"],
                    "last_run_ts": j["last_run_ts"],
                    "last_result": j["last_result"],
                }
                for j in self._jobs.values()
            ]
            self.jobs_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _sync_keep_awake(self) -> None:
        if not self.keep_awake:
            return
        has_active = any(j.get("active") for j in self._jobs.values())
        if has_active and not self._awake_active:
            _set_windows_keep_awake(True)
            self._awake_active = True
        elif not has_active and self._awake_active:
            _set_windows_keep_awake(False)
            self._awake_active = False

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop, name="EchoJobSchedulerThread", daemon=True
            )
            self._thread.start()
            self._sync_keep_awake()

    def shutdown(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        with self._lock:
            if self._awake_active:
                _set_windows_keep_awake(False)
                self._awake_active = False

    def add_job(
        self,
        name: str,
        kind: str,
        payload: dict[str, Any] | None = None,
        interval_sec: float = 60.0,
        run_immediately: bool = False,
    ) -> dict[str, Any]:
        job_id = "job-" + uuid.uuid4().hex[:8]
        interval = max(1.0, float(interval_sec))
        now = time.time()
        job = {
            "id": job_id,
            "name": (name or kind).strip(),
            "kind": (kind or "command").strip(),
            "payload": dict(payload or {}),
            "interval_sec": interval,
            "active": True,
            "run_count": 0,
            "last_run_ts": 0.0,
            "next_run_ts": now if run_immediately else now + interval,
            "last_result": None,
        }
        with self._lock:
            self._jobs[job_id] = job
            self._save_jobs()
            self._sync_keep_awake()
        self.start()
        return dict(job)

    def stop_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"ok": False, "error": f"Job '{job_id}' not found."}
            job["active"] = False
            self._save_jobs()
            self._sync_keep_awake()
            return {"ok": True, "job": dict(job)}

    def stop_all(self) -> dict[str, Any]:
        with self._lock:
            count = 0
            for job in self._jobs.values():
                if job.get("active"):
                    job["active"] = False
                    count += 1
            self._save_jobs()
            self._sync_keep_awake()
            return {"ok": True, "stopped_count": count}

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(j) for j in self._jobs.values()]

    def run_due_once(self, now: float | None = None) -> list[dict[str, Any]]:
        """Execute all currently due active jobs (safe for both daemon loop & unit tests)."""
        ts = time.time() if now is None else now
        due: list[dict[str, Any]] = []
        with self._lock:
            for job in self._jobs.values():
                if job.get("active") and ts >= float(job.get("next_run_ts", 0.0)):
                    job["next_run_ts"] = ts + float(job["interval_sec"])
                    due.append(dict(job))

        executed: list[dict[str, Any]] = []
        for job_copy in due:
            res_summary: Any = "no_executor"
            if self.executor_fn is not None:
                try:
                    res_summary = self.executor_fn(job_copy)
                except Exception as exc:
                    res_summary = {"ok": False, "error": str(exc)}
            with self._lock:
                live = self._jobs.get(job_copy["id"])
                if live is not None:
                    live["run_count"] = int(live.get("run_count", 0)) + 1
                    live["last_run_ts"] = ts
                    live["last_result"] = res_summary
                    executed.append(dict(live))
            self._save_jobs()
        return executed

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_due_once()
            except Exception:
                pass
            self._stop_event.wait(timeout=self.tick_sec)
