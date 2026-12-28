"""Universal tools module for EchoDriver.

Phase 1 provides `run_terminal_command`.
Future phases can register additional tools here (Playwright browser automation,
PyAutoGUI + Vision GUI control, MCP clients for Gmail/Calendar/Drive, image gen).
"""

import shlex
import subprocess
from config import COMMAND_TIMEOUT_SECONDS

MAX_OUTPUT_CHARS = 4000
_SHELL_META_CHARS = ("|", ">", "<", "&", ";", "%", "^", "`", "$(")


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n... [output truncated at {limit} chars]"


def run_terminal_command(command: str) -> str:
    """Execute a terminal command safely, preferring `shell=False` argv lists when possible.

    Args:
        command: The exact shell command to run (Windows cmd/PowerShell or POSIX shell).

    Returns:
        A formatted string containing the exit code, stdout, and stderr.
    """
    raw = (command or "").strip()
    if not raw or "\x00" in raw:
        return "ERROR: Empty or invalid command provided."

    use_shell = any(tok in raw for tok in _SHELL_META_CHARS)
    run_target: str | list[str] = raw
    if not use_shell:
        try:
            argv = shlex.split(raw, posix=False)
            if argv:
                run_target = argv
            else:
                use_shell = True
        except ValueError:
            use_shell = True

    try:
        completed = subprocess.run(
            run_target,
            shell=use_shell,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=COMMAND_TIMEOUT_SECONDS,
        )

        stdout = _truncate((completed.stdout or "").strip())
        stderr = _truncate((completed.stderr or "").strip())

        parts = [f"exit_code={completed.returncode}"]
        if stdout:
            parts.append(f"stdout:\n{stdout}")
        if stderr:
            parts.append(f"stderr:\n{stderr}")
        if not stdout and not stderr:
            parts.append("output: (no output)")

        return "\n".join(parts)

    except subprocess.TimeoutExpired:
        return f"ERROR: Command timed out after {COMMAND_TIMEOUT_SECONDS} seconds."
    except Exception as exc:
        return f"ERROR: Failed to execute command: {exc}"


# Registry of tools exposed to Gemini — extend this list in future phases.
from automation_tools import AUTOMATION_TOOLS
from computer_use import COMPUTER_USE_TOOLS
from knowledge_rag import RAG_TOOLS
from memory import MEMORY_TOOLS
from power_tools import POWER_TOOLS
from tools_windows import WINDOWS_TOOLS
from watcher import WATCHER_TOOLS

ALL_TOOLS = [
    run_terminal_command,
    *WINDOWS_TOOLS,
    *COMPUTER_USE_TOOLS,
    *AUTOMATION_TOOLS,
    *POWER_TOOLS,
    *MEMORY_TOOLS,
    *RAG_TOOLS,
    *WATCHER_TOOLS,
]
