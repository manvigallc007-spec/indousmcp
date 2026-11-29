"""A business listing's profile: completeness score + next step, the wizard's per-step save (owners
write live, everyone else files a suggestion), AI pre-fill from a photo (menu / price list / card /
hours sign), and the one-time rewards for reaching 100%.

Rewards (once, recorded in profile_completed_at): a "Complete profile" badge, a small ranking boost
(ranking.W_COMPLETE), a free 7-day Featured placement, higher poster limits, and a "welcome" post on
our Facebook page (shares the posters' daily Facebook cap).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from . import db, verticals
from .config import settings

_log = logging.getLogger(__name__)

STEPS = ("hours", "photos", "menu", "extras", "contact")      # wizard steps 1..5
PAYMENTS = ("cash", "card", "zelle", "venmo", "paypal", "upi")
LANGS = ("English", "Hindi", "Telugu", "Tamil", "Gujarati", "Punjabi", "Kannada", "Malayalam",
         "Marathi", "Bengali", "Urdu")
DAYS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
REWARD_FEATURED_DAYS = 7
REWARD_LIMITS = (10, 20)            # posters per day, live at once

# (key, weight, wizard step or None = basic details form, label key for the nudge)
_PARTS = (
    ("phone", 10, None), ("address", 10, None), ("web_or_email", 8, None), ("description", 10, None),
    ("hours", 14, "hours"), ("photos", 14, "photos"), ("menu", 10, "menu"),
    ("languages", 8, "extras"), ("payments", 8, "extras"), ("contact", 8, "contact"),
)


def _table(v: str) -> str:
    return verticals._table(v)


def _cols(v: str) -> set[str]:
    return verticals._table_columns(_table(v))


def get(v: str, listing_id: int) -> dict | None:
    if v not in verticals.VERTICALS:
        return None
    r = db.query_one(f"SELECT * FROM {_table(v)} WHERE id = %s AND deleted_at IS NULL", (listing_id,))
    if not r:
        return None
    try:
        r["photo_count"] = db.query_one(
            "SELECT count(*) AS n FROM listing_photos WHERE vertical = %s AND listing_id = %s "
            "AND status IN ('published','pending')", (v, listing_id))["n"]
    except Exception:
        r["photo_count"] = 0
    r["vertical"] = v
    return r


def _have(r: dict, key: str) -> bool:
    if key == "phone":
        return bool(r.get("phone"))
    if key == "address":
        return bool(r.get("address_full"))
    if key == "web_or_email":
        return bool(r.get("website") or r.get("email"))
    if key == "description":
        return len((r.get("description") or "").strip()) >= 20
    if key == "hours":
        hj = r.get("hours_json")
        return isinstance(hj, dict) and bool(hj.get("raw") or hj.get("structured"))
    if key == "photos":
        return (r.get("photo_count") or 0) >= 3 or ((r.get("photo_count") or 0) >= 1 and bool(r.get("photo_url")))
    if key == "menu":
        return bool(r.get("menu_items") or r.get("menu_url"))
    if key == "languages":
        return bool(r.get("languages"))
    if key == "payments":
        return bool(r.get("payment_methods")) or r.get("delivery") is not None or r.get("catering") is not None
    if key == "contact":
        s = r.get("socials")
        return bool(r.get("whatsapp") or (isinstance(s, dict) and any(s.values())))
    return False


def score(r: dict) -> dict[str, Any]:
    """{"pct", "missing": [keys], "next_step": wizard step or 'basics' or None, "next_key"}."""
    total = sum(w for _, w, _ in _PARTS)
    got, missing = 0, []
    for key, w, _ in _PARTS:
        if _have(r, key):
            got += w
        else:
            missing.append(key)
    pct = round(100 * got / total)
    nxt = None
    # most valuable missing first (hours, photos, menu before the extras)
    for key in ("hours", "photos", "menu", "phone", "address", "description", "web_or_email",
                "languages", "payments", "contact"):
        if key in missing:
            nxt = key
            break
    step = next((s for k, _, s in _PARTS if k == nxt), None) if nxt else None
    return {"pct": pct, "missing": missing, "next_key": nxt, "next_step": step or ("basics" if nxt else None)}


def step_number(step: str | None) -> int:
    return STEPS.index(step) + 1 if step in STEPS else 1


def recompute(v: str, listing_id: int) -> dict[str, Any]:
    r = get(v, listing_id)
    if not r:
        return {"pct": 0}
    s = score(r)
    if "profile_score" in _cols(v):
        db.execute(f"UPDATE {_table(v)} SET profile_score = %s WHERE id = %s", (s["pct"], listing_id))
    s["listing"] = r
    return s


# ============================================================================ saving a step
def hours_raw(days: dict[str, Any]) -> str:
    """{'Mo': ['09:00','21:00'] | None (closed)} -> OSM 'Mo 09:00-21:00; Tu off; ...'."""
    parts = []
    for d in DAYS:
        span = days.get(d)
        if span and span[0] and span[1] and re.fullmatch(r"\d{1,2}:\d{2}", span[0]) and re.fullmatch(r"\d{1,2}:\d{2}", span[1]):
            parts.append(f"{d} {span[0]}-{span[1]}")
        else:
            parts.append(f"{d} off")
    return "; ".join(parts)


def _clean_fields(v: str, step: str, f: dict[str, Any]) -> dict[str, Any]:
    """Form input for one step -> {column: value}, validated, only columns the table has."""
    from . import hours as hours_mod
    cols, out = _cols(v), {}
    if step == "hours":
        days = {}
        for d in DAYS:
            if f.get(f"{d}_closed"):
                days[d] = None
            else:
                days[d] = [str(f.get(f"{d}_open") or "").strip()[:5], str(f.get(f"{d}_close") or "").strip()[:5]]
        raw = hours_raw(days)
        if any(not p.endswith(" off") for p in raw.split("; ")):
            out["hours_json"] = hours_mod.with_hours({"raw": raw})
    elif step == "menu":
        items = []
        for i in range(40):
            name = str(f.get(f"item_{i}_name") or "").strip()[:80]
            if not name:
                continue
            items.append({"name": name, "price": str(f.get(f"item_{i}_price") or "").strip()[:20],
                          "note": str(f.get(f"item_{i}_note") or "").strip()[:120]})
        out["menu_items"] = items or None
        url = str(f.get("menu_url") or "").strip()[:300]
        if url and not re.match(r"^https?://", url, re.I):
            url = "https://" + url if "." in url else ""
        if url or "menu_url" in f:
            out["menu_url"] = url or None
    elif step == "extras":
        langs = [x for x in (f.get("languages") or []) if x in LANGS]
        out["languages"] = langs or None
        pays = [x for x in (f.get("payment_methods") or []) if x in PAYMENTS]
        out["payment_methods"] = pays or None
        for k in ("delivery", "catering"):
            val = f.get(k)
            out[k] = True if val in ("yes", True) else False if val in ("no", False) else None
    elif step == "contact":
        soc = {}
        for k in ("instagram", "facebook", "youtube"):
            u = str(f.get(k) or "").strip()[:200]
            if u:
                if not re.match(r"^https?://", u, re.I):
                    u = f"https://{k}.com/{u.lstrip('@/')}" if "." not in u else "https://" + u
                soc[k] = u
        out["socials"] = soc or None
        wa = re.sub(r"[^\d+]", "", str(f.get("whatsapp") or ""))[:16]
        out["whatsapp"] = wa or None
    return {k: v_ for k, v_ in out.items() if k in cols}


def save(v: str, listing_id: int, email: str, step: str, fields: dict[str, Any],
         *, ip: str | None = None) -> dict[str, Any]:
    """Owners' changes go live; anyone else's become a suggestion in the admin inbox (Q17)."""
    from . import ownership
    from psycopg.types.json import Jsonb
    r = get(v, listing_id)
    if not r or step not in STEPS or step == "photos":
        return {"ok": False, "error": "not_found"}
    data = _clean_fields(v, step, fields)
    if not ownership.owns(email or "", v, listing_id):
        from . import inbox
        inbox.create_message(email or "visitor", email or "", f"Suggested {step} for {r['name']} ({v} #{listing_id})",
                             json.dumps(data, default=str, ensure_ascii=False)[:4000], ip)
        return {"ok": True, "suggested": True}
    if data:
        sets = ", ".join(f"{k} = %s" for k in data)
        vals = [Jsonb(x) if isinstance(x, (dict, list)) and k in ("hours_json", "menu_items", "socials") else x
                for k, x in data.items()]
        db.execute(f"UPDATE {_table(v)} SET {sets}, updated_at = now() WHERE id = %s", vals + [listing_id])
    s = recompute(v, listing_id)
    rewards = check_rewards(v, listing_id, email) if s["pct"] >= 100 else None
    return {"ok": True, "pct": s["pct"], "next_step": s.get("next_step"), "rewarded": bool(rewards)}


# ============================================================================ rewards
def check_rewards(v: str, listing_id: int, owner_email: str) -> dict | None:
    """Grant the 100% rewards exactly once."""
    from . import posters
    if "profile_completed_at" not in _cols(v):
        return None
    row = db.query_one(f"UPDATE {_table(v)} SET profile_completed_at = now() WHERE id = %s "
                       f"AND profile_completed_at IS NULL RETURNING id, is_featured, featured_until", (listing_id,))
    if not row:
        return None                                            # already rewarded
    out = {"badge": True}
    try:
        if not row.get("is_featured"):
            verticals.set_featured(v, listing_id, days=REWARD_FEATURED_DAYS)
            out["featured_days"] = REWARD_FEATURED_DAYS
    except Exception:
        _log.warning("reward featured failed", exc_info=True)
    try:
        cur = db.query_one("SELECT post_daily_limit, post_live_limit FROM user_profiles WHERE email = %s",
                           (owner_email.lower(),)) or {}
        posters.admin_set_limits(owner_email, max(cur.get("post_daily_limit") or 0, REWARD_LIMITS[0]),
                                 max(cur.get("post_live_limit") or 0, REWARD_LIMITS[1]))
        out["limits"] = REWARD_LIMITS
    except Exception:
        _log.warning("reward limits failed", exc_info=True)
    if settings.posts_fb_autopost and "fb_welcome_state" in _cols(v):
        db.execute(f"UPDATE {_table(v)} SET fb_welcome_state = 'queued' WHERE id = %s", (listing_id,))
        out["facebook"] = True
    return out


def is_complete(r: dict) -> bool:
    return bool(r.get("profile_completed_at"))


# ============================================================================ AI pre-fill
_FILL_PROMPTS = {
    "hours": ("You read a photo of a shop's opening-hours sign or card. Return STRICT JSON only: "
              '{"Mo": ["HH:MM","HH:MM"] or null, "Tu": ..., "We": ..., "Th": ..., "Fr": ..., "Sa": ..., "Su": ...} '
              "using 24-hour times; null = closed or not shown. Use ONLY what is printed."),
    "menu": ("You read a photo of a menu or price list for an Indian business in the USA. Return STRICT JSON "
             'only: {"items": [{"name": "...", "price": "$12.99", "note": "short description or empty"}]} '
             "with at most 40 items, prices exactly as printed. Use ONLY what is printed."),
    "contact": ("You read a photo of a business card or flyer. Return STRICT JSON only: "
                '{"phone": "", "whatsapp": "", "website": "", "email": "", "instagram": "", "facebook": "", '
                '"youtube": "", "address": ""} using ONLY what is printed; empty string when not shown.'),
}


def ai_fill(step: str, data: bytes) -> dict[str, Any]:
    """Photo -> suggested field values for one wizard step (never saved here). {"ok", "fields"|"error"}."""
    from . import assistant, posters
    if step not in _FILL_PROMPTS:
        return {"ok": False, "error": "unsupported_step"}
    if not posters.reading_enabled():
        return {"ok": False, "error": "vision_unavailable"}
    try:
        img = posters.normalize_image(data)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    raw = assistant.complete_vision(_FILL_PROMPTS[step], "Read this photo and return the JSON.",
                                    img["jpeg"], "image/jpeg", json_mode=True)
    parsed = posters.parse_json_reply(raw)
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "extraction_failed"}
    if step == "hours":
        days = {}
        for d in DAYS:
            span = parsed.get(d)
            if isinstance(span, list) and len(span) == 2 and all(isinstance(x, str) for x in span):
                days[d] = [span[0][:5], span[1][:5]]
            else:
                days[d] = None
        return {"ok": True, "fields": {"days": days}}
    if step == "menu":
        items = [{"name": str(i.get("name") or "")[:80], "price": str(i.get("price") or "")[:20],
                  "note": str(i.get("note") or "")[:120]}
                 for i in (parsed.get("items") or []) if isinstance(i, dict) and i.get("name")][:40]
        return {"ok": True, "fields": {"items": items}}
    return {"ok": True, "fields": {k: str(parsed.get(k) or "")[:200] for k in
                                   ("phone", "whatsapp", "website", "email", "instagram", "facebook", "youtube", "address")}}


# ============================================================================ Facebook welcome
def run_fb_welcome(room: int) -> dict[str, int]:
    """Post queued 'welcome' posts for newly completed profiles (called from posters.run_fb_queue with
    whatever is left of the daily Facebook cap)."""
    from . import social
    out = {"posted": 0, "failed": 0}
    if room <= 0 or not social.facebook_configured():
        return out
    base = settings.public_web_url.rstrip("/")
    for v in verticals.VERTICALS:
        if room <= 0 or "fb_welcome_state" not in _cols(v):
            continue
        for r in db.query(f"SELECT id, name, city, state, photo_url, description FROM {_table(v)} "
                          f"WHERE fb_welcome_state = 'queued' AND deleted_at IS NULL LIMIT %s", (room,)):
            try:
                _fb_welcome(v, r, base)
                db.execute(f"UPDATE {_table(v)} SET fb_welcome_state = 'posted' WHERE id = %s", (r["id"],))
                out["posted"] += 1
            except Exception as exc:
                _log.warning("facebook welcome failed for %s %s: %s", v, r["id"], exc)
                db.execute(f"UPDATE {_table(v)} SET fb_welcome_state = 'failed' WHERE id = %s", (r["id"],))
                out["failed"] += 1
            room -= 1
    return out


def _fb_welcome(v: str, r: dict, base: str) -> None:
    import httpx
    ver = (settings.facebook_graph_version or "v21.0").strip()
    where = ", ".join(x for x in (r.get("city"), r.get("state")) if x)
    label = verticals.VERTICALS[v]["label"]
    caption = (f"🙏 Welcome to {settings.platform_name}: {r['name']}" + (f" — {where}" if where else "")
               + f"\n{label}. " + ((r.get('description') or '')[:240])
               + f"\nSee their hours, photos and reviews: {base}/listing/{v}/{r['id']}\n#IndianAmerican #Desi")
    token = settings.facebook_page_token.strip()
    page = settings.facebook_page_id.strip()
    if r.get("photo_url"):
        resp = httpx.post(f"https://graph.facebook.com/{ver}/{page}/photos",
                          data={"caption": caption, "url": r["photo_url"], "access_token": token}, timeout=25.0)
    else:
        resp = httpx.post(f"https://graph.facebook.com/{ver}/{page}/feed",
                          data={"message": caption, "link": f"{base}/listing/{v}/{r['id']}", "access_token": token},
                          timeout=25.0)
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}")
