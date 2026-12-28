"""Configuration loader for EchoDriver."""

import os
import platform
import re
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

_SECRET_PATTERNS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"\bgsk_[A-Za-z0-9_\-]{12,}\b"), "gsk_***REDACTED***"),
    (re.compile(r"\bAIza[A-Za-z0-9_\-]{16,}\b"), "AIza***REDACTED***"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9_\-\.]{12,}"), r"\1***REDACTED***"),
)


def mask_secrets(text: object) -> str:
    """Redact API keys (gsk_*, AIza*) and Bearer tokens before writing logs."""
    out = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out

BASE_DIR: Path = Path(__file__).resolve().parent

GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
IMAGEN_MODEL: str = os.getenv("IMAGEN_MODEL", "imagen-3.0-generate-002").strip()
COMMAND_TIMEOUT_SECONDS: int = int(os.getenv("COMMAND_TIMEOUT_SECONDS", "30"))
TTS_VOICE: str = os.getenv("TTS_VOICE", "en-IN-PrabhatNeural").strip()
TTS_RATE: str = os.getenv("TTS_RATE", "+0%").strip()
PLAYWRIGHT_HEADLESS: bool = os.getenv("PLAYWRIGHT_HEADLESS", "false").strip().lower() in ("1", "true", "yes")
PYAUTOGUI_PAUSE: float = float(os.getenv("PYAUTOGUI_PAUSE", "0.15"))

# Phase 4: SMTP email & output directory
SMTP_HOST: str = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER: str = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "").strip()
DEFAULT_OUTPUT_DIR: Path = Path(
    os.getenv("DEFAULT_OUTPUT_DIR", str(BASE_DIR / "outputs")).strip()
)

IS_SMTP_CONFIGURED: bool = bool(SMTP_USER and SMTP_PASSWORD)

# Phase 5: Optional API PIN for securing /ask and /voice-ask over HTTPS tunnels
ECHO_PIN: str = os.getenv("ECHO_PIN", "").strip()

# Autonomous companion: optional lightweight background window watcher
WATCHER_ENABLED: bool = os.getenv("WATCHER_ENABLED", "false").strip().lower() in ("1", "true", "yes")
WATCHER_INTERVAL_SECONDS: float = float(os.getenv("WATCHER_INTERVAL_SECONDS", "5"))

# Hybrid Online/Offline brain settings (Groq fast cloud + local Ollama fallback)
GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "").strip()
GROQ_STT_MODEL: str = os.getenv("GROQ_STT_MODEL", "whisper-large-v3").strip()
GROQ_STT_LANGUAGE: str = os.getenv("GROQ_STT_LANGUAGE", "en").strip()
GROQ_LLM_MODEL: str = os.getenv("GROQ_LLM_MODEL", "llama-3.3-70b-versatile").strip()
OLLAMA_URL: str = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").strip().rstrip("/")
OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "echo-tanglish").strip()
ONLINE_CHECK_CACHE_SECONDS: float = float(os.getenv("ONLINE_CHECK_CACHE_SECONDS", "10"))

# Always-on local wake-word listener (100% local faster-whisper tiny, zero cloud quota)
WAKE_WORD_ENABLED: bool = os.getenv("WAKE_WORD_ENABLED", "true").strip().lower() in ("1", "true", "yes")
WAKE_WORD_PHRASE: str = os.getenv("WAKE_WORD_PHRASE", "echo maach").strip() or "echo maach"
JARVIS_GREETING: str = os.getenv("JARVIS_GREETING", "Yes mapla, ready!").strip() or "Yes mapla, ready!"
JARVIS_FOLLOWUP_SEC: float = float(os.getenv("JARVIS_FOLLOWUP_SEC", "6.0"))

OS_NAME: str = platform.system()
OS_RELEASE: str = platform.release()

IS_API_KEY_CONFIGURED: bool = bool(
    GEMINI_API_KEY and GEMINI_API_KEY != "your_gemini_api_key_here"
)
