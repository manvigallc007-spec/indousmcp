"""Business ownership: who owns which listing, and the four ways to prove it.

  * domain  — the signed-in email is on the business's own website domain (owner@swaruchi.com for
              swaruchi.com): verified instantly, no human involved.
  * email   — a one-time link is sent to the address already on file for the listing (the old flow).
  * proof   — the owner uploads a document (licence, utility bill); an admin approves in /admin/claims.
  * admin   — set by hand.

Also: customer messages (leads) sent to a listing, and the owner's view of them. Pure data layer —
the web pages live in web/addbiz.py and web/account.py.
"""

from __future__ import annotations

import hashlib
import pathlib
import secrets
from typing import Any
from urllib.parse import urlparse

from . import db, verticals
from .config import settings
from .pipeline import outreach

# Webmail domains never prove ownership of anything.
GENERIC_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "hotmail.com", "outlook.com", "live.com",
    "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "protonmail.com", "proton.me", "zoho.com",
    "yandex.com", "mail.com", "gmx.com", "rediffmail.com", "yahoo.co.in", "hotmail.co.uk",
}

PROOF_DIR = "proofs"
PROOF_MIME = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "application/pdf": "pdf"}


def email_domain(email: str) -> str:
    e = (email or "").strip().lower()
    return e.rsplit("@", 1)[1] if "@" in e else ""


def site_domain(url: str | None) -> str:
    """'https://www.swaruchi.com/menu' -> 'swaruchi.com'."""
    u = (url or "").strip()
    if not u:
        return ""
    if "://" not in u:
        u = "https://" + u
    try:
        host = (urlparse(u).hostname or "").lower()
    except Exception:
        return ""
    return host[4:] if host.startswith("www.") else host


def domain_matches(email: str, website: str | None) -> bool:
    d, s = email_domain(email), site_domain(website)
    return bool(d and s and d not in GENERIC_DOMAINS and (d == s or d.endswith("." + s)))


def listing(vertical: str, listing_id: int) -> dict | None:
    if vertical not in verticals.VERTICALS:
        return None
    return db.query_one(f"SELECT id, name, city, state, email, website, phone, is_claimed, photo_url "
                        f"FROM {verticals._table(vertical)} WHERE id = %s AND deleted_at IS NULL AND is_active",
                        (listing_id,))


def owned_by(email: str) -> list[dict]:
    """All listings this email owns: claimed through any method, or self-added (listing email matches)."""
    owned: dict[tuple, dict] = {}
    cols = "id, name, city, state, photo_url, is_featured, featured_until, is_active, is_claimed"
    for c in db.query("SELECT vertical, record_id FROM claims WHERE lower(owner_email) = lower(%s) "
                      "AND status = 'claimed'", (email,)):
        v = c["vertical"]
        if v not in verticals.VERTICALS:
            continue
        r = db.query_one(f"SELECT {cols} FROM {verticals._table(v)} WHERE id = %s AND deleted_at IS NULL",
                         (c["record_id"],))
        if r:
            owned[(v, r["id"])] = {"vertical": v, **r}
    for v, cfg in verticals.VERTICALS.items():
        try:
            for r in db.query(f"SELECT {cols} FROM {cfg['table']} WHERE lower(email) = lower(%s) "
                              f"AND deleted_at IS NULL", (email,)):
                owned[(v, r["id"])] = {"vertical": v, **r}
        except Exception:
            continue
    return list(owned.values())


def owns(email: str, vertical: str, listing_id: int) -> bool:
    return any(o["vertical"] == vertical and o["id"] == listing_id for o in owned_by(email))


def pending_claims(email: str) -> list[dict]:
    """This owner's claims still waiting (proof under review, or an emailed link not yet clicked)."""
    rows = db.query("SELECT id, vertical, record_id, method, status, created_at FROM claims "
                    "WHERE lower(owner_email) = lower(%s) AND status IN ('pending','sent') "
                    "ORDER BY created_at DESC", (email,))
    out = []
    for c in rows:
        if c["vertical"] not in verticals.VERTICALS:
            continue
        r = db.query_one(f"SELECT name, city, state FROM {verticals._table(c['vertical'])} WHERE id = %s",
                         (c["record_id"],))
        if r:
            out.append({**c, **r})
    return out


# ------------------------------------------------------------------------------- the methods
def _grant(vertical: str, listing_id: int, owner_email: str, method: str, note: str | None = None) -> dict:
    """Create a claim and complete it in one step (domain / admin)."""
    claim = outreach.create_claim(listing_id, "form", owner_email, vertical=vertical)
    db.execute("UPDATE claims SET method = %s, note = %s WHERE id = %s", (method, note, claim["id"]))
    res = outreach.verify_claim(claim["token"], owner_email=owner_email)
    return {**res, "method": method}


def claim_by_domain(vertical: str, listing_id: int, owner_email: str) -> dict[str, Any]:
    rec = listing(vertical, listing_id)
    if not rec:
        return {"ok": False, "error": "not_found"}
    if rec.get("is_claimed"):
        return {"ok": False, "error": "already_claimed"}
    if not domain_matches(owner_email, rec.get("website")):
        return {"ok": False, "error": "domain_mismatch"}
    return _grant(vertical, listing_id, owner_email, "domain", f"email domain matches {site_domain(rec['website'])}")


def start_email_claim(vertical: str, listing_id: int, owner_email: str | None) -> dict[str, Any]:
    """Send a one-time link to the address ON FILE for the listing. Returns the claim (with token) so the
    caller can email or, in dev, show the link."""
    rec = listing(vertical, listing_id)
    if not rec:
        return {"ok": False, "error": "not_found"}
    if rec.get("is_claimed"):
        return {"ok": False, "error": "already_claimed"}
    on_file = (rec.get("email") or "").strip()
    if not on_file:
        return {"ok": False, "error": "no_email_on_file"}
    claim = outreach.create_claim(listing_id, "email", on_file, vertical=vertical)
    db.execute("UPDATE claims SET method = 'email', owner_email = %s, status = 'sent' WHERE id = %s",
               (owner_email, claim["id"]))
    link = f"{settings.public_web_url.rstrip('/')}/claim?token={claim['token']}"
    sent = False
    if settings.email_enabled:
        try:
            sent = outreach.send_email(
                on_file, f"Confirm you own {rec['name']} on {settings.platform_name}",
                f"Someone signed in as {owner_email or 'a visitor'} asked to manage {rec['name']} on "
                f"{settings.platform_name}.\n\nIf that is you (or your business), confirm here:\n\n{link}\n\n"
                "If you did not ask for this, ignore this email and nothing changes.")
        except Exception:
            sent = False
    return {"ok": True, "on_file": on_file, "link": link, "sent": sent, "claim_id": claim["id"]}


def store_proof(data: bytes, mime: str) -> str | None:
    """Save an uploaded proof document under uploads/proofs/. Returns the relative path or None."""
    ext = PROOF_MIME.get((mime or "").lower())
    if not ext or not data or len(data) > settings.max_upload_mb * 1024 * 1024:
        return None
    d = pathlib.Path(settings.upload_dir) / PROOF_DIR
    d.mkdir(parents=True, exist_ok=True)
    name = f"{secrets.token_hex(12)}.{ext}"
    (d / name).write_bytes(data)
    return f"{PROOF_DIR}/{name}"


def claim_with_proof(vertical: str, listing_id: int, owner_email: str, proof_path: str,
                     note: str | None) -> dict[str, Any]:
    rec = listing(vertical, listing_id)
    if not rec:
        return {"ok": False, "error": "not_found"}
    if rec.get("is_claimed"):
        return {"ok": False, "error": "already_claimed"}
    claim = outreach.create_claim(listing_id, "form", owner_email, vertical=vertical)
    db.execute("UPDATE claims SET method = 'proof', owner_email = %s, proof_path = %s, note = %s WHERE id = %s",
               (owner_email, proof_path, (note or "")[:500] or None, claim["id"]))
    return {"ok": True, "claim_id": claim["id"]}


# ------------------------------------------------------------------------------- admin
def review_queue(limit: int = 100) -> list[dict]:
    rows = db.query("SELECT id, vertical, record_id, method, status, owner_email, proof_path, note, created_at "
                    "FROM claims ORDER BY (status = 'pending' AND method = 'proof') DESC, created_at DESC LIMIT %s",
                    (limit,))
    for c in rows:
        c["listing_name"] = ""
        if c["vertical"] in verticals.VERTICALS:
            r = db.query_one(f"SELECT name, city, state FROM {verticals._table(c['vertical'])} WHERE id = %s",
                             (c["record_id"],))
            if r:
                c["listing_name"] = r["name"]
                c["city"], c["state"] = r["city"], r["state"]
    return rows


def approve(claim_id: int) -> dict[str, Any]:
    c = db.query_one("SELECT token, owner_email, status FROM claims WHERE id = %s", (claim_id,))
    if not c or c["status"] not in ("pending", "sent"):
        return {"ok": False, "error": "not_pending"}
    res = outreach.verify_claim(c["token"], owner_email=c["owner_email"])
    if res.get("ok"):
        db.execute("UPDATE claims SET reviewed_at = now() WHERE id = %s", (claim_id,))
    return res


def reject(claim_id: int) -> dict[str, Any]:
    db.execute("UPDATE claims SET status = 'revoked', reviewed_at = now() WHERE id = %s AND status IN ('pending','sent')",
               (claim_id,))
    return {"ok": True}


def pending_proof_count() -> int:
    try:
        return int(db.query_one("SELECT count(*) AS n FROM claims WHERE status = 'pending' AND method = 'proof'")["n"])
    except Exception:
        return 0


# ------------------------------------------------------------------------------- messages / leads
def send_message(vertical: str, listing_id: int, *, name: str, email: str, phone: str, body: str,
                 ip: str = "") -> dict[str, Any]:
    rec = listing(vertical, listing_id)
    if not rec:
        return {"ok": False, "error": "not_found"}
    body = (body or "").strip()
    email = (email or "").strip().lower()
    if not body or "@" not in email:
        return {"ok": False, "error": "incomplete"}
    row = db.query_one(
        "INSERT INTO listing_messages (vertical, listing_id, sender_name, sender_email, sender_phone, body, ip_hash) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (vertical, listing_id, (name or "").strip()[:120] or None, email[:200], (phone or "").strip()[:40] or None,
         body[:3000], hashlib.sha256(ip.encode()).hexdigest()[:16] if ip else None))
    # Tell the owner right away when we can.
    to = (rec.get("email") or "").strip()
    if settings.email_enabled and to:
        try:
            outreach.send_email(
                to, f"New customer message for {rec['name']} ({settings.platform_name})",
                f"{(name or 'A visitor').strip()} <{email}>{(' · ' + phone) if phone else ''} wrote:\n\n{body}\n\n"
                f"Reply directly to {email}. All your messages: {settings.public_web_url.rstrip('/')}/account/business")
        except Exception:
            pass
    return {"ok": True, "id": row["id"]}


def messages_for(vertical: str, listing_id: int, limit: int = 50) -> list[dict]:
    return db.query("SELECT * FROM listing_messages WHERE vertical = %s AND listing_id = %s "
                    "ORDER BY created_at DESC LIMIT %s", (vertical, listing_id, limit))


def unread_count(vertical: str, listing_id: int) -> int:
    try:
        return int(db.query_one("SELECT count(*) AS n FROM listing_messages WHERE vertical = %s AND listing_id = %s "
                                "AND status = 'new'", (vertical, listing_id))["n"])
    except Exception:
        return 0


def mark_read(vertical: str, listing_id: int) -> None:
    db.execute("UPDATE listing_messages SET status = 'read', read_at = now() WHERE vertical = %s AND listing_id = %s "
               "AND status = 'new'", (vertical, listing_id))
