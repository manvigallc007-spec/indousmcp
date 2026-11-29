"""Posters by WhatsApp (Meta's WhatsApp Cloud API).

Free as long as the customer writes first and we answer inside the 24-hour window, so we never send
a business-initiated template: reminders go by WhatsApp only while the window is open, otherwise by
email (posters.remind_due).

  GET  /webhooks/whatsapp   Meta's one-time verification (hub.verify_token)
  POST /webhooks/whatsapp   messages; X-Hub-Signature-256 checked against WHATSAPP_APP_SECRET; the
                            work runs after the 200 so Meta never times out and retries

Linking: Account settings shows a code; the customer sends "LINK 4821" to our number. That proves
they hold the phone and opens the free window. Unlinked numbers get a reply explaining how.
Commands: send a photo/PDF = new poster; EXTEND = extend the latest live poster; anything else
answers the latest poster's open question.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import logging
import random
import re
from typing import Any

import httpx
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from .. import db, posters
from ..config import settings

_log = logging.getLogger(__name__)


def enabled() -> bool:
    return bool(settings.whatsapp_enabled and posters.enabled())


def _graph() -> str:
    return f"https://graph.facebook.com/{(settings.facebook_graph_version or 'v21.0').strip()}"


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.whatsapp_token.strip()}"}


def signature_ok(body: bytes, header: str | None) -> bool:
    secret = (settings.whatsapp_app_secret or "").strip()
    if not secret or not header or not header.startswith("sha256="):
        return False
    want = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, header.split("=", 1)[1])


def send_text(to: str, body: str) -> bool:
    if not settings.whatsapp_enabled:
        return False
    try:
        r = httpx.post(f"{_graph()}/{settings.whatsapp_phone_id.strip()}/messages", headers=_auth(),
                       json={"messaging_product": "whatsapp", "to": to, "type": "text",
                             "text": {"body": body[:4000], "preview_url": True}}, timeout=20.0)
        return r.status_code == 200
    except Exception:
        _log.warning("whatsapp send failed", exc_info=True)
        return False


def _download(media_id: str) -> bytes | None:
    try:
        meta = httpx.get(f"{_graph()}/{media_id}", headers=_auth(), timeout=20.0).json()
        url = meta.get("url")
        if not url or int(meta.get("file_size") or 0) > settings.max_upload_mb * 1024 * 1024:
            return None
        r = httpx.get(url, headers=_auth(), timeout=40.0)
        return r.content if r.status_code == 200 else None
    except Exception:
        _log.warning("whatsapp media download failed", exc_info=True)
        return None


# ------------------------------------------------------------------------------- linking
def link_code_for(email: str) -> dict[str, Any]:
    """The account's current link code (a new one every 30 minutes), or its linked number."""
    email = email.strip().lower()
    row = db.query_one("SELECT * FROM user_phones WHERE email = %s", (email,))
    now = dt.datetime.now(dt.timezone.utc)
    if row and row.get("verified_at"):
        return {"linked": True, "e164": row["e164"]}
    if row and row["code_expires_at"] > now:
        return {"linked": False, "code": row["link_code"]}
    code = f"{random.SystemRandom().randint(0, 999999):06d}"
    db.execute("INSERT INTO user_phones (email, link_code, code_expires_at) VALUES (%s,%s,now() + interval '30 minutes') "
               "ON CONFLICT (email) DO UPDATE SET link_code = EXCLUDED.link_code, "
               "code_expires_at = EXCLUDED.code_expires_at", (email, code))
    return {"linked": False, "code": code}


def unlink(email: str) -> None:
    db.execute("DELETE FROM user_phones WHERE email = %s", (email.strip().lower(),))


def _email_for(wa_id: str) -> str | None:
    row = db.query_one("SELECT email FROM user_phones WHERE e164 = %s AND verified_at IS NOT NULL", (wa_id,))
    return row["email"] if row else None


def notify_if_window(email: str, text: str) -> bool:
    """Message a linked customer only inside the free 24-hour window."""
    if not settings.whatsapp_enabled:
        return False
    row = db.query_one("SELECT e164 FROM user_phones WHERE email = %s AND verified_at IS NOT NULL "
                       "AND last_inbound_at > now() - interval '23 hours'", (email.strip().lower(),))
    return send_text(row["e164"], text) if row else False


# ------------------------------------------------------------------------------- handling
def _outcome(res: dict[str, Any]) -> str:
    if not res.get("ok"):
        return {
            "daily_limit": "You've reached today's poster limit — try again tomorrow.",
            "live_limit": "You already have the maximum number of posters up. End one in My posters first.",
            "unsupported_type": "Please send the poster as a photo or a 1-page PDF.",
            "image_too_small": "That image is too small to read — please send a larger photo.",
            "vision_unavailable": "Poster reading is switched off right now — please try later.",
            "vision_error": "The poster reader isn't responding right now — please send it again in a few minutes.",
        }.get(res.get("error"), "Sorry, I couldn't read that poster. Please send a clearer photo.")
    out = res.get("message") or ""
    if res.get("url"):
        out += f"\n{res['url']}"
    if res.get("question"):
        out += f"\n\n{res['question']}"
    elif res.get("post"):
        try:
            from .. import business_link
            line = business_link.email_line(res["post"])
            if line:
                out += f"\n\n{line}"
        except Exception:
            pass
    return out


def handle_message(m: dict[str, Any]) -> dict[str, Any]:
    """One inbound WhatsApp message (the `messages[]` object Meta sends)."""
    mid, wa_id, mtype = m.get("id") or "", re.sub(r"\D", "", m.get("from") or ""), m.get("type")
    if not mid or not wa_id:
        return {"skipped": "bad"}
    claimed = db.query_one("INSERT INTO post_inbound (channel, external_id, sender) VALUES ('whatsapp',%s,%s) "
                           "ON CONFLICT (channel, external_id) DO NOTHING RETURNING id", (mid, wa_id))
    if not claimed:
        return {"skipped": "seen"}
    text = ((m.get("text") or {}).get("body") or (m.get("image") or {}).get("caption")
            or (m.get("document") or {}).get("caption") or "").strip()
    link = re.match(r"^\s*link\s+(\d{4,6})\s*$", text, re.I)
    if link:
        row = db.query_one("UPDATE user_phones SET e164 = %s, verified_at = now(), last_inbound_at = now() "
                           "WHERE link_code = %s AND code_expires_at > now() AND verified_at IS NULL "
                           "RETURNING email", (wa_id, link.group(1)))
        if row:
            db.execute("DELETE FROM user_phones WHERE e164 = %s AND email <> %s", (wa_id, row["email"]))
            send_text(wa_id, f"✅ Linked! Send me a poster photo any time and I'll put it up on "
                             f"{settings.platform_name}.")
            return {"linked": row["email"]}
        send_text(wa_id, "That code didn't work or has expired — get a fresh one in Account settings.")
        return {"skipped": "bad_code"}
    email = _email_for(wa_id)
    if not email:
        base = settings.public_web_url.rstrip("/")
        send_text(wa_id, f"Namaste! To post posters here, link this number to your free {settings.platform_name} "
                         f"account: sign in at {base}/account/settings and send me the LINK code shown there.")
        return {"skipped": "unlinked"}
    db.execute("UPDATE user_phones SET last_inbound_at = now() WHERE e164 = %s", (wa_id,))
    if mtype in ("image", "document"):
        media = (m.get(mtype) or {}).get("id")
        data = _download(media) if media else None
        if data is None:
            send_text(wa_id, "I couldn't download that file — please try sending it again.")
            return {"error": "download"}
        res = posters.process(email, data, channel="whatsapp")
        db.execute("UPDATE post_inbound SET post_id = %s WHERE id = %s",
                   ((res.get("post") or {}).get("id"), claimed["id"]))
        send_text(wa_id, _outcome(res))
        return {"ok": res.get("ok"), "status": res.get("status")}
    if re.match(r"^\s*extend\b", text, re.I):
        p = db.query_one("SELECT id FROM posts WHERE lower(owner_email) = %s AND status IN ('live','expired') "
                         "ORDER BY coalesce(reminder_sent_at, updated_at) DESC LIMIT 1", (email,))
        if not p:
            send_text(wa_id, "You don't have a poster to extend right now.")
            return {"skipped": "nothing"}
        res = posters.extend(p["id"], email)
        if res.get("ok"):
            e = res["expires_at"]
            send_text(wa_id, f"✅ Extended — it now stays up until {e:%a %b} {e.day}.")
        else:
            send_text(wa_id, "That poster can't be extended (the event may already be over).")
        return {"extended": res.get("ok")}
    open_post = db.query_one("SELECT id FROM posts WHERE lower(owner_email) = %s AND status = 'needs_info' "
                             "ORDER BY updated_at DESC LIMIT 1", (email,))
    if open_post and text:
        res = posters.answer(open_post["id"], email, text)
        send_text(wa_id, _outcome(res))
        return {"answered": res.get("status")}
    send_text(wa_id, "Send me a photo of your poster and I'll put it up. Reply EXTEND to keep your latest "
                     "poster up another 7 days.")
    return {"skipped": "help"}


def _handle_payload(payload: dict) -> None:
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            for m in (change.get("value") or {}).get("messages") or []:
                try:
                    handle_message(m)
                except Exception:
                    _log.warning("whatsapp message failed", exc_info=True)


async def webhook_verify(request: Request) -> Response:
    q = request.query_params
    if (q.get("hub.mode") == "subscribe" and settings.whatsapp_verify_token
            and hmac.compare_digest(q.get("hub.verify_token") or "", settings.whatsapp_verify_token)):
        return PlainTextResponse(q.get("hub.challenge") or "")
    return PlainTextResponse("forbidden", status_code=403)


async def webhook(request: Request) -> Response:
    body = await request.body()
    if not enabled() or not signature_ok(body, request.headers.get("x-hub-signature-256")):
        return PlainTextResponse("forbidden", status_code=403)
    try:
        import json
        payload = json.loads(body)
    except Exception:
        return JSONResponse({"ok": False}, status_code=400)
    return JSONResponse({"ok": True}, background=BackgroundTask(_handle_payload, payload))


routes = [
    Route("/webhooks/whatsapp", webhook_verify, methods=["GET"]),
    Route("/webhooks/whatsapp", webhook, methods=["POST"]),
]
