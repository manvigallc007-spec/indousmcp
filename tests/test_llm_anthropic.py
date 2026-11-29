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
    client = types.SimpleNamespace(messages=msgs, beta=types.SimpleNamespace(messages=msgs))
    client.with_options = lambda **opts: client
    return client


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

    def flaky(ep, payload, timeout=None):
        tried.append(ep["name"])
        if ep["provider"] != "anthropic":
            req = httpx.Request("POST", "https://x")
            raise httpx.HTTPStatusError("down", request=req, response=httpx.Response(503, request=req))
        return real_post(ep, payload, timeout)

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

    def gemini_down(ep, payload, timeout=None):
        if ep["provider"] == "gemini":
            req = httpx.Request("POST", "https://x")
            raise httpx.HTTPStatusError("busy", request=req, response=httpx.Response(503, request=req))
        return real_post(ep, payload, timeout)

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
    monkeypatch.setattr(assistant, "_post", lambda ep, payload, timeout=None: {"content": "pong"})
    info = assistant.diagnose()
    assert info["last_resort"]["status"] == "ok" and info["last_resort"]["model"] == "claude-opus-5-5"
    assert "sk-ant-test" not in str(info)


# ------------------------------------------------------------------------------- daily $ cap
import datetime as _dt

import pytest

from indo_usa_mcp import db, llm_budget

_TEST_DAY = _dt.date(2000, 1, 1)


@pytest.fixture()
def budget(monkeypatch):
    monkeypatch.setattr(llm_budget, "today", lambda: _TEST_DAY)
    monkeypatch.setattr(settings, "paid_llm_daily_cap_usd", 5.0)
    db.execute("DELETE FROM llm_spend WHERE day = %s", (_TEST_DAY,))
    sent = []
    monkeypatch.setattr("indo_usa_mcp.pipeline.outreach.send_email", lambda *a, **k: sent.append(a) or True)
    yield sent
    db.execute("DELETE FROM llm_spend WHERE day = %s", (_TEST_DAY,))


def test_cost_uses_list_prices():
    assert llm_budget.cost_of("claude-opus-5-5", 1_000_000, 0) == 4.0
    assert llm_budget.cost_of("claude-opus-5-5", 0, 1_000_000) == 20.0
    assert llm_budget.cost_of("claude-haiku-5-5", 2_000_000, 1_000_000) == pytest.approx(0.7)
    assert llm_budget.cost_of("some-new-model", 1_000_000, 0) == 10.0     # unknown -> priced high


def test_spend_is_recorded_from_real_token_counts(monkeypatch, budget):
    _setup(monkeypatch)
    calls = []
    fake = _fake_client(calls)

    def create(**kw):
        calls.append(kw)
        return types.SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5",
                                     usage=types.SimpleNamespace(input_tokens=3000, output_tokens=500),
                                     content=[types.SimpleNamespace(type="text", text="hi")])

    fake.messages.create = create
    monkeypatch.setattr(llm_anthropic, "_client", lambda key: fake)
    llm_anthropic.chat(assistant._claude_endpoint(), {"messages": [{"role": "user", "content": "x"}]})
    assert llm_budget.spent_today() == pytest.approx(3000 * 4 / 1e6 + 500 * 20 / 1e6)   # $0.022
    assert calls[0]["max_tokens"] == 8000


def test_cap_stops_claude_for_the_day_and_emails_once(monkeypatch, budget):
    _setup(monkeypatch)
    llm_budget.record("anthropic", "claude-opus-5-5", 1_000_000, 50_000)      # $4 + $1 = $5
    assert llm_budget.allow() is False and llm_budget.allow() is False
    assert len(budget) == 1 and "cap" in budget[0][1]
    called = []
    monkeypatch.setattr(llm_anthropic, "_client", lambda key: called.append(1))
    with pytest.raises(llm_budget.BudgetExceeded):
        llm_anthropic.chat(assistant._claude_endpoint(), {"messages": [{"role": "user", "content": "x"}]})
    assert called == []                                                       # no paid call made
    assert assistant._describe(llm_budget.BudgetExceeded("x"))[0] == 429      # reads as "busy", not "bad poster"
    st = llm_budget.status()
    assert st["paused_for_today"] and st["spent_today_usd"] == pytest.approx(5.0)


def test_under_the_cap_is_allowed_and_zero_cap_means_never(monkeypatch, budget):
    llm_budget.record("anthropic", "claude-opus-5-5", 100_000, 10_000)        # $0.60
    assert llm_budget.allow() is True
    monkeypatch.setattr(settings, "paid_llm_daily_cap_usd", 0)
    assert llm_budget.allow() is False
