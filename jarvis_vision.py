"""JARVIS Active-Window Screen Awareness (`jarvis_vision.py`).

Captures the current screen into an in-memory JPEG buffer using Pillow
(`ImageGrab.grab()`) without writing permanent files to disk. Analyzes the
buffer using Gemini Vision (or Groq Vision fallback when configured).
"""

from __future__ import annotations

import base64
import io
import os
import time

from PIL import Image, ImageGrab

from config import GEMINI_API_KEY, GEMINI_MODEL, GROQ_API_KEY, mask_secrets


def capture_screen_jpeg(max_width: int = 1024, quality: int = 70) -> tuple[bytes, tuple[int, int]]:
    """Capture the live desktop screen strictly in-memory as a resized JPEG."""
    img = ImageGrab.grab()
    orig_size = img.size
    if img.width > max_width:
        ratio = max_width / float(img.width)
        new_h = max(1, int(img.height * ratio))
        img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    return buf.getvalue(), orig_size


def is_vision_configured() -> bool:
    gem_ok = bool(GEMINI_API_KEY and GEMINI_API_KEY != "your_gemini_api_key_here")
    groq_ok = bool(GROQ_API_KEY)
    return gem_ok or groq_ok


def describe_screen(question: str = "What is currently visible on my screen?") -> dict:
    """Capture the screen in-memory and answer `question` via Gemini or Groq Vision."""
    q = (question or "What is currently visible on my screen?").strip()
    print(f'[JarvisVision] Analyzed screen (question="{mask_secrets(q)[:80]}")', flush=True)

    try:
        jpeg_bytes, size = capture_screen_jpeg()
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "reply": f"Screen capture failed machi: {mask_secrets(exc)}",
            "provider": None,
        }

    # 1. Try Gemini Vision if configured
    if GEMINI_API_KEY and GEMINI_API_KEY != "your_gemini_api_key_here":
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=GEMINI_API_KEY)
            prompt = (
                "You are Echo (JARVIS). Describe what is on this screenshot concisely in "
                "1-2 short natural Roman Tanglish/English sentences to answer the user.\n"
                f"Question: {q}"
            )
            part = types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg")
            resp = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=[prompt, part],
                config=types.GenerateContentConfig(temperature=0.2, max_output_tokens=160),
            )
            text = (resp.text or "").strip()
            if text:
                return {
                    "ok": True,
                    "status": "verified",
                    "reply": text,
                    "provider": f"gemini:{GEMINI_MODEL}",
                    "screen_size": size,
                    "bytes": len(jpeg_bytes),
                }
        except Exception as exc:
            print(f"[JarvisVision] Gemini Vision fallback: {mask_secrets(exc)}", flush=True)

    # 2. Try Groq Vision fallback if GROQ_API_KEY is present
    if GROQ_API_KEY:
        try:
            import requests

            b64 = base64.b64encode(jpeg_bytes).decode("ascii")
            vision_model = os.getenv(
                "GROQ_VISION_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct"
            ).strip()
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {GROQ_API_KEY}",
                    "User-Agent": "EchoDriver/1.0",
                    "Content-Type": "application/json",
                },
                json={
                    "model": vision_model,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": (
                                        "Answer concisely in 1-2 short natural Tanglish/English sentences: "
                                        + q
                                    ),
                                },
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                                },
                            ],
                        }
                    ],
                    "max_tokens": 160,
                    "temperature": 0.2,
                },
                timeout=18,
            )
            if r.status_code == 200:
                choices = r.json().get("choices") or []
                text = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
                if text:
                    return {
                        "ok": True,
                        "status": "verified",
                        "reply": text,
                        "provider": f"groq:{vision_model}",
                        "screen_size": size,
                        "bytes": len(jpeg_bytes),
                    }
        except Exception as exc:
            print(f"[JarvisVision] Groq Vision fallback: {mask_secrets(exc)}", flush=True)

    return {
        "ok": False,
        "status": "no_provider",
        "reply": (
            f"Captured screen ({size[0]}x{size[1]}) in memory, aana vision API key configure "
            "aagala / rate-limit aagiduchu machi."
        ),
        "provider": None,
        "screen_size": size,
        "bytes": len(jpeg_bytes),
    }
