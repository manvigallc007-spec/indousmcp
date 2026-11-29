"""Connect a business poster to its directory listing, and decide the "next step" we offer the poster's
owner: confirm the match / add the business pre-filled / claim it / complete its profile.

Also: mirror a linked promo poster as an "Offer" on the listing (text only -- never a coupon page),
and the weekly auto-repeat switch for recurring posters (owner-verified listings only).
"""

from __future__ import annotations

import logging
from typing import Any


from . import db, verticals
from .config import settings
from .pipeline import clean

_log = logging.getLogger(__name__)

# poster category -> directory vertical, when no listing matches and we offer "add your business"
_CAT_VERTICAL = {"puja": "temples", "dance": "studios", "workshop": "education", "kids": "education",
                 "music": "community", "festival": "community", "garba": "community", "networking": "community",
                 "sports": "community"}


def _base() -> str:
    return settings.public_web_url.rstrip("/")


def _phone(x: Any) -> str:
    return clean.normalize_phone(x) or ""


def _norm(x: Any) -> str:
    return clean.normalize_name(str(x or ""))


# ============================================================================ matching
def match(p: dict) -> dict | None:
    """Best existing listing for this poster, or None. Strong signals only: same phone, same website
    host, or the listing's name printed on the poster in the same city."""
    city, state = p.get("city"), p.get("state")
    names = [x for x in (p.get("organizer"), p.get("title")) if x]
    if not names or not (city or p.get("phone") or p.get("website")):
        return None
    cands: dict[tuple[str, int], dict] = {}
    for q in names[:2]:
        try:
            res = verticals.search_all(q, city=city, state=state, limit=8)
        except Exception:
            res = {"results": []}
        for r in res.get("results", []):
            if r.get("vertical") and r.get("vertical") != "events":
                cands.setdefault((r["vertical"], r["id"]), r)
    ph = _phone(p.get("phone"))
    if ph:                                           # phone match anywhere in the poster's state
        for v, cfg in verticals.VERTICALS.items():
            if v == "events":
                continue
            try:
                for r in db.query(f"SELECT id, name, city, state, phone, website FROM {cfg['table']} "
                                  f"WHERE deleted_at IS NULL AND is_active AND phone IS NOT NULL "
                                  f"AND regexp_replace(phone, '[^0-9]', '', 'g') LIKE %s LIMIT 3",
                                  (f"%{ph[-10:]}",)):
                    cands.setdefault((v, r["id"]), {**r, "vertical": v})
            except Exception:
                continue
    host = verticals._host(p.get("website"))
    text = _norm(" ".join(str(p.get(k) or "") for k in ("title", "organizer", "text_orig")))
    best, best_why = None, ""
    for (v, _), r in cands.items():
        why = ""
        if ph and _phone(r.get("phone")) and _phone(r.get("phone"))[-10:] == ph[-10:]:
            why = "phone"
        elif host and verticals._host(r.get("website")) == host:
            why = "website"
        else:
            nm = _norm(r.get("name"))
            same_city = city and (r.get("city") or "").lower() == city.lower()
            if same_city and nm and len(nm) >= 5 and (nm == _norm(p.get("organizer")) or f" {nm} " in f" {text} "):
                why = "name"
        if why and (best is None or (why != "name" and best_why == "name")):
            best, best_why = {"vertical": v, "id": r["id"], "name": r.get("name"), "city": r.get("city"),
                              "state": r.get("state")}, why
    if best:
        best["why"] = best_why
    return best


def find_existing(name: str | None, city: str | None, state: str | None, phone: str | None = None,
                  website: str | None = None) -> dict | None:
    """Is this business already listed? Same strong signals as poster matching (phone, website host,
    or the same name in the same city). Used before a new listing is published."""
    if not (name or "").strip():
        return None
    return match({"organizer": name, "title": name, "city": city, "state": state, "phone": phone,
                  "website": website, "text_orig": ""})


def suggest(p: dict) -> dict:
    """Store the match on the poster (once). If the poster's owner already owns it, link straight away."""
    from . import ownership, posters
    if p.get("listing_id") or p.get("link_suggested") or p.get("link_dismissed"):
        return p
    m = match(p)
    if not m:
        return p
    if ownership.owns(p["owner_email"], m["vertical"], m["id"]):
        p = posters._update(p["id"], listing_vertical=m["vertical"], listing_id=m["id"], link_suggested=m)
        sync_offer(p)
        return p
    return posters._update(p["id"], link_suggested=m)


def confirm(post_id: int, email: str) -> dict[str, Any]:
    """'Yes, this is my business' -> link; claim instantly when the email domain matches the website."""
    from . import ownership, posters
    p = posters.get_owned(post_id, email)
    if not p or not p.get("link_suggested"):
        return {"ok": False, "error": "not_found"}
    m = p["link_suggested"]
    v, lid = m["vertical"], int(m["id"])
    p = posters._update(p["id"], listing_vertical=v, listing_id=lid)
    owned = ownership.owns(email, v, lid)
    claimed_now = False
    if not owned:
        res = ownership.claim_by_domain(v, lid, email)
        claimed_now = owned = bool(res.get("ok"))
    if owned:
        sync_offer(p)
    return {"ok": True, "post": p, "owned": owned, "claimed_now": claimed_now,
            "claim_url": None if owned else f"/claim/start/{v}/{lid}"}


def dismiss(post_id: int, email: str) -> dict[str, Any]:
    from . import posters
    p = posters.get_owned(post_id, email)
    if not p:
        return {"ok": False, "error": "not_found"}
    return {"ok": True, "post": posters._update(p["id"], link_dismissed=True)}


def link_new_listing(post_id: int, email: str, v: str, listing_id: int) -> None:
    """After 'add my business' from a poster: link it and mark where the listing came from."""
    from . import posters
    p = posters.get_owned(post_id, email)
    if p:
        p = posters._update(p["id"], listing_vertical=v, listing_id=listing_id)
        sync_offer(p)
    try:
        cols = verticals._table_columns(verticals._table(v))
        if "onboard_source" in cols:
            db.execute(f"UPDATE {verticals._table(v)} SET onboard_source = 'poster' WHERE id = %s", (listing_id,))
    except Exception:
        pass


def prefill(p: dict) -> dict[str, Any]:
    """Add-business form values from what was read off the poster."""
    from . import assistant, submissions
    v = _CAT_VERTICAL.get(p.get("category") or "")
    if not v:
        v = assistant._guess_vertical(" ".join(str(p.get(k) or "") for k in ("title", "description", "organizer")))
    if v not in submissions.SUBMITTABLE:
        v = "services"
    name = p.get("organizer") or p.get("title") or ""
    return {"vertical": v, "name": name[:120], "phone": p.get("phone") or "", "website": p.get("website") or "",
            "email": "", "address_full": p.get("address") or "", "city": p.get("city") or "",
            "state": p.get("state") or "", "description": (p.get("description") or "")[:400]}


# ============================================================================ next steps
def next_steps(p: dict, email: str | None) -> dict | None:
    """What to offer the poster's owner now (UI renders it in the viewer's language)."""
    from . import business_profile, ownership
    if not p or not email or p.get("status") not in ("live", "pending", "needs_info"):
        return None
    if p.get("listing_id") and p.get("listing_vertical"):
        v, lid = p["listing_vertical"], int(p["listing_id"])
        r = business_profile.get(v, lid)
        if not r:
            return None
        if ownership.owns(email, v, lid):
            s = business_profile.score(r)
            return {"state": "owned", "vertical": v, "id": lid, "name": r["name"], "pct": s["pct"],
                    "next_key": s["next_key"], "next_step": s["next_step"],
                    "wizard_url": f"/account/business/{v}/{lid}/complete"
                                  + (f"?step={business_profile.step_number(s['next_step'])}"
                                     if s["next_step"] in business_profile.STEPS else ""),
                    "listing_url": f"/listing/{v}/{lid}", "repeat": bool(p.get("auto_repeat")),
                    "can_repeat": True, "post_id": p["id"]}
        return {"state": "claim", "vertical": v, "id": lid, "name": r["name"],
                "claim_url": f"/claim/start/{v}/{lid}", "post_id": p["id"]}
    m = p.get("link_suggested")
    if m and not p.get("link_dismissed"):
        return {"state": "match", "name": m.get("name"), "city": m.get("city"), "state_code": m.get("state"),
                "post_id": p["id"]}
    if p.get("kind") in ("promo", "class") or p.get("organizer"):
        return {"state": "add", "add_url": f"/add-business/from-poster/{p['id']}", "post_id": p["id"],
                "name": p.get("organizer") or p.get("title")}
    return None


def email_line(p: dict) -> str:
    """One plain-English line for the live / reminder emails and WhatsApp/inbox replies."""
    ns = next_steps(p, p.get("owner_email"))
    if not ns:
        return ""
    b = _base()
    if ns["state"] == "owned" and ns["pct"] < 100:
        return (f"Your listing {ns['name']} is {ns['pct']}% complete — finish it (hours, photos, menu) and "
                f"get a free week of Featured placement: {b}{ns['wizard_url']}")
    if ns["state"] == "claim":
        return f"Is {ns['name']} your business? Claim the listing (free) to manage it: {b}{ns['claim_url']}"
    if ns["state"] == "match":
        return f"Is {ns['name']} your business? Link this poster to your listing: {b}/account/posts"
    if ns["state"] == "add":
        return f"Add your business to the directory free (we pre-filled it from your poster): {b}{ns['add_url']}"
    return ""


# ============================================================================ offer mirror + auto-repeat
def sync_offer(p: dict) -> None:
    """A live, linked promo poster shows as an Offer on the listing; it follows the poster's lifetime."""
    from . import owner_content, ownership, posters
    try:
        oid = p.get("offer_post_id")
        live = (p.get("status") == "live" and p.get("kind") == "promo" and p.get("listing_id")
                and ownership.owns(p["owner_email"], p["listing_vertical"], int(p["listing_id"])))
        if not live:
            if oid:
                db.execute("UPDATE owner_posts SET status = 'removed' WHERE id = %s", (oid,))
                posters._update(p["id"], offer_post_id=None)
            return
        title = (p.get("title") or "Offer")[:120]
        x = posters.extras(p)
        body = " · ".join(t for t in (x.get("price"), (p.get("description") or "")[:400]) if t)[:600]
        exp = p.get("expires_at").isoformat() if p.get("expires_at") else None
        if oid and db.query_one("SELECT 1 AS x FROM owner_posts WHERE id = %s AND status = 'active'", (oid,)):
            db.execute("UPDATE owner_posts SET title = %s, body = %s, expires_at = %s WHERE id = %s",
                       (title, body or None, exp, oid))
            return
        res = owner_content.create_post(p["listing_vertical"], int(p["listing_id"]), p["owner_email"],
                                        kind="offer", title=title if len(title) >= 3 else "Special offer",
                                        body=body, expires_at=exp)
        if res.get("ok"):
            posters._update(p["id"], offer_post_id=res["id"])
    except Exception:
        _log.warning("offer sync failed for poster %s", p.get("id"), exc_info=True)


def set_repeat(post_id: int, email: str, on: bool) -> dict[str, Any]:
    from . import ownership, posters
    p = posters.get_owned(post_id, email)
    if not p:
        return {"ok": False, "error": "not_found"}
    if on and not (p.get("listing_id") and ownership.owns(email, p["listing_vertical"], int(p["listing_id"]))):
        return {"ok": False, "error": "needs_owned_listing"}
    return {"ok": True, "post": posters._update(p["id"], auto_repeat=bool(on))}


def should_repeat(p: dict) -> bool:
    from . import ownership, posters
    if not p.get("auto_repeat") or not p.get("listing_id"):
        return False
    end = posters.event_end(p)
    if end and end <= posters._now():
        return False
    try:
        return ownership.owns(p["owner_email"], p["listing_vertical"], int(p["listing_id"]))
    except Exception:
        return False


def listing_posters(v: str, listing_id: int, limit: int = 6) -> list[dict]:
    return db.query("SELECT * FROM posts WHERE listing_vertical = %s AND listing_id = %s AND status = 'live' "
                    "AND expires_at > now() ORDER BY went_live_at DESC LIMIT %s", (v, listing_id, limit))

