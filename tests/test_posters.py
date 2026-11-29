"""Community posters: file normalising, reading (mocked vision), the publish/review decision, the
7-day life + extensions, expiry, the public page (Event JSON-LD), Dost + MCP search, and the email /
WhatsApp channels. Real dev DB with ZZTEST rows, cleaned up in finally blocks; no network."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import io
import json

import pytest
from PIL import Image
from starlette.testclient import TestClient

from indo_usa_mcp import assistant, db, posters
from indo_usa_mcp.config import settings
from indo_usa_mcp.web import posts as posts_web
from indo_usa_mcp.web.app import app

OWNER = "zztest-poster@example.com"
OTHER = "zztest-poster2@example.com"
client = TestClient(app)


def _png(w=600, h=800, color=(200, 80, 20)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def _future(days=10) -> str:
    return (dt.date.today() + dt.timedelta(days=days)).isoformat()


def _raw(**over) -> dict:
    base = {"kind": "event", "category": "garba", "title": "ZZTEST Navratri Garba Night",
            "description": "Garba and dandiya with live music.", "title_orig": "", "text_orig": "",
            "lang": "en", "start_date": _future(10), "start_time": "19:00", "end_date": "", "end_time": "",
            "recurrence": "", "online": False, "venue": "ZZTEST Hall", "address": "1 Main St",
            "city": "Edison", "state": "NJ", "phone": "732-555-0100", "email": "org@example.com",
            "website": "example.com", "organizer": "ZZTEST Samaj", "indian_relevance": 0.95,
            "safety": [], "confidence": 0.9}
    base.update(over)
    return base


def _cleanup():
    ids = [r["id"] for r in db.query("SELECT id FROM posts WHERE owner_email IN (%s,%s)", (OWNER, OTHER))]
    if ids:
        db.execute("DELETE FROM kb_documents WHERE source_type = 'post' AND source_ref = ANY(%s)",
                   ([str(i) for i in ids],))
        db.execute("DELETE FROM event_versions WHERE event_id IN (SELECT id FROM events WHERE post_id = ANY(%s))", (ids,))
        db.execute("DELETE FROM events WHERE post_id = ANY(%s)", (ids,))
    db.execute("DELETE FROM posts WHERE owner_email IN (%s,%s)", (OWNER, OTHER))
    db.execute("DELETE FROM user_profiles WHERE email IN (%s,%s)", (OWNER, OTHER))
    db.execute("DELETE FROM user_phones WHERE email IN (%s,%s)", (OWNER, OTHER))
    db.execute("DELETE FROM post_inbound WHERE sender IN (%s,%s,'15550001111')", (OWNER, OTHER))
    db.execute("DELETE FROM users WHERE email IN (%s,%s)", (OWNER, OTHER))


@pytest.fixture()
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "llm_api_key", "fake")
    monkeypatch.setattr(settings, "posts_auto_publish", True)
    monkeypatch.setattr(settings, "posts_fb_autopost", False)
    monkeypatch.setattr(settings, "indexnow_key", "")
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr("indo_usa_mcp.geocode.coords_for", lambda *a, **k: (40.52, -74.41))
    state = {"raw": _raw()}
    monkeypatch.setattr(posters, "extract", lambda b: dict(state["raw"]))
    _cleanup()
    db.execute("INSERT INTO users (email, email_verified, verified_at) VALUES (%s, true, now()) "
               "ON CONFLICT (email) DO UPDATE SET email_verified = true", (OWNER,))
    yield state
    _cleanup()


def _trust(email=OWNER):
    db.execute("INSERT INTO user_profiles (email, trusted_poster) VALUES (%s, true) "
               "ON CONFLICT (email) DO UPDATE SET trusted_poster = true", (email,))


# ------------------------------------------------------------------------------- files
def test_sniff_never_trusts_names():
    assert posters.sniff(_png()) == "png"
    assert posters.sniff(b"%PDF-1.4 ...") == "pdf"
    assert posters.sniff(b"GIF89a....") is None
    assert posters.sniff(b"") is None


def test_normalize_reencodes_to_webp_and_drops_exif(env):
    img = Image.new("RGB", (900, 1200), (10, 20, 30))
    exif = Image.Exif()
    exif[0x8825] = {2: (40, 0, 0)}         # GPSInfo
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    out = posters.normalize_image(buf.getvalue())
    assert out["bytes"][:4] == b"RIFF" and out["bytes"][8:12] == b"WEBP"
    again = Image.open(io.BytesIO(out["bytes"]))
    assert not again.getexif().get(0x8825)
    assert max(out["w"], out["h"]) <= 1600


def test_normalize_handles_pdf_and_heic(env):
    pdf = io.BytesIO()
    Image.new("RGB", (800, 1000), (255, 255, 255)).save(pdf, format="PDF")
    assert posters.normalize_image(pdf.getvalue())["w"] >= 200
    import pillow_heif
    pillow_heif.register_heif_opener()
    heic = io.BytesIO()
    Image.new("RGB", (640, 800), (1, 2, 3)).save(heic, format="HEIF")
    assert posters.sniff(heic.getvalue()) == "heic"
    assert posters.normalize_image(heic.getvalue())["h"] == 800


@pytest.mark.parametrize("data,code", [(b"", "empty"), (b"not an image at all", "unsupported_type")])
def test_normalize_rejects_bad_files(env, data, code):
    with pytest.raises(ValueError) as e:
        posters.normalize_image(data)
    assert str(e.value) == code


def test_normalize_rejects_tiny_images(env):
    with pytest.raises(ValueError) as e:
        posters.normalize_image(_png(100, 100))
    assert str(e.value) == "image_too_small"


# ------------------------------------------------------------------------------- reading + cleaning
def test_clean_validates_model_output():
    out = posters.clean(_raw(kind="weird", category="nonsense", state="New Jersey", website="foo.org",
                             email="not-an-email"))
    assert out["kind"] == "event" and out["category"] == "networking"
    assert out["state"] == "NJ" and out["website"] == "https://foo.org" and out["email"] is None
    assert out["start_at"].tzinfo is not None and out["start_at"].hour == 19
    promo = posters.clean(_raw(kind="promo", category="garba"))
    assert promo["category"] == "promotion"


def test_vision_goes_only_to_gemini(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "groq")
    monkeypatch.setattr(settings, "llm_api_key", "g")
    monkeypatch.setattr(settings, "llm_fallback_provider", "gemini")
    monkeypatch.setattr(settings, "llm_fallback_api_key", "")
    assert assistant._vision_endpoints() == [] and settings.flyer_uploads_enabled is False
    monkeypatch.setattr(settings, "llm_fallback_api_key", "gem")
    eps = assistant._vision_endpoints()
    assert [e["name"] for e in eps] == ["backup"] and settings.flyer_uploads_enabled is True
    calls = []
    monkeypatch.setattr(assistant, "_post", lambda ep, payload, timeout=None: calls.append(ep["name"]) or {"content": "{}"})
    assert assistant.complete_vision("s", "u", b"x", "image/webp") == "{}"
    assert calls == ["backup"]


# ------------------------------------------------------------------------------- decisions
def test_first_post_waits_for_review_then_trust(env):
    res = posters.process(OWNER, _png(), channel="web")
    assert res["ok"] and res["status"] == "pending"
    assert "first_post" in res["post"]["review_reason"]
    p = posters.admin_approve(res["post"]["id"])
    assert p["status"] == "live"
    assert db.query_one("SELECT trusted_poster FROM user_profiles WHERE email = %s", (OWNER,))["trusted_poster"]
    env["raw"] = _raw(title="ZZTEST Second Event", start_date=_future(5))
    res2 = posters.process(OWNER, _png(color=(1, 1, 1)))
    assert res2["status"] == "live"


def test_live_post_is_everywhere(env):
    _trust()
    res = posters.process(OWNER, _png())
    p = res["post"]
    assert res["status"] == "live" and res["url"].endswith(f"-{p['id']}")
    # expiry: at most 7 days, never past the event (10 days out -> 7 days)
    assert p["expires_at"] <= posters._now() + dt.timedelta(days=7, minutes=1)
    ev = db.query_one("SELECT * FROM events WHERE post_id = %s", (p["id"],))
    assert ev and ev["status"] == "approved" and ev["is_active"] and ev["category"] == "garba"
    assert ev["email"] is None                   # the printed email is never exposed (Q24)
    kb = db.query_one("SELECT * FROM kb_documents WHERE source_type = 'post' AND source_ref = %s", (str(p["id"]),))
    assert kb and kb["is_active"] and "Garba" in kb["content"]
    from indo_usa_mcp.events import queries as eq
    assert any(r["id"] == ev["id"] for r in eq.get_indian_events(city="Edison", state="NJ")["results"])


def test_event_three_days_out_expires_with_the_event(env):
    _trust()
    env["raw"] = _raw(start_date=_future(3))
    p = posters.process(OWNER, _png())["post"]
    assert p["expires_at"] < posters._now() + dt.timedelta(days=4)


def test_missing_fields_ask_one_question_then_answer_fills_them(env, monkeypatch):
    _trust()
    env["raw"] = _raw(city="", state="", start_date="")
    monkeypatch.setattr(assistant, "complete_text", lambda s, u: None)    # heuristic path only
    res = posters.process(OWNER, _png(), channel="chat")
    assert res["status"] == "needs_info" and set(res["post"]["missing"]) == {"date", "city"}
    assert res["ask"] == "date" and "date" in res["question"].lower()
    day = dt.date.today() + dt.timedelta(days=6)
    r2 = posters.answer(res["post"]["id"], OWNER, f"{day:%b} {day.day}")
    assert r2["status"] == "needs_info" and r2["ask"] == "city"
    r3 = posters.answer(res["post"]["id"], OWNER, "Edison, NJ")
    assert r3["status"] == "live" and r3["post"]["city"] == "Edison" and r3["post"]["state"] == "NJ"


def test_past_date_is_not_published(env):
    _trust()
    env["raw"] = _raw(start_date=(dt.date.today() - dt.timedelta(days=3)).isoformat())
    res = posters.process(OWNER, _png())
    assert res["status"] == "needs_info" and "passed" in res["question"]


@pytest.mark.parametrize("over,reason", [
    ({"safety": ["scam"]}, "unsafe"),
    ({"description": "Guaranteed returns on crypto doubler"}, "unsafe"),
    ({"indian_relevance": 0.1}, "off_topic"),
])
def test_review_reasons(env, over, reason):
    _trust()
    env["raw"] = _raw(**over)
    res = posters.process(OWNER, _png())
    assert res["status"] == "pending" and reason in res["post"]["review_reason"]
    assert not db.query_one("SELECT 1 FROM events WHERE post_id = %s AND is_active", (res["post"]["id"],))


def test_duplicate_goes_to_review_and_same_file_is_not_reprocessed(env):
    _trust()
    _trust(OTHER)
    db.execute("INSERT INTO users (email, email_verified) VALUES (%s, true) ON CONFLICT DO NOTHING", (OTHER,))
    first = posters.process(OWNER, _png())
    again = posters.process(OWNER, _png())
    assert again["post"]["id"] == first["post"]["id"] and "already" in again["message"]
    dup = posters.process(OTHER, _png(color=(9, 9, 9)))
    assert dup["status"] == "pending" and "duplicate" in dup["post"]["review_reason"]


def test_kill_switch_holds_everything(env, monkeypatch):
    _trust()
    monkeypatch.setattr(settings, "posts_auto_publish", False)
    assert posters.process(OWNER, _png())["status"] == "pending"


def test_limits(env, monkeypatch):
    _trust()
    monkeypatch.setattr(settings, "posts_daily_limit", 1)
    assert posters.process(OWNER, _png())["ok"]
    env["raw"] = _raw(title="ZZTEST another")
    assert posters.process(OWNER, _png(color=(3, 3, 3)))["error"] == "daily_limit"
    posters.admin_set_limits(OWNER, 5, None)
    assert posters.process(OWNER, _png(color=(3, 3, 3)))["ok"]


def test_needs_login_and_vision_off(env, monkeypatch):
    assert posters.process("", _png())["error"] == "needs_login"
    monkeypatch.setattr(settings, "llm_provider", "groq")
    monkeypatch.setattr(settings, "llm_fallback_api_key", "")
    assert posters.process(OWNER, _png())["error"] == "vision_unavailable"


# ------------------------------------------------------------------------------- lifetime
def test_extend_expire_and_reextend(env):
    _trust()
    env["raw"] = _raw(kind="promo", category="promotion", start_date="", title="ZZTEST Diwali Sale")
    p = posters.process(OWNER, _png())["post"]
    assert p["status"] == "live" and p["kind"] == "promo"
    first = p["expires_at"]
    r = posters.extend(p["id"], OWNER)
    assert r["ok"] and r["expires_at"] > first + dt.timedelta(days=6)
    assert posters.extend(p["id"], OTHER)["error"] == "not_found"          # only the owner
    db.execute("UPDATE posts SET expires_at = now() - interval '1 minute' WHERE id = %s", (p["id"],))
    assert posters.expire_due()["expired"] >= 1
    p = posters.get(p["id"])
    assert p["status"] == "expired"
    kb = db.query_one("SELECT is_active FROM kb_documents WHERE source_type='post' AND source_ref=%s", (str(p["id"]),))
    assert kb["is_active"] is False
    assert posters.search("Diwali Sale") == [] or all(x["id"] != p["id"] for x in posters.search("Diwali Sale"))
    r = posters.extend(p["id"], OWNER)
    assert r["ok"] and posters.get(p["id"])["status"] == "live"


def test_extend_never_past_the_event(env):
    _trust()
    env["raw"] = _raw(start_date=_future(9))
    p = posters.process(OWNER, _png())["post"]
    r = posters.extend(p["id"], OWNER)
    assert r["ok"] and r["expires_at"] <= posters.event_end(posters.get(p["id"]))
    assert posters.extend(p["id"], OWNER)["error"] == "already_max"


def test_reminder_once_with_signed_extend_link(env, monkeypatch):
    _trust()
    env["raw"] = _raw(kind="notice", category="notice", start_date="", title="ZZTEST Room for rent")
    p = posters.process(OWNER, _png())["post"]
    db.execute("UPDATE posts SET expires_at = now() + interval '5 hours' WHERE id = %s", (p["id"],))
    sent = []
    monkeypatch.setattr(posters, "_send", lambda to, subj, body: sent.append(body) or True)
    assert posters.remind_due()["reminded"] >= 1
    assert posters.remind_due()["reminded"] == 0
    link = [ln for ln in sent[0].splitlines() if "/posts/extend?t=" in ln][0]
    tok = link.split("t=", 1)[1]
    assert posters.read_extend_token(tok) == (p["id"], OWNER)
    r = client.post("/posts/extend", data={"t": tok})
    assert r.status_code == 200 and "Extended" in r.text


def test_delete_removes_kb_and_image(env, tmp_path):
    _trust()
    p = posters.process(OWNER, _png())["post"]
    assert (tmp_path / p["image_path"]).exists()
    assert posters.delete(p["id"], OWNER)["ok"]
    assert not (tmp_path / p["image_path"]).exists()
    assert not db.query_one("SELECT 1 FROM kb_documents WHERE source_type='post' AND source_ref=%s", (str(p["id"]),))
    assert posters.find(p["id"]) is None


# ------------------------------------------------------------------------------- web
def test_public_page_has_event_jsonld_and_calendar(env):
    _trust()
    env["raw"] = _raw(text_orig="నవరాత్రి గర్బా", lang="te", title_orig="నవరాత్రి")
    p = posters.process(OWNER, _png())["post"]
    path = posters.path_for(p)
    assert path.startswith("/events/edison-nj/zztest-navratri-garba-night-")
    r = client.get(path)
    assert r.status_code == 200
    blob = r.text.split('<script type="application/ld+json">', 1)[1].split("</script>", 1)[0]
    data = json.loads(blob)
    ev = data[0]
    assert ev["@type"] == "Event" and ev["location"]["address"]["addressRegion"] == "NJ"
    assert ev["eventStatus"].endswith("EventScheduled") and ev["image"]
    assert "org@example.com" not in r.text                     # organizer email stays private
    assert "నవరాత్రి గర్బా" in r.text
    assert client.get(path.replace("zztest", "old"), follow_redirects=False).status_code == 301
    ics = client.get(f"/post/{p['id']}.ics")
    assert ics.status_code == 200 and "BEGIN:VEVENT" in ics.text
    sm = client.get("/sitemap.xml").text
    assert posters.url_for(p) in sm


def test_ended_page_is_kept(env):
    _trust()
    p = posters.process(OWNER, _png())["post"]
    posters.end_now(p["id"], OWNER)
    r = client.get(posters.path_for(p))
    assert r.status_code == 200 and "This has ended" in r.text and "noindex" not in r.text
    db.execute("UPDATE posts SET ended_at = now() - interval '100 days' WHERE id = %s", (p["id"],))
    assert "noindex" in client.get(posters.path_for(p)).text


def test_guest_reads_first_then_publishes_on_sign_in(env, monkeypatch):
    """Post first, sign in after: signed out you get a preview (nothing published); signing in
    publishes that same draft without a second AI read."""
    from indo_usa_mcp.web import security
    security._ATTEMPTS.clear()
    from starlette.testclient import TestClient
    from indo_usa_mcp.web import app
    c = TestClient(app)
    r = c.post("/post/upload", files={"poster": ("p.png", _png(), "image/png")})
    d = r.json()
    assert r.status_code == 200 and d["ok"] and d["guest"] and d["preview"]["title"]
    assert any("signup" in s["url"] for s in d["signin"])
    assert not db.query("SELECT 1 FROM posts WHERE lower(owner_email) = %s", (OWNER,))
    _trust()
    monkeypatch.setattr(posts_web, "portal_email", lambda req: OWNER)
    monkeypatch.setattr(posters, "extract", lambda b: (_ for _ in ()).throw(AssertionError("read twice")))
    assert "__POSTER_CLAIM=1" in c.get("/post").text
    d = c.post("/post/claim").json()
    assert d["ok"] and d["status"] == "live" and d["share"]["whatsapp"].startswith("https://wa.me/")
    assert c.post("/post/claim").json()["error"] == "draft_expired"        # one draft, one publish


def test_guest_reads_are_throttled(env):
    from indo_usa_mcp.web import security
    security._ATTEMPTS.clear()
    from starlette.testclient import TestClient
    from indo_usa_mcp.web import app
    c = TestClient(app)
    for _ in range(posts_web._GUEST_READS_PER_HOUR):
        assert c.post("/post/upload", files={"poster": ("p.png", _png(), "image/png")}).json()["ok"]
    r = c.post("/post/upload", files={"poster": ("p.png", _png(), "image/png")})
    assert r.status_code == 401 and r.json()["error"] == "guest_limit" and r.json()["signin"]
    security._ATTEMPTS.clear()


def test_price_and_performers_reach_page_and_jsonld(env, monkeypatch):
    _trust()
    raw = dict(posters.extract(b""))
    raw.update(price="$25 adults / $10 kids", ticket_url="tickets.example.com/garba", performers=["DJ Ravi", "Falguni"])
    monkeypatch.setattr(posters, "extract", lambda b: dict(raw))
    p = posters.process(OWNER, _png(color=(10, 20, 30)))["post"]
    page = client.get(posters.path_for(p)).text
    assert "$25 adults" in page and "DJ Ravi" in page and "https://tickets.example.com/garba" in page
    import json as _json, re as _re
    ev = _json.loads(_re.search(r'<script type="application/ld\+json">(.*?)</script>', page, _re.S).group(1))[0]
    assert ev["offers"]["price"] == "10" and ev["performer"][0]["name"] == "DJ Ravi"
    assert "Featuring: DJ Ravi" in posters.kb_text(posters.get(p["id"]))
    assert posters.price_value("Free entry") == 0.0 and posters.price_value("") is None


def test_upload_api_works_signed_in(env, monkeypatch):
    _trust()
    monkeypatch.setattr(posts_web, "portal_email", lambda req: OWNER)
    r = client.post("/post/upload?from=chat", files={"poster": ("p.png", _png(), "image/png")})
    d = r.json()
    assert d["ok"] and d["status"] == "live" and d["url"].startswith("/events/")
    assert posters.get(d["post"]["id"])["channel"] == "chat"
    r = client.post(f"/post/{d['post']['id']}/save", json={"title": "ZZTEST Renamed Garba"})
    assert r.json()["post"]["title"] == "ZZTEST Renamed Garba"
    page = client.get("/account/posts")
    assert "ZZTEST Renamed Garba" in page.text and "Extend" in page.text
    assert client.get("/post").status_code == 200


def test_admin_queue_lists_pending(env, monkeypatch):
    p = posters.process(OWNER, _png())["post"]
    monkeypatch.setattr(posts_web, "require_admin", lambda req: None)
    monkeypatch.setattr("indo_usa_mcp.web.common._nav_badges", lambda: {})
    r = client.get("/admin/posts")
    assert r.status_code == 200 and "ZZTEST Navratri" in r.text
    client.post(f"/admin/posts/{p['id']}/reject", data={"note": "test"})
    assert posters.get(p["id"])["status"] == "rejected"


# ------------------------------------------------------------------------------- Dost + MCP
def test_dost_and_mcp_find_notices(env, monkeypatch):
    _trust()
    env["raw"] = _raw(kind="notice", category="notice", start_date="", title="ZZTEST Room for rent near station",
                      description="Furnished room for rent, vegetarian household.")
    p = posters.process(OWNER, _png())["post"]
    rows = posters.search("room for rent", city="Edison", state="NJ")
    assert any(r["id"] == p["id"] for r in rows)
    out = assistant._posts_reply("rooms for rent in Edison, NJ", {}, None)
    assert out and out["provider"] == "posts" and out["cards"][0]["website"].endswith(f"-{p['id']}")
    from indo_usa_mcp import server
    tool = server.search_community_posts
    fn = getattr(tool, "fn", tool)
    res = fn(query="room for rent", state="NJ")
    hit = [r for r in res["results"] if r["id"] == p["id"]][0]
    assert "email" not in hit and hit["url"].startswith("http")
    help_ = assistant._posting_reply("how do I post my event poster?")
    assert "/post" in help_["reply"]


# ------------------------------------------------------------------------------- channels
def test_email_channel(env, monkeypatch):
    from email.message import EmailMessage

    from indo_usa_mcp.channels import email_inbox
    _trust()
    replies = []
    monkeypatch.setattr(email_inbox, "_reply", lambda to, subj, body, in_reply_to=None: replies.append((to, subj, body)))

    def mail(frm, mid, attach=True, subject="Poster"):
        m = EmailMessage()
        m["From"], m["To"], m["Subject"], m["Message-ID"] = frm, "posters@example.com", subject, mid
        m.set_content("Please post this. Ends " + _future(4))
        if attach:
            m.add_attachment(_png(), maintype="image", subtype="png", filename="p.png")
        return m.as_bytes()

    out = email_inbox.handle_message(mail(OWNER, "<zz1@example.com>"))
    assert out["ok"] and out["status"] == "live"
    assert email_inbox.handle_message(mail(OWNER, "<zz1@example.com>"))["skipped"] == "seen"
    assert "[Poster #" in replies[-1][1] and "/events/" in replies[-1][2]
    assert email_inbox.handle_message(mail("stranger@example.com", "<zz2@example.com>"))["skipped"] == "unverified_sender"
    db.execute("DELETE FROM post_inbound WHERE sender = 'stranger@example.com'")


def test_whatsapp_signature_and_linking(env, monkeypatch):
    from indo_usa_mcp.channels import whatsapp
    monkeypatch.setattr(settings, "whatsapp_token", "t")
    monkeypatch.setattr(settings, "whatsapp_phone_id", "1")
    monkeypatch.setattr(settings, "whatsapp_app_secret", "sekret")
    sent = []
    monkeypatch.setattr(whatsapp, "send_text", lambda to, body: sent.append((to, body)) or True)
    body = b'{"entry":[]}'
    good = "sha256=" + hmac.new(b"sekret", body, hashlib.sha256).hexdigest()
    assert whatsapp.signature_ok(body, good) and not whatsapp.signature_ok(body, "sha256=bad")
    assert client.post("/webhooks/whatsapp", content=body, headers={"x-hub-signature-256": "sha256=bad"}).status_code == 403
    assert client.post("/webhooks/whatsapp", content=body, headers={"x-hub-signature-256": good}).status_code == 200
    # unlinked number -> told how to link
    assert whatsapp.handle_message({"id": "zzw1", "from": "15550001111", "type": "text",
                                    "text": {"body": "hi"}})["skipped"] == "unlinked"
    code = whatsapp.link_code_for(OWNER)["code"]
    assert whatsapp.handle_message({"id": "zzw2", "from": "15550001111", "type": "text",
                                    "text": {"body": f"LINK {code}"}})["linked"] == OWNER
    _trust()
    monkeypatch.setattr(whatsapp, "_download", lambda mid: _png())
    out = whatsapp.handle_message({"id": "zzw3", "from": "15550001111", "type": "image", "image": {"id": "m1"}})
    assert out["ok"] and out["status"] == "live" and "/events/" in sent[-1][1]
    assert whatsapp.handle_message({"id": "zzw3", "from": "15550001111", "type": "image",
                                    "image": {"id": "m1"}})["skipped"] == "seen"
    db.execute("DELETE FROM post_inbound WHERE external_id LIKE 'zzw%%'")


def test_chat_page_script_keeps_escaped_newlines(env):
    # the chat template is a plain Python string: a "\n" inside a JS string literal must stay escaped
    # or the whole chat script fails to parse (found by loading the page in a real browser)
    page = client.get("/").text
    assert r"(d.question?'\n\n'+d.question:'')" in page
    assert 'id="flyerbtn"' in page and "image/heic" in page


def test_posting_is_visible_everywhere_even_before_vision_is_set_up(monkeypatch):
    # the user couldn't find the option: it must not depend on the Gemini key being configured
    monkeypatch.setattr(settings, "llm_provider", "groq")
    monkeypatch.setattr(settings, "llm_fallback_api_key", "")
    home = client.get("/").text
    assert 'id="flyerbtn"' in home and "Post a poster" in home
    for path in ("/events", "/explore", "/post"):
        assert "href='/post'" in client.get(path).text, path
    page = client.get("/post").text
    assert "Drop your poster here" in page


def test_model_reply_json_is_parsed_tolerantly():
    good = {"title": "Diwali Mela", "kind": "event"}
    for raw in ('{"title": "Diwali Mela", "kind": "event"}',
                'Here is the JSON:\n```json\n{"title": "Diwali Mela", "kind": "event"}\n```',
                '```\n{"title": "Diwali Mela", "kind": "event"}\n```',
                '[{"title": "Diwali Mela", "kind": "event"}]',
                'Sure! {"title": "Diwali Mela", "kind": "event"} Hope this helps.'):
        assert posters.parse_json_reply(raw) == good, raw
    assert posters.parse_json_reply("no json here") is None
    assert posters.parse_json_reply("") is None


def test_vision_retries_without_json_mode_and_reports_the_error(monkeypatch):
    import httpx
    monkeypatch.setattr(settings, "llm_provider", "groq")
    monkeypatch.setattr(settings, "llm_api_key", "g")
    monkeypatch.setattr(settings, "llm_fallback_provider", "gemini")
    monkeypatch.setattr(settings, "llm_fallback_api_key", "gem")
    seen = []

    def fake_post(ep, payload, timeout=None):
        seen.append("response_format" in payload)
        if "response_format" in payload:
            req = httpx.Request("POST", "https://x")
            raise httpx.HTTPStatusError("bad", request=req,
                                        response=httpx.Response(400, request=req, text="response_format unsupported"))
        return {"content": '{"title": "x"}'}

    monkeypatch.setattr(assistant, "_post", fake_post)
    assert assistant.complete_vision("s", "u", b"x", "image/jpeg", json_mode=True) == '{"title": "x"}'
    assert seen == [True, False]

    def always_fail(ep, payload, timeout=None):
        req = httpx.Request("POST", "https://x")
        raise httpx.HTTPStatusError("bad", request=req, response=httpx.Response(403, request=req, text="API key not valid"))

    monkeypatch.setattr(assistant, "_post", always_fail)
    assert assistant.complete_vision("s", "u", b"x", "image/jpeg", json_mode=True) is None
    assert assistant.VISION_LAST_ERROR["status"] == 403 and "not valid" in assistant.VISION_LAST_ERROR["error"]


def test_vision_retries_when_the_model_is_busy(monkeypatch):
    import httpx
    monkeypatch.setattr(settings, "llm_provider", "groq")
    monkeypatch.setattr(settings, "llm_fallback_provider", "gemini")
    monkeypatch.setattr(settings, "llm_fallback_api_key", "gem")
    monkeypatch.setattr(assistant, "_VISION_RETRY_WAITS", [0, 0])
    calls = []

    def busy_then_ok(ep, payload, timeout=None):
        calls.append(ep["model"])
        if len(calls) < 3:
            req = httpx.Request("POST", "https://x")
            raise httpx.HTTPStatusError("busy", request=req, response=httpx.Response(503, request=req, text="high demand"))
        return {"content": '{"title": "ok"}'}

    monkeypatch.setattr(assistant, "_post", busy_then_ok)
    assert assistant.complete_vision("s", "u", b"x", "image/jpeg") == '{"title": "ok"}'
    assert len(calls) == 3

    # still busy after the retries -> the alternate model is tried
    calls.clear()
    monkeypatch.setattr(settings, "llm_vision_alt_models", "gemini-alt-lite")

    def main_busy(ep, payload, timeout=None):
        calls.append(ep["model"])
        if ep["model"] != "gemini-alt-lite":
            req = httpx.Request("POST", "https://x")
            raise httpx.HTTPStatusError("busy", request=req, response=httpx.Response(503, request=req, text="high demand"))
        return {"content": '{"title": "alt"}'}

    monkeypatch.setattr(assistant, "_post", main_busy)
    assert assistant.complete_vision("s", "u", b"x", "image/jpeg") == '{"title": "alt"}'
    assert calls[-1] == "gemini-alt-lite" and calls.count(settings.effective_fallback_model) == 3


def test_poster_reading_gives_up_within_the_time_limit(monkeypatch):
    import time as _time

    import httpx
    monkeypatch.setattr(settings, "llm_provider", "groq")
    monkeypatch.setattr(settings, "llm_fallback_provider", "gemini")
    monkeypatch.setattr(settings, "llm_fallback_api_key", "gem")
    monkeypatch.setattr(settings, "vision_total_timeout_s", 7)
    monkeypatch.setattr(assistant, "_VISION_RETRY_WAITS", [0.5, 0.5])
    seen = []

    def slow(ep, payload, timeout=None):
        seen.append((timeout, "reasoning_effort" in payload))
        _time.sleep(1.5)
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(assistant, "_post", slow)
    t0 = _time.monotonic()
    assert assistant.complete_vision("s", "u", b"x", "image/jpeg", json_mode=True) is None
    assert _time.monotonic() - t0 < 7
    assert assistant.VISION_LAST_ERROR["status"] == 504
    assert seen[0][1] is True and seen[0][0] <= 7          # fast variant first, with a per-call timeout
    monkeypatch.setattr(settings, "posts_enabled", True)
    monkeypatch.setattr(settings, "llm_api_key", "g")
    assert posters.extract(b"x")["error"] == "vision_error"  # "reader is busy", never "bad poster"


def test_board_lists_live_posters_with_filters(env):
    _trust()
    ev = posters.process(OWNER, _png())["post"]
    env["raw"] = _raw(kind="notice", category="notice", start_date="", title="ZZTEST Room near Edison station")
    note = posters.process(OWNER, _png(color=(5, 5, 5)))["post"]
    page = client.get("/board").text
    assert posters.path_for(ev) in page and posters.path_for(note) in page
    assert "Community board" in page and "href='/post'" in page
    only_notices = client.get("/board?kind=notice").text
    assert posters.path_for(note) in only_notices and posters.path_for(ev) not in only_notices
    nj = client.get("/board?state=NJ&city=Edison").text
    assert posters.path_for(ev) in nj
    assert posters.path_for(ev) not in client.get("/board?state=CA").text
    posters.end_now(ev["id"], OWNER)
    assert posters.path_for(ev) not in client.get("/board").text         # expired = off the board


def test_events_explore_and_chat_link_to_poster_pages(env):
    _trust()
    p = posters.process(OWNER, _png())["post"]
    path = posters.path_for(p)
    events = client.get("/events?state=NJ").text
    assert path in events and posters.thumb_src(p) in events and posters.thumb_src(p).endswith('.t.webp')
    from indo_usa_mcp.web import home
    home._CACHE.clear()
    explore = client.get("/explore").text
    assert "New community posters" in explore and path in explore
    chat = client.get("/").text
    assert "New community posters" in chat and path in chat
    assert "href='/board'" in client.get("/explore").text                # menu entry


def test_event_times_show_in_local_time_everywhere(env):
    _trust()
    p = posters.process(OWNER, _png())["post"]          # 7:00 PM in Edison, NJ (stored as UTC)
    assert "07:00 PM" in client.get("/events?state=NJ").text
    from indo_usa_mcp.web import home
    home._CACHE.clear()
    assert "7:00 PM" in client.get("/explore").text
    out = assistant._events_reply("garba events in Edison NJ", {}, None)
    card = [c for c in out["cards"] if c["name"] == p["title"]][0]
    assert any("7:00 PM" in f for f in card["features"])
    assert card["website"].endswith(posters.path_for(p))


def test_upload_attempts_are_logged_with_the_reason(env, monkeypatch):
    db.execute("DELETE FROM post_attempts WHERE email = %s", (OWNER,))
    _trust()
    posters.process(OWNER, _png())                                         # live
    def failing_read(b, mime="image/jpeg"):
        assistant.VISION_LAST_ERROR.update(endpoint="backup", model="gemini-x", status=503, error="high demand")
        return {"error": "vision_error"}

    monkeypatch.setattr(posters, "extract", failing_read)
    posters.process(OWNER, _png(color=(7, 7, 7)))                          # fails
    rows = db.query("SELECT * FROM post_attempts WHERE email = %s ORDER BY id", (OWNER,))
    assert [r["outcome"] for r in rows] == ["live", "vision_error"]
    assert "503" in rows[1]["detail"] and "high demand" in rows[1]["detail"]
    db.execute("DELETE FROM post_attempts WHERE email = %s", (OWNER,))


def test_crash_returns_an_answer_not_a_spinner(env, monkeypatch):
    monkeypatch.setattr(posters, "_process", lambda *a, **k: 1 / 0)
    res = posters.process(OWNER, _png())
    assert res == {"ok": False, "error": "internal_error"}
    db.execute("DELETE FROM post_attempts WHERE email = %s", (OWNER,))


def test_trusted_emails_skip_first_poster_review(env, monkeypatch):
    monkeypatch.setattr(settings, "posts_trusted_emails", f"someone@x.com, {OWNER.upper()}")
    assert posters.process(OWNER, _png())["status"] == "live"


def test_admin_page_shows_health_and_test_button(env, monkeypatch):
    monkeypatch.setattr(posts_web, "require_admin", lambda req: None)
    monkeypatch.setattr("indo_usa_mcp.web.common._nav_badges", lambda: {})
    monkeypatch.setattr(posters, "self_test", lambda: {"status": "failed", "seconds": 1.2,
                        "last_error": {"endpoint": "backup", "model": "gemini-x", "status": 403, "error": "API key not valid"}})
    page = client.get("/admin/posts").text
    assert "Poster reading is ON" in page and "Test poster reading" in page
    client.post("/admin/posts/test")
    page = client.get("/admin/posts").text
    assert "Test read FAILED" in page and "API key not valid" in page and "403" in page


def test_poster_variants_small_thumb_and_whatsapp_safe_share_image():
    from PIL import Image
    import io as _io
    import random
    img = Image.new("RGB", (1600, 2200))
    rnd = random.Random(1)
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(1600 * 2200)])
    thumb, share = posters._variants(img)
    t = Image.open(_io.BytesIO(thumb))
    assert t.width == 480 and t.format == "WEBP"
    assert len(share) <= posters._SHARE_MAX_BYTES                # WhatsApp drops previews over ~300KB
    assert max(Image.open(_io.BytesIO(share)).size) <= 1200
    assert posters.variant_path("posters/ab.webp", "thumb") == "posters/ab.t.webp"
    assert posters.variant_path("posters/ab.webp", "share") == "posters/ab.s.jpg"


def test_kb_text_includes_english_poster_text():
    p = {"title": "Diwali Mela", "kind": "event", "category": "festival", "description": "A fair.",
         "text_orig": "Live DJ - Mehendi - Entry $10", "lang": "en", "state": "NJ"}
    assert "Entry $10" in posters.kb_text(p)


def test_qr_code_fb_invite_and_share_target(env):
    _trust()
    p = posters.process(OWNER, _png(color=(90, 10, 140)))["post"]
    r = client.get(f"/post/{p['id']}/qr.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg") and "<svg" in r.text
    assert "attachment" in client.get(f"/post/{p['id']}/qr.svg?download=1").headers["content-disposition"]
    assert f"/post/{p['id']}/qr.svg" in client.get(posters.path_for(p)).text
    assert "Post your poster free" in posters._fb_caption(p)
    m = client.get("/manifest.webmanifest").json()
    assert m["share_target"]["action"] == "/post/share" and m["background_color"].startswith("#")
    assert "/post/share" in client.get("/sw.js").text


def test_organizer_profile_page(env, monkeypatch):
    _trust()
    monkeypatch.setattr(posts_web, "portal_email", lambda req: OWNER)
    r = client.post("/account/org", data={"org_name": "ZZTEST Hindu Temple of Edison", "org_about": "Weekly pujas.",
                                          "org_website": "zztemple.example.org", "org_city": "edison", "org_state": "nj"},
                    follow_redirects=False)
    assert r.status_code == 303
    org = posters.org_for(OWNER)
    assert org["org_slug"] == "zztest-hindu-temple-of-edison" and org["org_state"] == "NJ"
    assert org["org_website"] == "https://zztemple.example.org"
    p = posters.process(OWNER, _png(color=(5, 120, 90)))["post"]
    page = client.get(posters.path_for(p)).text
    assert "Posted by" in page and "/org/zztest-hindu-temple-of-edison" in page
    o = client.get("/org/zztest-hindu-temple-of-edison")
    assert o.status_code == 200 and p["title"] in o.text and '"@type": "Organization"' in o.text
    assert "/org/zztest-hindu-temple-of-edison" in client.get("/sitemap.xml").text
    assert "Posted by: ZZTEST Hindu Temple" in posters.kb_text(posters.get(p["id"]))
    assert client.get("/org/nope-not-here").status_code == 404
    posters.set_org(OWNER, "")                                   # blank name removes the page
    assert posters.org_for(OWNER) is None


def test_today_feed_and_digest_show_new_posters(env):
    from indo_usa_mcp import today
    _trust()
    p = posters.process(OWNER, _png(color=(33, 66, 99)))["post"]
    feed = today.assemble(city=p.get("city"), state=p.get("state"))
    assert any(x["path"] == posters.path_for(p) for x in feed["posters"])
    txt = today.render_digest_text(feed, "https://example.org")
    assert "New on the community board" in txt and f"https://example.org{posters.path_for(p)}" in txt
    assert "Post your poster free" in txt
    assert client.get("/today").status_code == 200


def test_daily_report_includes_posters():
    from indo_usa_mcp import reporting
    t = reporting.render_text(reporting.compute_daily_report())
    assert "POSTERS:" in t and "uploads 24h" in t


def test_poster_ui_in_telugu_and_hindi(env, monkeypatch):
    from starlette.testclient import TestClient
    from indo_usa_mcp.web import app, posts_i18n, security
    for k, v in posts_i18n.T.items():                          # every string has all three languages
        assert set(v) == {"en", "hi", "te"} and all(v.values()), k
    te = TestClient(app, cookies={"lang": "te"})
    page = te.get("/post").text
    assert "మీ పోస్టర్‌ను ఇక్కడ వేయండి" in page and '"f_publish": "ప్రచురించండి"' in page
    assert "సమాజ బోర్డు" in te.get("/board").text
    security._ATTEMPTS.clear()
    hi = TestClient(app, cookies={"lang": "hi"})
    d = hi.post("/post/upload", files={"poster": ("p.png", _png(), "image/png")}).json()
    assert d["guest"] and "साइन इन" in d["message"] and d["preview"]["kind"] == "कार्यक्रम"
    _trust()
    monkeypatch.setattr(posts_web, "portal_email", lambda req: OWNER)
    live = hi.post("/post/claim").json()
    assert live["status"] == "live" and "लाइव" in live["message"]
    p = posters.get(live["post"]["id"])
    assert "रास्ता" in hi.get(posters.path_for(p)).text or "कैलेंडर" in hi.get(posters.path_for(p)).text
    assert "मेरे पोस्टर" in hi.get("/account/posts").text
    en = client.post("/post/upload", files={"poster": ("x.txt", b"not an image", "text/plain")}).json()
    assert en["message"].startswith("Please choose")                 # English unchanged
    security._ATTEMPTS.clear()
