"""Speech-to-text via Groq's free Whisper (OpenAI-compatible /audio/transcriptions).

Used by the chat page on phones whose browser has no built-in speech recognition (iPhone/Safari,
Firefox): the page records a short clip and posts it here. The audio is sent to Groq and not stored.
"""

from __future__ import annotations

import logging

import httpx

from .config import settings

_log = logging.getLogger(__name__)
_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MAX_BYTES = 4 * 1024 * 1024
_EXT = {"audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "m4a", "audio/webm": "webm",
        "audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/wav": "wav", "audio/x-wav": "wav"}


def transcribe(audio: bytes, mime: str = "audio/webm", lang: str | None = None) -> dict:
    """{"ok": True, "text": ...} or {"ok": False, "error": code}."""
    if not settings.stt_enabled:
        return {"ok": False, "error": "disabled"}
    if not audio or len(audio) < 800:
        return {"ok": False, "error": "empty"}
    if len(audio) > MAX_BYTES:
        return {"ok": False, "error": "too_long"}
    base = (mime or "").split(";")[0].strip().lower()
    ext = _EXT.get(base, "webm")
    data = {"model": settings.stt_model, "response_format": "json", "temperature": "0"}
    if lang in ("en", "hi", "te"):
        data["language"] = lang
    try:
        r = httpx.post(_URL, headers={"Authorization": f"Bearer {settings.stt_key}"},
                       files={"file": (f"voice.{ext}", audio, base or "audio/webm")}, data=data, timeout=30.0)
    except httpx.HTTPError as exc:
        _log.warning("stt request failed: %s", type(exc).__name__)
        return {"ok": False, "error": "unavailable"}
    if r.status_code != 200:
        _log.warning("stt HTTP %s: %s", r.status_code, r.text[:200])
        return {"ok": False, "error": "busy" if r.status_code == 429 else "unavailable"}
    text = (r.json().get("text") or "").strip()
    return {"ok": bool(text), "text": text} if text else {"ok": False, "error": "no_speech"}
