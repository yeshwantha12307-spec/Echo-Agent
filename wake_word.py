"""100% Local Always-On Wake-Word Listener (`wake_word.py`) for EchoDrive.

Listens continuously on the default microphone via `sounddevice` (16kHz mono PCM)
using a lightweight RMS/energy burst gate (`0.5s`–`2.2s`). Only short speech
bursts above the noise floor are transcribed locally with CPU `faster-whisper`
(`tiny`, `int8`) — zero background audio is ever sent to Groq or any cloud API.
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Callable

SAMPLE_RATE = 16000
BLOCK_SEC = 0.1
DEFAULT_RMS_THRESHOLD = 0.016
MIN_BURST_SEC = 0.5
MAX_BURST_SEC = 2.2
END_SILENCE_SEC = 0.45
DEFAULT_COOLDOWN_SEC = 2.0

# Fuzzy/phonetic aliases commonly produced by tiny Whisper for "echo maach"
WAKE_ALIASES: tuple[str, ...] = (
    "echo maach",
    "echo mach",
    "echo machi",
    "echo match",
    "echo march",
    "echo much",
    "echo max",
    "eco maach",
    "eco mach",
    "eco match",
    "eco march",
    "eco much",
    "hey echo",
    "hi echo",
    "ok echo",
)


def _normalize_phrase(text: str) -> str:
    clean = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    return re.sub(r"\s+", " ", clean).strip()


def matches_wake_phrase(transcript: str, target_phrase: str = "echo maach") -> tuple[bool, str]:
    """Return `(matched, matched_variant)` for fuzzy/phonetic wake-word checks."""
    norm = _normalize_phrase(transcript)
    if not norm:
        return False, ""

    target_norm = _normalize_phrase(target_phrase)
    candidates = (target_norm,) + WAKE_ALIASES if target_norm else WAKE_ALIASES
    for alias in candidates:
        if alias and alias in norm:
            return True, alias

    # Loose token check: "echo"/"eco" followed closely by "ma*"/"match"/"max"
    if re.search(r"\b(?:echo|eco)\s+(?:ma\w*|match|max|much)\b", norm):
        return True, target_norm or "echo maach"

    return False, ""


class WakeWordListener:
    """Lightweight daemon listener triggering `on_wake(matched_text)` locally."""

    def __init__(
        self,
        on_wake: Callable[[str], None],
        phrase: str = "echo maach",
        model_size: str | None = None,
        rms_threshold: float = DEFAULT_RMS_THRESHOLD,
        cooldown_sec: float = DEFAULT_COOLDOWN_SEC,
        is_busy_fn: Callable[[], bool] | None = None,
        enabled: bool = True,
    ) -> None:
        self.on_wake = on_wake
        self.phrase = (phrase or "echo maach").strip()
        self.model_size = (model_size or os.getenv("OFFLINE_WHISPER_MODEL", "tiny")).strip() or "tiny"
        self.rms_threshold = float(rms_threshold)
        self.cooldown_sec = float(cooldown_sec)
        self.is_busy_fn = is_busy_fn

        self._enabled = bool(enabled)
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._model = None
        self._last_trigger_ts = 0.0
        self._lock = threading.Lock()

    def is_enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, flag: bool) -> None:
        with self._lock:
            self._enabled = bool(flag)

    def start(self) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return True
            self._stop_evt.clear()
            self._thread = threading.Thread(
                target=self._run_loop, name="EchoWakeWordThread", daemon=True
            )
            self._thread.start()
            print(
                f'[WakeWord] Listener started (phrase="{self.phrase}", '
                f'model={self.model_size}, enabled={self._enabled})',
                flush=True,
            )
            return True

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _get_model(self):
        if self._model is None:
            from faster_whisper import WhisperModel  # type: ignore

            self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
        return self._model

    def _transcribe_burst(self, pcm_float32) -> str:
        try:
            model = self._get_model()
            try:
                segments, _info = model.transcribe(
                    pcm_float32,
                    language="en",
                    beam_size=1,
                    vad_filter=True,
                    without_timestamps=True,
                )
            except Exception:
                segments, _info = model.transcribe(
                    pcm_float32,
                    language="en",
                    beam_size=1,
                    vad_filter=False,
                    without_timestamps=True,
                )
            return " ".join((seg.text or "").strip() for seg in segments).strip()
        except Exception:
            return ""

    def _run_loop(self) -> None:
        try:
            import numpy as np
            import sounddevice as sd
        except Exception as exc:
            print(f"[WakeWord] Audio dependency missing ({exc}) — listener idle.", flush=True)
            return

        block_samples = int(SAMPLE_RATE * BLOCK_SEC)
        min_samples = int(SAMPLE_RATE * MIN_BURST_SEC)
        max_samples = int(SAMPLE_RATE * MAX_BURST_SEC)

        while not self._stop_evt.is_set():
            if not self.is_enabled() or (self.is_busy_fn and self.is_busy_fn()):
                time.sleep(0.25)
                continue

            try:
                with sd.InputStream(
                    samplerate=SAMPLE_RATE,
                    channels=1,
                    dtype="float32",
                    blocksize=block_samples,
                ) as stream:
                    burst: list = []
                    total_samples = 0
                    silence_start = 0.0

                    while not self._stop_evt.is_set() and self.is_enabled():
                        if self.is_busy_fn and self.is_busy_fn():
                            burst.clear()
                            total_samples = 0
                            silence_start = 0.0
                            break

                        data, _ = stream.read(block_samples)
                        chunk = data[:, 0].copy()
                        rms = float(np.sqrt(np.mean(chunk * chunk)))
                        now = time.monotonic()

                        if rms >= self.rms_threshold:
                            burst.append(chunk)
                            total_samples += len(chunk)
                            silence_start = 0.0
                            if total_samples >= max_samples:
                                self._process_burst(np.concatenate(burst, axis=0))
                                burst.clear()
                                total_samples = 0
                        elif burst:
                            burst.append(chunk)
                            total_samples += len(chunk)
                            if silence_start == 0.0:
                                silence_start = now
                            elif (now - silence_start) >= END_SILENCE_SEC or total_samples >= max_samples:
                                if total_samples >= min_samples:
                                    self._process_burst(np.concatenate(burst, axis=0))
                                burst.clear()
                                total_samples = 0
                                silence_start = 0.0
            except Exception:
                time.sleep(1.0)

    def _process_burst(self, pcm_float32) -> None:
        now = time.monotonic()
        if (now - self._last_trigger_ts) < self.cooldown_sec:
            return
        try:
            import numpy as np

            burst_rms = float(np.sqrt(np.mean(pcm_float32 * pcm_float32)))
        except Exception:
            burst_rms = 0.0
        text = self._transcribe_burst(pcm_float32)
        if not text:
            return
        print(f'[WakeWord] Burst rms={burst_rms:.4f} -> "{text}"', flush=True)
        matched, variant = matches_wake_phrase(text, self.phrase)
        if matched:
            self._last_trigger_ts = now
            print(f'[WakeWord] Triggered: "{self.phrase}" (heard="{text}", matched="{variant}")', flush=True)
            try:
                self.on_wake(variant or self.phrase)
            except Exception:
                pass
