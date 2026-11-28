"""Partner deals: live coupons syndicated from DealsBanana's public coupon feed.

DealsBanana (dealsbanana.com) publishes every live, claimable coupon at its verified Indian food
businesses as a JSON Feed 1.1 meant for agents to poll (`/api/v1/feeds/coupons.json`, keyless; see its
llms.txt). We import that feed hourly into `partner_deals`, best-effort link each coupon to one of our
own listings, and show the coupons next to owner-posted offers. Claiming + the QR redemption happen on
DealsBanana — every deal links to its `claim_url` and is credited "via DealsBanana".

Enabled by setting DEALSBANANA_FEED_URL. Parsing is pure + unit-tested without network; refresh() does
the HTTP + DB writes. A failed fetch changes nothing (the last good set keeps showing until it expires).
"""

from __future__ import annotations

import datetime
import re
from typing import Any

import httpx

from . import db
from .config import settings

SOURCE = "dealsbanana"
SOURCE_NAME = "DealsBanana"
SOURCE_URL = "https://dealsbanana.com"
# Food verticals a DealsBanana business can be in, tried in this order when linking to our listings.
_MATCH_VERTICALS = ("restaurants", "sweets", "groceries")
_MATCH_MIN_SIMILARITY = 0.5
_MAX_BODY = 400


def enabled() -> bool:
    return bool((settings.dealsbanana_feed_url or "").strip())


# ----------------------------------------------------------------------------------- parsing (pure)
def _num(v) -> float | None:
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


def _int(v) -> int | None:
    try:
        return None if v in (None, "") else int(v)
    except (TypeError, ValueError):
        return None


def _date(v) -> str | None:
    s = str(v or "").strip()[:10]
    try:
        return datetime.date.fromisoformat(s).isoformat() if s else None
    except ValueError:
        return None


def clean_business_name(name: str, city: str | None, state: str | None) -> str:
    """'Swaruchi Taste of India, Irving, TX' -> 'Swaruchi Taste of India' (the feed sometimes appends
    the location to the name; our listings don't carry it)."""
    n = (name or "").strip()
    for tail in (f", {city}, {state}", f", {city} {state}", f", {city}"):
        if city and n.lower().endswith(tail.lower()):
            n = n[: -len(tail)].rstrip(" ,")
            break
    return n.rstrip(" ,")


def clean_title(title: str, business: str) -> str:
    """Drop the feed's ' — Business, City, ST (City, ST)' suffix: the card already shows the place."""
    t = (title or "").strip()
    if " — " in t:
        head, tail = t.split(" — ", 1)
        if business and business.lower()[:12] in tail.lower():
            t = head.strip()
    return t


def clean_body(text: str) -> str | None:
    """The feed's content_text ends with a machine-generated recap ('.. free_item at X. Free to claim on
    DealsBanana; ...'). Keep the human part."""
    s = (text or "").strip()
    if ".. " in s:
        s = s.split(".. ", 1)[0].rstrip(".") + "."
    s = re.sub(r"\s+", " ", s)
    if len(s) > _MAX_BODY:
        s = s[: _MAX_BODY - 1].rsplit(" ", 1)[0] + "…"
    return s or None


def parse_item(item: dict) -> dict | None:
    """One JSON Feed item -> a partner_deals row. None if it lacks an id, title or claim link."""
    meta = item.get("_dealsbanana") or item.get("_biryanihub") or {}
    ext_id = str(item.get("id") or "").strip()
    claim = (meta.get("claim_url") or item.get("url") or "").strip()
    if not ext_id or not claim or not (item.get("title") or "").strip():
        return None
    if not claim.startswith("https://"):
        return None                                   # never render a non-https link from a feed
    city = (meta.get("city") or "").strip() or None
    state = (meta.get("state") or "").strip().upper()[:2] or None
    business = clean_business_name(meta.get("restaurant") or "", city, state)
    price = _num(meta.get("price_usd"))
    is_free = meta.get("is_free")
    if is_free is None and price is not None:
        is_free = price == 0
    image = (item.get("image") or "").strip()
    return {
        "source": SOURCE, "external_id": ext_id,
        "title": clean_title(item["title"], business)[:200],
        "body": clean_body(item.get("content_text") or ""),
        "coupon_type": (meta.get("coupon_type") or "").strip() or None,
        "business_name": business or None, "city": city, "state": state,
        "is_free": bool(is_free) if is_free is not None else None,
        "price_usd": price, "original_value_usd": _num(meta.get("original_value_usd")),
        "discount_pct": _num(meta.get("discount_pct")), "discount_amount": _num(meta.get("discount_amount")),
        "remaining": _int(meta.get("remaining")), "expires_on": _date(meta.get("expires")),
        "claim_url": claim, "image_url": image if image.startswith("https://") else None,
        "published_at": (item.get("date_published") or "").strip() or None,
    }


def price_label(d: dict) -> str:
    """'Free' / '$5 to claim' — what it costs to CLAIM (the partner always shows this first)."""
    if d.get("is_free") or not d.get("price_usd"):
        return "Free"
    return f"${float(d['price_usd']):g} to claim"


def ends_label(d: dict, today: datetime.date | None = None) -> str:
    exp = d.get("expires_on") or d.get("expires_at")     # a row, or a live()/live_offers() item
    if not exp:
        return ""
    if isinstance(exp, str):
        exp = datetime.date.fromisoformat(exp[:10])
    today = today or datetime.date.today()
    days = (exp - today).days
    if days <= 0:
        return "Ends today"
    if days == 1:
        return "Ends tomorrow"
    return f"Ends {exp.strftime('%b')} {exp.day}"


# ----------------------------------------------------------------------------------- fetch + store
def fetch_feed(url: str) -> list[dict] | None:
    """The feed's items, or None when the fetch failed (so refresh() leaves the stored set alone)."""
    try:
        r = httpx.get(url, timeout=15.0, follow_redirects=True,
                      headers={"User-Agent": f"{settings.platform_name}-deals/1",
                               "Accept": "application/feed+json, application/json"})
        if r.status_code != 200:
            return None
        items = r.json().get("items")
        return items if isinstance(items, list) else None
    except Exception:
        return None


def match_listing(name: str | None, city: str | None, state: str | None) -> tuple[str, int] | None:
    """Our listing for the same business in the same city (trigram name similarity), or None."""
    if not name or not city:
        return None
    from . import verticals
    for v in _MATCH_VERTICALS:
        try:
            # Same city, then either a close trigram match or one name containing the other
            # ("Swaruchi" vs "Swaruchi Taste of India" scores only ~0.38 on trigrams alone).
            row = db.query_one(
                f"SELECT id, similarity(lower(name), lower(%(n)s)) AS s, "
                f"  (length(name) >= 6 AND (strpos(lower(%(n)s), lower(name)) > 0 "
                f"                          OR strpos(lower(name), lower(%(n)s)) > 0)) AS c "
                f"FROM {verticals._table(v)} "
                f"WHERE deleted_at IS NULL AND is_active AND lower(city) = lower(%(city)s) "
                f"AND (%(st)s::text IS NULL OR upper(state) = upper(%(st)s)) "
                f"ORDER BY c DESC, s DESC LIMIT 1", {"n": name, "city": city, "st": state})
        except Exception:
            continue
        if row and (row["c"] or (row["s"] or 0) >= _MATCH_MIN_SIMILARITY):
            return v, int(row["id"])
    return None


_UPSERT = (
    "INSERT INTO partner_deals (source, external_id, title, body, coupon_type, business_name, city, "
    "state, is_free, price_usd, original_value_usd, discount_pct, discount_amount, remaining, "
    "expires_on, claim_url, image_url, published_at, vertical, listing_id, is_live, last_seen_at, "
    "updated_at) VALUES (%(source)s,%(external_id)s,%(title)s,%(body)s,%(coupon_type)s,"
    "%(business_name)s,%(city)s,%(state)s,%(is_free)s,%(price_usd)s,%(original_value_usd)s,"
    "%(discount_pct)s,%(discount_amount)s,%(remaining)s,%(expires_on)s,%(claim_url)s,%(image_url)s,"
    "%(published_at)s,%(vertical)s,%(listing_id)s,true,now(),now()) "
    "ON CONFLICT (source, external_id) DO UPDATE SET title=EXCLUDED.title, body=EXCLUDED.body, "
    "coupon_type=EXCLUDED.coupon_type, business_name=EXCLUDED.business_name, city=EXCLUDED.city, "
    "state=EXCLUDED.state, is_free=EXCLUDED.is_free, price_usd=EXCLUDED.price_usd, "
    "original_value_usd=EXCLUDED.original_value_usd, discount_pct=EXCLUDED.discount_pct, "
    "discount_amount=EXCLUDED.discount_amount, remaining=EXCLUDED.remaining, "
    "expires_on=EXCLUDED.expires_on, claim_url=EXCLUDED.claim_url, image_url=EXCLUDED.image_url, "
    "published_at=EXCLUDED.published_at, vertical=EXCLUDED.vertical, listing_id=EXCLUDED.listing_id, "
    "is_live=true, last_seen_at=now(), updated_at=now()")


def refresh() -> dict[str, Any]:
    """Pull the feed, upsert every coupon, retire the ones that left it. Idempotent; no-op when
    DEALSBANANA_FEED_URL is blank; a failed fetch changes nothing."""
    if not enabled():
        return {"skipped": "no_feed_url"}
    items = fetch_feed(settings.dealsbanana_feed_url.strip())
    if items is None:
        return {"error": "fetch_failed"}
    rows = [r for r in (parse_item(i) for i in items if isinstance(i, dict)) if r]
    if not rows:
        # An empty/unparseable feed is far likelier a partner-side glitch than every coupon ending at
        # once; keep the current set (each still drops off on its own expiry date).
        return {"fetched": 0, "matched": 0, "retired": 0, "kept": "empty_feed"}
    known = {r["external_id"] for r in db.query(
        "SELECT external_id FROM partner_deals WHERE source = %s AND is_live", (SOURCE,))}
    new_cities = {r["city"] for r in rows if r["external_id"] not in known and r["city"]}
    matched = 0
    for row in rows:
        m = match_listing(row["business_name"], row["city"], row["state"])
        row["vertical"], row["listing_id"] = m if m else (None, None)
        matched += bool(m)
        db.execute(_UPSERT, row)
    retired = db.query(
        "UPDATE partner_deals SET is_live = false, updated_at = now() "
        "WHERE source = %s AND is_live AND NOT (external_id = ANY(%s)) RETURNING id",
        (SOURCE, [r["external_id"] for r in rows]))
    pinged = _ping_new(new_cities) if (new_cities or retired) else 0
    return {"fetched": len(rows), "matched": matched, "retired": len(retired), "pinged": pinged}


def _ping_new(cities: set[str]) -> int:
    """Tell IndexNow engines (Bing / Copilot / Yandex) the deals pages changed. Google reads the
    sitemap instead. No-op without INDEXNOW_KEY; never raises."""
    try:
        from urllib.parse import quote

        from . import indexnow
        base = settings.public_web_url.rstrip("/")
        urls = [f"{base}/deals"] + [f"{base}/deals?city={quote(c)}" for c in sorted(cities)]
        return int(indexnow.submit(urls).get("submitted") or 0)
    except Exception:
        return 0


# ----------------------------------------------------------------------------------- reads
_LIVE = ("is_live AND is_active AND (expires_on IS NULL OR expires_on >= CURRENT_DATE) "
         "AND (remaining IS NULL OR remaining > 0)")


def outbound_url(claim_url: str, campaign: str = "deals") -> str:
    """Every coupon click goes to DealsBanana (claiming + the QR live there — we never host a coupon
    page). Tagged so DealsBanana's analytics can attribute the referral (campaign: deals | facebook)."""
    sep = "&" if "?" in claim_url else "?"
    return f"{claim_url}{sep}utm_source=namasteamerica&utm_medium=referral&utm_campaign={campaign}"


def _offer(r: dict) -> dict:
    """A partner_deals row in the same shape owner_content.live_offers() returns, plus deal fields.
    `url` is ALWAYS the DealsBanana claim page, even when the coupon is linked to one of our listings."""
    place = ", ".join(x for x in (r.get("city"), r.get("state")) if x)
    out_url = outbound_url(r["claim_url"])
    return {
        "title": r["title"], "body": r.get("body"), "kind": "offer", "source": r["source"], "partner": True,
        "external_id": r["external_id"], "source_claim_url": r["claim_url"],
        "source_name": SOURCE_NAME, "url": out_url, "claim_url": out_url,
        "vertical": r.get("vertical"), "listing_id": r.get("listing_id"),
        "name": r.get("business_name"), "city": r.get("city"), "state": r.get("state"), "place": place,
        "coupon_type": r.get("coupon_type"), "is_free": r.get("is_free"),
        "price_usd": float(r["price_usd"]) if r.get("price_usd") is not None else None,
        "original_value_usd": (float(r["original_value_usd"])
                               if r.get("original_value_usd") is not None else None),
        "remaining": r.get("remaining"), "image_url": r.get("image_url"),
        "expires_at": str(r["expires_on"]) if r.get("expires_on") else None,
        "created_at": str(r.get("published_at") or r.get("created_at")),
    }


def live(city: str | None = None, state: str | None = None, vertical: str | None = None,
         limit: int = 20) -> list[dict]:
    """Live, unexpired, not-sold-out partner deals, newest first. Never raises."""
    where, params = [_LIVE], []
    if city:
        where.append("lower(city) = lower(%s)")
        params.append(city)
    if state:
        where.append("upper(state) = upper(%s)")
        params.append(state)
    if vertical:
        where.append("vertical = %s")
        params.append(vertical)
    try:
        rows = db.query(
            f"SELECT * FROM partner_deals WHERE {' AND '.join(where)} "
            f"ORDER BY published_at DESC NULLS LAST, id DESC LIMIT %s", params + [limit])
    except Exception:
        return []
    return [_offer(r) for r in rows]


def for_listing(vertical: str, listing_id: int) -> list[dict]:
    try:
        rows = db.query(f"SELECT * FROM partner_deals WHERE {_LIVE} AND vertical = %s AND listing_id = %s "
                        f"ORDER BY expires_on NULLS LAST", (vertical, listing_id))
    except Exception:
        return []
    return [_offer(r) for r in rows]


def cities() -> list[dict]:
    """[{city, state, n}] with live deals, busiest first — for the /deals city chips + chat matching."""
    try:
        return db.query(f"SELECT city, state, count(*) AS n FROM partner_deals WHERE {_LIVE} "
                        f"AND city IS NOT NULL GROUP BY city, state ORDER BY n DESC, city")
    except Exception:
        return []


def listing_ids_with_deals(vertical: str) -> set[int]:
    """Listing ids in one vertical that have a live coupon — one query, so a results page can show a
    'Deal' badge on every card without a lookup per row. Never raises."""
    try:
        rows = db.query(f"SELECT DISTINCT listing_id FROM partner_deals WHERE {_LIVE} AND vertical = %s "
                        f"AND listing_id IS NOT NULL", (vertical,))
        return {int(r["listing_id"]) for r in rows}
    except Exception:
        return set()
