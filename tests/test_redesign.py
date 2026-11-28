"""The 2026 portal redesign: one site chrome, the dashboard homepage, one account for everyone, and the
search-first "Add your business" flow with its three ways to prove ownership + customer messages.

DB tests make their own ZZTEST rows (own emails, own listing names) and clean them up, so they never
touch real data."""

import io
import re

import pytest
from starlette.testclient import TestClient

from indo_usa_mcp import db, ownership, submissions, verticals
from indo_usa_mcp.web import shell
from indo_usa_mcp.web.app import app
from indo_usa_mcp.web.auth import make_action_token
from indo_usa_mcp.web.landing import parse_where

OWNER = "zztest-owner@zztest-redesign.com"


def _signed_in(email=OWNER) -> TestClient:
    c = TestClient(app)
    r = c.get(f"/login/link?t={make_action_token(email, 'magic', 30)}", follow_redirects=False)
    assert r.status_code == 303
    return c


def _captcha(html: str) -> dict:
    tok = re.search(r"name='captcha_token' value='([^']+)'", html).group(1)
    a, b = map(int, re.search(r"What is (\d+) \+ (\d+)\?", html).groups())
    return {"captcha": str(a + b), "captcha_token": tok}


@pytest.fixture
def cleanup():
    made: list[tuple[str, int]] = []
    yield made
    for v, rid in made:
        db.execute("DELETE FROM listing_messages WHERE vertical = %s AND listing_id = %s", (v, rid))
        db.execute("DELETE FROM claims WHERE vertical = %s AND record_id = %s", (v, rid))
        db.execute(f"DELETE FROM {verticals._table(v)} WHERE id = %s", (rid,))
    db.execute("DELETE FROM submissions WHERE contact_email = %s", (OWNER,))
    db.execute("DELETE FROM claims WHERE lower(owner_email) = %s", (OWNER,))
    db.execute("DELETE FROM users WHERE email LIKE 'zztest-%%@zztest-redesign.com' OR email = %s", (OWNER,))


def _mk(name="ZZTEST Redesign Biryani", **kw) -> int:
    data = {"name": name, "city": "Irving", "state": "TX", "lat": 32.81, "lng": -96.95, **kw}
    db.execute("DELETE FROM restaurants WHERE name = %s", (name,))
    return verticals.create_record("restaurants", data, source="test")["id"]


# ------------------------------------------------------------------------------- the chrome
def test_parse_where():
    assert parse_where("Irving, TX") == ("Irving", "TX")
    assert parse_where("Irving TX") == ("Irving", "TX")
    assert parse_where("New York, New York") == ("New York", "NY")
    assert parse_where("Texas") == ("", "TX")
    assert parse_where("Edison") == ("Edison", "")
    assert parse_where("") == ("", "")


def test_header_has_search_menus_signin_and_add_business():
    t = TestClient(app).get("/about").text
    assert "action='/find'" in t and "name='q'" in t and "name='where'" in t      # What + Where
    for href in ("/browse/restaurants", "/browse/groceries", "/browse/temples", "/browse/professionals",
                 "/deals", "/events", "/articles", "/questions", "/insights", "/movies"):
        assert f"href='{href}'" in t, href
    assert "href='/login'" in t and "href='/add-business'" in t
    assert "class='hmenu langdd'" in t                                             # 🌐 language menu
    assert "dost-fab" in t                                                         # floating Ask Dost


def test_header_shows_the_account_menu_when_signed_in(cleanup):
    c = _signed_in()
    t = c.get("/about").text
    assert "class='avatar'" in t and "href='/account/business'" in t and "href='/logout'" in t
    assert "href='/login'" not in t.split("</header>")[0]


def test_city_is_remembered_from_the_search_box():
    c = TestClient(app)
    r = c.get("/find?q=biryani&where=Irving, TX")
    assert r.status_code == 200 and "na_city=Irving|TX" in r.headers.get("set-cookie", "")
    explore = c.get("/explore").text
    assert "Showing <b>Irving, TX</b>" in explore and "value='Irving, TX'" in explore
    c.get("/loc?clear=1&next=/", follow_redirects=False)
    assert "Showing <b>" not in TestClient(app).get("/explore").text


def test_loc_rejects_open_redirect():
    r = TestClient(app).get("/loc?city=Plano&state=TX&next=//evil.example.com", follow_redirects=False)
    assert r.headers["location"] == "/"


def test_homepage_is_a_dashboard():
    t = TestClient(app).get("/explore").text
    assert "Find Indian America" in t and "catgrid2" in t
    assert "Own an Indian business?" in t
    assert '"CollectionPage"' in t and "/chat/api" not in t
    home = TestClient(app).get("/").text
    assert "/chat/api" in home and "dost-fab'" not in home.split("</header>")[1].split("<script")[0]


def test_every_coupon_on_the_homepage_links_to_dealsbanana(monkeypatch):
    from indo_usa_mcp import owner_content
    from indo_usa_mcp.web import home
    home._CACHE.clear()
    home._STRIP_CACHE.clear()
    monkeypatch.setattr(owner_content, "live_offers", lambda **k: [{
        "partner": True, "url": "https://dealsbanana.com/deal/zz?utm_source=namasteamerica", "title": "ZZ Free Dosa",
        "name": "ZZ Cafe", "city": "Irving", "state": "TX", "is_free": True, "external_id": "zz", "source": "zz"}])
    for path in ("/explore",):                     # the chat homepage carries no coupons
        t = TestClient(app).get(path).text
        assert "ZZ Free Dosa" in t and "href='https://dealsbanana.com/deal/zz?utm_source=namasteamerica'" in t, path
    home._CACHE.clear()
    home._STRIP_CACHE.clear()


# ------------------------------------------------------------------------------- accounts
def test_magic_link_signs_in_and_creates_the_account(cleanup):
    c = _signed_in("zztest-magic@zztest-redesign.com")
    assert db.query_one("SELECT email_verified FROM users WHERE email = %s",
                        ("zztest-magic@zztest-redesign.com",))["email_verified"] is True
    assert c.get("/account").status_code == 200
    c.get("/logout")
    assert c.get("/account", follow_redirects=False).status_code == 303


def test_login_returns_to_next_and_never_off_site(cleanup):
    c = TestClient(app)
    c.get("/login?next=/account/saved")
    r = c.get(f"/login/link?t={make_action_token(OWNER, 'magic', 30)}", follow_redirects=False)
    assert r.headers["location"] == "/account/saved"
    c2 = TestClient(app)
    c2.get("/login?next=//evil.example.com")
    r2 = c2.get(f"/login/link?t={make_action_token(OWNER, 'magic', 30)}", follow_redirects=False)
    assert r2.headers["location"] == "/account"


def test_expired_magic_link_is_refused():
    r = TestClient(app).get("/login/link?t=not-a-token", follow_redirects=False)
    assert r.headers["location"] == "/login?err=expired"


def test_old_account_urls_redirect_to_the_new_ones():
    c = TestClient(app)
    for old, new in (("/portal/login", "/login"), ("/portal/register", "/signup"), ("/me", "/account"),
                     ("/portal", "/account/business"), ("/me/login", "/login"), ("/submit", "/add-business"),
                     ("/portal/add", "/add-business"), ("/chat", "/")):
        assert c.get(old, follow_redirects=False).headers["location"] == new, old


def test_social_buttons_only_when_configured(monkeypatch):
    from indo_usa_mcp.config import settings
    monkeypatch.setattr(settings, "facebook_app_id", "")
    assert "Continue with Facebook" not in TestClient(app).get("/login").text
    monkeypatch.setattr(settings, "facebook_app_id", "123")
    monkeypatch.setattr(settings, "facebook_app_secret", "s")
    t = TestClient(app).get("/login").text
    assert "Continue with Facebook" in t and "/auth/facebook" in t
    r = TestClient(app).get("/auth/facebook", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://www.facebook.com/")
    assert "client_id=123" in r.headers["location"] and "auth%2Ffacebook%2Fcallback" in r.headers["location"]


def test_facebook_callback_rejects_a_forged_state(monkeypatch):
    from indo_usa_mcp.config import settings
    monkeypatch.setattr(settings, "facebook_app_id", "123")
    monkeypatch.setattr(settings, "facebook_app_secret", "s")
    r = TestClient(app).get("/auth/facebook/callback?code=x&state=forged", follow_redirects=False)
    assert r.headers["location"] == "/login?err=state"


# ------------------------------------------------------------------------------- add your business
def test_add_business_searches_first_and_offers_claim_or_add(cleanup):
    rid = _mk()
    cleanup.append(("restaurants", rid))
    t = TestClient(app).get("/add-business?name=ZZTEST Redesign Biryani&where=Irving, TX").text
    assert f"/claim/start/restaurants/{rid}" in t and "This is mine" in t
    assert "/add-business/new?name=ZZTEST" in t and "Not listed?" in t


def test_clean_listing_goes_live_instantly_and_is_owned(cleanup, monkeypatch):
    from indo_usa_mcp.web import addbiz
    monkeypatch.setattr(addbiz.onboard, "lookup", lambda *a, **k: {})
    monkeypatch.setattr(addbiz.onboard, "ai_fill", lambda v, rec: rec)
    c = _signed_in()
    r = c.post("/add-business/confirm", data={
        "vertical": "restaurants", "name": "ZZTEST Redesign Tandoor House", "address_full": "1 Main St",
        "city": "Irving", "state": "TX", "phone": "972-555-0101", "description": "Punjabi tandoor and biryani"},
        follow_redirects=False)
    assert r.status_code == 303 and "live=1" in r.headers["location"]
    rid = int(re.search(r"id=(\d+)", r.headers["location"]).group(1))
    cleanup.append(("restaurants", rid))
    assert ownership.owns(OWNER, "restaurants", rid)
    assert db.query_one("SELECT is_claimed FROM restaurants WHERE id = %s", (rid,))["is_claimed"] is True
    assert "ZZTEST Redesign Tandoor House" in c.get("/account/business").text


def test_unclear_listing_waits_for_a_human(cleanup):
    # no public phone/website/address: the owner's sign-in email alone must not make it "complete"
    c = _signed_in()
    r = c.post("/add-business/confirm", data={"vertical": "restaurants", "name": "ZZTEST Redesign Mystery Place",
                                              "city": "Irving", "state": "TX"}, follow_redirects=False)
    assert r.headers["location"] == "/account/business?pending=1"
    sub = db.query_one("SELECT status FROM submissions WHERE contact_email = %s ORDER BY id DESC LIMIT 1", (OWNER,))
    assert sub["status"] == "pending"
    assert "ZZTEST Redesign Mystery Place" in c.get("/account/business").text   # shown as pending


# ------------------------------------------------------------------------------- claiming
def test_domain_match_rules():
    assert ownership.domain_matches("raj@swaruchi.com", "https://www.swaruchi.com/menu")
    assert ownership.domain_matches("raj@mail.swaruchi.com", "swaruchi.com")
    assert not ownership.domain_matches("raj@gmail.com", "https://gmail.com")      # webmail proves nothing
    assert not ownership.domain_matches("raj@other.com", "https://swaruchi.com")
    assert not ownership.domain_matches("raj@swaruchi.com", None)


def test_claim_instantly_with_a_business_email(cleanup):
    rid = _mk(website="https://www.zztest-redesign.com")
    cleanup.append(("restaurants", rid))
    c = _signed_in()
    assert "Verify instantly" in c.get(f"/claim/start/restaurants/{rid}").text
    r = c.post(f"/claim/domain/restaurants/{rid}", follow_redirects=False)
    assert r.headers["location"] == "/account/business?claimed=1"
    assert ownership.owns(OWNER, "restaurants", rid)
    assert db.query_one("SELECT method FROM claims WHERE record_id = %s AND vertical = 'restaurants'", (rid,))["method"] == "domain"


def test_claim_by_domain_refuses_a_mismatch(cleanup):
    rid = _mk(website="https://someone-else.example")
    cleanup.append(("restaurants", rid))
    c = _signed_in()
    assert c.post(f"/claim/domain/restaurants/{rid}").status_code == 400
    assert not ownership.owns(OWNER, "restaurants", rid)


def test_claim_with_proof_then_admin_approves(cleanup, monkeypatch, tmp_path):
    from indo_usa_mcp.config import settings
    from indo_usa_mcp.web import admin
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    rid = _mk()
    cleanup.append(("restaurants", rid))
    c = _signed_in()
    r = c.post(f"/claim/proof/restaurants/{rid}", files={"proof": ("licence.pdf", io.BytesIO(b"%PDF-1.4 zz"), "application/pdf")},
               data={"note": "I'm the owner"}, follow_redirects=False)
    assert r.headers["location"] == "/account/business?proof=1"
    claim = db.query_one("SELECT id, method, status, proof_path FROM claims WHERE vertical='restaurants' AND record_id = %s", (rid,))
    assert claim["method"] == "proof" and claim["status"] == "pending" and (tmp_path / claim["proof_path"]).is_file()
    assert not ownership.owns(OWNER, "restaurants", rid)                # nothing until a human says yes
    assert "proof under review" in c.get("/account/business").text
    monkeypatch.setattr(admin, "require_admin", lambda request: None)
    a = TestClient(app)
    assert "view proof" in a.get("/admin/claims").text and "Approve" in a.get("/admin/claims").text
    a.post("/admin/claims/action", data={"id": str(claim["id"]), "do": "approve"})
    assert ownership.owns(OWNER, "restaurants", rid)


def test_proof_rejects_non_documents(cleanup, monkeypatch, tmp_path):
    from indo_usa_mcp.config import settings
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    rid = _mk()
    cleanup.append(("restaurants", rid))
    r = _signed_in().post(f"/claim/proof/restaurants/{rid}", files={"proof": ("x.exe", io.BytesIO(b"MZ"), "application/x-msdownload")})
    assert r.status_code == 400


# ------------------------------------------------------------------------------- customer messages
def test_visitor_message_reaches_the_owner_dashboard(cleanup):
    rid = _mk(email=OWNER)                                    # self-added: the listing email is the owner's
    cleanup.append(("restaurants", rid))
    v = TestClient(app)
    page = v.get(f"/listing/restaurants/{rid}").text
    assert "Message this business" in page
    r = v.post(f"/listing/restaurants/{rid}/message", data={
        "body": "Do you cater for 40 people?", "name": "Priya", "email": "priya@zztest-redesign.com", **_captcha(page)},
        follow_redirects=False)
    assert r.headers["location"] == f"/listing/restaurants/{rid}?ok=message"
    c = _signed_in()
    assert ">1</b>new message" in c.get("/account/business").text
    manage = c.get(f"/portal/listing/restaurants/{rid}").text
    assert "Do you cater for 40 people?" in manage and "priya@zztest-redesign.com" in manage
    assert ownership.unread_count("restaurants", rid) == 0        # opening the dashboard marks them read


def test_message_honeypot_and_bad_captcha(cleanup):
    rid = _mk(email=OWNER)
    cleanup.append(("restaurants", rid))
    v = TestClient(app)
    v.post(f"/listing/restaurants/{rid}/message", data={"body": "spam", "email": "a@b.co", "company": "bot"})
    assert v.post(f"/listing/restaurants/{rid}/message",
                  data={"body": "hi", "email": "a@b.co", "captcha": "0", "captcha_token": "bad"}).status_code == 400
    assert ownership.messages_for("restaurants", rid) == []


def test_no_message_form_when_nobody_would_receive_it(cleanup):
    rid = _mk()                                               # unclaimed, no email on file
    cleanup.append(("restaurants", rid))
    assert "Message this business" not in TestClient(app).get(f"/listing/restaurants/{rid}").text


# ------------------------------------------------------------------------------- result cards
def test_browse_cards_have_actions_badges_and_save(cleanup):
    rid = _mk(phone="972-555-0102", website="https://zz.example")
    cleanup.append(("restaurants", rid))
    verticals.set_claimed("restaurants", rid, True)
    t = TestClient(app).get("/browse/restaurants/tx/irving").text
    card = next(a for a in t.split("<article class='bcard'>")[1:] if f"/listing/restaurants/{rid}'" in a)
    assert "tel:" in card and "Directions" in card and "Website" in card
    assert "Owner-verified" in card and "/login?next=" in card          # Save asks anonymous visitors to sign in
