"""Business onboarding after a poster: listing match + confirm, pre-filled add, claim, the profile
wizard (owner vs non-owner), AI fill (mocked), completeness score + one-time rewards, auto-repeat,
the mirrored offer, Q&A as a business, review kit, calendar feed, the weekly digest + nudge emails.
Real dev DB with ZZTEST rows; no network."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from indo_usa_mcp import (business_link, business_mail, business_profile as bp, db, ownership, posters, qa,
                          verticals)
from indo_usa_mcp.config import settings
from indo_usa_mcp.web import business_wizard, posts as posts_web
from indo_usa_mcp.web.app import app
from test_posters import OWNER, _png, _raw, _trust, env  # noqa: F401  (env is a fixture)

client = TestClient(app)
V = "apparel"


@pytest.fixture()
def shop(env):
    db.execute("DELETE FROM apparel WHERE name LIKE 'ZZTEST %%'")
    db.execute("DELETE FROM claims WHERE lower(owner_email) = %s", (OWNER,))
    row = db.query_one(
        "INSERT INTO apparel (natural_key, name, city, state, phone, website, address_full, is_active, description) "
        "VALUES ('zztest-patel', 'ZZTEST Patel Sarees', 'Edison', 'NJ', '732-555-0199', 'https://zzpatel.example.com', "
        "'9 Oak Tree Rd', true, 'Sarees, lehengas and jewelry for every occasion.') RETURNING id")
    yield row["id"]
    db.execute("DELETE FROM owner_posts WHERE vertical = %s AND listing_id = %s", (V, row["id"]))
    db.execute("DELETE FROM listing_photos WHERE vertical = %s AND listing_id = %s", (V, row["id"]))
    db.execute("DELETE FROM claims WHERE vertical = %s AND record_id = %s", (V, row["id"]))
    db.execute("DELETE FROM apparel WHERE id = %s", (row["id"],))


def _promo(env, **over):
    env["raw"] = _raw(kind="promo", category="promotion", title="ZZTEST Diwali sale at ZZTEST Patel Sarees",
                      organizer="ZZTEST Patel Sarees", phone="(732) 555-0199", website="zzpatel.example.com",
                      start_date="", start_time="", price="20% off", **over)
    _trust()
    return posters.process(OWNER, _png(color=(20, 30, 200)))["post"]


# ------------------------------------------------------------------------------ matching + linking
def test_promo_matches_listing_by_phone_and_offers_confirm(env, shop):
    p = _promo(env)
    assert p["status"] == "live"
    m = posters.get(p["id"])["link_suggested"]
    assert m["vertical"] == V and m["id"] == shop and m["why"] in ("phone", "website")
    card = posts_web.business_card(posters.get(p["id"]), OWNER)
    assert card["state"] == "match" and "ZZTEST Patel Sarees" in card["text"]


def test_confirm_links_and_claims_when_domain_matches(env, shop, monkeypatch):
    p = _promo(env)
    # sign-in email on the shop's own domain -> instant claim
    monkeypatch.setattr(ownership, "domain_matches", lambda email, website: True)
    res = business_link.confirm(p["id"], OWNER)
    assert res["ok"] and res["owned"] and res["claimed_now"]
    p = posters.get(p["id"])
    assert p["listing_id"] == shop and p["offer_post_id"]                     # promo mirrored as an Offer
    offer = db.query_one("SELECT * FROM owner_posts WHERE id = %s", (p["offer_post_id"],))
    assert offer["status"] == "active" and "Diwali sale" in offer["title"]
    card = posts_web.business_card(p, OWNER)
    assert card["state"] == "owned" and card["buttons"][0]["href"].startswith(f"/account/business/{V}/{shop}/complete")
    # the listing page shows the poster + the offer
    page = client.get(f"/listing/{V}/{shop}").text
    assert "Current posters from ZZTEST Patel Sarees" in page
    posters.end_now(p["id"], OWNER)
    assert db.query_one("SELECT status FROM owner_posts WHERE id = %s", (offer["id"],))["status"] == "removed"


def test_confirm_without_domain_offers_claim(env, shop):
    p = _promo(env)
    res = business_link.confirm(p["id"], OWNER)
    assert res["ok"] and not res["owned"] and res["claim_url"] == f"/claim/start/{V}/{shop}"
    assert posts_web.business_card(posters.get(p["id"]), OWNER)["state"] == "claim"


def test_no_match_offers_prefilled_add(env, monkeypatch):
    env["raw"] = _raw(kind="promo", category="promotion", title="ZZTEST Grand opening at ZZTEST Unknown Mart",
                      organizer="ZZTEST Unknown Mart", phone="(201) 555-0142", website="zzunknown.example.com",
                      start_date="", start_time="")
    _trust()
    p = posters.process(OWNER, _png(color=(90, 90, 10)))["post"]
    card = posts_web.business_card(posters.get(p["id"]), OWNER)
    assert card["state"] == "add" and card["buttons"][0]["href"] == f"/add-business/from-poster/{p['id']}"
    monkeypatch.setattr("indo_usa_mcp.web.addbiz.portal_email", lambda req: OWNER)
    page = client.get(f"/add-business/from-poster/{p['id']}").text
    assert "ZZTEST Unknown Mart" in page and "2015550142" in page and "name='from_post'" in page


# ------------------------------------------------------------------------------ wizard + score + rewards
def test_wizard_owner_saves_steps_and_rewards_once(env, shop, monkeypatch):
    ownership._grant(V, shop, OWNER, "admin", "test")
    monkeypatch.setattr(settings, "posts_fb_autopost", True)
    r = bp.get(V, shop)
    s0 = bp.score(r)
    assert s0["pct"] < 100 and s0["next_step"] == "hours"
    hours = {f"{d}_open": "10:00" for d in bp.DAYS} | {f"{d}_close": "20:00" for d in bp.DAYS} | {"Su_closed": "on"}
    assert bp.save(V, shop, OWNER, "hours", hours)["ok"]
    r = bp.get(V, shop)
    assert r["hours_json"]["raw"].startswith("Mo 10:00-20:00") and "Su off" in r["hours_json"]["raw"]
    assert r["hours_json"]["structured"]["0"] == [[600, 1200]]                # feeds 'open now'
    bp.save(V, shop, OWNER, "menu", {"item_0_name": "Silk saree", "item_0_price": "$120", "item_0_note": ""})
    bp.save(V, shop, OWNER, "extras", {"languages": ["Hindi", "Gujarati", "Klingon"], "payment_methods": ["zelle", "card"],
                                       "delivery": "no", "catering": ""})
    r = bp.get(V, shop)
    assert r["languages"] == ["Hindi", "Gujarati"] and r["menu_items"][0]["price"] == "$120" and r["delivery"] is False
    db.execute("UPDATE apparel SET photo_url = 'https://example.com/a.jpg', email = 'shop@zzpatel.example.com' WHERE id = %s", (shop,))
    for i in range(3):
        db.execute("INSERT INTO listing_photos (vertical, listing_id, owner_email, status, path_sm, path_md, path_lg, sha256) "
                   "VALUES (%s,%s,%s,'published','a','b','c',%s)", (V, shop, OWNER, f"zz{i}{shop}"))
    res = bp.save(V, shop, OWNER, "contact", {"whatsapp": "+1 (732) 555-0199", "instagram": "@zzpatel"})
    assert res["pct"] == 100 and res["rewarded"]
    r = bp.get(V, shop)
    assert r["profile_completed_at"] and r["is_featured"] and r["fb_welcome_state"] == "queued"
    assert r["socials"]["instagram"] == "https://instagram.com/zzpatel" and r["whatsapp"] == "+17325550199"
    lim = db.query_one("SELECT post_daily_limit, post_live_limit FROM user_profiles WHERE email = %s", (OWNER,))
    assert (lim["post_daily_limit"], lim["post_live_limit"]) == (10, 20)
    assert bp.check_rewards(V, shop, OWNER) is None                           # never twice
    page = client.get(f"/listing/{V}/{shop}").text
    assert "Complete profile" in page and "wa.me/17325550199" in page and "Silk saree" in page and "Zelle" in page


def test_wizard_non_owner_becomes_suggestion(env, shop, monkeypatch):
    res = bp.save(V, shop, "zz-stranger@example.com", "contact", {"whatsapp": "123"})
    assert res["ok"] and res["suggested"]
    assert bp.get(V, shop)["whatsapp"] is None
    db.execute("DELETE FROM contact_messages WHERE email = 'zz-stranger@example.com'")


def test_wizard_pages_render(env, shop, monkeypatch):
    ownership._grant(V, shop, OWNER, "admin", "test")
    monkeypatch.setattr(business_wizard, "portal_email", lambda req: OWNER)
    for step in range(1, 6):
        t = client.get(f"/account/business/{V}/{shop}/complete?step={step}").text
        assert "Profile" in t and "bar" in t
    assert "QR" in client.get(f"/account/business/{V}/{shop}/review-kit").text
    assert client.get(f"/listing/{V}/{shop}/review-qr.svg").text.startswith("<?xml") or \
        "<svg" in client.get(f"/listing/{V}/{shop}/review-qr.svg").text


def test_ai_fill_menu_mocked(env, monkeypatch):
    monkeypatch.setattr("indo_usa_mcp.assistant.complete_vision",
                        lambda *a, **k: '{"items": [{"name": "Masala dosa", "price": "$9.99", "note": ""}]}')
    res = bp.ai_fill("menu", _png())
    assert res["ok"] and res["fields"]["items"][0]["name"] == "Masala dosa"
    monkeypatch.setattr("indo_usa_mcp.assistant.complete_vision",
                        lambda *a, **k: '{"Mo": ["09:00","18:00"], "Su": null}')
    days = bp.ai_fill("hours", _png())["fields"]["days"]
    assert days["Mo"] == ["09:00", "18:00"] and days["Su"] is None


# ------------------------------------------------------------------------------ repeat, Q&A, mail
def test_auto_repeat_extends_instead_of_expiring(env, shop):
    ownership._grant(V, shop, OWNER, "admin", "test")
    p = _promo(env)
    p = posters.get(p["id"])
    assert p["listing_id"] == shop                                             # owner already owns it -> auto-linked
    assert business_link.set_repeat(p["id"], OWNER, True)["ok"]
    db.execute("UPDATE posts SET expires_at = now() - interval '1 minute' WHERE id = %s", (p["id"],))
    out = posters.expire_due()
    assert out["repeated"] >= 1 and posters.get(p["id"])["status"] == "live"
    business_link.set_repeat(p["id"], OWNER, False)
    db.execute("UPDATE posts SET expires_at = now() - interval '1 minute' WHERE id = %s", (p["id"],))
    posters.expire_due()
    assert posters.get(p["id"])["status"] == "expired"


def test_answer_as_business(env, shop):
    ownership._grant(V, shop, OWNER, "admin", "test")
    q = db.query_one("INSERT INTO questions (slug, title, status, vertical, city) VALUES "
                     "('zztest-saree-q', 'ZZTEST where to buy sarees in Edison?', 'published', 'apparel', 'Edison') "
                     "RETURNING id, slug")
    try:
        assert any(x["id"] == q["id"] for x in qa.unanswered(50, vertical="apparel", city="Edison"))
        monkey = qa.add_answer(q["id"], "Come visit us on Oak Tree Rd!", OWNER, listing=(V, shop))
        assert monkey["ok"]
        page = client.get("/q/zztest-saree-q").text
        assert "ZZTEST Patel Sarees" in page and "business owner" in page
    finally:
        db.execute("DELETE FROM answers WHERE question_id = %s", (q["id"],))
        db.execute("DELETE FROM questions WHERE id = %s", (q["id"],))


def test_digest_and_nudge(env, shop, monkeypatch):
    ownership._grant(V, shop, OWNER, "admin", "test")
    db.execute("UPDATE claims SET claimed_at = now() - interval '5 days' WHERE vertical = %s AND record_id = %s", (V, shop))
    monkeypatch.setattr(type(settings), "email_enabled", property(lambda s: True))
    sent = []
    monkeypatch.setattr(business_mail, "_send", lambda to, subj, body: sent.append((to, subj, body)) or True)
    business_mail.nudge_due()
    mine = [s for s in sent if s[0] == OWNER]
    assert len(mine) == 1 and "/complete" in mine[0][2]
    business_mail.nudge_due()
    assert len([s for s in sent if s[0] == OWNER]) == 1                       # only once
    db.execute("INSERT INTO listing_events (vertical, record_id, kind, day, count) VALUES (%s,%s,'view',current_date,7) "
               "ON CONFLICT DO NOTHING", (V, shop))
    body = business_mail.digest_text(OWNER)
    assert body and "ZZTEST Patel Sarees" in body and "views" in body
    db.execute("DELETE FROM listing_events WHERE vertical = %s AND record_id = %s", (V, shop))


def test_checklist_and_strings(env, shop):
    from indo_usa_mcp.web import posts_i18n
    ownership._grant(V, shop, OWNER, "admin", "test")
    html = business_wizard.checklist_html({"vertical": V, "id": shop}, OWNER)
    assert "/complete" in html and "review-kit" in html
    for k, v in posts_i18n.T.items():
        assert set(v) == {"en", "hi", "te"} and all(v.values()), k
    assert verticals._table("apparel") == "apparel"


# ------------------------------------------------------------------------------ duplicates, dashboard, offers
def test_add_business_warns_about_existing_listing(env, shop, monkeypatch):
    monkeypatch.setattr("indo_usa_mcp.web.addbiz.portal_email", lambda req: OWNER)
    assert business_link.find_existing("ZZTEST Patel Sarees", "Edison", "NJ")["id"] == shop
    form = {"vertical": V, "name": "ZZTEST Patel Sarees", "city": "Edison", "state": "NJ", "phone": "732-555-0199",
            "address_full": "9 Oak Tree Rd", "website": "", "email": "", "languages": "", "description": "x" * 30}
    r = client.post("/add-business/confirm", data=form, follow_redirects=False)
    assert r.status_code == 200 and "already listed" in r.text and f"/claim/start/{V}/{shop}" in r.text
    assert "name='confirm_new'" in r.text
    assert db.query_one("SELECT count(*) AS n FROM apparel WHERE name = 'ZZTEST Patel Sarees'")["n"] == 1
    db.execute("DELETE FROM submissions WHERE payload->>'name' = 'ZZTEST Patel Sarees'")


def test_dashboard_chart_and_poster_views(env, shop, monkeypatch):
    from indo_usa_mcp import analytics
    from indo_usa_mcp.web import portal
    ownership._grant(V, shop, OWNER, "admin", "test")
    p = posters.get(_promo(env)["id"])
    # a human view counts, a bot / link-preview fetch doesn't
    client.get(posters.path_for(p), headers={"user-agent": "Mozilla/5.0 (iPhone)"})
    client.get(posters.path_for(p), headers={"user-agent": "facebookexternalhit/1.1"})
    assert analytics.post_views([p["id"]], 30)[p["id"]] == 1
    db.execute("INSERT INTO listing_events (vertical, record_id, kind, day, count) VALUES (%s,%s,'view',current_date,5) "
               "ON CONFLICT DO NOTHING", (V, shop))
    monkeypatch.setattr(portal, "portal_email", lambda req: OWNER)
    t = client.get(f"/portal/listing/{V}/{shop}").text
    assert "Daily views and taps" in t and "Your posters" in t and "brought the most visits" in t
    db.execute("DELETE FROM listing_events WHERE vertical = %s AND record_id = %s", (V, shop))
    db.execute("DELETE FROM post_views WHERE post_id = %s", (p["id"],))


def test_dost_sale_question_shows_promo_posters(env, shop):
    from indo_usa_mcp import assistant
    p = _promo(env)
    assert assistant._is_deal_query("any saree sales in Edison")
    assert not assistant._is_deal_query("house for sale in Edison")
    res = assistant._deals_reply("diwali sale in edison", None, None)
    assert any(c.get("vertical") == "posts" and c["id"] == p["id"] for c in res["cards"])


def test_hijacked_website_data_is_hidden():
    from indo_usa_mcp import spamguard
    bad = {"name": "ZZ Tadka", "photo_url": "https://imgstock.io/images/LOGO---Vegas88.gif", "rating": 4.9,
           "rating_count": 954638, "website": "https://zz-hijacked.example.com", "phone": "1"}
    assert spamguard.compromised(bad)
    c = spamguard.clean(bad)
    assert c["photo_url"] is None and c["website"] is None and c["rating"] is None and c["phone"] == "1"
    ok = {"photo_url": "https://lasvegas-curry.com/las-vegas-store.jpg", "rating_count": 1200}
    assert not spamguard.compromised(ok) and not spamguard._photo_spammy("https://x.com/timeslot.png")
    assert not spamguard.site_text_is_spam(None, "Book a time slot for your appointment")
    from indo_usa_mcp.web import cards
    html = cards.business_card({**bad, "id": 1, "city": "Edison", "state": "NJ"}, "restaurants")
    assert "Vegas88" not in html and "zz-hijacked" not in html and "954" not in html
