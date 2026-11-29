"""Community posters: drop a poster in -> Dost reads it -> it is published for up to 7 days.

One pipeline for every channel (web /post, Dost chat, the Gmail inbox, WhatsApp):

    process()      normalise the file (JPG/PNG/WEBP/HEIC/1-page PDF -> WebP, GPS stripped), read it
                   with Gemini vision, store a `posts` row, then _finalize()
    _finalize()    missing title/date/city -> 'needs_info' (Dost asks for them, one at a time);
                   duplicate / off-topic / unsafe / the account's first poster -> 'pending' (Admin ->
                   Posters); otherwise -> publish()
    publish()      'live' for min(owner's end, now + 7 days, the event's own end). Event and class
                   posters also get an `events` row, so /events, Dost's events answer and the MCP
                   event tools show them for free. Adds the text to the knowledge base (vector search
                   for Dost + MCP), pings IndexNow (Bing/Copilot) and queues a Facebook Page share.
    extend()       another 7 days from the later of now / the current expiry, never past the event.
    expire_due()   hourly-ish: live posters past their expiry -> 'expired' (page kept as "ended").

Nothing here raises to a web handler for bad input: results are {"ok": False, "error": code}.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from . import db
from .config import settings

_log = logging.getLogger(__name__)

KINDS = {"event": "Event", "promo": "Business promotion", "class": "Class / recurring",
         "notice": "Community notice"}
CATEGORIES = {
    "festival": "Festival", "garba": "Garba / Dandiya", "music": "Music & Concert",
    "puja": "Puja & Religious", "dance": "Dance & Cultural", "workshop": "Workshop / Class",
    "kids": "Kids & Family", "sports": "Sports / Cricket", "networking": "Networking / Community",
    "promotion": "Business Promotion", "notice": "Notice (Rooms / Jobs / Help)",
}
_KIND_DEFAULT_CAT = {"promo": "promotion", "notice": "notice", "class": "workshop", "event": "networking"}
# events.category words the rest of the site already filters on
_EVENT_CAT = {"festival": "festival", "garba": "garba", "music": "concert", "puja": "puja",
              "dance": "dance", "workshop": "workshop", "kids": "kids", "sports": "sports",
              "networking": "community"}

ALLOWED_EXT = ("jpg", "jpeg", "png", "webp", "heic", "heif", "pdf")
ACCEPT_ATTR = "image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif,application/pdf"
_SUBDIR = "posters"
_MAX_SIDE = 1600

# Words that send a poster to a human no matter what the model says. Kept short and obvious on
# purpose; the vision model's own safety flags do the nuanced work.
_BLOCKLIST = re.compile(
    r"\b(escort|xxx|porn|nude|onlyfans|casino bonus|crypto (?:giveaway|doubler)|guaranteed returns|"
    r"send (?:bitcoin|gift ?cards?)|wire transfer fee|green card guaranteed|visa guaranteed|"
    r"kill|terrorist|jihad)\b", re.I)

FIELD_QUESTIONS = {
    "title": "What's the name of this event or post?",
    "date": "What date is it on? (for example 2026-12-05 or Dec 5)",
    "city": "Which city and state is it in? (for example Edison, NJ) — or say 'online'.",
}

_TZ_BY_STATE = {
    **{s: "America/New_York" for s in "CT DE DC FL GA ME MD MA MI NH NJ NY NC OH PA RI SC VT VA WV IN KY".split()},
    **{s: "America/Chicago" for s in "AL AR IL IA KS LA MN MS MO NE ND OK SD TN TX WI".split()},
    **{s: "America/Denver" for s in "CO ID MT NM UT WY".split()},
    "AZ": "America/Phoenix",
    **{s: "America/Los_Angeles" for s in "CA NV OR WA".split()},
    "AK": "America/Anchorage", "HI": "Pacific/Honolulu",
}


def enabled() -> bool:
    return bool(settings.posts_enabled)


def reading_enabled() -> bool:
    """A vision-capable model is set up (the free Gemini key, as main or backup)."""
    return bool(settings.posts_enabled and settings.flyer_uploads_enabled)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _base() -> str:
    return settings.public_web_url.rstrip("/")


# =============================================================================== file handling
def sniff(data: bytes) -> str | None:
    """The real type from the bytes (never trust the client's MIME type or file name)."""
    if not data:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"heif", b"mif1", b"msf1", b"hevc", b"hevx"):
        return "heic"
    return None


def _register_heif() -> bool:
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        return True
    except Exception:
        return False


def _pdf_first_page_png(data: bytes) -> bytes:
    try:
        import pypdfium2 as pdfium
    except Exception as exc:
        raise ValueError("pdf_unsupported") from exc
    try:
        pdf = pdfium.PdfDocument(data)
        if len(pdf) < 1:
            raise ValueError("not_an_image")
        page = pdf[0]
        w, _h = page.get_size()
        scale = max(1.0, min(4.0, 1600 / max(w, 1)))
        img = page.render(scale=scale).to_pil()
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        pdf.close()
        return buf.getvalue()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("not_an_image") from exc


def normalize_image(data: bytes) -> dict[str, Any]:
    """Validate + re-encode an upload to WebP (max 1600px, EXIF/GPS dropped).

    Returns {"bytes", "w", "h", "sha256"}; raises ValueError(code) on a bad file:
    empty | file_too_large | unsupported_type | not_an_image | image_too_small | image_too_large."""
    from . import photos
    if not data:
        raise ValueError("empty")
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise ValueError("file_too_large")
    kind = sniff(data)
    if kind is None:
        raise ValueError("unsupported_type")
    if kind == "heic" and not _register_heif():
        raise ValueError("unsupported_type")
    src = _pdf_first_page_png(data) if kind == "pdf" else data
    img = photos._decode(src)                      # bomb guard, min size, orientation, RGB
    if max(img.width, img.height) > _MAX_SIDE:
        scale = _MAX_SIDE / max(img.width, img.height)
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                         photos._resample())
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=82, method=4)    # no exif passed through -> GPS gone
    jpg = io.BytesIO()
    small = img
    if max(img.width, img.height) > 1280:
        k = 1280 / max(img.width, img.height)
        small = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), photos._resample())
    small.convert("RGB").save(jpg, format="JPEG", quality=85)
    thumb, share = _variants(img)
    return {"bytes": buf.getvalue(), "jpeg": jpg.getvalue(), "w": img.width, "h": img.height,
            "thumb": thumb, "share": share, "sha256": hashlib.sha256(data).hexdigest()}


# Tiles (board, events, explore, chat) are ~200-260px wide, so a 480px-wide thumbnail covers 2x
# screens at ~20-40KB instead of the ~200-400KB full poster. WhatsApp silently drops a link preview
# whose image is over ~300KB, so shares get their own small JPEG.
_THUMB_W = 480
_SHARE_SIDE = 1200
_SHARE_MAX_BYTES = 290_000


def _variants(img) -> tuple[bytes, bytes]:
    from . import photos
    t = img
    if img.width > _THUMB_W:
        k = _THUMB_W / img.width
        t = img.resize((_THUMB_W, max(1, round(img.height * k))), photos._resample())
    tb = io.BytesIO()
    t.save(tb, format="WEBP", quality=72, method=4)
    s = img
    if max(img.width, img.height) > _SHARE_SIDE:
        k = _SHARE_SIDE / max(img.width, img.height)
        s = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), photos._resample())
    s = s.convert("RGB")
    share = b""
    for q in (82, 72, 62, 52, 42):
        sb = io.BytesIO()
        s.save(sb, format="JPEG", quality=q, optimize=True, progressive=True)
        share = sb.getvalue()
        if len(share) <= _SHARE_MAX_BYTES:
            break
    return tb.getvalue(), share


def variant_path(rel: str, which: str) -> str:
    """posters/abc.webp -> posters/abc.t.webp (thumb) | posters/abc.s.jpg (share)."""
    base = rel.rsplit(".", 1)[0]
    return f"{base}.t.webp" if which == "thumb" else f"{base}.s.jpg"


def _store(webp: bytes, thumb: bytes | None = None, share: bytes | None = None) -> str:
    rel = f"{_SUBDIR}/{uuid.uuid4().hex}.webp"
    dest = Path(settings.upload_dir) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(webp)
    if thumb:
        (Path(settings.upload_dir) / variant_path(rel, "thumb")).write_bytes(thumb)
    if share:
        (Path(settings.upload_dir) / variant_path(rel, "share")).write_bytes(share)
    return rel


def _ensure_variant(rel: str, which: str) -> str | None:
    """The variant's relative path, creating it from the stored poster if missing (posters uploaded
    before variants existed). None when it can't be made -- callers fall back to the full image."""
    root = Path(settings.upload_dir)
    v = variant_path(rel, which)
    if (root / v).is_file():
        return v
    try:
        from PIL import Image
        with Image.open(root / rel) as im:
            im.load()
            thumb, share = _variants(im.convert("RGB"))
        (root / v).write_bytes(thumb if which == "thumb" else share)
        return v
    except Exception:
        return None


def thumb_src(p: dict) -> str:
    """Site-relative src for a poster tile: the small thumbnail, else the full image, else ''."""
    if not p.get("image_path"):
        return ""
    return "/uploads/" + (_ensure_variant(p["image_path"], "thumb") or p["image_path"])


def share_image_url(p: dict) -> str | None:
    """Absolute URL of the <300KB JPEG used for og:image (WhatsApp / Facebook / X previews)."""
    if not p.get("image_path"):
        return None
    return f"{_base()}/uploads/{_ensure_variant(p['image_path'], 'share') or p['image_path']}"


# =============================================================================== reading (vision)
_SYSTEM = (
    "You read a poster or flyer for a US website serving the Indian-American community. Use ONLY what "
    "is printed on the image; never invent a fact. The poster may mix English with Hindi, Telugu, "
    "Tamil, Gujarati, Punjabi, Kannada, Malayalam, Marathi or Bengali.\n"
    "Return STRICT JSON only (no markdown), one object with exactly these keys:\n"
    "kind: one of event | promo | class | notice  (event = a dated gathering; promo = a business "
    "offer, sale or grand opening; class = a recurring class or course; notice = rooms for rent, jobs, "
    "lost & found, a request for help)\n"
    f"category: one of {', '.join(CATEGORIES)}\n"
    "title: a short English title\n"
    "description: 1-3 honest English sentences from what is shown\n"
    "title_orig: the title exactly as printed if it is NOT English, else empty\n"
    "text_orig: all readable printed text in its original language(s), lines separated by \\n\n"
    "lang: ISO 639-1 code of the main non-English language printed, or en\n"
    "start_date (YYYY-MM-DD), start_time (HH:MM 24h), end_date (YYYY-MM-DD), end_time (HH:MM): "
    "empty when not printed. If the year is not printed assume the next upcoming occurrence.\n"
    "recurrence: for classes, e.g. 'Every Saturday 10:00', else empty\n"
    "online: true if it is a virtual / Zoom event, else false\n"
    "venue, address, city, state (2-letter USPS code), phone, email, website, organizer\n"
    "price: entry / ticket price exactly as printed (e.g. Free, $10, $25 adults / $10 kids), else empty\n"
    "ticket_url: a link printed for tickets, RSVP or registration, else empty\n"
    "performers: a list of performer, artist, band, speaker or chief-guest names printed, else []\n"
    "indian_relevance: 0.0-1.0, how clearly this is for or by the Indian / South-Asian community\n"
    "safety: a list with any of adult, violence, hate, political_attack, scam, illegal; empty list "
    "if none\n"
    "confidence: 0.0-1.0, how reliably you could read it\n"
    "Use an empty string for anything not printed.")


def parse_json_reply(raw: str | None) -> dict | None:
    """The first JSON object in a model reply, tolerating ```json fences, a sentence before or after
    it, or a one-element list around it."""
    t = (raw or "").strip()
    if not t:
        return None
    for cand in (t, t[t.find("{"):t.rfind("}") + 1] if "{" in t and "}" in t else ""):
        if not cand:
            continue
        if cand.startswith("```"):
            cand = cand.split("\n", 1)[-1].rsplit("```", 1)[0]
        try:
            val = json.loads(cand)
        except Exception:
            continue
        if isinstance(val, list) and val and isinstance(val[0], dict):
            val = val[0]
        if isinstance(val, dict):
            return val
    return None


def extract(image_bytes: bytes, mime: str = "image/jpeg") -> dict[str, Any]:
    """Read a poster. Never raises: {'error': code} when it can't."""
    from . import assistant
    if not reading_enabled():
        return {"error": "vision_unavailable"}
    raw = assistant.complete_vision(_SYSTEM, "Read this poster and return the JSON.", image_bytes,
                                    mime, json_mode=True)
    if not raw:
        _log.warning("poster reading failed: %s", assistant.VISION_LAST_ERROR or "no reply")
        # the AI service itself failed (bad key, quota, outage) -- not the poster's fault
        return {"error": "vision_error" if assistant.VISION_LAST_ERROR.get("status") is not None
                else "extraction_failed"}
    parsed = parse_json_reply(raw)
    if parsed is None:
        _log.warning("poster reading: reply was not JSON: %r", raw[:300])
        return {"error": "extraction_failed"}
    return parsed


def _s(v: Any, cap: int = 500) -> str | None:
    if v is None:
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s[:cap] or None


def _parse_date(s: Any) -> dt.date | None:
    s = (str(s or "")).strip()
    if not s:
        return None
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        pass
    today = _now().date()
    m = re.match(r"^(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?$", s)
    if m:
        mo, d, y = int(m.group(1)), int(m.group(2)), m.group(3)
        year = int(y) + (2000 if y and len(y) == 2 else 0) if y else today.year
        try:
            out = dt.date(year, mo, d)
        except ValueError:
            return None
        return out if y or out >= today else dt.date(year + 1, mo, d)
    m = re.match(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})?$", s) or \
        re.match(r"^(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s*(\d{4})?$", s)
    if m:
        a, b, y = m.group(1), m.group(2), m.group(3)
        mon_s, day_s = (a, b) if a.isalpha() else (b, a)
        months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
        try:
            mo = months.index(mon_s[:3].lower()) + 1
            year = int(y) if y else today.year
            out = dt.date(year, mo, int(day_s))
        except ValueError:
            return None
        return out if y or out >= today else dt.date(year + 1, mo, int(day_s))
    return None


def _parse_time(s: Any) -> dt.time | None:
    s = (str(s or "")).strip().lower()
    m = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", s)
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    if not (0 <= h < 24 and 0 <= mi < 60):
        return None
    return dt.time(h, mi)


def _tz(state: str | None) -> ZoneInfo:
    return ZoneInfo(_TZ_BY_STATE.get((state or "").upper(), "America/New_York"))


def local(value: Any, state: str | None) -> Any:
    """A stored (UTC) timestamp shown in the US time zone of `state`; naive or non-dates pass through."""
    if isinstance(value, dt.datetime) and value.tzinfo is not None:
        return value.astimezone(_tz(state))
    return value


def _when(date_v: Any, time_v: Any, state: str | None) -> dt.datetime | None:
    d = date_v if isinstance(date_v, dt.date) else _parse_date(date_v)
    if d is None:
        return None
    t = time_v if isinstance(time_v, dt.time) else (_parse_time(time_v) or dt.time(0, 0))
    return dt.datetime.combine(d, t, tzinfo=_tz(state))


def clean(raw: dict[str, Any]) -> dict[str, Any]:
    """Model output -> the `posts` columns (validated, normalised, never trusted)."""
    from .pipeline import clean as rclean
    kind = str(raw.get("kind") or "").strip().lower()
    kind = kind if kind in KINDS else "event"
    cat = str(raw.get("category") or "").strip().lower()
    cat = cat if cat in CATEGORIES else _KIND_DEFAULT_CAT[kind]
    if kind == "promo":
        cat = "promotion"
    elif kind == "notice":
        cat = "notice"
    state = rclean.normalize_state(_s(raw.get("state"), 40))
    state = state if state and len(state) == 2 else None
    online = raw.get("online") in (True, "true", "True", 1, "yes")
    out = {
        "kind": kind, "category": cat,
        "title": _s(raw.get("title"), 140) or "",
        "description": _s(raw.get("description"), 1200),
        "title_orig": _s(raw.get("title_orig"), 200),
        "text_orig": (str(raw.get("text_orig") or "").strip()[:4000] or None),
        "lang": (str(raw.get("lang") or "en").strip().lower()[:5] or "en"),
        "recurrence": _s(raw.get("recurrence"), 120) if kind == "class" else None,
        "online": bool(online),
        "venue": _s(raw.get("venue"), 200), "address": _s(raw.get("address"), 300),
        "city": rclean.normalize_city(_s(raw.get("city"), 80)), "state": state,
        "phone": rclean.normalize_phone(_s(raw.get("phone"), 40)),
        "email": (_s(raw.get("email"), 200) or "").lower() or None,
        "website": _s(raw.get("website"), 300), "organizer": _s(raw.get("organizer"), 200),
    }
    if out["email"] and "@" not in out["email"]:
        out["email"] = None
    if out["website"] and not re.match(r"^https?://", out["website"], re.I) and "." in out["website"]:
        out["website"] = "https://" + out["website"].lstrip("/")
    out["start_at"] = _when(raw.get("start_date"), raw.get("start_time"), state)
    end_date = raw.get("end_date") or (raw.get("start_date") if raw.get("end_time") else None)
    out["end_at"] = _when(end_date, raw.get("end_time") or "23:59", state) if end_date else None
    if out["start_at"] and out["end_at"] and out["end_at"] < out["start_at"]:
        out["end_at"] = None
    return out


# =============================================================================== decisions
def missing_fields(p: dict) -> list[str]:
    miss = []
    if not (p.get("title") or "").strip():
        miss.append("title")
    if p.get("kind") == "event" and not p.get("start_at"):
        miss.append("date")
    if not p.get("online") and not (p.get("city") and p.get("state")):
        miss.append("city")
    return miss


def event_end(p: dict) -> dt.datetime | None:
    """When the thing itself is over (None = no natural end: promos, notices, classes)."""
    if p.get("end_at"):
        return p["end_at"]
    if p.get("kind") == "event" and p.get("start_at"):
        s = p["start_at"]
        return dt.datetime.combine(s.astimezone(_tz(p.get("state"))).date(), dt.time(23, 59),
                                   tzinfo=_tz(p.get("state")))
    return None


def compute_expiry(p: dict, base: dt.datetime | None = None) -> dt.datetime:
    base = base or _now()
    cap = base + dt.timedelta(days=max(1, settings.posts_max_days))
    end = event_end(p)
    return min(cap, end) if end else cap


def dedupe_key(p: dict) -> str:
    from .pipeline import clean as rclean
    day = p["start_at"].date().isoformat() if p.get("start_at") else ""
    return f"{rclean.normalize_name(p.get('title') or '')}@{day}@{(p.get('city') or '').lower()}"


def _limits(email: str) -> tuple[int, int, bool]:
    prof = db.query_one("SELECT post_daily_limit, post_live_limit, trusted_poster FROM user_profiles "
                        "WHERE email = %s", (email,)) or {}
    return (prof.get("post_daily_limit") or settings.posts_daily_limit,
            prof.get("post_live_limit") or settings.posts_live_limit,
            bool(prof.get("trusted_poster")))


def limit_error(email: str) -> str | None:
    daily, live, _ = _limits(email)
    n_day = db.query_one("SELECT count(*) AS n FROM posts WHERE lower(owner_email) = %s "
                         "AND created_at > now() - interval '24 hours' AND status <> 'removed'", (email,))["n"]
    if n_day >= daily:
        return "daily_limit"
    n_live = db.query_one("SELECT count(*) AS n FROM posts WHERE lower(owner_email) = %s "
                          "AND status IN ('live','pending','needs_info')", (email,))["n"]
    if n_live >= live:
        return "live_limit"
    return None


def review_reasons(p: dict) -> list[str]:
    """Why a complete poster must wait for a human (Q25). Empty list = publish instantly."""
    reasons: list[str] = []
    ex = p.get("extracted") or {}
    flags = ex.get("safety") if isinstance(ex.get("safety"), list) else []
    text = " ".join(str(p.get(k) or "") for k in ("title", "description", "text_orig"))
    if [f for f in flags if str(f).strip()] or _BLOCKLIST.search(text):
        reasons.append("unsafe")
    try:
        rel = float(ex.get("indian_relevance", 1.0))
    except (TypeError, ValueError):
        rel = 1.0
    if rel < settings.posts_min_relevance:
        reasons.append("off_topic")
    key = p.get("dedupe_key") or dedupe_key(p)
    if p.get("start_at"):
        dup_post = db.query_one("SELECT id FROM posts WHERE dedupe_key = %s AND id <> %s "
                                "AND status IN ('live','pending')", (key, p["id"]))
        dup_event = db.query_one(
            "SELECT id FROM events WHERE natural_key = %s AND deleted_at IS NULL AND status = 'approved' "
            "AND (post_id IS NULL OR post_id <> %s)", (key, p["id"]))
        if dup_post or dup_event:
            reasons.append("duplicate")
    _, _, trusted = _limits(p["owner_email"])
    trusted = trusted or p["owner_email"].lower() in {
        e.strip().lower() for e in (settings.posts_trusted_emails or "").split(",") if e.strip()}
    if not trusted:
        had_live = db.query_one("SELECT 1 FROM posts WHERE lower(owner_email) = %s AND id <> %s "
                                "AND went_live_at IS NOT NULL LIMIT 1", (p["owner_email"], p["id"]))
        if not had_live:
            reasons.append("first_post")
    if not settings.posts_auto_publish:
        reasons.append("auto_publish_off")
    return reasons


REASON_TEXT = {
    "unsafe": "flagged by the safety check", "off_topic": "may not be Indian-community related",
    "duplicate": "looks like an event that's already listed", "first_post": "first poster from this account",
    "auto_publish_off": "auto-publish is switched off", "past": "the date has already passed",
}


# =============================================================================== storage helpers
_COLS = ("kind", "category", "title", "description", "title_orig", "text_orig", "lang", "start_at",
         "end_at", "recurrence", "online", "venue", "address", "city", "state", "phone", "email",
         "website", "organizer")


def get(post_id: int) -> dict | None:
    return db.query_one("SELECT * FROM posts WHERE id = %s", (post_id,))


def get_owned(post_id: int, email: str) -> dict | None:
    return db.query_one("SELECT * FROM posts WHERE id = %s AND lower(owner_email) = lower(%s) "
                        "AND status <> 'removed'", (post_id, email))


def list_for_owner(email: str, limit: int = 50) -> list[dict]:
    return db.query("SELECT * FROM posts WHERE lower(owner_email) = lower(%s) AND status <> 'removed' "
                    "ORDER BY created_at DESC LIMIT %s", (email, limit))


def slugify(s: str, cap: int = 60) -> str:
    out = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return out[:cap].strip("-") or "post"


def city_slug(p: dict) -> str:
    if p.get("online") and not p.get("city"):
        return "online"
    parts = [p.get("city") or "", p.get("state") or ""]
    return slugify("-".join(x for x in parts if x), 50) or "usa"


def path_for(p: dict) -> str:
    root = "events" if p.get("kind") in ("event", "class") else "posts"
    return f"/{root}/{city_slug(p)}/{p.get('slug') or slugify(p.get('title') or '')}-{p['id']}"


def url_for(p: dict) -> str:
    return _base() + path_for(p)


def image_url(p: dict) -> str | None:
    return f"{_base()}/uploads/{p['image_path']}" if p.get("image_path") else None


def _update(post_id: int, **fields) -> dict:
    for k in ("extracted", "link_suggested"):
        if k in fields and fields[k] is not None:
            fields[k] = Jsonb(fields[k])
    sets = ", ".join(f"{k} = %s" for k in fields)
    return db.query_one(f"UPDATE posts SET {sets}, updated_at = now() WHERE id = %s RETURNING *",
                        [*fields.values(), post_id])


# =============================================================================== intake
def process(owner_email: str, data: bytes, *, channel: str = "web",
            hints: dict | None = None) -> dict[str, Any]:
    """Every channel's entry point. Returns {"ok", "post", "status", "ask", "message"} or
    {"ok": False, "error": code}. Every attempt is logged to post_attempts (Admin -> Posters)."""
    import time as _time
    from . import assistant
    t0 = _time.monotonic()
    assistant.VISION_LAST_ERROR.clear()
    try:
        res = _process(owner_email, data, channel=channel, hints=hints)
    except Exception as exc:                      # never leave the person with a spinner
        _log.exception("poster processing crashed")
        res = {"ok": False, "error": "internal_error", "_detail": f"{type(exc).__name__}: {exc}"[:300]}
    _log_attempt(owner_email, channel, res, _time.monotonic() - t0)
    res.pop("_detail", None)
    return res


def _log_attempt(email: str, channel: str, res: dict, seconds: float) -> None:
    from . import assistant
    try:
        post = res.get("post") or {}
        detail = res.get("_detail")
        if not detail and not res.get("ok"):
            le = assistant.VISION_LAST_ERROR
            if le:
                detail = f"{le.get('endpoint', '')} {le.get('model', '')}: {le.get('status') or ''} {le.get('error', '')}".strip()
        elif post.get("status") == "pending":
            detail = "waiting for review: " + ", ".join(REASON_TEXT.get(r, r) for r in (post.get("review_reason") or "").split(",") if r)
        elif post.get("status") == "needs_info":
            detail = "asked for: " + ", ".join(post.get("missing") or [])
        db.execute("INSERT INTO post_attempts (email, channel, outcome, detail, post_id, seconds) "
                   "VALUES (%s,%s,%s,%s,%s,%s)",
                   ((email or "").lower()[:200], channel, post.get("status") if res.get("ok") else res.get("error"),
                    (detail or "")[:500], post.get("id"), round(seconds, 1)))
    except Exception:
        _log.warning("could not log poster attempt", exc_info=True)


def recent_attempts(limit: int = 30) -> list[dict]:
    return db.query("SELECT * FROM post_attempts ORDER BY created_at DESC LIMIT %s", (limit,))


def self_test() -> dict[str, Any]:
    """Read a generated test poster with the configured AI models; says exactly what failed.
    Used by `cli poster-check` and the Admin -> Posters "Test poster reading" button. No keys shown."""
    import datetime as _dt
    import time as _time

    from PIL import Image, ImageDraw

    from . import assistant
    img = Image.new("RGB", (800, 1000), (255, 255, 255))
    d = ImageDraw.Draw(img)
    day = _dt.date.today() + _dt.timedelta(days=10)
    for i, line in enumerate(["DIWALI MELA", f"{day:%B} {day.day}, {day.year}  6 PM", "Edison Community Center",
                              "Edison, NJ", "Food stalls - Garba - Fireworks"]):
        d.text((60, 120 + i * 120), line, fill=(0, 0, 0), font_size=56)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    out: dict[str, Any] = {
        "reading_enabled": reading_enabled(),
        "endpoints": [{"name": e["name"], "provider": e["provider"], "model": e["model"]}
                      for e in assistant._vision_endpoints()]}
    t0 = _time.monotonic()
    raw = assistant.complete_vision(_SYSTEM, "Read this poster and return the JSON.", buf.getvalue(),
                                    "image/jpeg", json_mode=True)
    out["seconds"] = round(_time.monotonic() - t0, 1)
    out["reply_start"] = (raw or "")[:400]
    out["parsed"] = parse_json_reply(raw)
    out["last_error"] = dict(assistant.VISION_LAST_ERROR)
    out["status"] = "ok" if out["parsed"] else "failed"
    return out


def _process(owner_email: str, data: bytes, *, channel: str = "web",
             hints: dict | None = None) -> dict[str, Any]:
    email = (owner_email or "").strip().lower()
    if not enabled():
        return {"ok": False, "error": "disabled"}
    if not email:
        return {"ok": False, "error": "needs_login"}
    if not reading_enabled():
        return {"ok": False, "error": "vision_unavailable"}
    lim = limit_error(email)
    if lim:
        return {"ok": False, "error": lim}
    try:
        img = normalize_image(data)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    same = db.query_one("SELECT * FROM posts WHERE lower(owner_email) = %s AND image_sha256 = %s "
                        "AND status NOT IN ('removed','rejected','expired') ORDER BY id DESC LIMIT 1",
                        (email, img["sha256"]))
    if same:
        return _result(same, already=True)
    raw = extract(img["jpeg"])
    if raw.get("error"):
        return {"ok": False, "error": raw["error"]}
    rel = _store(img["bytes"], img.get("thumb"), img.get("share"))
    return _create(email, channel, rel, img["w"], img["h"], img["sha256"], raw, hints)


def _create(email: str, channel: str, rel: str, w: int, h: int, sha: str, raw: dict,
            hints: dict | None = None) -> dict[str, Any]:
    """Insert an already-read poster for `email` and decide its status."""
    fields = clean(raw)
    for k, v in (hints or {}).items():            # e.g. an end date typed in the email body
        if k in _COLS and v not in (None, ""):
            fields[k] = v
    row = db.query_one(
        f"INSERT INTO posts (owner_email, channel, image_path, image_w, image_h, image_sha256, "
        f"extracted, slug, {', '.join(_COLS)}) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,"
        f"{', '.join(['%s'] * len(_COLS))}) RETURNING *",
        [email, channel if channel in ("web", "chat", "email", "whatsapp") else "web", rel, w,
         h, sha, Jsonb(raw), slugify(fields.get("title") or ""),
         *[fields.get(c) for c in _COLS]])
    return _result(_finalize(row))


# ---- guests: read the poster BEFORE asking anyone to sign in ("post first, sign in after").
# The read result is kept as a draft file (never public, never in the DB) keyed by a random token that
# lives in the visitor's session; signing in then publishes it with no second AI call.
_DRAFT_DIR = "poster_drafts"
_DRAFT_TTL_S = 48 * 3600


def _draft_file(token: str) -> Path | None:
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", token):
        return None
    return Path(settings.upload_dir) / _DRAFT_DIR / f"{token}.json"


def _clean_drafts() -> None:
    import time as _time
    d = Path(settings.upload_dir) / _DRAFT_DIR
    if not d.is_dir():
        return
    cutoff = _time.time() - _DRAFT_TTL_S
    for f in d.glob("*.json"):
        try:
            if f.stat().st_mtime < cutoff:
                rel = json.loads(f.read_text(encoding="utf-8")).get("rel")
                if rel:
                    for r in (rel, variant_path(rel, "thumb"), variant_path(rel, "share")):
                        (Path(settings.upload_dir) / r).unlink(missing_ok=True)
                f.unlink(missing_ok=True)
        except Exception:
            pass


def preview(data: bytes, *, channel: str = "web") -> dict[str, Any]:
    """Read a poster for a visitor who isn't signed in. Returns {"ok", "guest", "token", "preview"}
    or {"ok": False, "error"}. Logged to post_attempts as account 'guest'."""
    import secrets
    import time as _time
    from . import assistant
    t0 = _time.monotonic()
    assistant.VISION_LAST_ERROR.clear()
    try:
        res = _preview(data)
    except Exception as exc:
        _log.exception("poster preview crashed")
        res = {"ok": False, "error": "internal_error", "_detail": f"{type(exc).__name__}: {exc}"[:300]}
    if res.get("ok"):
        token = secrets.token_urlsafe(24)
        f = _draft_file(token)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(res.pop("_draft")), encoding="utf-8")
        res["token"] = token
        _clean_drafts()
    log = dict(res)
    if res.get("ok"):
        log = {"ok": False, "error": "preview", "_detail": "read OK, waiting for sign-in: " + (res["preview"]["title"] or "")}
    _log_attempt("guest", channel, log, _time.monotonic() - t0)
    res.pop("_detail", None)
    return res


def _preview(data: bytes) -> dict[str, Any]:
    if not enabled():
        return {"ok": False, "error": "disabled"}
    if not reading_enabled():
        return {"ok": False, "error": "vision_unavailable"}
    try:
        img = normalize_image(data)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    raw = extract(img["jpeg"])
    if raw.get("error"):
        return {"ok": False, "error": raw["error"]}
    rel = _store(img["bytes"], img.get("thumb"), img.get("share"))
    f = clean(raw)
    shown = {**f, "extracted": raw}
    tz = _tz(f.get("state"))
    when = ""
    if f.get("start_at"):
        s = f["start_at"].astimezone(tz)
        when = f"{s:%a %b} {s.day}, {s.year}" + (" · " + s.strftime("%I:%M %p").lstrip("0") if s.time() != dt.time(0) else "")
    elif f.get("recurrence"):
        when = f["recurrence"]
    where = ", ".join(x for x in (f.get("venue"), f.get("city"), f.get("state")) if x) or ("Online" if f.get("online") else "")
    return {"ok": True, "guest": True,
            "_draft": {"rel": rel, "w": img["w"], "h": img["h"], "sha": img["sha256"], "raw": raw},
            "preview": {"title": f.get("title") or "", "kind_key": f["kind"], "category_key": f["category"],
                        "kind": KINDS.get(f["kind"], ""),
                        "category": CATEGORIES.get(f["category"], ""), "when": when, "where": where,
                        "description": f.get("description") or "", "price": extras(shown)["price"] or "",
                        "missing": missing_fields(f), "image": "/uploads/" + variant_path(rel, "thumb")}}


def claim(token: str, owner_email: str, *, channel: str = "web") -> dict[str, Any]:
    """Publish a guest's draft under the account they just signed in with (no second AI read)."""
    import time as _time
    t0 = _time.monotonic()
    email = (owner_email or "").strip().lower()
    f = _draft_file(token)
    try:
        d = json.loads(f.read_text(encoding="utf-8")) if f and f.is_file() else None
    except Exception:
        d = None
    if not email:
        return {"ok": False, "error": "needs_login"}
    if not d:
        return {"ok": False, "error": "draft_expired"}
    try:
        if not enabled():
            res = {"ok": False, "error": "disabled"}
        elif (lim := limit_error(email)):
            res = {"ok": False, "error": lim}
        else:
            same = db.query_one("SELECT * FROM posts WHERE lower(owner_email) = %s AND image_sha256 = %s "
                                "AND status NOT IN ('removed','rejected','expired') ORDER BY id DESC LIMIT 1",
                                (email, d["sha"]))
            res = (_result(same, already=True) if same else
                   _create(email, channel, d["rel"], d["w"], d["h"], d["sha"], d["raw"]))
    except Exception as exc:
        _log.exception("poster claim crashed")
        res = {"ok": False, "error": "internal_error", "_detail": f"{type(exc).__name__}: {exc}"[:300]}
    if res.get("ok"):
        f.unlink(missing_ok=True)
    _log_attempt(email, channel, res, _time.monotonic() - t0)
    res.pop("_detail", None)
    return res


def _finalize(p: dict) -> dict:
    """Decide what a poster's status should be now and apply it."""
    miss = missing_fields(p)
    key = dedupe_key(p)
    slug = slugify(p.get("title") or "")
    if miss:
        return _update(p["id"], status="needs_info", missing=miss, dedupe_key=key, slug=slug)
    end = event_end(p)
    if end and end < _now():
        return _update(p["id"], status="needs_info", missing=["date"], dedupe_key=key, slug=slug,
                       review_reason="past")
    p = _update(p["id"], missing=[], dedupe_key=key, slug=slug)
    reasons = review_reasons(p)
    if reasons:
        was_live = p["status"] == "live"
        p = _update(p["id"], status="pending", review_reason=",".join(reasons))
        if was_live:
            _hide_everywhere(p)
        return p
    return publish(p)


def _result(p: dict, already: bool = False) -> dict[str, Any]:
    ask = next((f for f in (p.get("missing") or []) if f in FIELD_QUESTIONS), None)
    msg = describe_status(p)
    if already:
        msg = "You've already sent this poster. " + msg
    return {"ok": True, "post": p, "status": p["status"], "ask": ask,
            "question": (("That date looks like it has already passed. " if p.get("review_reason") == "past"
                          and ask == "date" else "") + FIELD_QUESTIONS[ask]) if ask else None,
            "message": msg, "url": url_for(p) if p["status"] == "live" else None}


def describe_status(p: dict) -> str:
    title = p.get("title") or "your poster"
    if p["status"] == "live":
        e = p["expires_at"].astimezone(_tz(p.get("state")))
        return (f"🎉 “{title}” is live until {e:%a %b} {e.day}. "
                f"I'll email you a day before it ends so you can extend it another "
                f"{settings.posts_max_days} days.")
    if p["status"] == "pending":
        why = ", ".join(REASON_TEXT.get(r, r) for r in (p.get("review_reason") or "").split(",") if r)
        return (f"Thanks! “{title}” is with our team for a quick check ({why}). "
                "I'll email you as soon as it's live.")
    if p["status"] == "needs_info":
        return f"I read “{title}”, but I need a little more before it can go live."
    if p["status"] == "expired":
        return f"“{title}” has ended. You can extend it another 7 days from My posts."
    return f"“{title}” is {p['status']}."


# =============================================================================== answers / edits
_ANSWER_SYSTEM = (
    "A user is answering a question about their poster. Return STRICT JSON only with any of these "
    "keys you can fill from their reply (omit the rest): title, start_date (YYYY-MM-DD), start_time "
    "(HH:MM 24h), end_date (YYYY-MM-DD), city, state (2-letter USPS code), venue, address, online "
    "(true/false). Today is {today}.")


def _heuristic_answer(missing: list[str], text: str) -> dict[str, Any]:
    from .pipeline import clean as rclean
    out: dict[str, Any] = {}
    t = (text or "").strip()
    if not t:
        return out
    if "date" in missing:
        m = re.search(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?|"
                      r"[A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s*\d{4})?|"
                      r"\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}(?:,?\s*\d{4})?", t)
        if m and _parse_date(m.group(0)):
            out["start_date"] = _parse_date(m.group(0)).isoformat()
        tm = re.search(r"\b(\d{1,2}(?::\d{2})?\s*(?:am|pm))\b", t, re.I)
        if tm:
            out["start_time"] = tm.group(1)
    if "city" in missing:
        if re.search(r"\b(online|zoom|virtual)\b", t, re.I):
            out["online"] = True
        m = re.search(r"([A-Za-z][A-Za-z .'-]{1,40}?)[,\s]+([A-Za-z]{2}|[A-Za-z][a-z]+(?: [A-Za-z][a-z]+)?)\s*$", t)
        if m:
            st = rclean.normalize_state(m.group(2))
            if st and len(st) == 2:
                out["city"], out["state"] = m.group(1).strip(" ,"), st
    if "title" in missing and not out:
        out["title"] = t[:140]
    return out


def answer(post_id: int, owner_email: str, text: str) -> dict[str, Any]:
    """Fill a poster's missing fields from a free-text reply (chat, email, WhatsApp)."""
    from . import assistant
    from .onboard import _strip_json
    p = get_owned(post_id, owner_email)
    if not p:
        return {"ok": False, "error": "not_found"}
    miss = list(p.get("missing") or []) or missing_fields(p)
    if p["status"] != "needs_info" or not miss:
        return _result(p)
    parsed: dict[str, Any] = {}
    raw = assistant.complete_text(_ANSWER_SYSTEM.format(today=_now().date().isoformat()),
                                  f"Missing: {', '.join(miss)}\nReply: {text[:500]}")
    if raw:
        try:
            parsed = json.loads(_strip_json(raw))
            parsed = parsed if isinstance(parsed, dict) else {}
        except Exception:
            parsed = {}
    for k, v in _heuristic_answer(miss, text).items():
        parsed.setdefault(k, v)
    return update_fields(post_id, owner_email, parsed, from_answer=True)


def update_fields(post_id: int, owner_email: str, raw: dict[str, Any], *,
                  from_answer: bool = False) -> dict[str, Any]:
    """Owner edits (web form) and chat/email/WhatsApp answers. Re-runs every check (Q27)."""
    from .pipeline import clean as rclean
    p = get_owned(post_id, owner_email)
    if not p:
        return {"ok": False, "error": "not_found"}
    if p["status"] in ("rejected",):
        return {"ok": False, "error": "locked"}
    upd: dict[str, Any] = {}
    for k in ("title", "description", "venue", "address", "organizer", "website", "phone", "recurrence"):
        if k in raw and raw[k] is not None and (not from_answer or str(raw[k]).strip()):
            upd[k] = _s(raw[k], 1200 if k == "description" else 300)
    if raw.get("kind") in KINDS:
        upd["kind"] = raw["kind"]
    if raw.get("category") in CATEGORIES:
        upd["category"] = raw["category"]
    if "city" in raw and str(raw.get("city") or "").strip():
        upd["city"] = rclean.normalize_city(_s(raw["city"], 80))
    if "state" in raw and str(raw.get("state") or "").strip():
        st = rclean.normalize_state(_s(raw["state"], 40))
        if st and len(st) == 2:
            upd["state"] = st
    if "online" in raw and raw["online"] not in (None, ""):
        upd["online"] = raw["online"] in (True, "true", "on", "1", 1, "yes")
    state = upd.get("state", p.get("state"))
    if str(raw.get("start_date") or "").strip():
        s = _when(raw["start_date"], raw.get("start_time")
                  or (p["start_at"].astimezone(_tz(state)).time() if p.get("start_at") else None), state)
        if s:
            upd["start_at"] = s
    elif str(raw.get("start_time") or "").strip() and p.get("start_at"):
        s = _when(p["start_at"].astimezone(_tz(state)).date(), raw["start_time"], state)
        if s:
            upd["start_at"] = s
    if "end_date" in raw:
        upd["end_at"] = _when(raw["end_date"], raw.get("end_time") or "23:59", state) \
            if str(raw.get("end_date") or "").strip() else (None if not from_answer else p.get("end_at"))
    kind = upd.get("kind", p["kind"])
    if kind == "promo":
        upd["category"] = "promotion"
    elif kind == "notice":
        upd["category"] = "notice"
    if upd:
        p = _update(post_id, **upd, review_reason=None)
    if p["status"] in ("needs_info", "live", "pending"):
        # an owner edit can't approve itself past a human hold, but a fixed duplicate/date can clear
        p = _finalize(p)
    if p["status"] == "live":
        _sync_everywhere(p)
    return _result(p)


# =============================================================================== publish / hide
def publish(p: dict, *, base: dt.datetime | None = None) -> dict:
    now = _now()
    first = p.get("went_live_at") is None
    exp = p.get("expires_at") if (p["status"] == "live" and p.get("expires_at") and p["expires_at"] > now) \
        else compute_expiry(p, base)
    cap = event_end(p)
    if cap and exp > cap:
        exp = cap
    p = _update(p["id"], status="live", expires_at=exp, ended_at=None,
                went_live_at=p.get("went_live_at") or now, review_reason=None,
                fb_state=(p.get("fb_state") or ("queued" if settings.posts_fb_autopost else None)))
    try:
        from . import business_link
        p = business_link.suggest(p)
        business_link.sync_offer(p)
    except Exception:
        _log.warning("business link failed for poster %s", p["id"], exc_info=True)
    _sync_everywhere(p)
    if first:
        _notify_owner_live(p)
    return p


def _event_record(p: dict) -> dict:
    start = p.get("start_at") or p.get("went_live_at") or _now()
    end = p.get("end_at")
    if p["kind"] == "class":
        end = p.get("expires_at")       # classes stay "upcoming" for as long as the poster is live
    desc = p.get("description") or ""
    if p.get("recurrence"):
        desc = f"{p['recurrence']}. {desc}".strip()
    return {
        "natural_key": f"post:{p['id']}", "name": p["title"], "description": desc[:1200] or None,
        "category": _EVENT_CAT.get(p["category"], "community"), "organizer": p.get("organizer"),
        "venue_name": p.get("venue") or ("Online" if p.get("online") else None), "start_at": start,
        "end_at": end, "address_full": p.get("address"), "city": p.get("city"), "state": p.get("state"),
        "lat": p.get("lat"), "lng": p.get("lng"), "phone": p.get("phone"), "website": p.get("website"),
        "festival_specials": (p.get("description") or "")[:500] or None, "source_name": "poster",
        "source_url": url_for(p), "source_id": str(p["id"]), "confidence_score": 0.9,
    }


def _sync_event(p: dict) -> None:
    from .events import pipeline as epipe
    from .pipeline.ingest import _adapt
    if p["kind"] not in ("event", "class"):
        if p.get("event_id"):
            db.execute("UPDATE events SET is_active = false, updated_at = now() WHERE id = %s", (p["event_id"],))
        return
    rec = _event_record(p)
    cols = list(rec)
    existing = db.query_one("SELECT id, version FROM events WHERE natural_key = %s", (rec["natural_key"],))
    if existing:
        row = db.query_one(
            f"UPDATE events SET {', '.join(f'{c} = %s' for c in cols)}, status = 'approved', "
            f"is_active = true, deleted_at = NULL, post_id = %s, version = version + 1, "
            f"updated_at = now(), last_seen_at = now() WHERE id = %s RETURNING *",
            [_adapt(rec[c]) for c in cols] + [p["id"], existing["id"]])
    else:
        row = db.query_one(
            f"INSERT INTO events ({', '.join(cols)}, status, post_id, last_seen_at) VALUES "
            f"({', '.join(['%s'] * len(cols))}, 'approved', %s, now()) RETURNING *",
            [_adapt(rec[c]) for c in cols] + [p["id"]])
    try:
        epipe._snapshot(row, "poster")
    except Exception:
        _log.warning("event snapshot failed for post %s", p["id"], exc_info=True)
    if p.get("event_id") != row["id"]:
        db.execute("UPDATE posts SET event_id = %s WHERE id = %s", (row["id"], p["id"]))
        p["event_id"] = row["id"]


def extras(p: dict) -> dict[str, Any]:
    """Price, ticket link and performers read from the poster (kept in `extracted`; never trusted)."""
    ex = p.get("extracted") if isinstance(p.get("extracted"), dict) else {}
    price = _s(ex.get("price"), 120)
    url = _s(ex.get("ticket_url"), 300)
    if url and not re.match(r"^https?://", url, re.I):
        url = ("https://" + url.lstrip("/")) if "." in url and " " not in url else None
    perf = ex.get("performers")
    perf = [str(x).strip()[:120] for x in perf if str(x).strip()][:12] if isinstance(perf, list) else []
    return {"price": price, "ticket_url": url, "performers": perf}


def price_value(price: str | None) -> float | None:
    """The lowest number in a printed price ('$25 adults / $10 kids' -> 10.0, 'Free' -> 0.0)."""
    if not price:
        return None
    if re.search(r"\bfree\b", price, re.I):
        return 0.0
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", price)]
    return min(nums) if nums else None


def kb_text(p: dict) -> str:
    parts = [p.get("title"), KINDS.get(p["kind"]), CATEGORIES.get(p["category"]), p.get("description")]
    if p.get("start_at"):
        tz = _tz(p.get("state"))
        parts.append("When: " + p["start_at"].astimezone(tz).strftime("%A %B %d %Y %I:%M %p")
                     + (f" to {p['end_at'].astimezone(tz).strftime('%A %B %d %Y %I:%M %p')}" if p.get("end_at") else ""))
    if p.get("recurrence"):
        parts.append(f"Schedule: {p['recurrence']}")
    loc = ", ".join(x for x in (p.get("venue"), p.get("address"), p.get("city"), p.get("state")) if x)
    parts.append(f"Where: {loc}" if loc else ("Where: online" if p.get("online") else None))
    if p.get("organizer"):
        parts.append(f"Organizer: {p['organizer']}")
    try:
        org = org_for(p.get("owner_email"))
    except Exception:
        org = None
    if org and (org["org_name"] or "").lower() != (p.get("organizer") or "").lower():
        parts.append(f"Posted by: {org['org_name']}")
    x = extras(p)
    if x["price"]:
        parts.append(f"Price: {x['price']}")
    if x["performers"]:
        parts.append("Featuring: " + ", ".join(x["performers"]))
    if p.get("text_orig"):
        lbl = "Poster text" if (p.get("lang") or "en") == "en" else f"Original text ({p['lang']})"
        parts.append(f"{lbl}: {p['text_orig']}")
    return "\n".join(str(x) for x in parts if x)


def _sync_kb(p: dict, active: bool) -> None:
    from . import knowledge
    try:
        if active:
            res = knowledge.upsert_document(source_type="post", source_ref=str(p["id"]), content=kb_text(p),
                                            vertical="posts", title=p.get("title"), url=url_for(p),
                                            lang=p.get("lang") or "en")
            if res.get("document_id"):
                knowledge.set_active(res["document_id"], True)
        else:
            row = db.query_one("SELECT id FROM kb_documents WHERE source_type = 'post' AND source_ref = %s",
                               (str(p["id"]),))
            if row:
                knowledge.set_active(row["id"], False)
    except Exception:
        _log.warning("knowledge sync failed for post %s", p["id"], exc_info=True)


def _geo(p: dict) -> dict:
    if p.get("lat") is not None or p.get("online") or not p.get("city"):
        return p
    try:
        from . import geocode
        pt = geocode.coords_for(p.get("address"), p.get("city"), p.get("state"))
    except Exception:
        pt = None
    if pt:
        p = _update(p["id"], lat=pt[0], lng=pt[1])
    return p


def _ping(p: dict) -> None:
    try:
        from . import indexnow
        indexnow.submit([url_for(p), _base() + "/events"])
    except Exception:
        pass


def _sync_everywhere(p: dict) -> None:
    p = _geo(p)
    _sync_event(p)
    _sync_kb(p, True)
    _ping(p)


def _hide_everywhere(p: dict) -> None:
    if p.get("event_id"):
        db.execute("UPDATE events SET is_active = false, updated_at = now() WHERE id = %s", (p["event_id"],))
    _sync_kb(p, False)
    _ping(p)


def hide(p: dict, status: str, note: str | None = None) -> dict:
    p = _update(p["id"], status=status, ended_at=_now(),
                **({"review_reason": note} if note is not None else {}))
    _hide_everywhere(p)
    try:
        from . import business_link
        business_link.sync_offer(p)
    except Exception:
        pass
    return p


# =============================================================================== lifetime
def extend(post_id: int, owner_email: str) -> dict[str, Any]:
    p = get_owned(post_id, owner_email)
    if not p:
        return {"ok": False, "error": "not_found"}
    if p["status"] not in ("live", "expired"):
        return {"ok": False, "error": "not_extendable"}
    now = _now()
    end = event_end(p)
    if end and end <= now:
        return {"ok": False, "error": "event_over"}
    cur = p.get("expires_at") or now
    new = max(now, cur) + dt.timedelta(days=max(1, settings.posts_max_days))
    if end and new > end:
        new = end
    if p["status"] == "live" and p.get("expires_at") and new <= p["expires_at"]:
        return {"ok": False, "error": "already_max", "expires_at": p["expires_at"]}
    was_expired = p["status"] == "expired"
    p = _update(p["id"], expires_at=new, extend_count=(p.get("extend_count") or 0) + 1,
                reminder_sent_at=None, status="live", ended_at=None)
    if was_expired:
        _sync_everywhere(p)
    try:
        from . import business_link
        business_link.sync_offer(p)
    except Exception:
        pass
    return {"ok": True, "post": p, "expires_at": new}


def end_now(post_id: int, owner_email: str) -> dict[str, Any]:
    p = get_owned(post_id, owner_email)
    if not p:
        return {"ok": False, "error": "not_found"}
    return {"ok": True, "post": hide(p, "expired")}


def delete(post_id: int, owner_email: str) -> dict[str, Any]:
    """Owner delete: hidden everywhere, the knowledge-base copy removed, the image file deleted."""
    p = get_owned(post_id, owner_email)
    if not p:
        return {"ok": False, "error": "not_found"}
    hide(p, "removed")
    db.execute("DELETE FROM kb_documents WHERE source_type = 'post' AND source_ref = %s", (str(p["id"]),))
    if p.get("event_id"):
        db.execute("UPDATE events SET deleted_at = now() WHERE id = %s", (p["event_id"],))
    if p.get("image_path"):
        for rel in (p["image_path"], variant_path(p["image_path"], "thumb"), variant_path(p["image_path"], "share")):
            try:
                (Path(settings.upload_dir) / rel).unlink(missing_ok=True)
            except Exception:
                pass
        db.execute("UPDATE posts SET image_path = NULL WHERE id = %s", (p["id"],))
    return {"ok": True}


def expire_due() -> dict[str, int]:
    """Take down posters whose time is up -- except weekly auto-repeat ones from a verified owner,
    which roll on another week (never past the event itself)."""
    from . import business_link
    rows = db.query("SELECT * FROM posts WHERE status = 'live' AND expires_at <= now()")
    expired = repeated = 0
    for p in rows:
        if business_link.should_repeat(p):
            new = max(_now(), p["expires_at"]) + dt.timedelta(days=max(1, settings.posts_max_days))
            end = event_end(p)
            if end and new > end:
                new = end
            p = _update(p["id"], expires_at=new, extend_count=(p.get("extend_count") or 0) + 1,
                        reminder_sent_at=None)
            business_link.sync_offer(p)
            repeated += 1
            continue
        hide(p, "expired")
        expired += 1
    return {"expired": expired, "repeated": repeated}


def extend_token(p: dict) -> str:
    from .web.auth import make_action_token
    return make_action_token(f"{p['id']}:{p['owner_email']}", "post_extend", ttl_minutes=60 * 24 * 14)


def read_extend_token(token: str) -> tuple[int, str] | None:
    from .web.auth import verify_action_token
    raw = verify_action_token(token or "", "post_extend")
    if not raw or ":" not in raw:
        return None
    pid, email = raw.split(":", 1)
    try:
        return int(pid), email
    except ValueError:
        return None


def _send(to: str, subject: str, body: str) -> bool:
    try:
        from .pipeline.outreach import send_email
        return bool(send_email(to, subject, body))
    except Exception:
        _log.warning("poster email to owner failed", exc_info=True)
        return False


def _share_lines(p: dict) -> str:
    from urllib.parse import quote
    u = url_for(p)
    return (f"Share it:\n  WhatsApp: https://wa.me/?text={quote(p['title'] + ' ' + u)}\n"
            f"  Facebook: https://www.facebook.com/sharer/sharer.php?u={quote(u)}\n")


def _notify_owner_live(p: dict) -> None:
    exp = p["expires_at"].astimezone(_tz(p.get("state"))).strftime("%A %B %d")
    body = (f"Namaste!\n\nYour poster “{p['title']}” is live on {settings.platform_name}:\n{url_for(p)}\n\n"
            f"It stays up until {exp}. We'll email you a day before so you can extend it another "
            f"{settings.posts_max_days} days with one click.\n\n{_share_lines(p)}\n"
            f"Edit or end it any time: {_base()}/account/posts\n")
    try:
        from . import business_link
        line = business_link.email_line(p)
        if line:
            body += f"\n{line}\n"
    except Exception:
        pass
    _send(p["owner_email"], f"Your poster is live: {p['title']}", body)
    try:
        from .channels import whatsapp
        whatsapp.notify_if_window(p["owner_email"], f"🎉 “{p['title']}” is live: {url_for(p)}")
    except Exception:
        pass


def remind_due() -> dict[str, int]:
    rows = db.query("SELECT * FROM posts WHERE status = 'live' AND reminder_sent_at IS NULL AND NOT auto_repeat "
                    "AND expires_at > now() AND expires_at <= now() + interval '24 hours'")
    sent = 0
    for p in rows:
        end = event_end(p)
        if end and end <= p["expires_at"]:
            # it ends because the event itself is over -- nothing to extend
            db.execute("UPDATE posts SET reminder_sent_at = now() WHERE id = %s", (p["id"],))
            continue
        link = f"{_base()}/posts/extend?t={extend_token(p)}"
        body = (f"Namaste!\n\nYour poster “{p['title']}” comes down tomorrow.\n\n"
                f"Keep it up another {settings.posts_max_days} days (one click):\n{link}\n\n"
                f"View it: {url_for(p)}\nManage your posters: {_base()}/account/posts\n")
        try:
            from . import business_link
            line = business_link.email_line(p)
            if line:
                body += f"\n{line}\n"
        except Exception:
            pass
        _send(p["owner_email"], f"Extend your poster? {p['title']}", body)
        try:
            from .channels import whatsapp
            whatsapp.notify_if_window(p["owner_email"],
                                      f"⏰ “{p['title']}” comes down tomorrow. Reply EXTEND to keep it up "
                                      f"another {settings.posts_max_days} days.")
        except Exception:
            pass
        db.execute("UPDATE posts SET reminder_sent_at = now() WHERE id = %s", (p["id"],))
        sent += 1
    return {"reminded": sent}


# =============================================================================== Facebook share
def _fb_caption(p: dict) -> str:
    bits = [f"📢 {p['title']}"]
    if p.get("start_at"):
        bits.append("🗓 " + p["start_at"].astimezone(_tz(p.get("state"))).strftime("%a %b %d, %I:%M %p")
                    .replace(" 12:00 AM", ""))
    if p.get("recurrence"):
        bits.append(f"🔁 {p['recurrence']}")
    loc = ", ".join(x for x in (p.get("venue"), p.get("city"), p.get("state")) if x)
    if loc:
        bits.append(f"📍 {loc}")
    if p.get("description"):
        bits.append(p["description"][:300])
    x = extras(p)
    if x["price"]:
        bits.append(f"🎟 {x['price']}")
    bits.append(f"Details: {url_for(p)}")
    bits.append(f"📮 Organizing something? Post your poster free: {_base()}/post")
    tag = re.sub(r"[^A-Za-z0-9]", "", p.get("city") or "")
    bits.append("#IndianAmerican #Desi" + (f" #{tag}" if tag else ""))
    return "\n".join(bits)


# =============================================================================== organizer invites
# A one-time, CAN-SPAM-compliant note to organizers of events we already list (scraped from public
# calendars): "your event is on our site -- add the poster free". Never automatic: an admin previews
# the exact email in Admin -> Posters and presses Send. One email per address, ever; unsubscribed
# addresses are skipped; shares the outreach daily send cap.
def invite_candidates(limit: int = 50) -> list[dict]:
    from .pipeline import compliance
    rows = db.query(
        "SELECT DISTINCT ON (lower(e.email)) e.id, e.name, e.email, e.organizer, e.city, e.state, e.start_at "
        "FROM events e WHERE e.email LIKE '%%@%%' AND e.deleted_at IS NULL AND e.status = 'approved' "
        "AND coalesce(e.source_name, '') <> 'poster' AND e.post_id IS NULL "
        "AND e.start_at > now() - interval '120 days' "
        "AND NOT EXISTS (SELECT 1 FROM post_invites i WHERE i.email = lower(e.email)) "
        "AND NOT EXISTS (SELECT 1 FROM users u WHERE lower(u.email) = lower(e.email)) "
        "ORDER BY lower(e.email), e.start_at DESC LIMIT %s", (limit * 3,))
    out = [r for r in rows if not compliance.is_suppressed(r["email"])]
    return out[:limit]


def invite_message(ev: dict) -> tuple[str, str]:
    from .pipeline import compliance
    base = _base()
    who = ev.get("organizer") or "there"
    where = f" in {ev['city']}" if ev.get("city") else ""
    inbox = (f" or email it to {settings.poster_inbox_address}" if settings.poster_inbox_enabled else "")
    subject = f"Add your event poster free on {settings.platform_name}"
    body = (
        f"Hi {who},\n\n"
        f"Your event “{ev['name']}”{where} is listed on {settings.platform_name} ({base}), a free guide "
        "to Indian events, businesses and community news across the USA.\n\n"
        "You can now post your poster or flyer for free, for this event or your next one. Drop in a photo "
        "or PDF and it's online in about a minute, with:\n"
        "  - its own page with the date, place, map and an Add-to-calendar button\n"
        "  - a spot on our Community board, in Google search and in our assistant's answers\n"
        "  - a share link for your WhatsApp groups, plus a QR code for your printed flyers\n\n"
        f"Post it here: {base}/post{inbox}\n\n"
        f"Thank you for bringing the community together,\nThe {settings.platform_name} team\n\n"
        "--\n"
        "You're getting this one-time note because your email is printed on a public listing for this "
        "event. We won't email you about it again.\n"
        f"Unsubscribe: {compliance.opt_out_link(ev['email'])}\n"
        f"{settings.outreach_postal_address}")
    return subject, body


def invite_status() -> dict[str, Any]:
    from .pipeline import compliance
    sent_today = db.query_one("SELECT count(*) AS n FROM post_invites WHERE sent_at::date = "
                              "(now() AT TIME ZONE 'utc')::date")["n"]
    gate = compliance.gate_status()
    return {"can_send": gate["can_send"], "blockers": gate["blockers"],
            "remaining_today": max(0, compliance.remaining_quota() - sent_today),
            "sent_total": db.query_one("SELECT count(*) AS n FROM post_invites")["n"]}


def send_invites(limit: int = 20) -> dict[str, Any]:
    """Send up to `limit` invitations (capped by the daily outreach quota). Admin-triggered only."""
    from .pipeline import compliance, outreach
    st = invite_status()
    if not st["can_send"]:
        return {"sent": 0, "error": "; ".join(st["blockers"]) or "outreach not allowed"}
    n = min(limit, st["remaining_today"])
    sent = 0
    for ev in invite_candidates(n) if n > 0 else []:
        subject, body = invite_message(ev)
        if outreach.send_email(ev["email"], subject, body, list_unsubscribe=compliance.opt_out_link(ev["email"])):
            db.execute("INSERT INTO post_invites (email, event_id) VALUES (lower(%s), %s) ON CONFLICT DO NOTHING",
                       (ev["email"], ev["id"]))
            sent += 1
    return {"sent": sent}


def qr_svg(p: dict) -> bytes:
    """A QR code for the poster's page (SVG), for organizers to print on their next flyer."""
    import segno
    buf = io.BytesIO()
    segno.make(url_for(p) + "?utm_source=qr", error="m").save(buf, kind="svg", scale=8, border=2,
                                                                dark="#000000", light="#ffffff")
    return buf.getvalue()


def _fb_post_photo(p: dict) -> str:
    import httpx
    ver = (settings.facebook_graph_version or "v21.0").strip()
    data = {"caption": _fb_caption(p), "access_token": settings.facebook_page_token.strip()}
    img = image_url(p)
    if img:
        data["url"] = img
        endpoint = f"https://graph.facebook.com/{ver}/{settings.facebook_page_id.strip()}/photos"
    else:
        data = {"message": data["caption"], "link": url_for(p), "access_token": data["access_token"]}
        endpoint = f"https://graph.facebook.com/{ver}/{settings.facebook_page_id.strip()}/feed"
    r = httpx.post(endpoint, data=data, timeout=25.0)
    body = r.json() if "json" in r.headers.get("content-type", "") or "javascript" in r.headers.get("content-type", "") else {}
    pid = body.get("post_id") or body.get("id")
    if r.status_code != 200 or not pid:
        raise RuntimeError((body.get("error") or {}).get("message") or f"HTTP {r.status_code}")
    return str(pid)


def run_fb_queue() -> dict[str, Any]:
    """Share queued live posters on the Facebook Page, at most POSTS_FB_DAILY_CAP a day."""
    from . import social
    if not settings.posts_fb_autopost:
        return {"skipped": "off"}
    if not social.facebook_configured():
        return {"skipped": "facebook_not_configured"}
    if "localhost" in _base() or "127.0.0.1" in _base():
        return {"skipped": "local_base_url"}
    done = db.query_one("SELECT count(*) AS n FROM posts WHERE fb_state = 'posted' "
                        "AND updated_at > now() - interval '24 hours'")["n"]
    room = max(0, settings.posts_fb_daily_cap - done)
    out = {"posted": 0, "failed": 0}
    for p in db.query("SELECT * FROM posts WHERE status = 'live' AND fb_state = 'queued' "
                      "ORDER BY went_live_at LIMIT %s", (room,)):
        try:
            ext = _fb_post_photo(p)
            _update(p["id"], fb_state="posted", fb_post_id=ext)
            out["posted"] += 1
        except Exception as exc:
            _log.warning("facebook share failed for post %s: %s", p["id"], exc)
            _update(p["id"], fb_state="failed")
            out["failed"] += 1
    try:
        from . import business_profile
        out["welcome"] = business_profile.run_fb_welcome(room - out["posted"] - out["failed"])
    except Exception:
        _log.warning("facebook welcome posts failed", exc_info=True)
    return out


def run_worker() -> dict[str, Any]:
    """The post_lifecycle agent's tick: expire, remind, share."""
    out: dict[str, Any] = {}
    for name, fn in (("expire", expire_due), ("remind", remind_due), ("facebook", run_fb_queue)):
        try:
            out[name] = fn()
        except Exception as exc:
            out[name] = {"error": str(exc)[:200]}
    return out


# =============================================================================== admin
def pending_queue(limit: int = 100) -> list[dict]:
    return db.query("SELECT * FROM posts WHERE status = 'pending' ORDER BY created_at LIMIT %s", (limit,))


def admin_approve(post_id: int) -> dict | None:
    p = get(post_id)
    if not p or p["status"] not in ("pending", "rejected", "expired"):
        return p
    db.execute("INSERT INTO user_profiles (email, trusted_poster) VALUES (%s, true) "
               "ON CONFLICT (email) DO UPDATE SET trusted_poster = true", (p["owner_email"],))
    return publish(p)


def admin_reject(post_id: int, note: str = "") -> dict | None:
    p = get(post_id)
    if not p:
        return None
    p = hide(p, "rejected", note=(note or "")[:300] or p.get("review_reason"))
    _send(p["owner_email"], f"About your poster: {p['title'] or 'your poster'}",
          f"Namaste!\n\nWe couldn't publish your poster “{p['title']}”."
          + (f"\nReason: {note}" if note else "") +
          f"\n\nYou can post a different one any time: {_base()}/post\n")
    return p


def admin_set_limits(email: str, daily: int | None, live: int | None) -> None:
    db.execute("INSERT INTO user_profiles (email, post_daily_limit, post_live_limit) VALUES (%s,%s,%s) "
               "ON CONFLICT (email) DO UPDATE SET post_daily_limit = EXCLUDED.post_daily_limit, "
               "post_live_limit = EXCLUDED.post_live_limit", (email.lower(), daily, live))


# =============================================================================== reads
def find(path_id: int) -> dict | None:
    """A post for its public page: live, expired or pending-after-live; never removed/rejected."""
    return db.query_one("SELECT * FROM posts WHERE id = %s AND status IN ('live','expired')", (path_id,))


# =============================================================================== organizer profiles
def org_for(email: str | None) -> dict | None:
    """The organization an account posts for (name + public slug), or None."""
    if not email:
        return None
    r = db.query_one("SELECT org_name, org_slug, org_about, org_website, org_city, org_state FROM user_profiles "
                     "WHERE lower(email) = lower(%s) AND org_slug IS NOT NULL", (email,))
    return r or None


def org_by_slug(slug: str) -> dict | None:
    return db.query_one("SELECT email, org_name, org_slug, org_about, org_website, org_city, org_state "
                        "FROM user_profiles WHERE org_slug = %s", (slug,))


def set_org(email: str, name: str, about: str = "", website: str = "", city: str = "",
            state: str = "") -> dict | None:
    """Create/rename/clear (blank name) the account's organization profile. Slug stays stable once set."""
    from .pipeline import clean as rclean
    email = (email or "").strip().lower()
    name = (name or "").strip()[:120]
    if not name:
        db.execute("UPDATE user_profiles SET org_name = NULL, org_slug = NULL WHERE lower(email) = %s", (email,))
        return None
    website = (website or "").strip()[:300]
    if website and not re.match(r"^https?://", website, re.I):
        website = "https://" + website.lstrip("/") if "." in website else ""
    st = rclean.normalize_state((state or "").strip()) or None
    st = st if st and len(st) == 2 else None
    db.execute("INSERT INTO user_profiles (email) VALUES (%s) ON CONFLICT (email) DO NOTHING", (email,))
    cur = db.query_one("SELECT org_slug FROM user_profiles WHERE email = %s", (email,)) or {}
    slug = cur.get("org_slug")
    if not slug:
        base = slugify(name, 50)
        slug, n = base, 2
        while db.query_one("SELECT 1 FROM user_profiles WHERE org_slug = %s", (slug,)):
            slug, n = f"{base}-{n}", n + 1
    db.execute("UPDATE user_profiles SET org_name = %s, org_slug = %s, org_about = %s, org_website = %s, "
               "org_city = %s, org_state = %s WHERE email = %s",
               (name, slug, (about or "").strip()[:1000] or None, website or None,
                rclean.normalize_city((city or "").strip()[:80]) or None, st, email))
    return org_for(email)


def org_posts(email: str, *, include_ended: bool = True, limit: int = 60) -> list[dict]:
    status = "('live','expired')" if include_ended else "('live')"
    return db.query(f"SELECT * FROM posts WHERE lower(owner_email) = lower(%s) AND status IN {status} "
                    "AND (status = 'live' OR ended_at > now() - interval '365 days') "
                    "ORDER BY (status = 'live') DESC, coalesce(start_at, went_live_at) DESC LIMIT %s", (email, limit))


def org_path(org: dict) -> str:
    return f"/org/{org['org_slug']}"


def live_orgs(limit: int = 500) -> list[dict]:
    """Organizations with at least one live or recent poster (for the sitemap)."""
    return db.query("SELECT up.org_slug, max(p.updated_at) AS updated_at FROM user_profiles up "
                    "JOIN posts p ON lower(p.owner_email) = lower(up.email) "
                    "WHERE up.org_slug IS NOT NULL AND (p.status = 'live' OR (p.status = 'expired' "
                    "AND p.ended_at > now() - interval '365 days')) GROUP BY up.org_slug LIMIT %s", (limit,))


def live(*, city: str | None = None, state: str | None = None, kind: str | None = None,
         category: str | None = None, limit: int = 20, offset: int = 0, newest: bool = False) -> list[dict]:
    where, params = ["status = 'live'", "expires_at > now()"], []
    if city:
        where.append("lower(city) = lower(%s)")
        params.append(city)
    if state:
        where.append("upper(state) = upper(%s)")
        params.append(state)
    if kind in KINDS:
        where.append("kind = %s")
        params.append(kind)
    if category in CATEGORIES:
        where.append("category = %s")
        params.append(category)
    params += [max(1, min(int(limit), 100)), max(0, int(offset))]
    order = "went_live_at DESC" if newest else "coalesce(start_at, went_live_at), id"
    return db.query(f"SELECT * FROM posts WHERE {' AND '.join(where)} ORDER BY {order} LIMIT %s OFFSET %s",
                    params)


def count_live(*, city: str | None = None, state: str | None = None, kind: str | None = None,
               category: str | None = None) -> int:
    where, params = ["status = 'live'", "expires_at > now()"], []
    for col, val, ok in (("lower(city) = lower(%s)", city, bool(city)), ("upper(state) = upper(%s)", state, bool(state)),
                         ("kind = %s", kind, kind in KINDS), ("category = %s", category, category in CATEGORIES)):
        if ok:
            where.append(col)
            params.append(val)
    row = db.query_one(f"SELECT count(*) AS n FROM posts WHERE {' AND '.join(where)}", params)
    return int(row["n"]) if row else 0


def for_events(rows: list[dict]) -> dict[int, dict]:
    """{event id: its live poster} for the event rows that came from a poster (so event lists can show
    the poster image and link to the poster's own page)."""
    ids = [r["id"] for r in rows if r.get("source_name") == "poster"]
    if not ids:
        return {}
    got = db.query("SELECT * FROM posts WHERE event_id = ANY(%s) AND status = 'live'", (ids,))
    return {p["event_id"]: p for p in got}


def search(query: str, *, city: str | None = None, state: str | None = None, kind: str | None = None,
           category: str | None = None, limit: int = 10) -> list[dict]:
    """Live posters matching free text (English or the original language): semantic matches from the
    knowledge base first, then trigram/keyword matches on the posts table."""
    q = (query or "").strip()
    limit = max(1, min(int(limit), 50))
    base_where, params = ["status = 'live'", "expires_at > now()"], []
    if city:
        base_where.append("lower(city) = lower(%s)")
        params.append(city)
    if state:
        base_where.append("upper(state) = upper(%s)")
        params.append(state)
    if kind in KINDS:
        base_where.append("kind = %s")
        params.append(kind)
    if category in CATEGORIES:
        base_where.append("category = %s")
        params.append(category)
    if not q:
        return live(city=city, state=state, kind=kind, category=category, limit=limit)
    ids: list[int] = []
    try:
        from . import embeddings, knowledge
        if embeddings.enabled():
            for ch in knowledge.search(q, vertical="posts", limit=limit * 3):
                m = re.search(r"-(\d+)$", (ch.get("url") or ""))
                if m and int(m.group(1)) not in ids and (ch.get("dist") is None or ch["dist"] < 0.75):
                    ids.append(int(m.group(1)))
    except Exception:
        ids = []
    words = [w for w in re.findall(r"\w{3,}", q.lower()) if w not in _STOP][:6]
    text_sql = "(title || ' ' || coalesce(description,'') || ' ' || coalesce(text_orig,'') || ' ' || " \
               "coalesce(venue,'') || ' ' || coalesce(city,'') || ' ' || coalesce(organizer,''))"
    kw = " OR ".join([f"{text_sql} ILIKE %s"] * len(words)) or "false"
    rows = db.query(
        f"SELECT *, similarity(title, %s) AS sim FROM posts WHERE {' AND '.join(base_where)} "
        f"AND (id = ANY(%s) OR similarity(title, %s) > 0.2 OR {kw}) "
        f"ORDER BY (id = ANY(%s)) DESC, sim DESC, coalesce(start_at, went_live_at) LIMIT %s",
        [q, *params, ids or [0], q, *[f"%{w}%" for w in words], ids or [0], limit])
    order = {pid: i for i, pid in enumerate(ids)}
    rows.sort(key=lambda r: (order.get(r["id"], 10_000), -(r.get("sim") or 0)))
    return rows


_STOP = {"the", "and", "for", "any", "near", "with", "this", "that", "are", "there", "what", "where",
         "show", "find", "me", "posts", "post", "poster", "posters", "events", "event", "about", "from"}


def public_dict(p: dict) -> dict[str, Any]:
    """Shape for MCP / JSON: no owner email; the organizer email is never exposed (Q24)."""
    return {
        "id": p["id"], "kind": p["kind"], "category": CATEGORIES.get(p["category"], p["category"]),
        "title": p["title"], "description": p.get("description"), "title_original": p.get("title_orig"),
        "language": p.get("lang"), "start_at": p["start_at"].isoformat() if p.get("start_at") else None,
        "end_at": p["end_at"].isoformat() if p.get("end_at") else None, "recurrence": p.get("recurrence"),
        "online": p.get("online"), "venue": p.get("venue"), "address": p.get("address"),
        "city": p.get("city"), "state": p.get("state"), "phone": p.get("phone"), "website": p.get("website"),
        "organizer": p.get("organizer"), "image": image_url(p), "url": url_for(p),
        "expires_at": p["expires_at"].isoformat() if p.get("expires_at") else None,
        "status": p["status"],
    }
