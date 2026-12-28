"""Voice module for EchoDriver (Phase 2).

Handles:
- Tanglish Speech-to-Text (STT) using Gemini 2.5 Flash multimodal audio input.
- Tanglish Text-to-Speech (TTS) using Edge TTS (free, fast neural voices).
"""

import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import tempfile
import threading
import time
import wave
from pathlib import Path
import edge_tts
import requests
from google import genai
from google.genai import types

from config import (
    GEMINI_MODEL,
    GROQ_API_KEY,
    GROQ_STT_LANGUAGE,
    GROQ_STT_MODEL,
    TTS_RATE,
    TTS_VOICE,
    mask_secrets,
)

GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
_STT_LOG_PATH = Path(__file__).resolve().parent / "logs" / "echo_bar_server.log"
_STT_LOGGER = logging.getLogger("echo.voice_stt")
_STT_LOGGER.setLevel(logging.INFO)
_STT_LOGGER.propagate = False


def _ensure_stt_handler() -> None:
    if _STT_LOGGER.handlers:
        return
    try:
        _STT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            str(_STT_LOG_PATH),
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("[%(asctime)s] [VoiceSTT] %(message)s", "%Y-%m-%d %H:%M:%S"))
        _STT_LOGGER.addHandler(handler)
    except Exception:
        pass


def _log_stt(msg: str) -> None:
    """Write secret-masked STT diagnostics to stdout and rotating echo_bar_server.log."""
    safe_msg = mask_secrets(msg)
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [VoiceSTT] {safe_msg}", flush=True)
    _ensure_stt_handler()
    try:
        _STT_LOGGER.info(safe_msg)
    except Exception:
        pass

_WHISPER_LOCK = threading.Lock()
_WHISPER_MODEL = None
_WHISPER_MODEL_SIZE = os.getenv("OFFLINE_WHISPER_MODEL", "tiny").strip() or "tiny"

MIME_BY_EXTENSION = {
    ".webm": "audio/webm",
    ".wav": "audio/wav",
    ".mp3": "audio/mp3",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".flac": "audio/flac",
}

STT_PROMPT = (
    "Transcribe this spoken audio accurately for a desktop AI assistant.\n"
    "LANGUAGE & CODE-SWITCHING RULES:\n"
    "- The speaker uses natural Tamil Nadu Tanglish (mixed Tamil + English in one sentence, "
    "e.g., 'indha chat-ku reply pannu', '8th contact open pannu', 'naan thoongiten nu anuppu').\n"
    "- Write Tamil words in natural Roman/Latin script (Tanglish). Do NOT output Tamil script.\n"
    "- Preserve English tech, app, and action words accurately: reply, slept, WhatsApp, YouTube, "
    "Chrome, focus, close, scroll, screenshot, send, search, Antigravity, Gemini, Calculator, Wi-Fi.\n"
    "- Strip stray filler sounds ('aa', 'umm', 'uh', 'naa u') and ignore background ad/TV bleed.\n"
    "- Use phonetic & sentence context to fix common homophones: "
    "'I slipped' in sleep context -> 'I slept', 'replay' in messaging context -> 'reply', "
    "'open you tube' -> 'open YouTube'.\n"
    "Return ONLY the clean transcript text with no quotes, no labels, and no commentary. "
    "If the audio is silent or unintelligible, return an empty string."
)


def infer_mime_type(filename: str | None, content_type: str | None) -> str:
    """Resolve a Gemini-compatible audio MIME type from filename or header."""
    if content_type:
        base_type = content_type.split(";", 1)[0].strip().lower()
        if base_type.startswith("audio/"):
            return base_type
    if filename:
        lower = filename.lower()
        for ext, mime in MIME_BY_EXTENSION.items():
            if lower.endswith(ext):
                return mime
    return "audio/webm"


def trim_wav_silence(
    audio_bytes: bytes,
    mime_type: str,
    threshold: int = 320,
    pad_ms: int = 120,
) -> bytes:
    """Trim leading/trailing silence from PCM16 WAV bytes for faster STT & less noise bleed."""
    if not audio_bytes or "wav" not in (mime_type or "").lower():
        return audio_bytes
    try:
        import numpy as np

        with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            raw = wf.readframes(wf.getnframes())

        if sampwidth != 2 or not raw:
            return audio_bytes

        samples = np.frombuffer(raw, dtype=np.int16)
        if channels > 1:
            mono = np.abs(samples.reshape(-1, channels)).max(axis=1)
        else:
            mono = np.abs(samples)

        active = np.where(mono >= threshold)[0]
        if active.size == 0:
            return audio_bytes

        pad_frames = int(framerate * (pad_ms / 1000.0))
        start_idx = max(0, int(active[0]) - pad_frames)
        end_idx = min(len(mono), int(active[-1]) + pad_frames)

        if channels > 1:
            trimmed = samples.reshape(-1, channels)[start_idx:end_idx].tobytes()
        else:
            trimmed = samples[start_idx:end_idx].tobytes()

        out = io.BytesIO()
        with wave.open(out, "wb") as wf_out:
            wf_out.setnchannels(channels)
            wf_out.setsampwidth(sampwidth)
            wf_out.setframerate(framerate)
            wf_out.writeframes(trimmed)
        return out.getvalue()
    except Exception:
        return audio_bytes


def _get_whisper_model(model_size: str = _WHISPER_MODEL_SIZE):
    """Lazy-load CPU-friendly faster-whisper model only when offline STT is needed."""
    global _WHISPER_MODEL
    if _WHISPER_MODEL is not None:
        return _WHISPER_MODEL
    with _WHISPER_LOCK:
        if _WHISPER_MODEL is None:
            from faster_whisper import WhisperModel  # type: ignore

            _WHISPER_MODEL = WhisperModel(model_size, device="cpu", compute_type="int8")
    return _WHISPER_MODEL


def transcribe_offline_whisper(
    audio_bytes: bytes,
    mime_type: str = "audio/wav",
    model_size: str = _WHISPER_MODEL_SIZE,
) -> str:
    """Offline STT fallback using lazy-loaded CPU `faster-whisper` (int8)."""
    if not audio_bytes:
        return ""

    ext = ".wav"
    low_mime = (mime_type or "").lower()
    if "webm" in low_mime:
        ext = ".webm"
    elif "mp4" in low_mime or "m4a" in low_mime:
        ext = ".m4a"
    elif "mp3" in low_mime:
        ext = ".mp3"
    elif "ogg" in low_mime:
        ext = ".ogg"

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = tmp.name

        model = _get_whisper_model(model_size)
        segments, _info = model.transcribe(tmp_path, beam_size=1, vad_filter=True)
        text = " ".join((seg.text or "").strip() for seg in segments).strip()
        return text
    except Exception:
        return ""
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


_TANGLISH_STT_FIXES: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"\b(?:vatsap|watts\s*app|whats\s+app|what's\s+app|vattap|vatafo)\b", re.IGNORECASE), "whatsapp"),
    (re.compile(r"\banti\s+gravity\b", re.IGNORECASE), "antigravity"),
    (re.compile(r"\byou\s+tube\b", re.IGNORECASE), "youtube"),
    (re.compile(r"\bnave\b", re.IGNORECASE), "naveen"),
    (re.compile(r"\bjemini\b", re.IGNORECASE), "gemini"),
)


def normalize_tanglish_stt(text: str) -> str:
    """Lightweight post-correction for common Indian English / Tanglish phonetic mis-hearings."""
    out = (text or "").strip()
    if not out:
        return ""
    for pat, repl in _TANGLISH_STT_FIXES:
        out = pat.sub(repl, out)
    return re.sub(r"\s+", " ", out).strip()


def transcribe_groq_whisper(
    audio_bytes: bytes,
    mime_type: str = "audio/wav",
    api_key: str | None = None,
    model: str = GROQ_STT_MODEL,
    language: str | None = None,
    temperature: str = "0.0",
    timeout: float = 18.0,
) -> str:
    """Fast English/Tanglish STT via Groq Whisper (`whisper-large-v3`, `temperature=0.0`)."""
    key = (api_key if api_key is not None else os.getenv("GROQ_API_KEY", GROQ_API_KEY)).strip()
    if not key or not audio_bytes:
        return ""

    lang = (
        os.getenv("GROQ_STT_LANGUAGE", GROQ_STT_LANGUAGE)
        if language is None
        else language
    ).strip().lower()

    ext = ".wav"
    low_mime = (mime_type or "").lower()
    if "webm" in low_mime:
        ext = ".webm"
    elif "mp4" in low_mime or "m4a" in low_mime:
        ext = ".m4a"
    elif "mp3" in low_mime:
        ext = ".mp3"
    elif "ogg" in low_mime:
        ext = ".ogg"

    form_data = {
        "model": model,
        "temperature": str(temperature),
        "response_format": "json",
    }
    if lang and lang != "auto":
        form_data["language"] = lang

    _log_stt(
        f"Sending to Groq: model={model} | language={form_data.get('language', 'auto')} | "
        f"temperature={form_data['temperature']} | bytes={len(audio_bytes)} | mime={mime_type or 'audio/wav'}"
    )
    try:
        resp = requests.post(
            GROQ_STT_URL,
            headers={
                "Authorization": f"Bearer {key}",
                "User-Agent": "EchoDriver/1.0",
            },
            data=form_data,
            files={"file": (f"audio{ext}", audio_bytes, mime_type or "audio/wav")},
            timeout=timeout,
        )
        if resp.status_code != 200:
            _log_stt(f"Groq HTTP {resp.status_code}: {resp.text[:300]}")
            return ""
        data = resp.json()
        raw_text = str(data.get("text") or "").strip()
        text = normalize_tanglish_stt(raw_text)
        _log_stt(
            f"Groq HTTP 200 | model={model} | language_sent={form_data.get('language', 'auto')} | "
            f"temperature={form_data['temperature']} | text={text!r}"
        )
        return text
    except Exception as exc:
        _log_stt(f"Groq STT exception: {exc}")
        return ""


def transcribe_tanglish_audio(
    client: genai.Client | None,
    audio_bytes: bytes,
    mime_type: str,
) -> str:
    """Transcribe Tanglish audio via Groq Whisper first, with instant local faster-whisper fallback.

    Avoids waiting on slow Gemini Free Tier 429/quota retry backoffs.
    """
    cleaned_bytes = trim_wav_silence(audio_bytes, mime_type)

    # 1. Groq Whisper (`whisper-large-v3-turbo`) — fast (~0.5s) primary STT when key is set
    groq_key = (os.getenv("GROQ_API_KEY", GROQ_API_KEY) or "").strip()
    if groq_key:
        groq_text = transcribe_groq_whisper(cleaned_bytes, mime_type, api_key=groq_key)
        if groq_text:
            return groq_text

    # 2. Instant fallback to local CPU faster-whisper (never wait 52s on Gemini 429)
    return normalize_tanglish_stt(transcribe_offline_whisper(cleaned_bytes, mime_type))


def _clean_text_for_speech(text: str) -> str:
    """Strip markdown symbols so TTS reads replies naturally."""
    cleaned = re.sub(r"```[\s\S]*?```", " ", text)
    cleaned = re.sub(r"[*_`#>~]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


async def synthesize_speech_mp3(
    text: str,
    voice: str = TTS_VOICE,
    rate: str = TTS_RATE,
) -> bytes:
    """Convert Echo's Tanglish text reply into MP3 audio bytes using edge-tts."""
    spoken_text = _clean_text_for_speech(text)
    if not spoken_text:
        return b""

    communicate = edge_tts.Communicate(text=spoken_text, voice=voice, rate=rate)
    chunks: list[bytes] = []
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio" and chunk.get("data"):
            chunks.append(chunk["data"])
    return b"".join(chunks)
