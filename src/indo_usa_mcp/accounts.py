"""Consumer account layer: profile, saved places, followed cities/categories.

Shares the SAME login/session as business owners (session 'owner_email', web/auth.py) -- a profile or
saved rows simply mark someone as a consumer; there is one account type. Powers the personalized Today
feed, saved lists, follows, and digest notifications. All emails are lower-cased on write/read.
"""

from __future__ import annotations

import hashlib
from typing import Any

from . import db, verticals

_DIGEST_FREQS = {"off", "daily", "weekly"}
_FOLLOW_KINDS = {"city", "vertical"}


def _norm(email: str) -> str:
    return (email or "").strip().lower()


# --------------------------------------------------------------------------- profile
def get_profile(email: str) -> dict | None:
    return db.query_one("SELECT * FROM user_profiles WHERE email = %s", (_norm(email),))


def upsert_profile(email: str, *, display_name: str | None = None, home_city: str | None = None,
                   home_state: str | None = None, languages: list[str] | None = None,
                   followed_verticals: list[str] | None = None, notify_web: bool = False,
                   notify_email: bool = True, digest_freq: str = "weekly") -> dict:
    """Create/replace the caller's profile. Unknown verticals are dropped; digest_freq is clamped."""
    email = _norm(email)
    langs = [s.strip() for s in (languages or []) if s and s.strip()]
    fvs = [v for v in (followed_verticals or []) if v in verticals.VERTICALS]
    freq = digest_freq if digest_freq in _DIGEST_FREQS else "weekly"
    db.execute(
        "INSERT INTO user_profiles (email, display_name, home_city, home_state, languages, "
        "followed_verticals, notify_web, notify_email, digest_freq) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (email) DO UPDATE SET display_name=EXCLUDED.display_name, "
        "home_city=EXCLUDED.home_city, home_state=EXCLUDED.home_state, languages=EXCLUDED.languages, "
        "followed_verticals=EXCLUDED.followed_verticals, notify_web=EXCLUDED.notify_web, "
        "notify_email=EXCLUDED.notify_email, digest_freq=EXCLUDED.digest_freq, updated_at=now()",
        (email, (display_name or "").strip() or None, (home_city or "").strip() or None,
         (home_state or "").strip().upper() or None, langs, fvs,
         bool(notify_web), bool(notify_email), freq))
    return get_profile(email)


# --------------------------------------------------------------------------- saved places
def save_place(email: str, vertical: str, listing_id: int) -> dict[str, Any]:
    """Save a listing to the caller's list. Verifies the listing exists + is live first."""
    if vertical not in verticals.VERTICALS:
        return {"ok": False, "error": "bad_vertical"}
    row = db.query_one(
        f"SELECT id, name FROM {verticals._table(vertical)} "
        f"WHERE id = %s AND deleted_at IS NULL AND is_active", (listing_id,))
    if not row:
        return {"ok": False, "error": "not_found"}
    db.execute("INSERT INTO saved_places (email, vertical, listing_id) VALUES (%s,%s,%s) "
               "ON CONFLICT (email, vertical, listing_id) DO NOTHING", (_norm(email), vertical, listing_id))
    return {"ok": True, "name": row["name"]}


def unsave_place(email: str, vertical: str, listing_id: int) -> None:
    db.execute("DELETE FROM saved_places WHERE email=%s AND vertical=%s AND listing_id=%s",
               (_norm(email), vertical, listing_id))


def is_saved(email: str, vertical: str, listing_id: int) -> bool:
    return bool(db.query_one(
        "SELECT 1 FROM saved_places WHERE email=%s AND vertical=%s AND listing_id=%s",
        (_norm(email), vertical, listing_id)))


def list_saved(email: str, limit: int = 100) -> list[dict]:
    """Saved places joined to their live listing (name/city/state), newest-saved first. Silently drops
    any that were since removed."""
    rows = db.query("SELECT vertical, listing_id, created_at FROM saved_places WHERE email=%s "
                    "ORDER BY created_at DESC LIMIT %s", (_norm(email), limit))
    out: list[dict] = []
    for s in rows:
        v = s["vertical"]
        if v not in verticals.VERTICALS:
            continue
        r = db.query_one(f"SELECT id, name, city, state FROM {verticals._table(v)} "
                         f"WHERE id=%s AND deleted_at IS NULL", (s["listing_id"],))
        if r:
            out.append({"vertical": v, "saved_at": s["created_at"], **r})
    return out


# --------------------------------------------------------------------------- follows
def follow(email: str, kind: str, value: str) -> dict[str, Any]:
    value = (value or "").strip()
    if kind not in _FOLLOW_KINDS or not value:
        return {"ok": False, "error": "bad_follow"}
    if kind == "vertical" and value not in verticals.VERTICALS:
        return {"ok": False, "error": "bad_vertical"}
    db.execute("INSERT INTO follows (email, kind, value) VALUES (%s,%s,%s) "
               "ON CONFLICT (email, kind, value) DO NOTHING", (_norm(email), kind, value))
    return {"ok": True}


def unfollow(email: str, kind: str, value: str) -> None:
    db.execute("DELETE FROM follows WHERE email=%s AND kind=%s AND value=%s",
               (_norm(email), kind, (value or "").strip()))


def list_follows(email: str, kind: str | None = None) -> list[dict]:
    if kind:
        return db.query("SELECT kind, value, created_at FROM follows WHERE email=%s AND kind=%s "
                        "ORDER BY created_at DESC", (_norm(email), kind))
    return db.query("SELECT kind, value, created_at FROM follows WHERE email=%s "
                    "ORDER BY created_at DESC", (_norm(email),))


# --------------------------------------------------------------------------- digest (Today email)
def due_for_digest(limit: int = 500, *, email_ok: bool = True, push_ok: bool = True) -> list[dict]:
    """Consumers whose digest is due now: opted in, not 'off', past their cadence window (daily = not
    sent today; weekly = not sent in 7 days).

    `email_ok`/`push_ok` reflect whether each channel is actually deliverable right now (SMTP / VAPID
    configured). A user is only returned if at least one of their opted-in channels is live — so we don't
    rebuild `today.assemble` every tick for someone whose only channel is dead."""
    if not (email_ok or push_ok):
        return []
    deliverable = " OR ".join(
        c for c, ok in (("notify_email", email_ok), ("notify_web", push_ok)) if ok)
    return db.query(
        f"SELECT * FROM user_profiles WHERE ({deliverable}) AND digest_freq <> 'off' AND ("
        "  digest_sent_at IS NULL"
        "  OR (digest_freq = 'daily'  AND digest_sent_at < date_trunc('day', now()))"
        "  OR (digest_freq = 'weekly' AND digest_sent_at < now() - interval '7 days')"
        ") ORDER BY digest_sent_at ASC NULLS FIRST LIMIT %s", (limit,))


def mark_digest_sent(email: str) -> None:
    db.execute("UPDATE user_profiles SET digest_sent_at = now() WHERE email = %s", (_norm(email),))


def set_notify_email(email: str, on: bool) -> None:
    """One-click unsubscribe / resubscribe. Upserts a minimal profile so an unsubscribe always sticks."""
    email = _norm(email)
    db.execute("INSERT INTO user_profiles (email, notify_email) VALUES (%s, %s) "
               "ON CONFLICT (email) DO UPDATE SET notify_email = EXCLUDED.notify_email, updated_at=now()",
               (email, on))


def set_notify_web(email: str, on: bool) -> None:
    """Turn browser-push delivery on/off. Called when a device subscribes so the digest push branch is
    actually reachable (otherwise notify_web stays False and no push is ever sent)."""
    email = _norm(email)
    db.execute("INSERT INTO user_profiles (email, notify_web) VALUES (%s, %s) "
               "ON CONFLICT (email) DO UPDATE SET notify_web = EXCLUDED.notify_web, updated_at=now()",
               (email, on))


# --------------------------------------------------------------------------- referral loop
def _code_for(email: str) -> str:
    return hashlib.sha1(_norm(email).encode()).hexdigest()[:8]


def ensure_referral_code(email: str) -> str:
    """Return this member's stable share code, creating (and persisting) their profile row if needed."""
    email = _norm(email)
    code = _code_for(email)
    db.execute("INSERT INTO user_profiles (email, referral_code) VALUES (%s, %s) "
               "ON CONFLICT (email) DO UPDATE SET referral_code = COALESCE(user_profiles.referral_code, "
               "EXCLUDED.referral_code), updated_at = now()", (email, code))
    return code


def referrer_for_code(code: str) -> str | None:
    code = (code or "").strip()
    if not code:
        return None
    row = db.query_one("SELECT email FROM user_profiles WHERE referral_code = %s", (code,))
    return row["email"] if row else None


def attribute_referral(new_email: str, code: str) -> bool:
    """Attribute a newly-joining member to the referrer behind `code` (first-touch, never self,
    never overwrites an existing attribution). Returns True if attribution was recorded."""
    new_email = _norm(new_email)
    referrer = referrer_for_code(code)
    if not referrer or referrer == new_email:
        return False
    row = db.query_one(
        "INSERT INTO user_profiles (email, referred_by) VALUES (%s, %s) "
        "ON CONFLICT (email) DO UPDATE SET referred_by = COALESCE(user_profiles.referred_by, EXCLUDED.referred_by), "
        "updated_at = now() RETURNING referred_by", (new_email, referrer))
    return bool(row and row["referred_by"] == referrer)


def referral_count(email: str) -> int:
    r = db.query_one("SELECT count(*) AS n FROM user_profiles WHERE lower(referred_by) = lower(%s)",
                     (_norm(email),))
    return int(r["n"]) if r else 0


# --------------------------------------------------------------------------- contributor stats (gamification-lite)
def contributor_stats(email: str) -> dict[str, Any]:
    """A member's contribution footprint, tied to their email across submissions/flyers/reviews/saves,
    plus a simple points total + tier badge. Powers the 'you've helped N people find places' loop."""
    e = _norm(email)

    def scalar(sql: str) -> int:
        try:
            r = db.query_one(sql, (e,))
            return int(list(r.values())[0]) if r else 0
        except Exception:
            return 0

    added = scalar("SELECT count(*) FROM submissions WHERE lower(contact_email)=%s AND created_record_id IS NOT NULL")
    pending = scalar("SELECT count(*) FROM submissions WHERE lower(contact_email)=%s AND status='pending'")
    flyers = scalar("SELECT count(*) FROM flyer_uploads WHERE lower(uploader_email)=%s")
    reviews = scalar("SELECT count(*) FROM reviews WHERE lower(author_email)=%s")
    asked = scalar("SELECT count(*) FROM questions WHERE asker_email=%s AND status='published'")
    answered = scalar("SELECT count(*) FROM answers WHERE author_email=%s AND status='published'")
    saved = scalar("SELECT count(*) FROM saved_places WHERE email=%s")
    points = added * 5 + reviews * 3 + flyers * 2 + answered * 2 + asked + pending
    tier = ("🌟 Community Champion" if points >= 50 else "🏅 Regular Contributor" if points >= 15
            else "🌱 New Contributor" if points > 0 else "")
    return {"added": added, "pending": pending, "flyers": flyers, "reviews": reviews,
            "asked": asked, "answered": answered, "saved": saved, "points": points, "tier": tier}


def profile_by_code(code: str) -> dict | None:
    """Public-profile lookup by the member's share code (their referral_code doubles as a handle)."""
    code = (code or "").strip()
    if not code:
        return None
    return db.query_one("SELECT email, display_name, home_city, home_state, referral_code, created_at "
                        "FROM user_profiles WHERE referral_code = %s", (code,))


def leaderboard(city: str | None = None, state: str | None = None, limit: int = 20) -> list[dict]:
    """Top contributors by points, optionally scoped to a city/state. Computes contributor_stats over
    candidate members (those with a profile) and ranks by points>0 — turns the private tier into social
    proof. Candidate set is bounded so this stays cheap at our scale."""
    where, params = [], []
    if city:
        where.append("lower(home_city) = lower(%s)")
        params.append(city)
    if state:
        where.append("upper(home_state) = upper(%s)")
        params.append(state)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    cands = db.query(
        f"SELECT email, display_name, referral_code, home_city, home_state FROM user_profiles"
        f"{clause} ORDER BY updated_at DESC LIMIT 500", tuple(params))
    ranked: list[dict] = []
    for c in cands:
        st = contributor_stats(c["email"])
        if st["points"] <= 0:
            continue
        ranked.append({"display_name": c.get("display_name"), "code": c.get("referral_code"),
                       "home_city": c.get("home_city"), "home_state": c.get("home_state"),
                       "points": st["points"], "tier": st["tier"], "added": st["added"],
                       "reviews": st["reviews"], "answered": st["answered"]})
    ranked.sort(key=lambda r: r["points"], reverse=True)
    return ranked[:limit]


def saved_ids(email: str, vertical: str) -> set[int]:
    """Listing ids this viewer has saved in one vertical (for the ♥ state on result cards)."""
    if not email:
        return set()
    try:
        rows = db.query("SELECT listing_id FROM saved_places WHERE email = %s AND vertical = %s",
                        (_norm(email), vertical))
        return {int(r["listing_id"]) for r in rows}
    except Exception:
        return set()
