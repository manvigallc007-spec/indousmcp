"""Claude as the last-resort model: message conversion, ordering after Groq + Gemini, vision, streaming,
error reporting and the health check. The Anthropic client is always mocked - no network, no cost."""

from __future__ import annotations

import types

import httpx

from indo_usa_mcp import assistant, llm_anthropic
from indo_usa_mcp.config import settings


class _FakeMessages:
    def __init__(self, calls, reply="Namaste from Claude", stop="end_turn"):
        self.calls, self.reply, self.stop = calls, reply, stop

    def create(self, **kw):
        self.calls.append(kw)
        return types.SimpleNamespace(stop_reason=self.stop,
                                     content=[types.SimpleNamespace(type="text", text=self.reply)])


def _fake_client(calls, **kw):
    msgs = _FakeMessages(calls, **kw)
    return types.SimpleNamespace(messages=msgs, beta=types.SimpleNamespace(messages=msgs))


def _setup(monkeypatch, *, groq=True, gemini=True, claude=True):
    monkeypatch.setattr(settings, "llm_provider", "groq" if groq else "search")
    monkeypatch.setattr(settings, "llm_api_key", "g" if groq else "")
    monkeypatch.setattr(settings, "llm_fallback_provider", "gemini")
    monkeypatch.setattr(settings, "llm_fallback_api_key", "gem" if gemini else "")
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-test" if claude else "")
    monkeypatch.setattr(assistant, "_PRIMARY_SKIP_UNTIL", 0.0)


def test_convert_openai_messages_to_claude():
    system, msgs = llm_anthropic.convert([
        {"role": "system", "content": "You are Dost."},
        {"role": "user", "content": [{"type": "text", "text": "Read this"},
                                     {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}]},
        {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "search_all"}}]},
        {"role": "tool", "content": "3 results"},
    ])
    assert system == "You are Dost."
    first = msgs[0]["content"]
    assert first[0] == {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}}
    assert first[1]["text"] == "Read this"
    assert msgs[1] == {"role": "assistant", "content": "(looked up: search_all)"}
    assert msgs[2]["role"] == "user" and "3 results" in msgs[2]["content"]
    # a conversation can't start with the assistant
    _, msgs = llm_anthropic.convert([{"role": "assistant", "content": "hi"}])
    assert msgs[0]["role"] == "user"


def test_claude_is_tried_last_and_only_when_both_free_models_fail(monkeypatch):
    _setup(monkeypatch)
    assert [e["name"] for e in assistant._endpoints()] == ["main", "backup", "claude"]
    calls, tried = [], []
    monkeypatch.setattr(llm_anthropic, "_client", lambda key: _fake_client(calls))
    real_post = assistant._post

    def flaky(ep, payload):
        tried.append(ep["name"])
        if ep["provider"] != "anthropic":
            req = httpx.Request("POST", "https://x")
            raise httpx.HTTPStatusError("down", request=req, response=httpx.Response(503, request=req))
        return real_post(ep, payload)

    monkeypatch.setattr(assistant, "_post", flaky)
    msg = assistant._chat([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}], use_tools=True)
    assert msg["content"] == "Namaste from Claude" and tried == ["main", "backup", "claude"]
    sent = calls[0]
    assert sent["model"] == "claude-opus-5-5" and sent["system"] == "s"
    assert sent["output_config"] == {"effort": "low"} and "tools" not in sent and "temperature" not in sent
    assert sent.get("fallbacks") == "default"


def test_claude_off_without_key(monkeypatch):
    _setup(monkeypatch, claude=False)
    assert "claude" not in [e["name"] for e in assistant._endpoints()]
    assert assistant.diagnose()["last_resort"]["status"] == "off"


def test_claude_reads_posters_when_gemini_fails(monkeypatch):
    _setup(monkeypatch)
    monkeypatch.setattr(assistant, "_VISION_RETRY_WAITS", [0, 0])
    calls = []
    monkeypatch.setattr(llm_anthropic, "_client", lambda key: _fake_client(calls, reply='{"title": "Diwali"}'))
    assert [e["name"] for e in assistant._vision_endpoints()] == ["backup", "claude"]
    real_post = assistant._post

    def gemini_down(ep, payload):
        if ep["provider"] == "gemini":
            req = httpx.Request("POST", "https://x")
            raise httpx.HTTPStatusError("busy", request=req, response=httpx.Response(503, request=req))
        return real_post(ep, payload)

    monkeypatch.setattr(assistant, "_post", gemini_down)
    out = assistant.complete_vision("sys", "Read it", b"\xff\xd8jpeg", "image/jpeg", json_mode=True)
    assert out == '{"title": "Diwali"}'
    assert calls[0]["messages"][0]["content"][0]["type"] == "image"


def test_vision_works_with_only_a_claude_key(monkeypatch):
    _setup(monkeypatch, gemini=False)
    assert settings.flyer_uploads_enabled is True


def test_streaming_falls_back_to_claude_in_one_piece(monkeypatch):
    _setup(monkeypatch)
    calls = []
    monkeypatch.setattr(llm_anthropic, "_client", lambda key: _fake_client(calls))

    def broken_stream(*a, **k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(assistant.httpx, "stream", broken_stream)
    assert list(assistant._chat_stream([{"role": "user", "content": "hi"}])) == ["Namaste from Claude"]


def test_refusal_and_errors_are_reported(monkeypatch):
    _setup(monkeypatch)
    monkeypatch.setattr(llm_anthropic, "_client", lambda key: _fake_client([], stop="refusal", reply=""))
    ep = assistant._claude_endpoint()
    try:
        llm_anthropic.chat(ep, {"messages": [{"role": "user", "content": "x"}]})
        raise AssertionError("expected a refusal error")
    except RuntimeError as exc:
        assert "refusal" in str(exc)
    err = types.SimpleNamespace(status_code=401, body={"error": {"message": "invalid x-api-key"}})
    code, detail = llm_anthropic.describe(err)
    assert code == 401 and "invalid x-api-key" in detail
    assert assistant._describe(Exception("plain"))[0] is None


def test_health_check_never_prints_the_key(monkeypatch):
    _setup(monkeypatch)
    monkeypatch.setattr(assistant, "_post", lambda ep, payload: {"content": "pong"})
    info = assistant.diagnose()
    assert info["last_resort"]["status"] == "ok" and info["last_resort"]["model"] == "claude-opus-5-5"
    assert "sk-ant-test" not in str(info)
