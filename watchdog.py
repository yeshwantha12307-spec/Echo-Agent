"""24/7 Watchdog for EchoDriver FastAPI Server.

Checks `http://127.0.0.1:8000/` every 15 seconds and automatically restarts
`uvicorn main:app --host 0.0.0.0 --port 8000` silently via `pythonw.exe`
if the server stops responding or exits. Logs events to `logs/echo_watchdog.log`.
"""

from datetime import datetime, timezone
from pathlib import Path
import subprocess
import time
import urllib.request

from config import ECHO_PIN

BASE_DIR = Path(__file__).resolve().parent
LOGS_DIR = BASE_DIR / "logs"
WATCHDOG_LOG = LOGS_DIR / "echo_watchdog.log"
SERVER_LOG = LOGS_DIR / "echo_server.log"
VENV_PYTHONW = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"
HEALTH_URL = "http://127.0.0.1:8000/live-control/status"
FALLBACK_URL = "http://127.0.0.1:8000/"
INTERVAL_SECONDS = 15


def _log(msg: str) -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    line = f"[{ts}] {msg}\n"
    try:
        with WATCHDOG_LOG.open("a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def _is_server_healthy() -> bool:
    headers = {"Accept": "application/json"}
    if ECHO_PIN:
        headers["X-Echo-Pin"] = ECHO_PIN
    for url in (HEALTH_URL, FALLBACK_URL):
        try:
            req = urllib.request.Request(url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            continue
    return False


def _start_server() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    pyw = str(VENV_PYTHONW) if VENV_PYTHONW.exists() else "pythonw"
    with SERVER_LOG.open("a", encoding="utf-8") as out:
        subprocess.Popen(
            [pyw, "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"],
            cwd=str(BASE_DIR),
            stdout=out,
            stderr=out,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
        )
    _log("Restarted EchoDriver uvicorn server silently.")


def run_watchdog() -> None:
    _log("EchoDriver 24/7 Watchdog started (interval=15s).")
    while True:
        if not _is_server_healthy():
            _log("Server unreachable on port 8000 — triggering auto-restart.")
            try:
                _start_server()
            except Exception as exc:
                _log(f"ERROR restarting server: {exc}")
            time.sleep(4)
        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    run_watchdog()
