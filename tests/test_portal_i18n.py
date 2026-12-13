"""The redesigned homepage, result cards, listing page and events page speak Hindi and Telugu."""

import pytest
from starlette.testclient import TestClient

from indo_usa_mcp import db
from indo_usa_mcp.web import cards, i18n, portal_i18n
from indo_usa_mcp.web.app import app


def _get(path: str, lang: str):
    c = TestClient(app)
    c.get(f"/lang/{lang}?next=/about")
    return c.get(path)


def test_every_portal_key_has_three_languages():
    for k, e in portal_i18n.T.items():
        assert set(e) >= {"en", "hi", "te"}, k
        assert e["hi"] != e["en"] and e["te"] != e["en"], k
        assert k in i18n._T


def test_category_labels_follow_the_language():
    assert i18n.vlabel("temples") == "Temples"
    assert i18n.tr("vl_temples", lang_code="hi") == "मंदिर"
    assert i18n.vlabel("not-a-vertical", "Fallback") == "Fallback"


@pytest.mark.parametrize("lang,needle", [("hi", "श्रेणी के अनुसार देखें"), ("te", "వర్గం వారీగా చూడండి")])
def test_homepage_in_hindi_and_telugu(lang, needle):
    r = _get("/", lang)
    assert r.status_code == 200
    assert needle in r.text
    assert "Browse by category" not in r.text


def test_homepage_english_unchanged():
    r = TestClient(app).get("/")
    assert "Browse by category" in r.text
    assert "Find trusted Indian businesses" in r.text


@pytest.mark.parametrize("lang,needle", [("hi", "इस वीकेंड"), ("te", "ఈ వీకెండ్")])
def test_events_page_chips(lang, needle):
    r = _get("/events", lang)
    assert r.status_code == 200
    assert needle in r.text
    assert "This weekend" not in r.text


def test_result_card_actions_translate():
    row = {"id": 1, "name": "ZZTEST Dosa", "phone": "5551234567", "city": "Edison", "state": "NJ",
           "open_now": True, "website": "https://example.com", "lat": 40.5, "lng": -74.4}
    tok = i18n._CURRENT.set("te")
    try:
        out = cards.business_card(row, "restaurants")
    finally:
        i18n._CURRENT.reset(tok)
    assert "కాల్ చేయండి" in out and "ఇప్పుడు తెరిచి ఉంది" in out and "వెబ్‌సైట్" in out
    assert ">Call<" not in out


def test_listing_page_in_hindi():
    try:
        row = db.query_one("SELECT id FROM restaurants WHERE deleted_at IS NULL AND is_active LIMIT 1")
    except Exception:
        row = None
    if not row:
        pytest.skip("no restaurant rows in the local DB")
    r = _get(f"/listing/restaurants/{row['id']}", "hi")
    assert r.status_code == 200
    assert "परिचय" in r.text or "व्यवसाय को संदेश भेजें" in r.text


def test_event_dates_follow_the_language():
    import datetime
    d = datetime.datetime(2026, 11, 8, 13, 0)          # a Sunday
    assert i18n.day_heading(d) == "Sunday, November 8"
    assert i18n.month_short(d) == "Nov"
    for code, head, mon in (("hi", "रविवार, 8 नवंबर", "नव"), ("te", "ఆదివారం, నవంబర్ 8", "నవం")):
        tok = i18n._CURRENT.set(code)
        try:
            assert i18n.day_heading(d) == head and i18n.month_short(d) == mon
            assert i18n.day_short(d) != "Sun"
        finally:
            i18n._CURRENT.reset(tok)
