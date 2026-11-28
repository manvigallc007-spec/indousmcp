"""Automated social posts: schedule (Central time + grace window), composers (real data only, the deal
links to dealsbanana.com), no repeats, publish/draft/failed paths, the double-post guard, admin page.

DB tests post to their OWN platform ('zztest') with a fake publisher, so they never touch real rows."""

import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from indo_usa_mcp import db, social

P = "zztest"
CT = ZoneInfo("America/Chicago")
DAY = dt.date(2031, 3, 10)                    # a far-future day: no real rows can collide


def _at(h, m=0):
    return dt.datetime(DAY.year, DAY.month, DAY.day, h, m, tzinfo=CT)


@pytest.fixture
def fake(monkeypatch):
    """A zztest publisher that records what it posted; composers return canned posts."""
    sent = []
    state = {"configured": True, "fail": False}

    def publish(message, link):
        if state["fail"]:
            raise RuntimeError("boom")
        sent.append((message, link))
        return f"page_{len(sent)}"

    monkeypatch.setitem(social.PUBLISHERS, P, (lambda: state["configured"], publish))
    for s in social.SLOTS:
        monkeypatch.setitem(social.COMPOSERS, s, lambda d, p, s=s: {
            "ref_key": f"t:{s}:{d}", "message": f"{s} post", "link": f"https://namasteamerica.us/{s}"})
    monkeypatch.setattr(social.settings, "social_posting_enabled", True)
    monkeypatch.setattr(social.settings, "social_timezone", "America/Chicago")
    monkeypatch.setattr(social.settings, "social_post_times", "")
    db.execute("DELETE FROM social_posts WHERE platform = %s", (P,))
    yield sent, state
    db.execute("DELETE FROM social_posts WHERE platform = %s", (P,))


def _status(slot):
    r = db.query_one("SELECT status, external_id, error FROM social_posts WHERE platform=%s AND slot=%s "
                     "AND post_date=%s", (P, slot, DAY))
    return r


# ------------------------------------------------------------------------------- schedule (pure)
def test_slot_times_defaults_and_overrides(monkeypatch):
    monkeypatch.setattr(social.settings, "social_post_times", "")
    t = social.slot_times()
    assert list(t) == ["morning", "deal", "spotlight", "evening"]
    assert t["morning"] == dt.time(8, 0) and t["evening"] == dt.time(19, 30)
    monkeypatch.setattr(social.settings, "social_post_times", "deal=13:15, evening=bad, nope=01:00")
    t = social.slot_times()
    assert t["deal"] == dt.time(13, 15) and t["evening"] == dt.time(19, 30)   # malformed -> default


def test_local_now_is_central():
    utc_noon = dt.datetime(2031, 3, 10, 18, 0, tzinfo=dt.timezone.utc)      # 1 PM CDT
    assert social.local_now(utc_noon).hour == 13


def test_city_hashtag():
    assert social._tag("Flower Mound") == "#FlowerMoundDesi" and social._tag(None) == ""


# ------------------------------------------------------------------------------- composers
def _offer(ext="zz1", **kw):
    o = {"external_id": ext, "title": "Free Veg Biryani box", "name": "ZZ Biryani", "city": "Irving",
         "state": "TX", "is_free": True, "price_usd": 0, "original_value_usd": 12.99, "remaining": 41,
         "expires_at": "2031-03-12", "source_claim_url": f"https://dealsbanana.com/deal/{ext}"}
    o.update(kw)
    return o


def test_deal_links_to_dealsbanana_with_facebook_tag(monkeypatch):
    import indo_usa_mcp.deals as deals
    monkeypatch.setattr(deals, "live", lambda limit=200: [_offer()])
    post = social._deal(DAY, P)
    assert post["link"].startswith("https://dealsbanana.com/deal/zz1?")
    assert "utm_campaign=facebook" in post["link"]
    assert "Free Veg Biryani box" in post["message"] and "Ends Mar 12" in post["message"]
    assert "41 left" in post["message"] and "#IrvingDesi" in post["message"]


def test_deal_prefers_free_and_never_repeats_within_14_days(monkeypatch):
    import indo_usa_mcp.deals as deals
    monkeypatch.setattr(deals, "live", lambda limit=200: [
        _offer("paid", is_free=False, price_usd=5), _offer("free1"), _offer("free2")])
    db.execute("DELETE FROM social_posts WHERE platform = %s", (P,))
    try:
        assert social._deal(DAY, P)["ref_key"] == "deal:free1"
        db.execute("INSERT INTO social_posts (platform, slot, post_date, ref_key, status) "
                   "VALUES (%s, 'deal', %s, 'deal:free1', 'posted')", (P, DAY))
        assert social._deal(DAY, P)["ref_key"] == "deal:free2"
    finally:
        db.execute("DELETE FROM social_posts WHERE platform = %s", (P,))


def test_morning_needs_real_content(monkeypatch):
    import indo_usa_mcp.today as today
    monkeypatch.setattr(today, "assemble", lambda **k: {"tithi": "Shukla Dashami", "festival": None,
                                                        "nugget": None})
    assert social._morning(DAY, P) is None           # a tithi alone isn't a post
    monkeypatch.setattr(today, "assemble", lambda **k: {
        "tithi": "Shukla Dashami (approx.)", "nugget": None,
        "festival": {"name": "Holi", "emoji": "🎨", "when": "tomorrow", "days_until": 1,
                     "greeting": "Happy Holi!"}})
    post = social._morning(DAY, P)
    assert "Holi is tomorrow — Happy Holi!" in post["message"] and "#Holi" in post["message"]
    assert post["message"].count("approx") == 1 and post["link"].endswith("/today")


def test_evening_events_then_movies_then_nothing(monkeypatch):
    import indo_usa_mcp.movies as movies
    import indo_usa_mcp.qa as qa
    from indo_usa_mcp.events import queries as eq
    ev = {"id": 7, "name": "Holi Mela", "start_at": dt.datetime(2031, 3, 14, 11, 0),
          "venue_name": "Fair Park", "city": "Dallas"}
    monkeypatch.setattr(eq, "get_indian_events", lambda **k: {"results": [ev]})
    monkeypatch.setattr(qa, "enabled", lambda: False)
    post = social._evening(DAY, P)
    assert "Holi Mela — Fri Mar 14 · Fair Park, Dallas" in post["message"]
    assert post["link"].endswith("/events")
    monkeypatch.setattr(eq, "get_indian_events", lambda **k: {"results": []})
    monkeypatch.setattr(movies, "list_in_theaters", lambda limit=5: [
        {"tmdb_id": 1, "title": "RRR 2", "language": "Telugu"}])
    assert "RRR 2 (Telugu)" in social._evening(DAY, P)["message"]
    monkeypatch.setattr(movies, "list_in_theaters", lambda limit=5: [])
    assert social._evening(DAY, P) is None


def test_spotlight_article_first(monkeypatch):
    import indo_usa_mcp.articles as articles
    monkeypatch.setattr(articles, "latest", lambda limit=10: [
        {"slug": "zz-h1b-roundup", "title": "H-1B roundup", "dek": "What changed this week."}])
    post = social._spotlight(DAY, P)
    assert post["link"].endswith("/article/zz-h1b-roundup") and "What changed this week." in post["message"]


# ------------------------------------------------------------------------------- running
def test_run_due_posts_due_slot_and_skips_missed(fake):
    sent, _ = fake
    out = social.run_due(now=_at(12, 30), platform=P)          # morning (8:00) is >2h late
    by = {r["slot"]: r["status"] for r in out["results"]}
    assert by == {"morning": "missed", "deal": "posted"}       # spotlight/evening not due yet
    assert _status("morning")["status"] == "skipped"
    assert _status("deal")["status"] == "posted" and _status("deal")["external_id"] == "page_1"
    assert sent == [("deal post", "https://namasteamerica.us/deal")]
    # idempotent: a second pass in the same window posts nothing
    assert social.run_due(now=_at(12, 40), platform=P)["results"] == []
    assert len(sent) == 1
    # evening later that day
    social.run_due(now=_at(19, 35), platform=P)
    assert _status("evening")["status"] == "posted" and _status("spotlight")["status"] == "skipped"


def test_not_connected_records_drafts(fake):
    sent, state = fake
    state["configured"] = False
    social.run_due(now=_at(8, 5), platform=P)
    assert _status("morning")["status"] == "draft" and sent == []


def test_failure_is_recorded_not_raised(fake):
    _, state = fake
    state["fail"] = True
    social.run_due(now=_at(8, 5), platform=P)
    row = _status("morning")
    assert row["status"] == "failed" and "boom" in row["error"]


def test_disabled_does_nothing(fake, monkeypatch):
    sent, _ = fake
    monkeypatch.setattr(social.settings, "social_posting_enabled", False)
    assert social.run_due(now=_at(8, 5), platform=P) == {"skipped": "disabled"}
    assert sent == [] and _status("morning") is None


def test_localhost_link_is_never_published(fake, monkeypatch):
    sent, _ = fake
    monkeypatch.setitem(social.COMPOSERS, "morning", lambda d, p: {
        "ref_key": "x", "message": "m", "link": "http://localhost:8080/today"})
    social.run_due(now=_at(8, 5), platform=P)
    assert sent == [] and "PUBLIC_WEB_URL" in _status("morning")["error"]


def test_nothing_to_post_is_skipped(fake, monkeypatch):
    monkeypatch.setitem(social.COMPOSERS, "morning", lambda d, p: None)
    social.run_due(now=_at(8, 5), platform=P)
    assert _status("morning")["status"] == "skipped"


def test_double_post_guard(fake):
    sent, _ = fake
    assert social.publish_slot("deal", DAY, P)["status"] == "posted"
    assert social.publish_slot("deal", DAY, P)["status"] == "already_done"
    assert len(sent) == 1


def test_admin_post_now_and_skip(fake):
    sent, state = fake
    state["configured"] = False
    social.run_due(now=_at(8, 5), platform=P)                   # morning -> draft
    state["configured"] = True
    assert social.post_now("morning", now=_at(9, 0), platform=P)["status"] == "posted"
    assert social.post_now("morning", now=_at(9, 1), platform=P)["status"] == "already_done"
    social.skip("evening", now=_at(9, 2), platform=P)
    assert _status("evening")["status"] == "skipped"
    social.skip("morning", now=_at(9, 3), platform=P)            # already posted: stays posted
    assert _status("morning")["status"] == "posted" and len(sent) == 1


# ------------------------------------------------------------------------------- wiring
def test_agent_registered_and_scheduled():
    from indo_usa_mcp.agents.registry import AGENTS
    from indo_usa_mcp.agents.scheduler import _RUN_ORDER
    assert "social_poster" in AGENTS and "social_poster" in _RUN_ORDER


def test_admin_social_page(monkeypatch):
    import indo_usa_mcp.web.admin_content as ac
    from indo_usa_mcp.web.app import app
    client = TestClient(app)
    r = client.get("/admin/social", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"
    monkeypatch.setattr(ac, "require_admin", lambda request: None)
    monkeypatch.setattr(social.settings, "facebook_page_token", "")
    html = client.get("/admin/social").text
    for label in ("Morning briefing", "Deal of the day", "Spotlight", "Evening"):
        assert label in html
    assert "not connected" in html and "Post now" in html
