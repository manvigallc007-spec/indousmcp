"""Automated social posts: 4 a day to the Namaste America Facebook Page (more platforms later).

Slots (SOCIAL_POST_TIMES, in SOCIAL_TIMEZONE — default Central):
  morning   08:00  Today in Indian America: festival countdown, tithi, a daily "did you know"
  deal      12:00  Deal of the day: a DealsBanana coupon -> its dealsbanana.com claim page
  spotlight 16:00  newest article -> else a newly added business -> else a top-rated listing
  evening   19:30  events this week -> else Indian movies in theaters -> else a community question

Every caption is templated from database facts (no LLM), so nothing is ever invented; a slot with
nothing real to say is skipped, never padded. Posts are link posts: Facebook pulls the preview image
from the link's og:image. The `social_poster` agent calls run_due() every 10 minutes; a slot posts
once, within a 2-hour grace window after its time (a worker restart late in the day won't dump every
slot at once — missed slots are recorded as skipped).

Without FACEBOOK_PAGE_ID/FACEBOOK_PAGE_TOKEN everything still runs and records DRAFTS (visible at
/admin/social). SOCIAL_POSTING_ENABLED=false stops all posting. Never raises into the agent.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Callable
from zoneinfo import ZoneInfo

import httpx

from . import db
from .config import settings

PLATFORM = "facebook"
SLOTS = ("morning", "deal", "spotlight", "evening")
SLOT_LABELS = {"morning": "Morning briefing", "deal": "Deal of the day", "spotlight": "Spotlight",
               "evening": "Evening"}
_DEFAULT_TIMES = {"morning": "08:00", "deal": "12:00", "spotlight": "16:00", "evening": "19:30"}
GRACE = _dt.timedelta(hours=2)
REPEAT_DAYS = 14
_BASE_TAGS = "#IndianAmerican #Desi"


# ------------------------------------------------------------------------------------ schedule
def tz() -> ZoneInfo:
    try:
        return ZoneInfo((settings.social_timezone or "America/Chicago").strip())
    except Exception:
        return ZoneInfo("America/Chicago")


def slot_times() -> dict[str, _dt.time]:
    """{'morning': time(8,0), ...} from SOCIAL_POST_TIMES ('morning=08:00,deal=12:00,...'); any slot
    left out or malformed keeps its default. Ordered by SLOTS."""
    raw = dict(_DEFAULT_TIMES)
    for part in (settings.social_post_times or "").split(","):
        k, _, v = part.strip().partition("=")
        if k.strip() in raw and re.fullmatch(r"\d{1,2}:\d{2}", v.strip()):
            raw[k.strip()] = v.strip()
    out = {}
    for s in SLOTS:
        h, m = (int(x) for x in raw[s].split(":"))
        out[s] = _dt.time(min(h, 23), min(m, 59))
    return out


def local_now(now: _dt.datetime | None = None) -> _dt.datetime:
    now = now or _dt.datetime.now(_dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_dt.timezone.utc)
    return now.astimezone(tz())


def _base() -> str:
    return settings.public_web_url.rstrip("/")


def _tag(s: str | None) -> str:
    """'Flower Mound' -> '#FlowerMoundDesi'."""
    w = re.sub(r"[^A-Za-z0-9]", "", s or "")
    return f"#{w}Desi" if w else ""


def _tags(*extra: str) -> str:
    return " ".join(x for x in (_BASE_TAGS, *extra) if x)


def _recently_used(ref_key: str, platform: str, days: int = REPEAT_DAYS) -> bool:
    try:
        return bool(db.query_one(
            "SELECT 1 FROM social_posts WHERE platform = %s AND ref_key = %s "
            "AND status IN ('posted', 'draft', 'pending') AND created_at > now() - make_interval(days => %s)",
            (platform, ref_key, days)))
    except Exception:
        return False


# ------------------------------------------------------------------------------------ composers
def _morning(d: _dt.date, platform: str) -> dict | None:
    from . import today
    feed = today.assemble(today=d)
    lines = []
    f = feed.get("festival")
    tags = []
    if f:
        lines.append(f"{f.get('emoji') or '🪔'} {f['name']} is {f['when']}"
                     + (f" — {f['greeting']}" if f.get("greeting") and f["days_until"] <= 3 else ""))
        tags.append("#" + re.sub(r"[^A-Za-z0-9]", "", f["name"]))
    if feed.get("tithi"):
        t = feed["tithi"]
        lines.append(f"🌙 Tithi today: {t}" + ("" if "approx" in t.lower() else " (approx.)"))
    n = feed.get("nugget")
    if n and n.get("title"):
        lines.append(f"📖 Did you know? {n['title']}" + (f": {n['snippet']}" if n.get("snippet") else ""))
    if not f and not n:
        return None
    head = f"☀️ Good morning, Indian America! Here's your {d.strftime('%A, %B')} {d.day}:"
    msg = "\n\n".join([head, *lines, "Your full daily briefing 👇", _tags("#TodayInIndianAmerica", *tags)])
    return {"ref_key": f"morning:{d.isoformat()}", "message": msg, "link": f"{_base()}/today"}


def _deal(d: _dt.date, platform: str) -> dict | None:
    from . import deals, owner_content
    rows = deals.live(limit=200)
    rows.sort(key=lambda o: (not o.get("is_free"), o.get("expires_at") or "9999"))
    for o in rows:
        ref = f"deal:{o['external_id']}"
        if _recently_used(ref, platform):
            continue
        place = ", ".join(x for x in (o.get("city"), o.get("state")) if x)
        facts = [deals.price_label(o)]
        if o.get("original_value_usd"):
            facts.append(f"${o['original_value_usd']:g} value")
        if o.get("expires_at"):
            facts.append(deals.ends_label(o, d))
        if o.get("remaining"):
            facts.append(f"{int(o['remaining'])} left")
        msg = "\n\n".join([
            f"🎟 Deal of the day: {o['title']}",
            "📍 " + " · ".join(x for x in (o.get("name"), place) if x),
            " · ".join(facts),
            "Claim it on DealsBanana, then show the QR at the restaurant 👇",
            _tags("#IndianFood", "#Deals", _tag(o.get("city")))])
        return {"ref_key": ref, "message": msg,
                "link": deals.outbound_url(o["source_claim_url"], campaign="facebook")}
    for o in owner_content.live_offers(limit=50, include_partner=False):    # owner-posted fallback
        ref = f"offer:{o['vertical']}:{o['listing_id']}:{o['title'][:40]}"
        if _recently_used(ref, platform):
            continue
        place = ", ".join(x for x in (o.get("city"), o.get("state")) if x)
        msg = "\n\n".join([f"🏷️ Offer of the day: {o['title']}" + (f" — {o['body']}" if o.get("body") else ""),
                           "📍 " + " · ".join(x for x in (o.get("name"), place) if x),
                           _tags("#Deals", _tag(o.get("city")))])
        return {"ref_key": ref, "message": msg, "link": _base() + o["url"]}
    return None


def _first_sentence(s: str | None, cap: int = 220) -> str:
    s = (s or "").strip()
    m = re.match(r"(.+?[.!?])(\s|$)", s)
    s = m.group(1) if m else s
    return s if len(s) <= cap else s[: cap - 1].rsplit(" ", 1)[0] + "…"


def _spotlight(d: _dt.date, platform: str) -> dict | None:
    from . import articles, reviews, verticals
    for a in articles.latest(limit=10):
        ref = f"article:{a['slug']}"
        if not _recently_used(ref, platform, days=365):
            msg = "\n\n".join([f"📰 {a['title']}", *([a["dek"]] if a.get("dek") else []),
                               "Read more 👇", _tags("#IndianAmericanNews")])
            return {"ref_key": ref, "message": msg, "link": f"{_base()}/article/{a['slug']}"}

    def _listing_post(v: str, r: dict, head: str) -> dict:
        label = (verticals.VERTICALS.get(v) or {}).get("label", v).lower()
        place = ", ".join(x for x in (r.get("city"), r.get("state")) if x)
        lines = [f"{head} {r['name']} — {label} in {place}" if place else f"{head} {r['name']} — {label}"]
        if r.get("description"):
            lines.append(_first_sentence(r["description"]))
        if r.get("community_rating"):
            lines.append(f"⭐ {float(r['community_rating']):.1f} from {int(r['community_rating_count'])} "
                         "community reviews")
        lines += ["See details 👇", _tags(_tag(r.get("city")))]
        return {"ref_key": f"listing:{v}:{r['id']}", "message": "\n\n".join(lines),
                "link": f"{_base()}/listing/{v}/{r['id']}"}

    new: list[tuple[str, dict]] = []
    for v in verticals.VERTICALS:
        if v == "events":
            continue
        try:
            for r in db.query(
                    f"SELECT id, name, city, state, description, created_at FROM {verticals._table(v)} "
                    f"WHERE deleted_at IS NULL AND is_active AND city IS NOT NULL "
                    f"AND created_at > now() - interval '14 days' ORDER BY created_at DESC LIMIT 5"):
                new.append((v, r))
        except Exception:
            continue
    new.sort(key=lambda x: x[1]["created_at"], reverse=True)
    for v, r in new:
        if not _recently_used(f"listing:{v}:{r['id']}", platform, days=365):
            return _listing_post(v, r, "✨ New on Namaste America:")

    top: list[tuple[str, dict]] = []
    for v in reviews.REVIEWABLE:
        try:
            for r in db.query(
                    f"SELECT id, name, city, state, description, community_rating, community_rating_count "
                    f"FROM {verticals._table(v)} WHERE deleted_at IS NULL AND is_active "
                    f"AND community_rating_count >= 2 ORDER BY community_rating DESC, "
                    f"community_rating_count DESC LIMIT 5"):
                top.append((v, r))
        except Exception:
            continue
    top.sort(key=lambda x: (float(x[1]["community_rating"] or 0), x[1]["community_rating_count"]), reverse=True)
    for v, r in top:
        if not _recently_used(f"listing:{v}:{r['id']}", platform, days=60):
            return _listing_post(v, r, "⭐ Community favourite:")
    return None


def _evening(d: _dt.date, platform: str) -> dict | None:
    from . import movies, qa
    from .events import queries as eq
    week_end = d + _dt.timedelta(days=7)
    try:
        evs = [e for e in eq.get_indian_events(limit=10).get("results", [])
               if hasattr(e.get("start_at"), "date") and e["start_at"].date() <= week_end]
    except Exception:
        evs = []
    if evs:
        ref = "events:" + ",".join(str(e.get("id")) for e in evs[:3])
        if not _recently_used(ref, platform, days=3):
            items = []
            for e in evs[:3]:
                when = e["start_at"]
                where = ", ".join(x for x in (e.get("venue_name"), e.get("city")) if x)
                items.append(f"• {e.get('name')} — {when.strftime('%a %b')} {when.day}"
                             + (f" · {where}" if where else ""))
            msg = "\n\n".join(["📅 Coming up this week in Indian America:", "\n".join(items),
                               "All events 👇", _tags("#IndianEvents")])
            return {"ref_key": ref, "message": msg, "link": f"{_base()}/events"}
    mv = movies.list_in_theaters(limit=5)
    if mv:
        ref = "movies:" + ",".join(str(m["tmdb_id"]) for m in mv[:4])
        if not _recently_used(ref, platform, days=7):
            items = "\n".join(f"• {m['title']}" + (f" ({m['language']})" if m.get("language") else "")
                              for m in mv[:4])
            msg = "\n\n".join(["🎬 Indian movies in US theaters now:", items,
                               "Find showtimes near you 👇", _tags("#Bollywood", "#Tollywood")])
            return {"ref_key": ref, "message": msg, "link": f"{_base()}/movies"}
    try:
        qs = qa.trending(limit=5) if qa.enabled() else []
    except Exception:
        qs = []
    for q in qs:
        ref = f"q:{q['slug']}"
        if not _recently_used(ref, platform, days=60):
            n = int(q.get("answer_count") or 0)
            msg = "\n\n".join([f"💬 The community is asking: {q['title']}",
                               f"{n} answer{'s' if n != 1 else ''} so far. Know the answer? Help out 👇",
                               _tags("#AskTheCommunity")])
            return {"ref_key": ref, "message": msg, "link": f"{_base()}/q/{q['slug']}"}
    return None


COMPOSERS: dict[str, Callable[[_dt.date, str], dict | None]] = {
    "morning": _morning, "deal": _deal, "spotlight": _spotlight, "evening": _evening}


def compose(slot: str, d: _dt.date, platform: str = PLATFORM) -> dict | None:
    try:
        post = COMPOSERS[slot](d, platform)
    except Exception:
        return None
    if post:
        post["slot"] = slot
    return post


def preview(now: _dt.datetime | None = None, platform: str = PLATFORM) -> dict[str, dict | None]:
    """Today's composed post per slot. Writes nothing."""
    d = local_now(now).date()
    return {s: compose(s, d, platform) for s in SLOTS}


# ------------------------------------------------------------------------------------ publishers
def facebook_configured() -> bool:
    return bool((settings.facebook_page_id or "").strip() and (settings.facebook_page_token or "").strip())


def _post_facebook(message: str, link: str | None) -> str:
    """Publish a link post to the Page; returns the post id. Raises on failure (caller records it)."""
    ver = (settings.facebook_graph_version or "v21.0").strip()
    data = {"message": message, "access_token": settings.facebook_page_token.strip()}
    if link:
        data["link"] = link
    r = httpx.post(f"https://graph.facebook.com/{ver}/{settings.facebook_page_id.strip()}/feed",
                   data=data, timeout=20.0)
    body = r.json() if r.headers.get("content-type", "").startswith(("application/json", "text/javascript")) else {}
    if r.status_code != 200 or not body.get("id"):
        err = (body.get("error") or {}).get("message") or f"HTTP {r.status_code}"
        raise RuntimeError(err)
    return str(body["id"])


# platform -> (is_configured, publish(message, link) -> post id)
PUBLISHERS: dict[str, tuple[Callable[[], bool], Callable[[str, str | None], str]]] = {
    "facebook": (facebook_configured, _post_facebook),
}


def post_url(platform: str, external_id: str | None) -> str | None:
    if platform == "facebook" and external_id:
        return f"https://www.facebook.com/{external_id}"
    return None


# ------------------------------------------------------------------------------------ running
def _claim(platform: str, slot: str, d: _dt.date) -> int | None:
    """Reserve (platform, slot, day). None when it's already taken — the double-post guard."""
    row = db.query_one(
        "INSERT INTO social_posts (platform, slot, post_date, status) VALUES (%s,%s,%s,'pending') "
        "ON CONFLICT (platform, slot, post_date) DO NOTHING RETURNING id", (platform, slot, d))
    return row["id"] if row else None


def _finish(row_id: int, **fields) -> None:
    sets = ", ".join(f"{k} = %s" for k in fields)
    db.execute(f"UPDATE social_posts SET {sets} WHERE id = %s", [*fields.values(), row_id])


def publish_slot(slot: str, d: _dt.date, platform: str = PLATFORM) -> dict[str, Any]:
    """Compose and publish one slot for day `d` (once). Returns {slot, status, ...}."""
    row_id = _claim(platform, slot, d)
    if row_id is None:
        return {"slot": slot, "status": "already_done"}
    post = compose(slot, d, platform)
    if not post:
        _finish(row_id, status="skipped", error="nothing to post")
        return {"slot": slot, "status": "skipped"}
    _finish(row_id, ref_key=post["ref_key"], message=post["message"], link=post.get("link"))
    configured, publish = PUBLISHERS.get(platform, (lambda: False, None))
    if not configured():
        _finish(row_id, status="draft", error=f"{platform} not connected")
        return {"slot": slot, "status": "draft"}
    if re.match(r"https?://(localhost|127\.|0\.0\.0\.0)", post.get("link") or ""):
        # PUBLIC_WEB_URL isn't set for this process: never publish a link nobody can open.
        _finish(row_id, status="failed", error="PUBLIC_WEB_URL is not set (link points at localhost)")
        return {"slot": slot, "status": "failed", "error": "PUBLIC_WEB_URL not set"}
    try:
        ext = publish(post["message"], post.get("link"))
    except Exception as e:                                   # never raise into the agent
        _finish(row_id, status="failed", error=str(e)[:500])
        return {"slot": slot, "status": "failed", "error": str(e)[:200]}
    _finish(row_id, status="posted", external_id=ext, posted_at=_dt.datetime.now(_dt.timezone.utc),
            error=None)
    return {"slot": slot, "status": "posted", "external_id": ext}


def run_due(now: _dt.datetime | None = None, platform: str = PLATFORM) -> dict[str, Any]:
    """Post every slot whose time has come today (within the grace window). Idempotent."""
    if not settings.social_posting_enabled:
        return {"skipped": "disabled"}
    local = local_now(now)
    d = local.date()
    done = {r["slot"] for r in db.query(
        "SELECT slot FROM social_posts WHERE platform = %s AND post_date = %s", (platform, d))}
    results = []
    for slot, t in slot_times().items():
        if slot in done:
            continue
        at = local.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
        if local < at:
            continue
        if local - at > GRACE:
            row_id = _claim(platform, slot, d)
            if row_id:
                _finish(row_id, status="skipped", error="missed its posting window")
            results.append({"slot": slot, "status": "missed"})
            continue
        results.append(publish_slot(slot, d, platform))
    return {"date": d.isoformat(), "results": results}


# ------------------------------------------------------------------------------------ admin
def post_now(slot: str, now: _dt.datetime | None = None, platform: str = PLATFORM) -> dict[str, Any]:
    """Admin 'Post now': publish this slot today unless it already went out."""
    d = local_now(now).date()
    row = db.query_one("SELECT status FROM social_posts WHERE platform=%s AND slot=%s AND post_date=%s",
                       (platform, slot, d))
    if row and row["status"] in ("posted", "pending"):
        return {"slot": slot, "status": "already_done"}
    db.execute("DELETE FROM social_posts WHERE platform=%s AND slot=%s AND post_date=%s",
               (platform, slot, d))
    return publish_slot(slot, d, platform)


def skip(slot: str, now: _dt.datetime | None = None, platform: str = PLATFORM) -> None:
    """Admin 'Skip': don't post this slot today (no effect once it has gone out)."""
    d = local_now(now).date()
    db.execute(
        "INSERT INTO social_posts (platform, slot, post_date, status, error) "
        "VALUES (%s,%s,%s,'skipped','skipped by admin') ON CONFLICT (platform, slot, post_date) "
        "DO UPDATE SET status='skipped', error='skipped by admin' "
        "WHERE social_posts.status NOT IN ('posted', 'pending')", (platform, slot, d))


def today_rows(now: _dt.datetime | None = None, platform: str = PLATFORM) -> dict[str, dict]:
    d = local_now(now).date()
    return {r["slot"]: r for r in db.query(
        "SELECT * FROM social_posts WHERE platform=%s AND post_date=%s", (platform, d))}


def recent(limit: int = 30, platform: str = PLATFORM) -> list[dict]:
    return db.query("SELECT * FROM social_posts WHERE platform=%s ORDER BY post_date DESC, created_at DESC "
                    "LIMIT %s", (platform, limit))
