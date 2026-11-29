"""Posters by email: people email a poster to a dedicated Gmail inbox; the `post_inbox` agent reads it
every 2 minutes over IMAP (stdlib, an app password, no paid service) and replies from the same inbox.

Rules (the user's Q5 / Q22 answers):
- the sender must be a verified account email -- anyone else gets one "sign up first" reply a day;
- the first image / PDF attachment is the poster; "ends 2026-12-05" / "until Dec 5" in the body
  sets the end date;
- a reply to one of our "[Poster #123]" emails answers that poster's missing question;
- every message is recorded in post_inbound by Message-ID so it is never handled twice;
- auto-replies, bounces and mailing lists are ignored (no reply loops).
"""

from __future__ import annotations

import email
import email.policy
import email.utils
import imaplib
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any

from .. import db, posters
from ..config import settings

_log = logging.getLogger(__name__)
_TAG = re.compile(r"\[Poster #(\d+)\]")
_POSTER_TYPES = ("image/jpeg", "image/png", "image/webp", "image/heic", "image/heif", "application/pdf")


def enabled() -> bool:
    return bool(settings.poster_inbox_enabled and posters.enabled())


def _verified(addr: str) -> bool:
    row = db.query_one("SELECT email_verified FROM users WHERE email = %s", (addr,))
    return bool(row and row.get("email_verified"))


def _is_automatic(msg) -> bool:
    auto = (msg.get("Auto-Submitted") or "no").lower()
    prec = (msg.get("Precedence") or "").lower()
    frm = (msg.get("From") or "").lower()
    return (auto != "no" or prec in ("bulk", "list", "junk") or bool(msg.get("List-Id"))
            or any(x in frm for x in ("mailer-daemon", "postmaster", "no-reply", "noreply")))


def _body_text(msg) -> str:
    part = msg.get_body(preferencelist=("plain",))
    text = ""
    if part is not None:
        try:
            text = part.get_content()
        except Exception:
            text = ""
    elif msg.get_body(preferencelist=("html",)) is not None:
        try:
            text = re.sub(r"<[^>]+>", " ", msg.get_body(preferencelist=("html",)).get_content())
        except Exception:
            text = ""
    # drop the quoted original ("On ... wrote:" and "> " lines) so only the new reply is read
    lines = []
    for ln in text.splitlines():
        if re.match(r"^\s*On .+wrote:\s*$", ln) or ln.strip().startswith("-----Original"):
            break
        if not ln.lstrip().startswith(">"):
            lines.append(ln)
    return "\n".join(lines).strip()[:2000]


def _attachment(msg) -> bytes | None:
    for part in msg.iter_attachments():
        ctype = (part.get_content_type() or "").lower()
        name = (part.get_filename() or "").lower()
        if ctype in _POSTER_TYPES or name.endswith((".heic", ".heif", ".pdf", ".jpg", ".jpeg", ".png", ".webp")):
            try:
                return part.get_payload(decode=True)
            except Exception:
                continue
    return None


def _hints(text: str, state: str | None = None) -> dict[str, Any]:
    m = re.search(r"\b(?:ends?|until|till|end date)[:\s]+([A-Za-z0-9 ,/-]{3,20})", text or "", re.I)
    if not m:
        return {}
    d = posters._parse_date(m.group(1).strip(" ,."))
    return {"end_at": posters._when(d, "23:59", state)} if d else {}


def _reply(to: str, subject: str, body: str, in_reply_to: str | None = None) -> bool:
    """Send from the inbox itself, so the customer's reply comes straight back here."""
    msg = EmailMessage()
    msg["From"] = f"{settings.assistant_name} at {settings.platform_name} <{settings.poster_inbox_address}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg["Auto-Submitted"] = "auto-replied"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)
    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as s:
            s.starttls(context=ssl.create_default_context())
            s.login(settings.poster_inbox_address, settings.poster_inbox_app_password)
            s.send_message(msg)
        return True
    except Exception:
        _log.warning("poster inbox reply failed", exc_info=True)
        return False


def _seen(mid: str) -> bool:
    return bool(db.query_one("SELECT 1 FROM post_inbound WHERE channel = 'email' AND external_id = %s", (mid,)))


def _record(mid: str, sender: str, post_id: int | None) -> None:
    db.execute("INSERT INTO post_inbound (channel, external_id, sender, post_id) VALUES ('email',%s,%s,%s) "
               "ON CONFLICT (channel, external_id) DO NOTHING", (mid, sender, post_id))


def _outcome_text(res: dict[str, Any]) -> tuple[str, str]:
    p = res.get("post") or {}
    tag = f"[Poster #{p.get('id')}]" if p.get("id") else ""
    lines = [res.get("message") or ""]
    if res.get("url"):
        lines.append(res["url"])
    if res.get("question"):
        lines += ["", res["question"], "Just reply to this email with the answer."]
    if p and not res.get("question"):
        try:
            from .. import business_link
            line = business_link.email_line(p)
            if line:
                lines += ["", line]
        except Exception:
            pass
    lines += ["", f"Manage your posters: {settings.public_web_url.rstrip('/')}/account/posts"]
    return f"{tag} {p.get('title') or 'Your poster'}".strip(), "\n".join(lines)


_ERRORS = {
    "daily_limit": f"You've reached today's limit of {settings.posts_daily_limit} new posters — try again tomorrow.",
    "live_limit": f"You already have {settings.posts_live_limit} posters up. End one in My posters to add another.",
    "unsupported_type": "Please attach the poster as a JPG, PNG, WEBP, HEIC photo or a 1-page PDF.",
    "file_too_large": f"That file is too large (max {settings.max_upload_mb} MB).",
    "image_too_small": "That image is too small to read — please send a larger photo.",
    "not_an_image": "I couldn't open that attachment — please send it as a photo or PDF.",
    "vision_unavailable": "Poster reading is switched off right now — please try the website later.",
    "extraction_failed": "I couldn't read that poster — please send a clearer photo or use the website.",
    "vision_error": "The poster reader isn't responding right now — please send it again in a few minutes.",
}


def handle_message(raw: bytes) -> dict[str, Any]:
    """One email -> one outcome. Separate from IMAP so it can be tested with plain bytes."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    mid = (msg.get("Message-ID") or "").strip() or f"nomid:{hash(raw)}"
    if _seen(mid):
        return {"skipped": "seen"}
    sender = email.utils.parseaddr(msg.get("From") or "")[1].strip().lower()
    if not sender or _is_automatic(msg) or sender == settings.poster_inbox_address.lower():
        _record(mid, sender, None)
        return {"skipped": "automatic"}
    subject = msg.get("Subject") or ""
    if not _verified(sender):
        recent = db.query_one("SELECT 1 FROM post_inbound WHERE channel = 'email' AND sender = %s "
                              "AND post_id IS NULL AND created_at > now() - interval '24 hours'", (sender,))
        _record(mid, sender, None)
        if not recent:
            base = settings.public_web_url.rstrip("/")
            _reply(sender, "Please create a free account first",
                   f"Namaste!\n\nTo post a poster by email, this address needs a free "
                   f"{settings.platform_name} account. Sign up (or sign in with Google) here:\n{base}/signup\n\n"
                   "Then just email the poster again.", in_reply_to=mid)
        return {"skipped": "unverified_sender"}
    text = _body_text(msg)
    data = _attachment(msg)
    m = _TAG.search(subject)
    if data is None and m:
        res = posters.answer(int(m.group(1)), sender, text)
        _record(mid, sender, int(m.group(1)))
    elif data is not None:
        res = posters.process(sender, data, channel="email", hints=_hints(text))
        _record(mid, sender, (res.get("post") or {}).get("id"))
    else:
        _record(mid, sender, None)
        _reply(sender, "Attach your poster", "Namaste! Please attach the poster (a photo or a PDF) and send it "
               "again — I'll read it and put it up for you.", in_reply_to=mid)
        return {"skipped": "no_attachment"}
    if not res.get("ok"):
        _reply(sender, f"Re: {subject}"[:120], _ERRORS.get(res.get("error"), "Sorry, that didn't work — "
               "please try the website."), in_reply_to=mid)
        return {"error": res.get("error")}
    subj, body = _outcome_text(res)
    _reply(sender, subj, body, in_reply_to=mid)
    return {"ok": True, "status": res.get("status"), "post_id": res["post"]["id"]}


def poll(limit: int = 20) -> dict[str, Any]:
    """The post_inbox agent's tick."""
    if not enabled():
        return {"skipped": "not_configured"}
    out = {"handled": 0, "errors": 0}
    try:
        box = imaplib.IMAP4_SSL(settings.poster_inbox_imap_host, timeout=30)
    except TypeError:                       # Python < 3.9 signature
        box = imaplib.IMAP4_SSL(settings.poster_inbox_imap_host)
    try:
        box.login(settings.poster_inbox_address, settings.poster_inbox_app_password)
        box.select("INBOX")
        typ, data = box.search(None, "UNSEEN")
        ids = (data[0] or b"").split()[:limit] if typ == "OK" else []
        for num in ids:
            typ, parts = box.fetch(num, "(RFC822)")       # fetching marks it \Seen
            if typ != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            try:
                handle_message(parts[0][1])
                out["handled"] += 1
            except Exception:
                _log.warning("poster inbox message failed", exc_info=True)
                out["errors"] += 1
    finally:
        try:
            box.logout()
        except Exception:
            pass
    return out
