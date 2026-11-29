"""Main -> backup LLM failover (LLM_FALLBACK_*): a retired model / bad key / outage on the main
provider must not take Dost down, and must tell the admin. Mocked -- no real network."""

import httpx
import pytest

import indo_usa_mcp.assistant as a
from indo_usa_mcp.config import Settings, settings


def _err(code: int):
    req = httpx.Request("POST", "https://x/chat/completions")
    return httpx.HTTPStatusError("boom", request=req, response=httpx.Response(code, content=b"model_decommissioned", request=req))


@pytest.fixture
def both(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "groq")
    monkeypatch.setattr(settings, "llm_api_key", "gsk_test")
    monkeypatch.setattr(settings, "llm_fallback_provider", "gemini")
    monkeypatch.setattr(settings, "llm_fallback_api_key", "gem_test")
    monkeypatch.setattr(a, "_PRIMARY_SKIP_UNTIL", 0.0)
    monkeypatch.setattr(a, "_ALERTED_AT", 0.0)
    alerts = []
    monkeypatch.setattr(a, "_alert_admin", lambda ep, code, detail: alerts.append((ep["name"], code)))
    return alerts


def test_backup_settings_default_to_gemini_preset():
    s = Settings(llm_fallback_api_key="k", _env_file=None)
    assert s.llm_fallback_enabled and "generativelanguage.googleapis.com" in s.effective_fallback_base_url
    assert s.effective_fallback_model == "gemini-3.8-flash"
    assert not Settings(_env_file=None).llm_fallback_enabled          # blank key = no backup


def test_retired_main_model_fails_over_and_alerts(both, monkeypatch):
    calls = []

    def post(ep, payload, timeout=None):
        calls.append(ep["name"])
        if ep["name"] == "main":
            raise _err(400)
        return {"content": "from backup"}
    monkeypatch.setattr(a, "_post", post)
    assert a._chat([{"role": "user", "content": "hi"}], use_tools=False)["content"] == "from backup"
    assert calls == ["main", "backup"]
    import time; time.sleep(0.05)                                     # alert runs in a thread
    assert both == [("main", 400)]
    # the dead main model is skipped for a while: next call goes straight to the backup
    calls.clear()
    a._chat([{"role": "user", "content": "again"}], use_tools=False)
    assert calls == ["backup"]


def test_rate_limit_is_soft_and_does_not_alert(both, monkeypatch):
    monkeypatch.setattr(a, "_post", lambda ep, p: (_ for _ in ()).throw(_err(429)) if ep["name"] == "main" else {"content": "ok"})
    a._chat([{"role": "user", "content": "hi"}], use_tools=False)
    assert both == [] and a._PRIMARY_SKIP_UNTIL - __import__("time").time() <= a._SOFT_SKIP_S + 1


def test_no_backup_still_raises_so_chat_degrades_to_search(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "groq")
    monkeypatch.setattr(settings, "llm_api_key", "gsk_test")
    monkeypatch.setattr(settings, "llm_fallback_api_key", "")
    monkeypatch.setattr(a, "_PRIMARY_SKIP_UNTIL", 0.0)
    monkeypatch.setattr(a, "_ALERTED_AT", 0.0)
    monkeypatch.setattr(a, "_alert_admin", lambda *x: None)
    monkeypatch.setattr(a, "_post", lambda ep, p: (_ for _ in ()).throw(_err(404)))
    with pytest.raises(httpx.HTTPStatusError):
        a._chat([{"role": "user", "content": "hi"}], use_tools=False)


def test_diagnose_reports_the_backup(both, monkeypatch):
    monkeypatch.setattr(a, "_post", lambda ep, p: (_ for _ in ()).throw(_err(400)) if ep["name"] == "main" else {"content": "pong"})
    out = a.diagnose()
    assert out["status"] == "error" and out["http_status"] == 400           # main reported honestly
    assert out["backup"]["status"] == "ok" and out["backup"]["model"] == "gemini-3.8-flash"
    assert "gem_test" not in str(out) and "gsk_test" not in str(out)        # never prints keys
