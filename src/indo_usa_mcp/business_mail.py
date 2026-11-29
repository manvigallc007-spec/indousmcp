"""Emails to business owners (English, plain text, one-click unsubscribe):

- weekly_digest(): Mondays, per owner with activity in the last 7 days -- views, calls, website and
  direction taps, change vs the week before, new messages/reviews, plus ONE next step.
- nudge_due(): once, 3+ days after a listing was claimed or added from a poster, if its profile is
  still under 60% -- "finish your profile" with a link to the wizard. Never sent twice (nudge_sent_at).
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from . import analytics, business_profile as bp, db, ownership, verticals
from .config import settings

_log = logging.getLogger(__name__)
NUDGE_AFTER_DAYS = 3
NUDGE_BELOW_PCT = 60


def _base() -> str:
    return settings.public_web_url.rstrip("/")


def _send(to: str, subject: str, body: str) -> bool:
    from .pipeline import compliance, outreach
    if compliance.is_suppressed(to):
        return False
    try:
        return bool(outreach.send_email(to, subject, body, list_unsubscribe=compliance.opt_out_link(to)))
    except Exception:
        _log.warning("business email failed", exc_info=True)
        return False


def _footer(to: str) -> str:
    from .pipeline import compliance
    return (f"\n--\nManage your business: {_base()}/account/business\n"
            f"Stop these emails: {compliance.opt_out_link(to)}\n{settings.outreach_postal_address}".rstrip())


def _owner_emails() -> list[str]:
    rows = db.query("SELECT DISTINCT lower(owner_email) AS e FROM claims WHERE status = 'claimed' "
                    "AND owner_email IS NOT NULL")
    return [r["e"] for r in rows if r["e"]]


def _opted_out(email: str) -> bool:
    r = db.query_one("SELECT digest_opt_out FROM user_profiles WHERE email = %s", (email,))
    return bool(r and r.get("digest_opt_out"))


def digest_text(email: str) -> str | None:
    """The weekly email body for one owner, or None when there was no activity."""
    owned = ownership.owned_by(email)
    if not owned:
        return None
    blocks, any_activity = [], False
    for x in owned:
        v, lid = x["vertical"], x["id"]
        t = analytics.listing_trend(v, lid, 7)
        msgs = ownership.unread_count(v, lid)
        try:
            new_reviews = db.query_one("SELECT count(*) AS n FROM reviews WHERE vertical = %s AND listing_id = %s "
                                       "AND status = 'published' AND created_at > now() - interval '7 days'",
                                       (v, lid))["n"]
        except Exception:
            new_reviews = 0
        if t["views"] or t["taps"] or msgs or new_reviews:
            any_activity = True
        r = bp.get(v, lid) or {}
        s = bp.score(r) if r else {"pct": 0, "next_key": None}
        trend = (f" ({'+' if t['delta_pct'] >= 0 else ''}{t['delta_pct']}% vs last week)"
                 if t["prev_views"] else "")
        lines = [f"{x['name']} — {x.get('city') or ''}",
                 f"  {t['views']} views{trend} · {t['taps']} calls / website / directions taps"]
        if msgs:
            lines.append(f"  {msgs} unread message(s): {_base()}/portal/listing/{v}/{lid}#messages")
        if new_reviews:
            lines.append(f"  {new_reviews} new review(s) — reply in one tap: {_base()}/portal/listing/{v}/{lid}#reviews")
        try:
            pids = [r["id"] for r in db.query(
                "SELECT id FROM posts WHERE listing_vertical = %s AND listing_id = %s AND status = 'live'", (v, lid))]
            pv = sum(analytics.post_views(pids, 7).values()) if pids else 0
        except Exception:
            pv = 0
        if pv:
            any_activity = True
            lines.append(f"  {pv} views of your posters")
        if s["pct"] < 100 and s.get("next_key"):
            lines.append(f"  Next step: {_NEXT_EN.get(s['next_key'], 'complete your profile')} "
                         f"({s['pct']}% complete): {_base()}/account/business/{v}/{lid}/complete")
        blocks.append("\n".join(lines))
    if not any_activity:
        return None
    return (f"Namaste!\n\nHere's how your business did on {settings.platform_name} this week:\n\n"
            + "\n\n".join(blocks)
            + f"\n\nGot a sale, event or new class? Post the flyer free: {_base()}/post\n" + _footer(email))


_NEXT_EN = {"hours": "add your hours", "photos": "add 3+ photos", "menu": "add your menu or services",
            "phone": "add a phone number", "address": "add your address", "description": "add a short description",
            "web_or_email": "add a website or email", "languages": "add the languages you speak",
            "payments": "add payment & delivery options", "contact": "add WhatsApp or social links"}


def weekly_digest(force: bool = False) -> dict[str, int]:
    if not settings.email_enabled:
        return {"skipped": 1}
    today = dt.datetime.now(dt.timezone.utc)
    if not force and today.weekday() != 0:          # Mondays
        return {"not_monday": 1}
    sent = 0
    for email in _owner_emails():
        if _opted_out(email):
            continue
        last = db.query_one("SELECT digest_sent_at FROM user_profiles WHERE email = %s", (email,)) or {}
        if last.get("digest_sent_at") and last["digest_sent_at"] > today - dt.timedelta(days=6):
            continue
        body = digest_text(email)
        if not body:
            continue
        if _send(email, f"Your week on {settings.platform_name}", body):
            db.execute("INSERT INTO user_profiles (email, digest_sent_at) VALUES (%s, now()) "
                       "ON CONFLICT (email) DO UPDATE SET digest_sent_at = now()", (email,))
            sent += 1
    return {"sent": sent}


def _nudge_candidates() -> list[tuple[str, int, str]]:
    """(vertical, id, owner_email) for listings claimed or added from a poster 3+ days ago, not nudged."""
    out: dict[tuple[str, int], str] = {}
    for c in db.query("SELECT vertical, record_id, lower(owner_email) AS e FROM claims WHERE status = 'claimed' "
                      "AND owner_email IS NOT NULL AND coalesce(claimed_at, created_at) <= now() - %s::interval",
                      (f"{NUDGE_AFTER_DAYS} days",)):
        if c["vertical"] in verticals.VERTICALS and c["record_id"]:
            out[(c["vertical"], int(c["record_id"]))] = c["e"]
    for v, cfg in verticals.VERTICALS.items():
        if "onboard_source" not in verticals._table_columns(cfg["table"]):
            continue
        for r in db.query(f"SELECT id, lower(email) AS e FROM {cfg['table']} WHERE onboard_source = 'poster' "
                          f"AND nudge_sent_at IS NULL AND deleted_at IS NULL AND email IS NOT NULL "
                          f"AND created_at <= now() - %s::interval", (f"{NUDGE_AFTER_DAYS} days",)):
            out.setdefault((v, r["id"]), r["e"])
    return [(v, lid, e) for (v, lid), e in out.items()]


def nudge_due() -> dict[str, int]:
    if not settings.email_enabled:
        return {"skipped": 1}
    sent = 0
    for v, lid, email in _nudge_candidates():
        table = verticals._table(v)
        if "nudge_sent_at" not in verticals._table_columns(table):
            continue
        row = db.query_one(f"SELECT nudge_sent_at, name FROM {table} WHERE id = %s AND deleted_at IS NULL", (lid,))
        if not row or row.get("nudge_sent_at"):
            continue
        s = bp.recompute(v, lid)
        if s.get("pct", 100) >= NUDGE_BELOW_PCT:
            continue
        body = (f"Namaste!\n\n{row['name']} is {s['pct']}% complete on {settings.platform_name}.\n\n"
                f"Listings with hours, photos and a menu get far more calls. It takes about 3 minutes — "
                f"and you can snap a photo of your menu or hours sign and we'll fill it in for you:\n"
                f"{_base()}/account/business/{v}/{lid}/complete\n\n"
                f"Finish it and you get a free week of Featured placement, a 'Complete profile' badge, "
                f"and higher poster limits.\n" + _footer(email))
        db.execute(f"UPDATE {table} SET nudge_sent_at = now() WHERE id = %s", (lid,))   # once, even if send fails
        if _send(email, f"Finish your {settings.platform_name} profile — free week of Featured", body):
            sent += 1
    return {"sent": sent}


def run() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, fn in (("digest", weekly_digest), ("nudge", nudge_due)):
        try:
            out[name] = fn()
        except Exception as exc:
            _log.warning("business mail %s failed", name, exc_info=True)
            out[name] = {"error": type(exc).__name__}
    return out
