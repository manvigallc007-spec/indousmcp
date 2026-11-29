"""Plan leftovers: city event canonicals, the retired flyer page, verify-email safeguards."""
from starlette.testclient import TestClient

from indo_usa_mcp import db
from indo_usa_mcp.config import settings
from indo_usa_mcp.pipeline import outreach
from indo_usa_mcp.web import app, portal

client = TestClient(app)


def test_events_city_query_redirects_to_city_page():
    r = client.get("/events?city=Edison&state=NJ", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/browse/events/nj/edison"
    assert client.get("/events?state=NJ", follow_redirects=False).status_code == 200     # state-only stays


def test_events_page_links_city_pages():
    row = db.query_one(
        "INSERT INTO events (natural_key, name, city, state, start_at, status, source_name) VALUES "
        "('zztest-citylink', 'ZZTEST Mela', 'Zztestville', 'NJ', now() + interval '5 days', 'approved', 'ical') "
        "RETURNING id")
    try:
        assert "/browse/events/nj/zztestville" in client.get("/events").text
    finally:
        db.execute("DELETE FROM events WHERE id = %s", (row["id"],))


def test_old_flyer_page_goes_to_post():
    r = client.get("/portal/flyer", follow_redirects=False)
    assert r.status_code in (301, 303) and r.headers["location"] in ("/post", "/login?next=/account/business")
    assert client.post("/portal/flyer", follow_redirects=False).headers["location"] == "/post"


def test_verify_email_cooldown_and_failure_alert(monkeypatch):
    monkeypatch.setattr(type(settings), "email_enabled", property(lambda s: True))
    portal._LAST_LINK_SENT.clear()
    sent = []
    monkeypatch.setattr(outreach, "send_email", lambda to, subj, body, **k: sent.append(to) or True)
    assert portal._send_or_show("zz@example.com", "verify", "Verify", "Hi") == ""
    assert "a moment ago" in portal._send_or_show("ZZ@example.com", "verify", "Verify", "Hi")
    assert sent == ["zz@example.com"]                                  # second request didn't send

    def boom(*a, **k):
        raise OSError("smtp down")
    monkeypatch.setattr(outreach, "send_email", boom)
    db.execute("DELETE FROM agent_alerts WHERE kind = 'account_email'")
    try:
        assert "couldn't send" in portal._send_or_show("other@example.com", "reset", "Reset", "Hi")
        assert db.query_one("SELECT 1 AS x FROM agent_alerts WHERE kind='account_email' AND NOT resolved")
    finally:
        db.execute("DELETE FROM agent_alerts WHERE kind = 'account_email'")
        portal._LAST_LINK_SENT.clear()
