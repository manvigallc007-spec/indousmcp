"""DealsBanana coupon import: feed parsing, refresh/retire against the DB, the merge into live_offers,
and that EVERY coupon surface links out to dealsbanana.com (claiming happens there, never here)."""

import datetime

from starlette.testclient import TestClient

import indo_usa_mcp.deals as deals
from indo_usa_mcp import assistant as a
from indo_usa_mcp import db, owner_content

_SRC_ID = "zztest-0000-deal"
_SOON = (datetime.date.today() + datetime.timedelta(days=5)).isoformat()


def _item(ext_id=_SRC_ID, **meta):
    m = {"coupon_type": "free_item", "restaurant": "ZZTest Biryani House, Irving, TX", "city": "Irving",
         "state": "TX", "is_free": True, "price_usd": 0, "original_value_usd": 12.99, "remaining": 141,
         "expires": _SOON, "claim_url": f"https://dealsbanana.com/deal/{ext_id}"}
    m.update(meta)
    return {"id": ext_id, "url": m["claim_url"],
            "title": "Free Veg Biryani box — ZZTest Biryani House, Irving, TX (Irving, TX)",
            "content_text": "A free 16 oz box of Veg Biryani. One per person.. free_item at ZZTest. "
                            "Free to claim on DealsBanana.",
            "date_published": "2026-11-13T04:29:56+00:00",
            "image": "https://dealsbanana.com/uploads/x.jpg", "_dealsbanana": m}


# ------------------------------------------------------------------------------- pure parsing
def test_parse_item_cleans_title_name_and_body():
    row = deals.parse_item(_item())
    assert row["title"] == "Free Veg Biryani box"
    assert row["business_name"] == "ZZTest Biryani House"
    assert row["body"] == "A free 16 oz box of Veg Biryani. One per person."
    assert row["is_free"] is True and row["remaining"] == 141 and row["expires_on"] == _SOON
    assert row["claim_url"].startswith("https://dealsbanana.com/deal/")


def test_parse_item_rejects_incomplete_or_non_https():
    assert deals.parse_item({"title": "x"}) is None
    assert deals.parse_item(_item(claim_url="http://evil.example/deal")) is None
    bad = _item()
    bad["title"] = ""
    assert deals.parse_item(bad) is None


def test_parse_item_reads_legacy_alias():
    it = _item()
    it["_biryanihub"] = it.pop("_dealsbanana")
    assert deals.parse_item(it)["city"] == "Irving"


def test_labels():
    assert deals.price_label({"is_free": True}) == "Free"
    assert deals.price_label({"is_free": False, "price_usd": 5.0}) == "$5 to claim"
    today = datetime.date(2026, 11, 28)
    assert deals.ends_label({"expires_on": "2026-11-28"}, today) == "Ends today"
    assert deals.ends_label({"expires_on": "2026-11-29"}, today) == "Ends tomorrow"
    assert deals.ends_label({"expires_on": "2026-12-02"}, today) == "Ends Dec 2"
    # live()/live_offers() items carry the date as expires_at -- the label must read that too
    assert deals.ends_label({"expires_at": "2026-12-02"}, today) == "Ends Dec 2"


def test_outbound_url_always_dealsbanana():
    u = deals.outbound_url("https://dealsbanana.com/deal/abc")
    assert u.startswith("https://dealsbanana.com/deal/abc?") and "utm_source=namasteamerica" in u


def test_refresh_disabled_is_noop(monkeypatch):
    monkeypatch.setattr(deals.settings, "dealsbanana_feed_url", "")
    assert deals.refresh() == {"skipped": "no_feed_url"}


def test_agent_registered_and_scheduled():
    from indo_usa_mcp.agents.registry import AGENTS
    from indo_usa_mcp.agents.scheduler import _RUN_ORDER
    assert "dealsbanana" in AGENTS and "dealsbanana" in _RUN_ORDER


def test_deal_intent():
    assert a._is_deal_query("any biryani deals in Dallas")
    assert a._is_deal_query("free food coupons")
    assert a._is_deal_query("20% off dinner")
    assert not a._is_deal_query("restaurants that offer catering")   # 'offer' is a place search
    assert not a._is_deal_query("dosa in edison")


# ------------------------------------------------------------------------------- against the DB
# Every DB test runs refresh() under its OWN source name: refresh retires whatever of its source left
# the feed, so using the real 'dealsbanana' source would retire the real imported coupons.
_TEST_SOURCE = "zztest-src"


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_source(monkeypatch):
    monkeypatch.setattr(deals, "SOURCE", _TEST_SOURCE)


def _cleanup():
    db.execute("DELETE FROM partner_deals WHERE source = %s", (_TEST_SOURCE,))


def test_refresh_upserts_and_retires(monkeypatch):
    _cleanup()
    monkeypatch.setattr(deals.settings, "dealsbanana_feed_url", "https://dealsbanana.com/feed.json")
    try:
        monkeypatch.setattr(deals, "fetch_feed", lambda url: [_item(), _item("zztest-0001-deal")])
        out = deals.refresh()
        assert out["fetched"] == 2
        ids = {d["claim_url"].split("?")[0].rsplit("/", 1)[1] for d in deals.live(city="Irving", limit=500)}
        assert {_SRC_ID, "zztest-0001-deal"} <= ids
        # second pull: one coupon left the feed -> retired, not deleted
        monkeypatch.setattr(deals, "fetch_feed", lambda url: [_item()])
        assert deals.refresh()["retired"] >= 1
        ids = {d["claim_url"].split("?")[0].rsplit("/", 1)[1] for d in deals.live(city="Irving", limit=500)}
        assert _SRC_ID in ids and "zztest-0001-deal" not in ids
        # a failed fetch changes nothing
        monkeypatch.setattr(deals, "fetch_feed", lambda url: None)
        assert deals.refresh() == {"error": "fetch_failed"}
        assert any(_SRC_ID in d["url"] for d in deals.live(city="Irving", limit=500))
    finally:
        _cleanup()


def test_match_links_coupon_to_our_listing_and_listing_page_links_out(monkeypatch):
    _cleanup()
    db.execute("DELETE FROM restaurants WHERE natural_key = 'zztest-deal-match'")
    rid = db.query_one(
        "INSERT INTO restaurants (natural_key, name, city, state, is_active, source_name) "
        "VALUES ('zztest-deal-match', 'ZZTest Biryani', 'Irving', 'TX', true, 'test') RETURNING id")["id"]
    monkeypatch.setattr(deals.settings, "dealsbanana_feed_url", "https://dealsbanana.com/feed.json")
    try:
        monkeypatch.setattr(deals, "fetch_feed", lambda url: [_item()])
        assert deals.refresh()["matched"] == 1          # 'ZZTest Biryani House' contains 'ZZTest Biryani'
        assert [d["title"] for d in deals.for_listing("restaurants", rid)] == ["Free Veg Biryani box"]
        from indo_usa_mcp.web.reviews import _offers_html
        banner = _offers_html("restaurants", rid)
        assert "Claim on DealsBanana" in banner and f"dealsbanana.com/deal/{_SRC_ID}?" in banner
    finally:
        _cleanup()
        db.execute("DELETE FROM restaurants WHERE id = %s", (rid,))


def test_sold_out_and_expired_are_hidden(monkeypatch):
    _cleanup()
    monkeypatch.setattr(deals.settings, "dealsbanana_feed_url", "https://dealsbanana.com/feed.json")
    try:
        monkeypatch.setattr(deals, "fetch_feed", lambda url: [
            _item("zztest-soldout", remaining=0), _item("zztest-expired", expires="2020-01-01")])
        deals.refresh()
        urls = " ".join(d["url"] for d in deals.live(limit=500))
        assert "zztest-soldout" not in urls and "zztest-expired" not in urls
    finally:
        _cleanup()


def test_live_offers_merges_and_links_out(monkeypatch):
    _cleanup()
    monkeypatch.setattr(deals.settings, "dealsbanana_feed_url", "https://dealsbanana.com/feed.json")
    try:
        monkeypatch.setattr(deals, "fetch_feed", lambda url: [_item()])
        deals.refresh()
        mine = [o for o in owner_content.live_offers(city="Irving", limit=500) if _SRC_ID in o["url"]]
        assert mine and mine[0]["source"] == _TEST_SOURCE
        assert mine[0]["url"].startswith("https://dealsbanana.com/deal/")
    finally:
        _cleanup()


def test_deals_page_and_chat_link_to_dealsbanana(monkeypatch):
    _cleanup()
    monkeypatch.setattr(deals.settings, "dealsbanana_feed_url", "https://dealsbanana.com/feed.json")
    try:
        monkeypatch.setattr(deals, "fetch_feed", lambda url: [_item()])
        deals.refresh()
        from indo_usa_mcp.web import app
        r = TestClient(app).get("/deals?city=Irving")
        assert r.status_code == 200
        assert "Free Veg Biryani box" in r.text and "Claim on DealsBanana" in r.text
        assert f"https://dealsbanana.com/deal/{_SRC_ID}?utm_source=namasteamerica" in r.text
        out = a._deals_reply("free biryani deals in Irving", {})
        assert out["provider"] == "deals"
        card = next(c for c in out["cards"] if c["name"] == "Free Veg Biryani box")
        assert card["website"].startswith("https://dealsbanana.com/deal/")
        assert card["cta_label"] == "Claim on DealsBanana"
    finally:
        _cleanup()


def test_deals_in_header_and_mobile_sheet_in_every_language():
    from indo_usa_mcp.web import app
    from indo_usa_mcp.web.common import nav_items
    assert ("/deals", "🎟 Deals") in nav_items("en") or any(h == "/deals" for h, _ in nav_items("en"))
    assert any(h == "/deals" and "डील्स" in lbl for h, lbl in nav_items("hi"))
    assert any(h == "/deals" and "డీల్స్" in lbl for h, lbl in nav_items("te"))
    for path in ("/", "/browse", "/about", "/deals"):
        assert "href='/deals'" in TestClient(app).get(path).text, path


def test_refresh_pings_indexnow_only_for_new_deals(monkeypatch):
    _cleanup()
    sent = []
    import indo_usa_mcp.indexnow as indexnow
    monkeypatch.setattr(indexnow, "submit", lambda urls: sent.append(list(urls)) or {"submitted": len(urls)})
    monkeypatch.setattr(deals.settings, "dealsbanana_feed_url", "https://dealsbanana.com/feed.json")
    monkeypatch.setattr(deals, "fetch_feed", lambda url: [_item()])
    try:
        assert deals.refresh()["pinged"] == 2                    # /deals + /deals?city=Irving
        assert sent[0][0].endswith("/deals") and sent[0][1].endswith("/deals?city=Irving")
        assert deals.refresh()["pinged"] == 0                    # nothing new -> no ping
        assert len(sent) == 1
    finally:
        _cleanup()


def test_deals_page_empty(monkeypatch):
    monkeypatch.setattr(owner_content, "live_offers", lambda **k: [])
    from indo_usa_mcp.web import app
    r = TestClient(app).get("/deals")
    assert r.status_code == 200 and "No live deals" in r.text
