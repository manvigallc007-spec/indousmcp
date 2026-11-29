"""Hijacked-website guard.

Some small businesses' websites get taken over by gambling spam (expired domains, hacked WordPress).
Our web-enrichment then copies that site's "logo" (a slot-machine banner) and its fake review count
(e.g. 954,638) onto the listing -- and the Website button sends visitors to a casino page.

- `compromised(row)`  : the row shows the signs (gambling words in the photo URL, or an impossible web
                        review count for a local business).
- `clean(row)`        : a copy safe to display -- scraped photo, web rating and website link dropped.
                        Name, address, phone and community reviews stay.
- `quarantine_all()`  : one-time/periodic DB cleanup: website -> website_quarantined (kept for an
                        admin to restore), scraped photo + web rating cleared.
- `site_text_is_spam`: used by web_enrich so a hijacked site is quarantined instead of copied.
"""

from __future__ import annotations

import re
from typing import Any

SPAM_RE = re.compile(
    r"(?i)((?<!time)(?<!time-)(?<!time_)slot|casino|vegas\d+|togel|gacor|judi|poker|maxwin|jackpot|sbobet|bandar|bet88|"
    r"\bs77\b|/s77/|scatter|pragmatic|zeus|sportsbook|betting|bola88|qq\d{2,}|situs)")
MAX_LOCAL_REVIEWS = 50_000          # no single local business has more web reviews than this


def _photo_spammy(url: str | None) -> bool:
    return bool(url) and bool(SPAM_RE.search(url or ""))


def compromised(row: dict) -> bool:
    try:
        too_many = int(row.get("rating_count") or 0) > MAX_LOCAL_REVIEWS
    except (TypeError, ValueError):
        too_many = False
    return _photo_spammy(row.get("photo_url")) or too_many


def clean(row: dict) -> dict:
    if not compromised(row):
        return row
    out = dict(row)
    from . import photos
    if not photos.is_owner_photo(out.get("photo_url")):
        out["photo_url"] = None
    out["rating"] = None
    out["rating_count"] = None
    out["website"] = None
    return out


# page TEXT is held to a stricter list than image URLs ("book a time slot" is a normal sentence)
TEXT_RE = re.compile(r"(?i)(casino|togel|gacor|judi online|maxwin|sbobet|slot online|online slot|slot gacor|"
                     r"poker online|sportsbook|situs slot|bandar)")


def site_text_is_spam(photo_url: str | None = None, *texts: str | None) -> bool:
    return _photo_spammy(photo_url) or any(t and TEXT_RE.search(t) for t in texts)


def quarantine_all(dry_run: bool = False) -> dict[str, Any]:
    """Clean every vertical's compromised rows in the database."""
    from . import db, photos, verticals
    out: dict[str, Any] = {"dry_run": dry_run, "by_vertical": {}}
    total = 0
    for v in verticals.VERTICALS:
        table = verticals._table(v)
        cols = verticals._table_columns(table)
        if not {"photo_url", "rating_count", "website"} <= cols:
            continue
        rows = db.query(f"SELECT id, name, photo_url, rating_count, website FROM {table} WHERE deleted_at IS NULL "
                        f"AND (rating_count > %s OR photo_url ~* %s)", (MAX_LOCAL_REVIEWS, SPAM_RE.pattern[4:]))
        rows = [r for r in rows if compromised(r)]
        if rows and not dry_run:
            for r in rows:
                sets = ["rating = NULL", "rating_count = NULL"]
                if not photos.is_owner_photo(r.get("photo_url")):
                    sets.append("photo_url = NULL")
                if "website_quarantined" in cols and r.get("website"):
                    sets.append("website_quarantined = website")
                    sets.append("website = NULL")
                db.execute(f"UPDATE {table} SET {', '.join(sets)}, updated_at = now() WHERE id = %s", (r["id"],))
        if rows:
            out["by_vertical"][v] = [r["name"] for r in rows][:50]
            total += len(rows)
    out["cleaned"] = total
    return out
