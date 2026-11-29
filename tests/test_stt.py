"""iPhone voice: recorded clip -> Groq Whisper -> text (never a real network call in tests)."""
import httpx
from starlette.testclient import TestClient

from indo_usa_mcp import stt
from indo_usa_mcp.config import settings
from indo_usa_mcp.web import security
from indo_usa_mcp.web.app import app


class _R:
    def __init__(self, code, body):
        self.status_code, self._b, self.text = code, body, str(body)

    def json(self):
        return self._b


def test_stt_key_falls_back_to_groq_llm_key(monkeypatch):
    monkeypatch.setattr(settings, "stt_groq_api_key", "")
    monkeypatch.setattr(settings, "llm_base_url", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(settings, "llm_api_key", "gsk_test")
    assert settings.stt_key == "gsk_test" and settings.stt_enabled
    monkeypatch.setattr(settings, "llm_base_url", "https://generativelanguage.googleapis.com/v1beta/openai")
    assert not settings.stt_enabled


def test_transcribe_endpoint(monkeypatch):
    security._ATTEMPTS.clear()
    monkeypatch.setattr(settings, "stt_groq_api_key", "gsk_test")
    seen = {}

    def fake_post(url, headers=None, files=None, data=None, timeout=None):
        seen.update(url=url, name=files["file"][0], lang=data.get("language"), model=data["model"])
        return _R(200, {"text": " biryani near Edison "})

    monkeypatch.setattr(httpx, "post", fake_post)
    c = TestClient(app)
    r = c.post("/chat/transcribe", files={"audio": ("voice", b"\0" * 5000, "audio/mp4")}, data={"lang": "te"})
    assert r.json() == {"ok": True, "text": "biryani near Edison"}
    assert seen["name"] == "voice.m4a" and seen["lang"] == "te" and "groq.com" in seen["url"]
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _R(429, {"error": "rate"}))
    r = c.post("/chat/transcribe", files={"audio": ("voice", b"\0" * 5000, "audio/webm")})
    assert r.status_code == 400 and r.json()["error"] == "busy" and r.json()["message"]
    assert stt.transcribe(b"x", "audio/webm")["error"] == "empty"
    security._ATTEMPTS.clear()


def test_chat_page_wires_recording_fallback(monkeypatch):
    monkeypatch.setattr(settings, "stt_groq_api_key", "gsk_test")
    t = TestClient(app).get("/chat").text
    assert "const STT_ON=true" in t and "function recordVoice()" in t and "/chat/transcribe" in t
    assert "gsk_test" not in t                                   # the key never reaches the page
