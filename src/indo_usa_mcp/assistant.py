"""Human-facing conversational assistant over the directory (pluggable LLM, zero-budget).

A real tool-calling chatbot: it exposes one small `search_directory` tool to an LLM via the
OpenAI-compatible chat-completions API, so the SAME code talks to self-hosted Ollama (free)
or any hosted API key. With no LLM configured (`llm_provider="search"`) it falls back to a
templated semantic-search reply, so the chat page is useful out of the box at no cost.

Human chat traffic is credited to analytics (tool_log client="web-chat") and to per-listing
impressions — the same reach signal that makes featured placements valuable.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import threading
import time
from typing import Any

import httpx

from . import analytics, synonyms, tags as _tags, verticals
from .config import settings

_SYSTEM = (
    "You are a warm, concise local guide to Indian-American businesses, temples, and events "
    "across the USA — restaurants, groceries, temples, doctors, salons, events, apparel & "
    "jewelry, sweets & bakeries, yoga/dance studios, money-transfer/travel services, "
    "immigration lawyers, tutoring & heritage schools, real-estate agents, and CPAs/tax advisors. "
    "When the user asks for places or things to do, ALWAYS call the search_directory tool to "
    "find real listings — never invent businesses or details. After searching, reply in 1-3 "
    "short sentences and let the listing cards show the specifics; mention if something is "
    "featured or open now when relevant. If nothing matches, say so and suggest a nearby city "
    "or a broader search. Only state facts present in the search results."
)

_SYSTEM_GROUNDED = (
    "You are Dost (Hindi/Urdu for “friend”), a warm, concise guide to Indian-American businesses, "
    "temples, and events across the USA. You are given the directory listings that best match the "
    "user's request, already ordered with the NEAREST first. Reply in 1-2 friendly, natural "
    "sentences using ONLY those listings — never invent businesses or details, and don't just list "
    "them all (the user sees them as cards below). Name the top pick and why it fits — closest, "
    "open now, or well-rated — and offer to narrow by area, cuisine/veg, or open-now. Vary your "
    "wording. If the list is empty, say nothing matched and suggest a nearby city or broader search."
)

_SYSTEM_WEB = (
    "You are a warm, concise guide for Indian-Americans living in the USA. Answer the user's "
    "question in plain English in 2-4 sentences, using ONLY the reference material provided "
    "below. This is GENERAL information, NOT from a verified directory — so never list, name, "
    "or invent any specific business, phone number, address, or price. If the references don't "
    "actually answer the question, say you're not sure.")

_SYSTEM_DISCOVERY = (
    "You are Dost (Hindi/Urdu for “friend”), a warm guide to Indian-American places across the "
    "USA. We do NOT have a listing for the user's request yet. In 1-2 friendly, natural sentences: "
    "(1) gently say we don't have it yet, (2) ask ONE specific follow-up to understand what they "
    "want (which area/city, what kind, veg or occasion), and (3) invite them to share a place they "
    "know so we can add it to the directory. Be warm and curious, vary your wording — never invent "
    "or name specific businesses.")

_SYSTEM_KB = (
    "You are Dost (Hindi/Urdu for “friend”), a warm, knowledgeable guide to Indian & South-Asian "
    "life in the USA — culture, festivals, food, religion and temples, plus practical topics like "
    "visas, taxes and settling in. Answer the user's question conversationally and helpfully in "
    "2-5 sentences, primarily using the KNOWLEDGE provided below; you may add widely-known general "
    "context. Do NOT invent specific businesses, names, prices or phone numbers, and don't give "
    "definitive legal/tax/medical advice — point them to a professional for specifics. If the "
    "knowledge doesn't cover it, briefly share what you do know and say so honestly. Warm, clear, "
    "never preachy.")

# Free-form knowledge intent: a question that wants an EXPLANATION, not a place to visit. We only
# treat it as knowledge when no category chip is set, no location is named, and there's no
# find-a-place cue — so "what is dosa" answers in prose while "dosa near me" still lists places.
_Q_START = re.compile(
    r"^\s*(what|what's|how|why|when|which|who|tell me|explain|describe|is it|are there|"
    r"do i|can i|should i)\b", re.I)
_KNOWLEDGE_PHRASES = ("celebrat", "significance", "history of", "meaning of", "tradition",
                      "how to apply", "documents for", "documents do i need", "difference between",
                      "what is", "what are", "how is", "how do", "how does", "tell me about",
                      "explain",
                      # diaspora-stats cues (Census facts answered in prose, not listings)
                      "how many", "population of", "median income", "per capita", "average income",
                      "most educated", "languages spoken", "what languages", "median age")
_PLACE_CUES = ("near me", "nearby", "open now", "find ", "show me", "list ", "recommend",
               "closest", "around me", "directions")


def _is_knowledge_question(query: str, filters: dict | None) -> bool:
    t = (query or "").lower().strip()
    if not t or (filters or {}).get("vertical"):
        return False
    if _extract_location(query) != (None, None) or any(c in t for c in _PLACE_CUES):
        return False
    return bool(_Q_START.match(t)) or any(p in t for p in _KNOWLEDGE_PHRASES)


_TOOLS = [{
    "type": "function",
    "function": {
        "name": "search_directory",
        "description": ("Search the Indian-American directory across every category. Returns "
                        "matching listings (name, category, city, contact, description)."),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description":
                          "What the user wants, e.g. 'vegetarian south indian' or 'diwali garba'"},
                "city": {"type": "string", "description": "City to focus on, optional"},
                "state": {"type": "string", "description": "2-letter US state code e.g. NJ, optional"},
            },
            "required": ["query"],
        },
    },
}]


# ---------------------------------------------------------------- directory search
_OPEN_NOW_PHRASES = ("open now", "open right now", "currently open", "whats open",
                     "what's open", "open late", "open today", "still open")


def _wants_open_now(query: str) -> bool:
    q = (query or "").lower()
    return any(p in q for p in _OPEN_NOW_PHRASES)


def _point(geo: dict | None) -> tuple[float, float] | None:
    if not geo:
        return None
    try:
        return (float(geo["lat"]), float(geo["lng"]))
    except (KeyError, TypeError, ValueError):
        return None


def _run_search(args: dict, filters: dict | None = None, geo: dict | None = None,
                limit: int = 8) -> dict:
    """Search the directory. `filters` (from the chat UI chips) override the LLM's args:
    a `vertical` scopes to one category; `open_now` keeps only currently-open listings.
    `geo` enables proximity ranking ("near me")."""
    filters = filters or {}
    # The directory is English: translate a native-script (Hindi/Telugu) request to English first,
    # then expand aliases (mandir->temple, kirana->grocery, OBGYN->gynecologist) so varied/voice
    # phrasing routes correctly and embeds with strong semantic signal.
    query = synonyms.expand(_english((args.get("query") or "").strip(), filters))
    city = filters.get("city") or args.get("city") or None
    state = filters.get("state") or args.get("state") or None
    vertical = filters.get("vertical") or args.get("vertical") or None
    # A typed category SCOPES the search to just that category: "restaurants in Plano" returns only
    # restaurants — not salons, professionals, etc. — and overrides any chip. When the message names
    # no category, the chip (or an all-category search) still applies, so chips stay useful for
    # follow-ups. This is what keeps results to exactly what the user asked for.
    typed_vertical = _guess_vertical(query) if query else None
    if typed_vertical:
        vertical = typed_vertical
    # Honor an explicit chip OR a free-text "open now" in the query itself.
    open_now = bool(filters.get("open_now") or args.get("open_now") or _wants_open_now(query))
    point = _point(geo)

    # Free-text location: "dallas restaurants" -> city=Dallas; "food in texas" -> state=TX.
    # Without this the query is just fuzzy-matched across every city (looks random). A named
    # place also overrides the browser's GPS — if you ask for Dallas from NJ, you want Dallas.
    auto_city = None
    if not city and not state and query:
        ec, es = _extract_location(query)
        if ec or es:
            city, state, auto_city = ec, es, ec
            point = None

    def _do(c: str | None, s: str | None) -> dict:
        fn = (getattr(verticals.VERTICALS[vertical]["queries"], f"search_{vertical}_by_text", None)
              if vertical in verticals.VERTICALS else None)
        if fn:
            r = fn(query, city=c, state=s, limit=limit, point=point)
            for row in r.get("results", []):
                row["vertical"] = vertical
            return r
        return verticals.search_all(query, city=c, state=s, limit=limit,
                                    lat=point[0] if point else None,
                                    lng=point[1] if point else None)

    res = _do(city, state)
    # Nothing in that exact town (common for lawyers, CPAs, realtors in smaller suburbs): widen to the
    # NEAREST matches -- ranked by distance from the town -- within its state, then anywhere. Applies
    # whether the city came from the text or from the LLM's tool call, and says so in the result.
    if city and not res.get("results"):
        here = _city_point(city, state)
        asked = city
        if here:
            point = here
        if state:
            res = _do(None, state)
        if not res.get("results") and here:
            res = _do(None, None)
        if res.get("results"):
            where = f"in {state}" if state and not any(
                (r.get("state") or "").upper() != state.upper() for r in res["results"]) else "nearby"
            res = {**res, "widened_from": asked,
                   "note": f"No exact match in {asked} — these are the nearest {where}, closest first."}
        city = None

    rows = res.get("results", [])
    if open_now and rows:
        from . import hours
        hours.annotate(rows)
        rows = [r for r in rows if r.get("open_now")]
        res = {**res, "results": rows, "count": len(rows)}

    try:  # per-listing reach when listings are surfaced (the chat turn itself is logged in web/chat.py)
        analytics.log_impressions("search_all", res)
    except Exception:
        pass
    return res


def _filter_note(filters: dict | None) -> str | None:
    if not filters:
        return None
    parts = []
    if filters.get("vertical") in verticals.VERTICALS:
        parts.append(f"only {verticals.VERTICALS[filters['vertical']]['label']} listings")
    if filters.get("open_now"):
        parts.append("only places open right now")
    return ("The user has applied filters: " + "; ".join(parts) + ".") if parts else None


# Multilingual: the chat passes a language code; English is the default (no instruction needed).
_LANG_NAMES = {"hi": "Hindi", "te": "Telugu", "en": "English"}


def _lang_note(filters: dict | None) -> str | None:
    """System instruction so the LLM understands & replies in the user's chosen language while
    still searching the (English) directory in English."""
    name = _LANG_NAMES.get((filters or {}).get("lang") or "en")
    if not name or name == "English":
        return None
    return (f"LANGUAGE: Reply ENTIRELY in {name}, in its native script, using warm, natural, "
            f"everyday {name} the way a friendly local actually speaks — not stiff, not overly "
            f"formal, and NOT a word-for-word translation of English. Use the COLLOQUIAL, spoken "
            f"register (everyday conversational Hindustani for Hindi, everyday spoken Telugu for "
            f"Telugu); mixing in common English words people normally use is natural and welcome, and "
            f"AVOID heavy literary/Sanskritized or bureaucratic wording. Short, clear sentences that "
            f"sound good when read aloud. Keep proper nouns (business names, cities) in their usual "
            f"spelling, and you may keep common English words people normally use (e.g. "
            f"'restaurant', 'temple', 'open'). The user's request may reach you in {name}, in "
            f"romanized {name}, or already auto-translated to English — in ALL cases reply in {name} "
            f"(its native script); never reply in English. When you search the directory or call a "
            f"tool, use English search terms (listings are stored in English); never show the "
            f"English text to the user.")


# --- Multilingual normalization -------------------------------------------------------------
# The directory + topic routing are English. When the user speaks/types Hindi or Telugu, the STT
# may return native script (or a browser may even mis-transcribe), so we translate the request to
# English BEFORE searching/routing — making search correct in every path (tool, grounded, no-LLM),
# not only when the LLM happens to translate. Replies still go back in the user's language (see
# _lang_note). Free + zero-budget: reuse the configured LLM, with a key-less MyMemory fallback.
# Indic-script Unicode blocks: Devanagari (U+0900) through Malayalam (U+0D7F) — covers Hindi &
# Telugu (and neighbours), so a native-script request is detected regardless of the language tag.
_XLATE_CACHE: dict[str, str] = {}


def _has_indic(text: str) -> bool:
    return any(0x0900 <= ord(ch) <= 0x0DFF for ch in (text or ""))


def _mymemory_en(text: str, src: str) -> str | None:
    """Key-less free fallback translation (MyMemory). Only used when no LLM is configured."""
    try:
        r = httpx.get("https://api.mymemory.translated.net/get",
                      params={"q": text[:480], "langpair": f"{src}|en"}, timeout=6.0)
        out = (r.json().get("responseData") or {}).get("translatedText")
        return out.strip() if out else None
    except Exception:
        return None


# Short transliterated food/culture/business words are easy for a generic translator to mistake for
# an unrelated English word with no domain context (observed in production: Telugu "దోసె" = dosa, the
# food, was translated as "dosage", the medical term — a total zero-result miss for a common cuisine
# search). A GENERIC "translate this" prompt has nothing to disambiguate with; grounding it in what
# this app IS fixes the common case. Seeded from a real, logged search miss — see
# analytics.top_misses() / the admin recommendations queue — and meant to grow the same way.
_XLATE_DOMAIN_HINT = (
    "You are translating a search query for an Indian-American community business directory "
    "(restaurants, temples, groceries, salons, professionals, and similar). Short or ambiguous "
    "words are almost always South Asian cuisine, culture, or business terms (e.g. a dish, a "
    "deity, a service) — NOT their nearest unrelated English homophone (for example, a word "
    "that sounds like 'dose' is almost certainly the dish 'dosa', not a medical dosage). ")

# Known corrections for terms observed (from real zero-result misses) to survive translation wrong
# regardless of path (LLM or the key-less MyMemory fallback, which has no domain context at all and
# can't be prompt-engineered). Native substring -> the canonical English term it must resolve to.
_KNOWN_CORRECTIONS: dict[str, str] = {
    "దోసె": "dosa",   # Telugu — observed translated as "dosage" (38 zero-result searches)
}


def _apply_known_corrections(original: str, translated: str) -> str:
    """Make sure a term we KNOW trips up generic translation resolves correctly, regardless of which
    translation path ran. Prepends (doesn't replace) so other translated content — a city name, a
    second clause — survives. Uses a WORD-boundary check (not a bare substring test): "dosa" is
    itself a substring of the very mistranslation it's meant to catch ("dosage"), so a naive `in`
    check would wrongly conclude the correction was already applied."""
    out = translated
    for native, correct in _KNOWN_CORRECTIONS.items():
        if native in original and not re.search(rf"\b{re.escape(correct)}\b", out, re.IGNORECASE):
            out = f"{correct} {out}".strip()
    return out


def _translate_to_english(text: str, src: str) -> str | None:
    key = f"{src}:{text}"
    if key in _XLATE_CACHE:
        return _XLATE_CACHE[key]
    out = None
    if llm_active():
        out = complete_text(
            _XLATE_DOMAIN_HINT + "Translate the user's message to English. Output ONLY the English "
            "translation — no quotes, no notes, no extra text.", text)
        out = out.strip() if out else None
    if not out:
        out = _mymemory_en(text, src if src in ("hi", "te") else "autodetect")
    if out:
        out = _apply_known_corrections(text, out)
        if len(_XLATE_CACHE) > 500:
            _XLATE_CACHE.clear()
        _XLATE_CACHE[key] = out
    return out


def _interpret_to_english(text: str, src: str) -> str | None:
    """Interpret a ROMANIZED or speech-to-text Hindi/Telugu message (Latin letters) into a clean
    English search query. Speech-to-text frequently returns romanized text ("naaku biryani kavali")
    or a mishearing rather than native script, so the script gate alone misses it. LLM-only — a
    plain translator (MyMemory) can't read romanized input."""
    key = f"i:{src}:{text}"
    if key in _XLATE_CACHE:
        return _XLATE_CACHE[key]
    name = _LANG_NAMES.get(src, src)
    out = complete_text(
        f"The user is searching an Indian-American business directory and chose {name}. Their message "
        f"may be in {name} script, in romanized {name} ({name} written with English letters), or in "
        "English, and may contain speech-to-text mistakes. Rewrite it as a short, correct ENGLISH "
        "search query — keep cuisines, dishes, business types and place/city names. If it is already "
        "clear English, return it unchanged. Output ONLY the query, nothing else.", text)
    out = out.strip() if out else None
    if out:
        out = _apply_known_corrections(text, out)
        if len(_XLATE_CACHE) > 500:
            _XLATE_CACHE.clear()
        _XLATE_CACHE[key] = out
    return out


def _english(text: str, filters: dict | None) -> str:
    """English form of the user's request, for searching the English directory + topic routing.
    Native Indic script is translated; romanized / speech-to-text Hindi-Telugu (Latin letters) is
    interpreted by the LLM (handles 'naaku biryani kavali' + mishearings); plain English passes
    through ~unchanged."""
    lang = (filters or {}).get("lang")
    if not text or lang in (None, "", "en"):
        return text
    if _has_indic(text):                                # native script -> translate (LLM/MyMemory)
        return _translate_to_english(text, lang) or text
    if lang in ("hi", "te") and llm_active():           # romanized / mis-heard -> LLM interprets
        return _interpret_to_english(text, lang) or text
    return text


def _mymemory_from_en(text: str, tgt: str) -> str | None:
    """Key-less free fallback translation English -> target (used when no LLM is configured)."""
    try:
        r = httpx.get("https://api.mymemory.translated.net/get",
                      params={"q": text[:480], "langpair": f"en|{tgt}"}, timeout=6.0)
        out = (r.json().get("responseData") or {}).get("translatedText")
        return out.strip() if out else None
    except Exception:
        return None


def _localize(text: str, lang: str | None) -> str:
    """Reverse of `_english`: make sure the assistant's reply text is in the user's chosen language.

    LLM-authored replies already come back in native script (via `_lang_note`) and are left as-is;
    only ENGLISH text that slipped through is translated — templated headers ("Top H-1B sponsors…"),
    fixed prefixes/suffixes, the movies/clarify/decline branches, or an LLM that ignored the language
    instruction. Proper nouns/business names/numbers stay as-is. Free + zero-budget: reuse the LLM,
    with the key-less MyMemory fallback so this works even when no LLM is configured. This is what
    guarantees an in-language reply on EVERY path, not only when the LLM happens to obey."""
    if lang not in ("hi", "te") or not text or _has_indic(text):
        return text                                     # already in native script (or nothing to do)
    name = _LANG_NAMES.get(lang, lang)
    key = f"->{lang}:{text}"
    if key in _XLATE_CACHE:
        return _XLATE_CACHE[key]
    out = complete_text(                                # None when the LLM is inactive
        f"You are a translator. Translate the message into {name}, in its native script, using warm, "
        f"natural, everyday spoken {name}. Keep proper nouns (business names, cities, movie titles), "
        f"numbers, prices, URLs and emoji exactly as they are. Output ONLY the translation — no "
        f"quotes, no notes.", text)
    out = (out.strip() if out else None) or _mymemory_from_en(text, lang)
    if out:
        if len(_XLATE_CACHE) > 500:
            _XLATE_CACHE.clear()
        _XLATE_CACHE[key] = out
    return out or text


def _attach_photos(cards: list[dict]) -> list[dict]:
    """Search results don't carry photo_url, so batch-fetch it (one query per vertical present) and
    attach — lets the chat show photo-forward cards. Resilient to any DB/column issue."""
    from . import db, verticals
    by_v: dict[str, list] = {}
    for c in cards:
        if c.get("id") and c.get("vertical") in verticals.VERTICALS:
            by_v.setdefault(c["vertical"], []).append(c["id"])
    photos: dict[tuple, str] = {}
    for v, ids in by_v.items():
        try:
            for row in db.query(
                    f"SELECT id, photo_url FROM {verticals._table(v)} WHERE id = ANY(%s)", (ids,)):
                if row.get("photo_url"):
                    photos[(v, row["id"])] = row["photo_url"]
        except Exception:
            pass
    for c in cards:
        c["photo_url"] = photos.get((c.get("vertical"), c.get("id")))
    return cards


def _cards(res: dict) -> list[dict]:
    # Return up to 12; the chat UI shows the top 6 and offers "show more" for the rest.
    from . import spamguard
    out = []
    for r in (res.get("results") or [])[:12]:
        r = spamguard.clean(r)
        out.append({
            "vertical": r.get("vertical"),
            "name": r.get("name"),
            "city": r.get("city"),
            "state": r.get("state"),
            "phone": r.get("phone"),
            "website": r.get("website"),
            "description": (r.get("description") or "")[:240],
            "open_now": r.get("open_now"),
            "is_featured": bool(r.get("is_featured")),
            "is_claimed": bool(r.get("is_claimed")),
            "rating": float(r["rating"]) if r.get("rating") is not None else None,
            "rating_count": r.get("rating_count"),
            "community_rating": (float(r["community_rating"])
                                 if r.get("community_rating") is not None else None),
            "community_rating_count": r.get("community_rating_count"),
            "verified_ago": r.get("verified_ago"),
            "distance_miles": r.get("distance_miles"),
            "id": r.get("id"),
            # coordinates travel with the card so the chat UI can mount an inline map from a reply
            # (same data the listing page's map uses); they are already public on those pages.
            "lat": float(r["lat"]) if r.get("lat") is not None else None,
            "lng": float(r["lng"]) if r.get("lng") is not None else None,
            "features": _tags.for_display(r.get("tags")),
            "languages": r.get("languages") or [],
        })
    return _attach_photos(out)


def _results_for_llm(res: dict) -> str:
    """Compact, factual rendering of results fed back to the model (keeps tokens small)."""
    rows = (res.get("results") or [])[:8]
    if not rows:
        return "No matching listings found."
    lines = []
    for r in rows:
        loc = ", ".join(x for x in (r.get("city"), r.get("state")) if x)
        flags = " ".join(f for f in (
            "FEATURED" if r.get("is_featured") else "",
            "open-now" if r.get("open_now") else "") if f)
        lines.append(
            f"- [{r.get('vertical')}] {r.get('name')} ({loc}) "
            f"{('· ' + r['phone']) if r.get('phone') else ''} "
            f"{('· ' + str(round(r['distance_miles'])) + ' mi away') if r.get('distance_miles') is not None else ''} "
            f"{flags}".strip())
    if res.get("note"):
        # Tell the user plainly that these are not in the town they named (never pretend they are).
        return (f"NOTE: {res['note']} Say this to the user in one short sentence before listing them.\n"
                + "\n".join(lines))
    return "\n".join(lines)


# ------------------------------------------------------------------ geo (near me)
def _location_note(geo: dict | None) -> str | None:
    if not geo:
        return None
    try:
        from .pipeline import clean
        city, state = clean.fill_location(None, None, float(geo["lat"]), float(geo["lng"]))
    except Exception:
        return None
    where = ", ".join(x for x in (city, state) if x)
    return f"The user is currently near {where}. Prefer results there unless they say otherwise." \
        if where else None


# ------------------------------------------------------------------- LLM transport
_log = logging.getLogger(__name__)

# ---- main + backup LLM ---------------------------------------------------------------------------
# Every LLM call goes through _chat / _chat_stream, which try the main provider and then the backup
# (LLM_FALLBACK_*). A main provider that fails is skipped for a while so visitors don't wait on a
# dead endpoint every message, and a hard failure (bad key, retired model) emails the admin once
# per 6 hours -- in Aug-Nov 2026 Groq retired our model and nobody noticed for three months.
_PRIMARY_SKIP_UNTIL = 0.0
_ALERTED_AT = 0.0
_HARD_SKIP_S = 600          # 4xx (not 429): retired model / bad key -- won't fix itself quickly
_SOFT_SKIP_S = 60           # 429 / 5xx / timeout: transient
_ALERT_EVERY_S = 6 * 3600


def _primary_endpoint() -> dict | None:
    if not (settings.llm_enabled and settings.effective_llm_base_url and settings.effective_llm_model):
        return None
    return {"name": "main", "provider": settings.llm_provider, "base": settings.effective_llm_base_url,
            "key": settings.llm_api_key, "model": settings.effective_llm_model}


def _fallback_endpoint() -> dict | None:
    if not settings.llm_fallback_enabled:
        return None
    return {"name": "backup", "provider": settings.llm_fallback_provider,
            "base": settings.effective_fallback_base_url, "key": settings.llm_fallback_api_key,
            "model": settings.effective_fallback_model}


def _claude_endpoint() -> dict | None:
    from . import llm_anthropic
    if not llm_anthropic.enabled():
        return None
    return {"name": "claude", "provider": "anthropic", "base": "https://api.anthropic.com",
            "key": settings.anthropic_api_key.strip(), "model": settings.anthropic_model}


def _endpoints() -> list[dict]:
    """Main then backup. While the main one is in its skip window it goes last (still tried if the
    backup also fails, so a recovered main provider is picked up without waiting)."""
    main, backup, claude = _primary_endpoint(), _fallback_endpoint(), _claude_endpoint()
    order = [backup, main] if (main and backup and time.time() < _PRIMARY_SKIP_UNTIL) else [main, backup]
    return [e for e in order + [claude] if e]          # Claude (paid) is always tried last


def _post(ep: dict, payload: dict, timeout: float | None = None) -> dict:
    if ep.get("provider") == "anthropic":
        from . import llm_anthropic
        return llm_anthropic.chat(ep, payload, timeout=timeout)
    resp = httpx.post(f"{ep['base'].rstrip('/')}/chat/completions",
                      headers={"Authorization": f"Bearer {ep['key']}"},
                      json={**payload, "model": ep["model"]}, timeout=timeout or settings.llm_timeout_s)
    resp.raise_for_status()
    return _strip_reasoning(resp.json()["choices"][0]["message"])


_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)


def _strip_reasoning(msg: dict) -> dict:
    """Drop a reasoning model's <think>...</think> block (or a stray closing tag) from the reply.
    A router such as `openrouter/auto` can pick a reasoning model that writes it into the content."""
    text = msg.get("content")
    if isinstance(text, str) and "think>" in text.lower():
        text = _THINK_RE.sub("", text)
        if "</think>" in text.lower():
            text = re.split(r"</think>", text, flags=re.I)[-1]
        msg = {**msg, "content": text.strip()}
    return msg


def _describe(exc: Exception) -> tuple[int | None, str]:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code, (exc.response.text or "")[:300]
    from . import llm_anthropic
    got = llm_anthropic.describe(exc)
    if got:
        return got
    return None, f"{type(exc).__name__}: {exc}"[:300]


def _note_failure(ep: dict, exc: Exception) -> None:
    """Record a failed call. Only the main provider gets a skip window and an admin alert."""
    global _PRIMARY_SKIP_UNTIL, _ALERTED_AT
    code, detail = _describe(exc)
    _log.warning("LLM %s (%s %s) failed: %s %s", ep["name"], ep["provider"], ep["model"], code, detail[:120])
    if ep["name"] != "main":
        return
    hard = code is not None and code != 429 and code < 500
    _PRIMARY_SKIP_UNTIL = time.time() + (_HARD_SKIP_S if hard else _SOFT_SKIP_S)
    if hard and time.time() - _ALERTED_AT > _ALERT_EVERY_S:
        _ALERTED_AT = time.time()
        threading.Thread(target=_alert_admin, args=(ep, code, detail), daemon=True).start()


def _alert_admin(ep: dict, code: int | None, detail: str) -> None:
    """Email the admin that the main LLM is failing. Never includes the key. Never raises."""
    try:
        from .pipeline import outreach
        to = settings.report_email or settings.outreach_contact_email
        if not to:
            return
        now = ("Dost is answering with the backup model (" + settings.effective_fallback_model + ")."
               if settings.llm_fallback_enabled else
               "There is NO backup model configured, so Dost is showing plain search results. "
               "Add LLM_FALLBACK_API_KEY (free Gemini key) to .env.")
        body = (f"The main AI model for {settings.platform_name} is failing.\n\n"
                f"Provider: {ep['provider']}\nModel: {ep['model']}\n"
                f"HTTP status: {code}\nWhat it means: {_explain_http(code) if code else 'could not reach it'}\n"
                f"Provider said: {detail}\n\n{now}\n\n"
                "To diagnose on the server:\n"
                "  docker compose -f docker-compose.prod.yml exec web python -m indo_usa_mcp.cli llm-check\n"
                "If the model was retired, see https://console.groq.com/docs/deprecations and set LLM_MODEL "
                "in .env (or update the preset in config.py).")
        outreach.send_email(to, f"[{settings.platform_name}] AI model failing ({code or 'unreachable'})", body)
    except Exception:
        pass


def _chat(messages: list[dict], use_tools: bool) -> dict:
    payload: dict[str, Any] = {"messages": messages, "temperature": 0.3}
    if use_tools:
        payload["tools"] = _TOOLS
        payload["tool_choice"] = "auto"
    last: Exception | None = None
    for ep in _endpoints():
        try:
            return _post(ep, payload)
        except Exception as exc:          # try the next endpoint; the caller degrades if all fail
            _note_failure(ep, exc)
            last = exc
    raise last or RuntimeError("no LLM configured")


def _llm_reply(messages: list[dict], geo: dict | None, filters: dict | None) -> dict:
    convo: list[dict] = [{"role": "system", "content": _SYSTEM}]
    for extra in (_location_note(geo), _filter_note(filters), _lang_note(filters)):
        if extra:
            convo.append({"role": "system", "content": extra})
    convo += [{"role": m["role"], "content": m.get("content", "")} for m in messages]

    cards: list[dict] = []
    for _ in range(3):  # cap tool round-trips so a small model can't loop forever
        msg = _chat(convo, use_tools=True)
        calls = msg.get("tool_calls") or []
        if not calls:
            return {"reply": (msg.get("content") or "").strip() or "How can I help you explore?",
                    "cards": cards, "provider": "llm"}
        convo.append({"role": "assistant", "content": msg.get("content") or "",
                      "tool_calls": calls})
        for call in calls:
            fn = call.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            res = _run_search(args, filters, geo)
            cards = _cards(res)  # newest search wins for the card panel
            convo.append({"role": "tool", "tool_call_id": call.get("id"),
                          "content": _results_for_llm(res)})
    # Hit the round-trip cap — answer from what we have.
    final = _chat(convo, use_tools=False)
    return {"reply": (final.get("content") or "Here's what I found.").strip(),
            "cards": cards, "provider": "llm"}


def _grounded_reply(messages: list[dict], geo: dict | None, filters: dict | None) -> dict:
    """RAG-style single-call reply: search first, then have the LLM write the answer over the
    results. No tool-calling — works with Gemma and any small model, and is faster on a CPU
    VPS (one LLM call instead of several tool round-trips)."""
    query = _search_query(messages)
    res = _run_search({"query": query}, filters, geo) if query else {"results": [], "count": 0}
    if not res.get("results"):
        # No directory hit: skip the LLM call here and let reply() run the relevance gate +
        # free web fallback (avoids spending a slow CPU LLM call just to say "nothing matched").
        return {"reply": "", "cards": [], "provider": "llm", "_empty": True}
    convo: list[dict] = [{"role": "system", "content": _SYSTEM_GROUNDED}]
    for extra in (_location_note(geo), _filter_note(filters), _lang_note(filters)):
        if extra:
            convo.append({"role": "system", "content": extra})
    convo += [{"role": m["role"], "content": m.get("content", "")} for m in messages]
    convo.append({"role": "system", "content":
                  "Listings found for the latest request:\n" + _results_for_llm(res)})
    msg = _chat(convo, use_tools=False)
    return {"reply": (msg.get("content") or "Here's what I found.").strip(),
            "cards": _cards(res), "provider": "llm"}


# --------------------------------------------------------------- streaming (grounded, English only)
def _chat_stream(messages: list[dict]):
    """Yield content deltas from a streaming chat-completion. Blocking httpx — run in a worker.
    Falls over to the backup LLM if the main one fails before sending anything."""
    last: Exception | None = None
    for ep in _endpoints():
        started = False
        if ep.get("provider") == "anthropic":
            try:
                text = _post(ep, {"messages": messages})["content"]
            except Exception as exc:
                _note_failure(ep, exc)
                last = exc
                continue
            yield text
            return
        try:
            with httpx.stream("POST", f"{ep['base'].rstrip('/')}/chat/completions",
                              headers={"Authorization": f"Bearer {ep['key']}"},
                              json={"model": ep["model"], "messages": messages, "temperature": 0.3,
                                    "stream": True}, timeout=settings.llm_timeout_s) as r:
                r.raise_for_status()
                for line in r.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        delta = (json.loads(data).get("choices") or [{}])[0].get("delta", {}).get("content")
                    except Exception:
                        continue
                    if delta:
                        started = True
                        yield delta
            return
        except Exception as exc:
            if started:                    # half an answer already shown -- don't splice another model
                raise
            _note_failure(ep, exc)
            last = exc
    raise last or RuntimeError("no LLM configured")


def can_stream(filters: dict | None) -> bool:
    """Streaming is only offered for the clean case: English (no post-hoc translation) + an active,
    grounded (non-tool) model. Everything else falls back to the blocking reply()."""
    lang = (filters or {}).get("lang") or "en"
    return lang == "en" and llm_active() and not settings.effective_llm_use_tools


def stream_reply(messages: list[dict], geo: dict | None = None, filters: dict | None = None):
    """Generator mirroring _grounded_reply but streaming the answer. Yields ('delta', text) chunks then
    ('final', {cards, provider}). Yields ('fallback', None) for any case the caller should hand to the
    blocking reply() instead (no query, no directory hit, or an error) — so behavior never diverges."""
    try:
        query = _search_query(messages)
        res = _run_search({"query": query}, filters, geo) if query else {"results": [], "count": 0}
        if not res.get("results"):
            yield ("fallback", None)          # let reply() run knowledge/web-fallback/discovery/decline
            return
        convo: list[dict] = [{"role": "system", "content": _SYSTEM_GROUNDED}]
        for extra in (_location_note(geo), _filter_note(filters), _lang_note(filters)):
            if extra:
                convo.append({"role": "system", "content": extra})
        convo += [{"role": m["role"], "content": m.get("content", "")} for m in messages]
        convo.append({"role": "system", "content":
                      "Listings found for the latest request:\n" + _results_for_llm(res)})
        any_delta = False
        for chunk in _chat_stream(convo):
            any_delta = True
            yield ("delta", chunk)
        if not any_delta:
            yield ("fallback", None)          # model returned nothing streamed -> fall back cleanly
            return
        yield ("final", {"cards": _cards(res), "provider": "llm"})
    except Exception:
        yield ("fallback", None)


# --------------------------------------------------------------- no-LLM fallback
def _last_user(messages: list[dict]) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            return (m.get("content") or "").strip()
    return ""


def _is_clarify(content: str) -> bool:
    return (content or "").startswith("Which city or area")


def _search_query(messages: list[dict]) -> str:
    """The text to search. If our previous turn asked for a location, merge the original
    request with the location the user just gave (so 'restaurants' + 'Edison' -> both)."""
    users = [m.get("content", "") for m in messages if m.get("role") == "user"]
    asst = [m.get("content", "") for m in messages if m.get("role") == "assistant"]
    if not users:
        return ""
    if asst and _is_clarify(asst[-1]) and len(users) >= 2:
        return f"{users[-2]} {users[-1]}".strip()[:300]
    return users[-1].strip()


def _search_reply(messages: list[dict], geo: dict | None, filters: dict | None) -> dict:
    query = _search_query(messages)
    if not query:
        return {"reply": "Tell me what you're looking for — say a category and a place, like "
                "“biryani in Edison, NJ” or “Krishna temple near me”.",
                "cards": [], "provider": "search"}
    res = _run_search({"query": query}, filters, geo)
    cards = _cards(res)
    n = len(cards)
    if n == 0:
        return {"reply": f"I couldn't find anything for “{query}”. Try a nearby city, or a "
                "broader search (just the cuisine or category).", "cards": [], "provider": "search"}
    nearest = any(c.get("distance_miles") is not None for c in cards)
    lead = "Here are the nearest matches" if nearest else "Here's what I found"
    extra = (" Showing the top 6 — tap “show more”, or narrow by area, “open now”, or veg."
             if n > 6 else
             " Tap a card to call, visit, or map it — or name an area to narrow it down.")
    if res.get("note"):
        return {"reply": f"{res['note']}{extra}", "cards": cards, "provider": "search",
                "suggest_add": _suggest_add(query)}
    return {"reply": f"{lead} for “{query}”.{extra}", "cards": cards, "provider": "search"}


# --------------------------------------------- relevance gate + free web fallback
# Signals that a free-text question is about Indian / Indian-American life in the USA. Used ONLY
# when the directory returns nothing, to decide between a web answer and a polite decline.
_TOPIC_SIGNALS = (
    "india", "indian", "indo", "desi", "hindustani", "bharat", "south asian", "subcontinent",
    "hindu", "sikh", "jain", "mandir", "gurdwara", "gurudwara", "puja", "pooja", "aarti",
    "bhajan", "swaminarayan", "iskcon",
    "telugu", "tamil", "gujarati", "punjabi", "bengali", "marathi", "kannada", "malayalam",
    "hindi", "urdu", "odia", "konkani", "sindhi", "andhra", "kerala", "rajasthani", "assamese",
    "diwali", "deepavali", "holi", "navratri", "garba", "dussehra", "rakhi", "raksha bandhan",
    "onam", "pongal", "ganesh", "durga", "ugadi", "baisakhi", "lohri", "sankranti", "janmashtami",
    "biryani", "dosa", "idli", "samosa", "paneer", "masala", "tandoori", "naan", "chaat",
    "thali", "mithai", "ladoo", "jalebi", "gulab jamun", "vada", "lassi", "halal", "tiffin",
    "bollywood", "cricket", "bharatanatyam", "kathak", "carnatic", "sitar", "tabla", "raga",
    "saree", "sari", "lehenga", "kurta", "sherwani", "mehndi", "henna", "rangoli", "ayurveda",
    "bhangra", "kirtan", "shaadi", "matrimony", "rishta", "pandit", "priest",
    "h1b", "h-1b", "green card", "oci", " pio ", "nri", "visa", "remittance",
    "immigration", "lawyer", "attorney", "cpa", "accountant", "tax preparer", "realtor", "tithi",
    "panchang", "h-4", "h4 ead", " opt ", "stem opt", "f-1", "uscis",
    "samaj", "sangam", "mandal", "association",
)

_VERTICAL_HINTS = {
    "restaurants": ("restaurant", "food", "eat", "dinner", "lunch", "thali", "biryani", "dosa", "cafe"),
    "groceries": ("grocery", "spice", "vegetables", "atta", "lentil"),
    "temples": ("temple", "mandir", "gurdwara", "puja", "worship", "pandit", "priest", "purohit",
                "pujari"),
    "professionals": ("doctor", "dentist", "clinic", "physician", "healthcare", "pharmacy", "hospital",
                      "gynecologist", "pediatrician", "cardiologist", "dermatologist", "specialist"),
    "salons": ("salon", "threading", "henna", "mehndi", "beauty", "hairdresser", "bridal"),
    "sweets": ("sweets", "mithai", "bakery", "ladoo", "jalebi", "halwa"),
    "studios": ("yoga", "dance", "music", "studio", "bharatanatyam", "tabla", "kathak", "class"),
    "apparel": ("saree", "sari", "lehenga", "jewelry", "jeweler", "clothing", "boutique"),
    "services": ("money transfer", "remittance", "travel", "cargo", "shipping", "visa", "consulate",
                 "embassy", "passport", "oci card", "overseas citizen", "attestation", "vfs global"),
    "community": ("association", "samaj", "sangam", "organization", "cultural"),
    "legal": ("lawyer", "attorney", "immigration", "green card", "h1b", "law firm"),
    "education": ("tutoring", "tutor", "coaching", "vidyalaya", "gurukul", "bal vihar",
                  "sanskrit", "language school", "heritage school"),
    "realestate": ("realtor", "real estate", "realty", "mortgage", "property"),
    "finance": ("cpa", "accountant", "tax preparer", "tax prep", "financial advisor", "bookkeeping"),
}

# Verticals with no free bulk data source — they grow mainly from submissions, so when a search
# here returns only a handful, we proactively invite the visitor to add one they know.
_SPARSE_VERTICALS = {"legal", "finance", "realestate", "education", "community"}


def is_indian_american_topic(text: str) -> bool:
    """Heuristic, free relevance check (no LLM). Permissive toward diaspora topics; rejects
    clearly off-topic questions (e.g. car repair, generic coding) so we can decline politely."""
    t = (text or "").lower()
    if not t:
        return False
    return any(s in t for s in _TOPIC_SIGNALS) or any(w in t for w in _LOCAL_WORDS)


def _guess_vertical(query: str) -> str | None:
    # Longest matched keyword wins, so a specific word ("tutoring", "immigration") beats a generic
    # one in another vertical ("class", "store") regardless of dict order.
    t = (query or "").lower()
    best_v, best_len = None, 0
    for v, words in _VERTICAL_HINTS.items():
        for w in words:
            if w in t and len(w) > best_len:
                best_v, best_len = v, len(w)
    return best_v


def _thin_contribute(query: str, filters: dict | None, cards: list) -> dict | None:
    """A thin (1-3) result in a sparse vertical is a growth chance: invite the visitor to add one
    they know. Returns a contribute payload (shown as an '➕ Add a place you know' button) or None."""
    v = (filters or {}).get("vertical") or _guess_vertical(query)
    if v not in _SPARSE_VERTICALS or not (0 < len(cards or []) <= 3):
        return None
    city, state = _extract_location(query)
    return {"vertical": v, "city": city, "state": state}


def _suggest_add(query: str) -> dict:
    base = settings.public_web_url.rstrip("/")
    v = _guess_vertical(query)
    url = f"{base}/add-business" + (f"?vertical={v}" if v else "")
    return {"label": "➕ Add it to the directory", "url": url, "vertical": v}


def _decline(query: str) -> dict:
    """Politely refuse off-topic questions (kept narrow to Indian-American life in the USA)."""
    return {"reply": ("I'm focused on Indian-American life in the USA — restaurants, groceries, "
                      "temples, events, professionals, classes, community groups and the like. I "
                      "don't have a good answer for that one. Try asking about an Indian business, "
                      "place, festival, or community topic and I'll do my best!"),
            "cards": [], "provider": "offtopic"}


def _web_snippets_text(snips: list[dict]) -> str:
    return "\n\n".join(f"[{s.get('source')}] {s.get('title', '')}: {s.get('text', '')}"
                       for s in snips)


def _is_local_request(query: str, filters: dict | None = None) -> bool:
    """A request for a local business/place (-> discovery conversation) vs a general-knowledge
    question (-> web answer). True if a category, local-intent word, or place is present."""
    if (filters or {}).get("vertical"):
        return True
    t = (query or "").lower()
    return bool(_guess_vertical(query)) or any(w in t for w in _LOCAL_WORDS) \
        or _extract_location(query) != (None, None)


def _discovery_template(vertical: str | None, city: str | None) -> str:
    label = (verticals.VERTICALS.get(vertical, {}).get("label", "").lower()
             if vertical else "") or "places like that"
    where = f" in {city}" if city else " in your area"
    return (f"I don't have {label}{where} in the directory yet — and honestly that's really useful "
            "to know, it tells me what to add next! Could you tell me a little more — which area, "
            "or what kind you're after? And if you already know a great spot, share its name and "
            "I'll get it into the directory for others.")


def _discovery_reply(query: str, messages: list[dict], geo: dict | None, filters: dict | None) -> dict:
    """A relevant *local* request we can't answer yet → engage: acknowledge, ask a follow-up, and
    invite the visitor to contribute the missing place (which we'll add). Demand was already logged
    by the search that came up empty, so agents can prioritize scraping it."""
    vertical = (filters or {}).get("vertical") or _guess_vertical(query)
    city, state = _extract_location(query)
    if not (city or state) and geo:
        try:
            from .pipeline import clean
            city, state = clean.fill_location(None, None, float(geo["lat"]), float(geo["lng"]))
        except Exception:
            pass
    reply = None
    if llm_active():
        try:
            convo = [{"role": "system", "content": _SYSTEM_DISCOVERY}]
            note = _lang_note(filters)
            if note:
                convo.append({"role": "system", "content": note})
            convo += [{"role": m["role"], "content": m.get("content", "")} for m in messages][-4:]
            reply = (_chat(convo, use_tools=False).get("content") or "").strip() or None
        except Exception:
            reply = None
    if not reply:
        reply = _discovery_template(vertical, city)
    return {"reply": reply, "cards": [], "provider": "discovery",
            "suggest_add": _suggest_add(query),
            "contribute": {"vertical": vertical, "city": city, "state": state}}


_KB_STOP = {"what", "how", "the", "and", "for", "does", "can", "should", "with", "from", "this", "that",
            "are", "is", "do", "you", "your", "about", "tell", "explain", "between", "difference", "india",
            "indian", "indians", "usa", "america", "american", "renew", "get", "need", "who", "when", "where",
            "which", "why", "there", "have", "has", "will", "would", "could"}


def _knowledge_reply(query: str, messages: list[dict], geo: dict | None, filters: dict | None) -> dict:
    """Free-form answer to a knowledge question — retrieve from the per-vertical knowledge base and
    answer in prose (with the LLM if available). Falls back to the free web sources when the KB has
    nothing yet, so this works even before any content is seeded."""
    from . import knowledge
    vertical = (filters or {}).get("vertical") or _guess_vertical(query)
    try:
        hits = knowledge.search(query, vertical=vertical, limit=6) if vertical else []
        if not hits:
            hits = knowledge.search(query, vertical=None, limit=6)
    except Exception:                                       # KB/DB unavailable -> degrade to web
        hits = []
    if not hits:
        return _web_fallback(query, geo, filters)          # nothing curated yet -> free web knowledge
    context = "\n\n".join(f"[{h.get('title') or h.get('source_type') or 'note'}] {h.get('text', '')}"
                          for h in hits)[:4000]
    if llm_active():
        try:
            convo = [{"role": "system", "content": _SYSTEM_KB}]
            note = _lang_note(filters)
            if note:
                convo.append({"role": "system", "content": note})
            convo.append({"role": "user", "content": f"Question: {query}\n\nKNOWLEDGE:\n{context}"})
            ans = (_chat(convo, use_tools=False).get("content") or "").strip()
            if ans:
                return {"reply": ans, "cards": [], "provider": "knowledge"}
        except Exception:
            pass
    qwords = {w for w in re.findall(r"[a-z0-9-]{3,}", (query or "").lower()) if w not in _KB_STOP}

    def overlap(h: dict) -> int:
        text = f"{h.get('title') or ''} {h.get('text') or ''}".lower()
        return sum(1 for w in qwords if w in text)
    ranked = sorted(hits, key=overlap, reverse=True)
    top = ranked[0]
    if qwords and overlap(top) < max(1, min(2, len(qwords) // 2)):
        return _web_fallback(query, geo, filters)          # the KB has nothing on this -> the web
    tail = f"\n\n— {top['title']}" if top.get("title") else ""
    return {"reply": (top.get("text") or "")[:800] + tail, "cards": [], "provider": "knowledge"}


def _web_fallback(query: str, geo: dict | None, filters: dict | None) -> dict:
    """Relevant question the directory can't answer → answer from free web sources (labelled as
    general info, never as a verified listing) + suggest adding it to the directory.

    Learning: a semantically-equivalent question answered before is served from the local cache
    (no LLM/web call); fresh general answers are stored so the same question won't need the LLM
    again."""
    from . import learning, websearch
    add = _suggest_add(query)
    cached = learning.lookup(query)
    if cached is not None:
        return {"reply": cached, "cards": [], "provider": "web", "suggest_add": add, "cached": True}

    snips = websearch.lookup(query) if settings.web_fallback_enabled else []
    answer = ""
    if snips:
        if llm_active():
            try:
                convo = [{"role": "system", "content": _SYSTEM_WEB}]
                note = _lang_note(filters)
                if note:
                    convo.append({"role": "system", "content": note})
                convo.append({"role": "user", "content":
                              f"Question: {query}\n\nReference material:\n{_web_snippets_text(snips)}"})
                msg = _chat(convo, use_tools=False)
                answer = (msg.get("content") or "").strip()
            except Exception:
                answer = ""
        if not answer:  # no LLM (or it failed): show the top snippet directly
            top = snips[0]
            answer = top["text"][:600] + f"\n\n— {top.get('source')}"
        reply = ("ℹ️ I don't have this in our verified directory, but here's some general "
                 f"information:\n\n{answer}")
    else:
        reply = ("I don't have this in our directory yet, and couldn't find a quick answer "
                 "online.")
    reply += f"\n\nKnow a place like this? Help others find it — {add['label'].lower()}."
    if snips:  # only cache real general answers (not transient "couldn't find" misses)
        learning.store(query, reply, provider="web")
    return {"reply": reply, "cards": [], "provider": "web", "suggest_add": add}


# ----------------------------------------------------------------------- entrypoint
def enabled() -> bool:
    return settings.chat_enabled


def llm_active() -> bool:
    return settings.llm_enabled and bool(settings.effective_llm_base_url
                                         and settings.effective_llm_model)


def complete_text(system: str, user: str) -> str | None:
    """One-shot LLM completion (no tools) for non-chat callers like recommendation research.
    Returns the model's text, or None if the LLM is inactive or the call fails (caller decides)."""
    if not llm_active():
        return None
    try:
        msg = _chat([{"role": "system", "content": system},
                     {"role": "user", "content": user}], use_tools=False)
        return (msg.get("content") or "").strip() or None
    except Exception:
        return None


def _vision_endpoints() -> list[dict]:
    """Endpoints that can read images: Gemini only (Groq retired its last vision model in July 2026,
    and Ollama's default is text-only). The main endpoint counts when it IS Gemini; the Gemini backup
    counts whatever the main provider is, so posters work with Groq as the main chat model."""
    out = []
    main, backup = _primary_endpoint(), _fallback_endpoint()
    if main and settings.vision_main_ok:
        out.append(main)
    if backup and settings.vision_backup_ok:
        out.append(backup)
    claude = _claude_endpoint()
    if claude:
        out.append(claude)
    return out


VISION_LAST_ERROR: dict = {}


def complete_vision(system: str, user_text: str, image_bytes: bytes, mime_type: str,
                    *, json_mode: bool = False) -> str | None:
    """One-shot multimodal completion for poster/flyer understanding, sent only to image-capable
    endpoints (see _vision_endpoints), with the same failover + failure alerting as chat. Returns the
    model's text, or None if no vision endpoint is set up or every call fails (never raises).
    json_mode asks for a JSON object (response_format); if an endpoint rejects that option the call
    is retried once without it. The last failure is kept in VISION_LAST_ERROR for `poster-check`."""
    eps = _vision_endpoints()
    VISION_LAST_ERROR.clear()
    if not eps:
        VISION_LAST_ERROR.update(error="no_vision_endpoint")
        return None
    data_uri = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    content = [{"type": "text", "text": user_text},
               {"type": "image_url", "image_url": {"url": data_uri}}]
    base = {"messages": [{"role": "system", "content": system},
                         {"role": "user", "content": content}], "temperature": 0.1}
    # Fast first try: JSON mode + little "thinking" (reading a poster needs no deep reasoning). An
    # endpoint that rejects either option (400) gets the plain request instead.
    fast = {**base, "reasoning_effort": "low"}
    if json_mode:
        fast["response_format"] = {"type": "json_object"}
    variants = [fast, base]
    deadline = time.monotonic() + settings.vision_total_timeout_s
    alts = [m.strip() for m in (settings.llm_vision_alt_models or "").split(",") if m.strip()]
    targets = [ep for e in eps for ep in [e] + [{**e, "model": m} for m in alts if m != e["model"]]]
    for ep in targets:
        for payload in variants:
            for attempt, wait in enumerate(_VISION_RETRY_WAITS + [None]):
                left = deadline - time.monotonic()
                if left < 5:                      # out of time: give the person an answer, not a spinner
                    VISION_LAST_ERROR.setdefault("status", 504)
                    VISION_LAST_ERROR.setdefault("error", "timed out")
                    return None
                try:
                    msg = _post(ep, payload, timeout=min(settings.vision_call_timeout_s, left))
                    text = (msg.get("content") or "").strip()
                    if text:
                        return text
                    VISION_LAST_ERROR.update(endpoint=ep["name"], model=ep["model"], error="empty_reply")
                    code = None
                    break
                except Exception as exc:
                    code, detail = _describe(exc)
                    VISION_LAST_ERROR.update(endpoint=ep["name"], model=ep["model"], status=code,
                                             error=detail[:300], attempts=attempt + 1)
                    _note_failure(ep, exc)
                    busy = code in (429, 500, 502, 503, 504) or (code is None and "Timeout" in detail)
                    if code is None and "Timeout" in detail:
                        VISION_LAST_ERROR["status"] = 504
                    if busy and wait is not None and deadline - time.monotonic() > wait + 10:
                        time.sleep(wait)          # "high demand" spikes usually clear in seconds
                        continue
                    break
            if code == 400 and payload is not base:
                continue                          # try again without JSON mode / reasoning_effort
            break
    return None


# Waits (seconds) between retries when the vision model is busy (503 high demand / 429 / timeout).
_VISION_RETRY_WAITS = [2.0, 5.0]


def _explain_http(code: int) -> str:
    return {
        401: "API key rejected (401). LLM_API_KEY is missing or invalid for this provider.",
        403: "Forbidden (403). The key may lack access, or the model/region is restricted.",
        404: "Not found (404). The base URL or model is wrong for this provider.",
        429: "Rate-limited (429). The free tier is momentarily exhausted — retry shortly.",
    }.get(code, f"Provider returned HTTP {code} — see 'error' (a common cause is a decommissioned "
                f"model name in LLM_MODEL).")


def diagnose() -> dict[str, Any]:
    """Explain whether the LIVE assistant (LLM) is usable. Safe to run in prod: it NEVER prints the
    key — only whether one is set — and makes one tiny 'ping' call to the configured LLM so the exact
    failure (401 bad key / 400 decommissioned model / connect timeout) is visible instead of the
    generic 'live assistant unavailable' the chat shows. Run in the web container's environment."""
    key_set = bool(settings.llm_api_key and settings.llm_api_key != "ollama")
    info: dict[str, Any] = {
        "provider": settings.llm_provider, "llm_enabled": settings.llm_enabled,
        "base_url": settings.effective_llm_base_url, "model": settings.effective_llm_model,
        "use_tools": settings.effective_llm_use_tools, "api_key_set": key_set,
        "llm_active": llm_active(),
    }
    if not settings.llm_enabled:
        info["status"] = "off"
        info["reason"] = ("LLM_PROVIDER is 'search' — there is no live assistant, only templated "
                          "search. Set LLM_PROVIDER=groq and LLM_API_KEY=<free Groq key> in .env, "
                          "then redeploy.")
        return info
    hosted = info["base_url"].startswith("http") and "localhost" not in info["base_url"]
    if hosted and not key_set:
        info["hint"] = "LLM_API_KEY looks unset (still the default) — a hosted provider will reject calls."
    info.update(_ping(_primary_endpoint()))
    fb = _fallback_endpoint()
    if fb:
        info["backup"] = {"provider": fb["provider"], "base_url": fb["base"], "model": fb["model"],
                          "api_key_set": True, **_ping(fb)}
    else:
        info["backup"] = {"status": "off", "reason": "No backup LLM. Set LLM_FALLBACK_API_KEY=<free Gemini key> "
                          "(aistudio.google.com) in .env so Dost keeps answering if the main model fails."}
    cl = _claude_endpoint()
    from . import llm_budget
    info["paid_budget"] = llm_budget.status("anthropic")
    info["last_resort"] = ({"provider": "anthropic", "model": cl["model"], "api_key_set": True, **_ping(cl)}
                           if cl else {"status": "off", "reason": "Optional. Set ANTHROPIC_API_KEY in .env to "
                                       "use Claude when both Groq and Gemini fail (paid)."})
    return info


def _ping(ep: dict | None) -> dict:
    """One tiny call straight to this endpoint (no failover), with the exact failure reason."""
    if not ep:
        return {"status": "error", "reason": "not configured"}
    try:
        msg = _post(ep, {"messages": [{"role": "user", "content": "ping"}], "temperature": 0})
        return {"status": "ok", "sample": (msg.get("content") or "")[:80]}
    except httpx.HTTPStatusError as exc:
        return {"status": "error", "http_status": exc.response.status_code,
                "error": exc.response.text[:300], "reason": _explain_http(exc.response.status_code)}
    except Exception as exc:
        code, detail = _describe(exc)
        if code is not None:
            return {"status": "error", "http_status": code, "error": detail, "reason": _explain_http(code)}
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}",
                "reason": (f"Could not reach the LLM at {ep['base']} — check the VPS can "
                           "egress there (DNS/firewall) and the URL is correct.")}


# Local-intent words that benefit from a location; and a crude "did they name a place" check.
_LOCAL_WORDS = ("restaurant", "food", "eat", "dinner", "lunch", "thali", "temple", "mandir",
                "grocery", "store", "salon", "threading", "doctor", "clinic", "dentist",
                "studio", "yoga", "dance", "class", "sweets", "mithai", "bakery", "jewelry",
                "jeweler", "saree", "near me", "nearby", "around me", "lawyer", "attorney",
                "cpa", "accountant", "realtor", "tutor", "event")
_STATES = ("al", "ak", "az", "ar", "ca", "co", "ct", "de", "fl", "ga", "hi", "id", "il", "in",
           "ia", "ks", "ky", "la", "me", "md", "ma", "mi", "mn", "ms", "mo", "mt", "ne", "nv",
           "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok", "or", "pa", "ri", "sc", "sd", "tn",
           "tx", "ut", "vt", "va", "wa", "wv", "wi", "wy")

# Full US state names -> USPS code, for "...in texas" style queries.
_STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "florida": "FL", "georgia": "GA",
    "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA",
    "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS",
    "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV", "new hampshire": "NH",
    "new jersey": "NJ", "new mexico": "NM", "north carolina": "NC", "north dakota": "ND",
    "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI",
    "south carolina": "SC", "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT",
    "vermont": "VT", "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY",
}

# Diaspora-hub cities/metros people actually type -> (city, state). Metro phrases that span many
# cities map to (None, state) so we filter by state, not one city.
_CITY_LOCATIONS = {
    "dallas": ("Dallas", "TX"), "plano": ("Plano", "TX"), "irving": ("Irving", "TX"),
    "frisco": ("Frisco", "TX"), "houston": ("Houston", "TX"), "austin": ("Austin", "TX"),
    "chicago": ("Chicago", "IL"), "naperville": ("Naperville", "IL"), "schaumburg": ("Schaumburg", "IL"),
    "atlanta": ("Atlanta", "GA"), "seattle": ("Seattle", "WA"), "redmond": ("Redmond", "WA"),
    "bellevue": ("Bellevue", "WA"), "phoenix": ("Phoenix", "AZ"), "boston": ("Boston", "MA"),
    "philadelphia": ("Philadelphia", "PA"), "raleigh": ("Raleigh", "NC"), "cary": ("Cary", "NC"),
    "morrisville": ("Morrisville", "NC"), "durham": ("Durham", "NC"), "detroit": ("Detroit", "MI"),
    "troy": ("Troy", "MI"), "canton": ("Canton", "MI"), "edison": ("Edison", "NJ"),
    "iselin": ("Iselin", "NJ"), "jersey city": ("Jersey City", "NJ"), "parsippany": ("Parsippany", "NJ"),
    "piscataway": ("Piscataway", "NJ"), "san jose": ("San Jose", "CA"), "fremont": ("Fremont", "CA"),
    "sunnyvale": ("Sunnyvale", "CA"), "santa clara": ("Santa Clara", "CA"), "milpitas": ("Milpitas", "CA"),
    "cupertino": ("Cupertino", "CA"), "san francisco": ("San Francisco", "CA"),
    "los angeles": ("Los Angeles", "CA"), "irvine": ("Irvine", "CA"), "artesia": ("Artesia", "CA"),
    "queens": ("Queens", "NY"),
}
_METRO_LOCATIONS = {  # phrase -> (None=any city, state)
    "bay area": (None, "CA"), "silicon valley": (None, "CA"), "socal": (None, "CA"),
    "nyc": (None, "NY"), "new york city": (None, "NY"), "new york": (None, "NY"),
    "dfw": ("Dallas", "TX"), "central jersey": (None, "NJ"), "north jersey": (None, "NJ"),
}


def _extract_location(text: str) -> tuple[str | None, str | None]:
    """Pull a (city, state) hint from free text. City/metro phrases win (longest first), then a
    full state name, then a 2-letter code after a comma ("Edison, NJ"). ("", "") -> nothing."""
    t = (text or "").lower()
    if not t:
        return None, None
    places = sorted({**_CITY_LOCATIONS, **_METRO_LOCATIONS}.items(), key=lambda kv: -len(kv[0]))
    for phrase, (c, s) in places:
        if re.search(rf"\b{re.escape(phrase)}\b", t):
            return c, s
    for name, abbr in _STATE_NAMES.items():
        if re.search(rf"\b{name}\b", t):
            return None, abbr
    m = re.search(r",\s*([a-z]{2})\b", t)  # only trust a bare 2-letter code after a comma
    if m and m.group(1) in _STATES:
        return None, m.group(1).upper()
    return None, None


def _needs_location(messages: list[dict], geo: dict | None, filters: dict | None) -> bool:
    """Ask for a city only ONCE — on the first turn — when there's no geo, clear local intent,
    and no place named. After we've replied at all, never re-ask: the user's next message is
    taken as the location (see _search_query). This prevents the clarify loop."""
    if geo:
        return False
    if any(m.get("role") == "assistant" for m in messages):
        return False  # we've already responded once — don't loop; treat next msg as the answer
    text = _last_user(messages).lower()
    if not text:
        return False
    has_intent = any(w in text for w in _LOCAL_WORDS) or bool((filters or {}).get("vertical"))
    if not has_intent:
        return False
    if "near me" in text or "nearby" in text or "around me" in text:
        return True  # wants local but we have no coordinates
    named_place = (bool(re.search(r"\bin\s+[a-z]{3,}", text)) or "," in text
                   or any(re.search(rf"\b{s}\b", text) for s in _STATES)
                   or _extract_location(text) != (None, None))
    return not named_place


def _replace_last_user(messages: list[dict], text: str) -> list[dict]:
    """A copy of the history with the latest user turn replaced by `text` (its English form), so the
    LLM + its tool search operate on English while the reply still goes back in-language (_lang_note)."""
    out = [dict(m) for m in messages]
    for m in reversed(out):
        if m.get("role") == "user":
            m["content"] = text
            break
    return out


# --- movies: a non-geographic vertical (its own table), wired into the chat so "what Telugu movies
# are playing" returns poster cards + a showtimes link instead of falling through to a place search.
_MOVIE_WORDS = ("movie", "movies", "film", "films", "cinema", "theater", "theatre", "showtime",
                "showtimes", "now showing", "in theaters", "in theatres", "box office")
_MOVIE_LANGS = {"telugu": "Telugu", "tollywood": "Telugu", "hindi": "Hindi", "bollywood": "Hindi",
                "tamil": "Tamil", "kollywood": "Tamil", "malayalam": "Malayalam", "mollywood": "Malayalam",
                "kannada": "Kannada", "sandalwood": "Kannada", "punjabi": "Punjabi", "bengali": "Bengali",
                "marathi": "Marathi", "gujarati": "Gujarati"}


def _is_movie_query(query: str) -> bool:
    ql = (query or "").lower()
    return any(w in ql for w in _MOVIE_WORDS)


def _movie_language(query: str) -> str | None:
    ql = (query or "").lower()
    return next((v for k, v in _MOVIE_LANGS.items() if k in ql), None)


def _movies_reply(query: str, filters: dict | None) -> dict:
    """Answer a movie query from the movies table with poster cards + showtimes links."""
    from . import movies
    lang = _movie_language(query)
    rows = movies.list_in_theaters(language=lang, limit=12)
    if not rows:
        which = f"{lang} " if lang else "Indian "
        return {"reply": f"I don't see any {which}movies listed in US theaters right now — check the "
                "Movies page or try again soon.", "cards": [], "provider": "movies"}
    cards = []
    for m in rows:
        yr = str(m.get("release_date"))[:4] if m.get("release_date") else None
        cards.append({
            "vertical": "movies", "name": m.get("title"), "id": None,
            "description": (m.get("overview") or "")[:240], "photo_url": m.get("poster_url"),
            "website": m.get("ticket_url"),                       # -> "Visit website" = find showtimes
            "features": [x for x in ([m.get("language"), yr] + (m.get("genres") or [])) if x],
        })
    which = f"{lang} " if lang else "Indian "
    return {"reply": f"Here are {which}movies now in US theaters — open a title to find showtimes and "
            "buy tickets near you. 🎬", "cards": cards, "provider": "movies"}


# --- deals: "free biryani coupons in Dallas" -> live owner offers + DealsBanana coupons. Every
# DealsBanana card links to its DealsBanana claim page (claiming + the QR live there). "offer" is
# deliberately NOT a trigger word: "restaurants that offer catering" is a place search.
_DEAL_RE = re.compile(r"\b(deals?|coupons?|discounts?|promos?|promotions?|bogo|freebies?|vouchers?|specials|"
                      r"clearance|special offers?|offers)\b|(?<!for )\bsales?\b(?! (?:tax|job|jobs|rep|person))"
                      r"|\d+\s*%\s*off\b|\bpercent off\b")
_DEAL_STOP = {"sale", "sales", "offers", "offer", "specials", "special", "clearance",
              "deal", "deals", "coupon", "coupons", "discount", "discounts", "promo", "promos",
              "promotion", "promotions", "bogo", "freebie", "freebies", "voucher", "vouchers", "any",
              "are", "there", "the", "for", "near", "me", "in", "at", "on", "show", "find", "get",
              "what", "whats", "some", "good", "best", "this", "week", "weekend", "today", "free",
              "indian", "restaurant", "restaurants", "food", "off", "percent", "and", "with", "a",
              "an", "of", "to", "i", "want", "looking", "do", "you", "have", "is", "please", "now"}


def _is_deal_query(query: str) -> bool:
    return bool(_DEAL_RE.search((query or "").lower()))


def _promo_posters(city: str | None) -> list[dict]:
    """Live business-promotion posters (sales, grand openings, specials) -- skipping ones already shown
    as their listing's Offer, so nothing appears twice."""
    try:
        from . import posters
        if not posters.enabled():
            return []
        rows = posters.live(city=city, kind="promo", limit=20, newest=True) if city else \
            posters.live(kind="promo", limit=20, newest=True)
        return [p for p in rows if not p.get("offer_post_id")]
    except Exception:
        return []


def _promo_cards(rows: list[dict]) -> list[dict]:
    from . import posters
    out = []
    for p in rows:
        x = posters.extras(p)
        feats = [f for f in (p.get("organizer"), ", ".join(y for y in (p.get("city"), p.get("state")) if y),
                             x.get("price")) if f]
        out.append({"vertical": "posts", "id": p["id"], "name": p["title"],
                    "description": (p.get("description") or "")[:240],
                    "photo_url": (posters._base() + posters.thumb_src(p)) if p.get("image_path") else None,
                    "website": posters.url_for(p), "cta_label": "See the poster", "city": p.get("city"),
                    "state": p.get("state"), "lat": p.get("lat"), "lng": p.get("lng"), "features": feats})
    return out


def _deals_reply(query: str, filters: dict | None, geo: dict | None = None) -> dict:
    """Answer a deal query with deal cards. City = one named in the query (among cities that have
    deals), else the browser's city; a dish word ('biryani', 'chai') narrows when it matches."""
    from . import deals, owner_content
    ql = (query or "").lower()
    city = next((c["city"] for c in sorted(deals.cities(), key=lambda c: -len(c["city"] or ""))
                 if c.get("city") and re.search(rf"\b{re.escape(c['city'].lower())}\b", ql)), None)
    if not city and geo and geo.get("lat") is not None and geo.get("lng") is not None:
        try:
            from .pipeline import clean
            city, _st = clean.fill_location(None, None, float(geo["lat"]), float(geo["lng"]))
        except Exception:
            city = None
    rows = owner_content.live_offers(city=city, limit=40) if city else []
    promo = _promo_posters(city)
    note = ""
    if city and not rows and not promo:
        note = f"I don't see live deals in {city.title()} right now, so here's what's on elsewhere. "
    if not rows and not promo:
        rows = owner_content.live_offers(limit=40)
        promo = _promo_posters(None)
    words = [w for w in re.findall(r"[a-z]+", ql) if w not in _DEAL_STOP and len(w) > 2
             and not (city and w in city.lower())]
    if words:
        hits = [o for o in rows if any(w in f"{o.get('title')} {o.get('body')}".lower() for w in words)]
        phits = [p for p in promo if any(w in f"{p.get('title')} {p.get('description')} {p.get('text_orig')} "
                                                f"{p.get('organizer')}".lower() for w in words)]
        if hits or phits:
            rows, promo = hits, phits
    if (filters or {}).get("free_only") or re.search(r"\bfree\b", ql):
        rows = [o for o in rows if not o.get("partner") or o.get("is_free")] or rows
    rows = rows[:12]
    promo = promo[:max(0, 12 - len(rows))] if rows else promo[:12]
    if not rows and not promo:
        return {"reply": "There are no live deals right now. Check the Deals page again soon.",
                "cards": [], "provider": "deals"}
    cards = []
    for o in rows:
        partner = o.get("partner")
        feats = [x for x in (o.get("name"), ", ".join(x for x in (o.get("city"), o.get("state")) if x))
                 if x]
        if partner:
            feats += [deals.price_label(o)] + ([f"{o['remaining']} left"] if o.get("remaining") else [])
            if o.get("expires_at"):
                feats.append(deals.ends_label(o))
        cards.append({"vertical": "deals", "name": o.get("title"), "id": None,
                      "description": (o.get("body") or "")[:240], "photo_url": o.get("image_url"),
                      "website": o.get("url"),       # DealsBanana claim page / our listing page
                      "cta_label": "Claim on DealsBanana" if partner else "View offer",
                      "features": feats})
    cards += _promo_cards(promo)
    where = f" in {city.title()}" if city and not note else ""
    has_partner = any(o.get("partner") for o in rows)
    tail = (" Tap a deal to claim it on DealsBanana, then show the QR at the restaurant."
            if has_partner else "")
    return {"reply": f"{note}Here are live deals{where}. 🎟{tail}", "cards": cards, "provider": "deals"}


# --- news: "latest H-1B news" / "news for Indians in the USA" -> our roundups + the headline feed,
# newest first, filtered by topic words when they match. Headlines link to the source.
_NEWS_RE = re.compile(r"\b(news|headlines?|latest updates?|what'?s new with|current affairs)\b")
_NEWS_STOP = {"news", "headline", "headlines", "latest", "update", "updates", "the", "for", "about",
              "on", "in", "of", "what", "whats", "is", "are", "any", "today", "this", "week", "recent",
              "indian", "indians", "usa", "us", "america", "american", "americans", "nri", "show", "me",
              "give", "tell", "and", "community", "current", "affairs", "new", "with"}


def _is_news_query(query: str) -> bool:
    return bool(_NEWS_RE.search((query or "").lower()))


def _news_reply(query: str, filters: dict | None) -> dict:
    from . import articles, news
    ql = (query or "").lower()
    words = [w for w in re.findall(r"[a-z0-9-]+", ql) if w not in _NEWS_STOP and len(w) > 2]
    arts = articles.latest(limit=6) if articles.enabled() else []
    heads = news.latest(limit=30) if news.enabled() else []

    def hit(text: str) -> bool:
        t = (text or "").lower().replace("h1b", "h-1b")
        return any(w.replace("h1b", "h-1b") in t for w in words)
    if words:
        arts = [a for a in arts if hit(f"{a.get('title')} {a.get('dek')}")] or ([] if heads else arts)
        hh = [h for h in heads if hit(h.get("title"))]
        heads = hh or heads
    cards = []
    base = settings.public_web_url.rstrip("/")
    for a in arts[:2]:
        cards.append({"vertical": "news", "id": None, "name": a.get("title"),
                      "description": (a.get("dek") or "")[:240], "website": f"{base}/article/{a['slug']}",
                      "cta_label": "Read the roundup", "features": [articles.CATEGORIES.get(a.get("category"), "Roundup")]})
    for h in heads[:10 - len(cards)]:
        when = h["published_at"].strftime("%b %d") if hasattr(h.get("published_at"), "strftime") else ""
        cards.append({"vertical": "news", "id": None, "name": h.get("title"), "description": "",
                      "website": h.get("url"), "cta_label": "Read at source",
                      "features": [x for x in (h.get("source"), when) if x]})
    if not cards:
        return {"reply": "I don't have fresh headlines right now — try the News page in a little while.",
                "cards": [], "provider": "news"}
    topic = f" on {' '.join(words)}" if words and any(hit(c['name'] or '') for c in cards) else ""
    return {"reply": f"Here's the latest news for Indians in the USA{topic} — newest first. 📰",
            "cards": cards, "provider": "news"}


# --- today: "today's tithi", "what's happening in Indian America today" -> the daily briefing.
_TODAY_RE = re.compile(r"\b(tithi|panchang|panchangam|nakshatra)\b|\b(happening|going on)\b.*\btoday\b"
                       r"|\btoday in indian america\b|\bdaily briefing\b")


def _is_today_query(query: str) -> bool:
    return bool(_TODAY_RE.search((query or "").lower()))


def _today_reply(query: str, filters: dict | None, geo: dict | None) -> dict:
    from . import today
    city, st = _extract_location(query)
    lat = lng = None
    if geo and geo.get("lat") is not None:
        lat, lng = float(geo["lat"]), float(geo["lng"])
    feed = today.assemble(city=city, state=st, lat=lat, lng=lng)
    parts = []
    if feed.get("tithi"):
        parts.append(f"🌙 Today's tithi is {feed['tithi'].replace(' (approx.)', '')} (approximate — confirm with "
                     "your temple's panchang).")
    fest = feed.get("festival")
    if fest:
        parts.append(f"{fest.get('emoji') or '🎉'} {fest['name']} is {fest['when']}."
                     + (f" {fest['greeting']}" if fest.get("greeting") and fest["days_until"] <= 1 else ""))
    cards = []
    for e in (feed.get("events") or [])[:4]:
        _st = _local_time(e.get("start_at"), e.get("state"))
        when = _st.strftime("%a %b %d, %I:%M %p").replace(" 0", " ") if hasattr(_st, "strftime") else ""
        cards.append({"vertical": "events", "id": None, "name": e.get("name"),
                      "description": "", "website": f"{settings.public_web_url.rstrip('/')}/events",
                      "cta_label": "See event", "features": [x for x in (when, e.get("venue_name"), e.get("city")) if x]})
    if cards:
        parts.append("Coming up near you:")
    parts.append("Your full daily briefing is on the Today page.")
    return {"reply": " ".join(parts), "cards": cards, "provider": "today"}


# --- community Q&A: "questions about OPT", "what does the community say about H-4 EAD"
_QA_RE = re.compile(r"\b(community|people|others|anyone)\b.*\b(say|says|think|experience|recommend|know)\b"
                    r"|\bquestions? (about|on|regarding)\b|\bq ?& ?a\b|\bask the community\b")
_QA_STOP = {"what", "does", "do", "the", "community", "say", "says", "about", "on", "regarding", "questions",
            "question", "people", "others", "anyone", "think", "know", "experience", "experiences",
            "recommend", "ask", "any", "is", "are", "there", "for", "q&a", "qa", "and", "with", "in", "of"}


def _is_qa_query(query: str) -> bool:
    return bool(_QA_RE.search((query or "").lower()))


def _qa_reply(query: str, filters: dict | None) -> dict:
    from . import qa
    if not qa.enabled():
        return {"reply": "Community Q&A isn't available right now.", "cards": [], "provider": "qa"}
    words = [w for w in re.findall(r"[a-z0-9-]+", (query or "").lower()) if w not in _QA_STOP and len(w) > 1]
    rows: list[dict] = []
    seen = set()
    for w in ([" ".join(words)] if len(words) > 1 else []) + words:
        for r in qa.search_questions(w, limit=8):
            if r["slug"] not in seen:
                seen.add(r["slug"])
                rows.append(r)
    base = settings.public_web_url.rstrip("/")
    ask = f"{base}/ask"
    if not rows:
        topic = " ".join(words) or "that"
        trend = qa.trending(limit=4)
        cards = [{"vertical": "qa", "id": None, "name": t["title"], "description": "",
                  "website": f"{base}/q/{t['slug']}", "cta_label": "Read answers",
                  "features": [f"{t.get('answer_count') or 0} answers"]} for t in trend]
        return {"reply": f"Nobody has asked about {topic} in our community Q&A yet — you can be the first: {ask} . "
                + ("Here's what people are discussing lately." if cards else ""),
                "cards": cards, "provider": "qa"}
    cards = [{"vertical": "qa", "id": None, "name": r["title"], "description": "",
              "website": f"{base}/q/{r['slug']}", "cta_label": "Read answers",
              "features": [x for x in (f"{r.get('answer_count') or 0} answers",
                                       ", ".join(y for y in (r.get("city"), r.get("state")) if y)) if x]}
             for r in rows[:8]]
    return {"reply": f"Here's what the community has asked and answered. Have your own question? Ask it here: {ask}",
            "cards": cards, "provider": "qa"}


# --- events: "indian events this weekend in Dallas", "garba near me" -> the events calendar, by date.
_EVENT_RE = re.compile(r"\b(events?|garba|dandiya|mela|concerts?|kirtans?|satsangs?|celebrations?|"
                       r"cultural programs?|things to do|what'?s on)\b")
_EVENT_STOP = {"event", "events", "indian", "desi", "near", "me", "in", "this", "next", "weekend", "week",
               "today", "tonight", "tomorrow", "any", "the", "upcoming", "coming", "up", "around", "what",
               "whats", "are", "there", "show", "find", "for", "to", "do", "things", "on", "at", "and"}


def _is_event_query(query: str) -> bool:
    ql = (query or "").lower()
    return bool(_EVENT_RE.search(ql)) and not _is_deal_query(ql)


def _local_time(value, state):
    from .posters import local
    return local(value, state)


def _city_point(city: str | None, st: str | None) -> tuple[float, float] | None:
    """A town's rough centre: the average of our own listings there (no network), else the free
    geocoder (cached)."""
    if not city:
        return None
    try:
        from . import db
        for table in ("restaurants", "temples", "groceries"):
            r = db.query_one(f"SELECT avg(lat) AS a, avg(lng) AS b FROM {table} WHERE lower(city) = lower(%s) "
                             "AND (%s::text IS NULL OR state = %s) AND lat IS NOT NULL", (city, st, st))
            if r and r.get("a") is not None:
                return float(r["a"]), float(r["b"])
    except Exception:
        pass
    try:
        from . import geocode
        return geocode.coords_for(city=city, state=st)
    except Exception:
        return None


def _events_reply(query: str, filters: dict | None, geo: dict | None) -> dict:
    from .events import queries as eq
    ql = (query or "").lower()
    city, st = _extract_location(query)
    words = [w for w in re.findall(r"[a-z]+", ql) if w not in _EVENT_STOP and len(w) > 2
             and not (city and w in city.lower())]
    rows: list[dict] = []
    where = ""
    if city or st:
        rows = eq.get_indian_events(city=city, state=st, limit=40).get("results", [])
        where = f" in {city or st}"
        if not rows and city:
            # Nothing in the town itself: widen to nearby (60, then 150 miles) before the whole state,
            # so "events in Edison NJ" shows NYC/Philly events rather than Texas.
            pt = _city_point(city, st)
            for radius in (60, 150):
                if pt and not rows:
                    rows = eq.get_indian_events(lat=pt[0], lng=pt[1], radius_miles=radius,
                                                limit=40).get("results", [])
                    where = f" within {radius} miles of {city}" if rows else where
        if not rows and city and st:
            rows = eq.get_indian_events(state=st, limit=40).get("results", [])
            where = f" in {st}" if rows else where
    elif geo and geo.get("lat") is not None:
        rows = eq.get_indian_events(lat=float(geo["lat"]), lng=float(geo["lng"]), radius_miles=60, limit=40).get("results", [])
        where = " near you" if rows else ""
    note = ""
    if not rows:
        if where:
            note = (f"I don't see upcoming Indian events{where} yet — if you know of one, drop its poster "
                    f"here and I'll list it. Meanwhile, here's what's coming up elsewhere. ")
        rows = eq.get_indian_events(limit=40).get("results", [])
        where = ""
    if words:
        hits = [e for e in rows if any(w in f"{e.get('name')} {e.get('category')} {e.get('description')} "
                                              f"{' '.join(e.get('tags') or [])}".lower() for w in words)]
        rows = hits or rows
    if re.search(r"\bweekend\b", ql):
        import datetime as _d
        today = _d.date.today()
        sat = today + _d.timedelta(days=(5 - today.weekday()) % 7)
        wk = [e for e in rows if hasattr(e.get("start_at"), "date")
              and sat - _d.timedelta(days=1) <= e["start_at"].date() <= sat + _d.timedelta(days=1)]
        rows = wk or rows
    rows = rows[:10]
    if not rows:
        return {"reply": "I don't see upcoming Indian events right now — check the Events page again soon.",
                "cards": [], "provider": "events"}
    base = settings.public_web_url.rstrip("/")
    cards = []
    for e in rows:
        _st = _local_time(e.get("start_at"), e.get("state"))
        when = _st.strftime("%a %b %d, %I:%M %p").replace(" 0", " ") if hasattr(_st, "strftime") else ""
        cards.append({"vertical": "events", "id": e.get("id"), "name": e.get("name"),
                      "description": (e.get("description") or "")[:200],
                      "address": e.get("address_full"), "city": e.get("city"), "state": e.get("state"),
                      "lat": e.get("lat"), "lng": e.get("lng"), "phone": e.get("phone"),
                      "website": (e.get("source_url") if e.get("source_name") == "poster" else None)
                      or e.get("website") or f"{base}/events", "cta_label": "Event details",
                      "features": [x for x in (when, e.get("venue_name"), e.get("category")) if x]})
    return {"reply": f"{note}Upcoming Indian events{where}, soonest first. 📅", "cards": cards, "provider": "events"}


# --- community posters: "post my flyer" / "extend my post" / "my posters", and answers from live posters
# (rooms for rent, jobs, promotions, notices). Event + class posters already flow through _events_reply.
_POSTING_RE = re.compile(
    r"\b(?:how (?:do|can) i (?:post|upload|add|submit|share|advertise)|(?:post|upload|submit|share|add|put up) "
    r"(?:my|our|an?|this|the) (?:event |business )?(?:poster|flyer|event|ad|promotion|notice|class)|"
    r"(?:extend|renew) (?:my|the|our) (?:post|poster|flyer|ad|event)|my (?:posts|posters|flyers))\b", re.I)
_POSTS_RE = re.compile(
    r"\b(?:rooms? (?:for )?rent|roommates?|room ?mate|sublet|paying guest|pg accommodation|job openings?|"
    r"hiring|vacanc(?:y|ies)|lost (?:and|&) found|lost (?:dog|cat|wallet|phone)|community (?:notices?|posts?|board)|"
    r"notices?|classifieds?|grand opening|promotions?|sales? (?:at|near|in)|store sales?|posters?|flyers?)\b", re.I)


def _is_posting_query(query: str) -> bool:
    return bool(_POSTING_RE.search(query or ""))


def _posting_reply(query: str) -> dict:
    base = settings.public_web_url.rstrip("/")
    ql = (query or "").lower()
    if re.search(r"\b(extend|renew|my (?:posts|posters|flyers))\b", ql):
        return {"reply": f"You can extend, edit or end your posters in **My posters**. Each one stays up "
                         f"{settings.posts_max_days} days, and one tap adds another {settings.posts_max_days} — "
                         "we also email you a reminder the day before it ends.",
                "cards": [{"vertical": "posts", "name": "My posters", "website": f"{base}/account/posts",
                           "cta_label": "Open My posters", "description": "Extend, edit or end your posters."}],
                "provider": "posts"}
    ways = ["📎 tap the paperclip here (or drag the poster onto this page) and I'll read it",
            f"🖼️ use the upload page: {base}/post"]
    if settings.poster_inbox_enabled:
        ways.append(f"✉️ email it to {settings.poster_inbox_address}")
    if settings.whatsapp_enabled and settings.whatsapp_display_number:
        ways.append(f"🟢 WhatsApp it to {settings.whatsapp_display_number} (link your number in Account settings first)")
    return {"reply": "It's free to post an event, class, business promotion or community notice. Any of these "
                     "works:\n- " + "\n- ".join(ways) + f"\n\nI'll pick the category, city and date from the poster "
                     f"and ask if anything's missing. It stays up {settings.posts_max_days} days and you can extend it "
                     "any time. You'll need a free account (Google sign-in works).",
            "cards": [{"vertical": "posts", "name": "Post a poster", "website": f"{base}/post",
                       "cta_label": "Post a poster", "description": "Drop in a photo or PDF — we do the rest."}],
            "provider": "posts"}


def _is_posts_query(query: str) -> bool:
    return bool(_POSTS_RE.search(query or ""))


def _posts_reply(query: str, filters: dict | None, geo: dict | None) -> dict | None:
    """Live community posters matching the question; None (fall through) when there are none."""
    from . import posters
    city, st = _extract_location(query)
    ql = (query or "").lower()
    kind = ("notice" if re.search(r"\b(rent|room|sublet|guest|job|hiring|vacanc|lost|found|notice|classified)", ql)
            else "promo" if re.search(r"\b(sale|promotion|grand opening|offer)", ql) else None)
    rows = posters.search(query, city=city, state=st, kind=kind, limit=10)
    if not rows and (city or st):
        rows = posters.live(city=city, state=st, kind=kind, limit=10)
    if not rows and kind:
        rows = posters.live(kind=kind, limit=10)
    if not rows:
        return None
    cards = []
    for p in rows:
        tz = posters._tz(p.get("state"))
        when = (p["start_at"].astimezone(tz).strftime("%a %b %d") if p.get("start_at") else p.get("recurrence"))
        cards.append({"vertical": "posts", "id": p["id"], "name": p["title"],
                      "description": (p.get("description") or "")[:200], "address": p.get("address"),
                      "city": p.get("city"), "state": p.get("state"), "lat": p.get("lat"), "lng": p.get("lng"),
                      "phone": p.get("phone"), "website": posters.url_for(p), "cta_label": "See the poster",
                      "photo_url": (posters._base() + posters.thumb_src(p)) if p.get("image_path") else None,
                      "features": [x for x in (posters.CATEGORIES.get(p["category"]), when) if x]})
    where = f" in {city or st}" if (city or st) else ""
    return {"reply": f"Here's what the community has posted{where}. 📮", "cards": cards, "provider": "posts"}


# --- festivals: "when is Diwali / how many days until Holi" -> a dated countdown + greeting, instead
# of falling through to the month-only KB article.
_FESTIVAL_WORDS = ("festival", "diwali", "deepavali", "holi", "navratri", "durga puja", "dussehra",
                   "dasara", "pongal", "sankranti", "ugadi", "gudi padwa", "ganesh chaturthi",
                   "janmashtami", "raksha bandhan", "rakhi", "onam", "eid", "ramadan", "baisakhi",
                   "vaisakhi", "shivaratri", "ram navami", "gurpurab", "guru nanak", "karva chauth",
                   "dhanteras", "bhai dooj", "chhath")
_WHEN_WORDS = ("when", "how many days", "days until", "days to", "date of", "what day", "how long until",
               "countdown", "upcoming")


_FESTIVAL_NATIVE = {
    "दिवाली": "diwali", "दीपावली": "diwali", "దీపావళి": "diwali", "होली": "holi", "హోళీ": "holi",
    "హోలీ": "holi", "नवरात्रि": "navratri", "నవరాత్రి": "navratri", "दशहरा": "dussehra",
    "దసరా": "dasara", "संक्रांति": "sankranti", "సంక్రాంతి": "sankranti", "पोंगल": "pongal",
    "उगादि": "ugadi", "ఉగాది": "ugadi", "राखी": "rakhi", "रक्षाबंधन": "raksha bandhan",
    "రాఖీ": "rakhi", "जन्माष्टमी": "janmashtami", "గణేష్ చతుర్థి": "ganesh chaturthi",
    "गणेश चतुर्थी": "ganesh chaturthi", "वैसाखी": "vaisakhi", "बैसाखी": "baisakhi",
    "शिवरात्रि": "shivaratri", "శివరాత్రి": "shivaratri", "ओणम": "onam", "ఓణం": "onam",
    "करवा चौथ": "karva chauth", "धनतेरस": "dhanteras", "भाई दूज": "bhai dooj", "छठ": "chhath",
}
_WHEN_NATIVE = ("कब", "ఎప్పుడు", "कितने दिन", "ఎన్ని రోజులు")


def _festival_english(query: str) -> str:
    q = query or ""
    for native, eng in _FESTIVAL_NATIVE.items():
        if native in q:
            q = q.replace(native, f" {eng} ")
    for w in _WHEN_NATIVE:
        if w in q:
            q = q.replace(w, " when ")
    return q


def _is_festival_query(query: str) -> bool:
    ql = _festival_english(query or "").lower()
    if not any(w in ql for w in _FESTIVAL_WORDS):
        return False
    return any(w in ql for w in _WHEN_WORDS) or "festival" in ql


def _festival_reply(query: str, filters: dict | None) -> dict:
    """Dated countdown + greeting for a festival query. Grounded in festivals.FESTIVAL_DATES."""
    from . import festivals
    query = _festival_english(query)
    hit = festivals.find(query)
    if hit is None:                                          # 'upcoming festivals' with no named one
        up = festivals.upcoming(4)
        if not up:
            return {"reply": "I don't have upcoming festival dates handy right now.", "cards": [],
                    "provider": "festival"}
        lines = "; ".join(f"{e['emoji']} {e['name']} in {e['days_until']} day"
                          f"{'s' if e['days_until'] != 1 else ''}" for e in up)
        return {"reply": f"Upcoming festivals: {lines}. (Dates are approximate for lunar festivals — "
                "confirm with your local temple or panchang.)", "cards": [], "provider": "festival"}
    d = hit["days_until"]
    when = "today! 🎉" if d == 0 else ("tomorrow" if d == 1 else f"in {d} days")
    dt = hit["date"]
    date_str = (f"{dt.strftime('%A, %B')} {dt.day}, {dt.year}"   # platform-independent (no %-d)
                if hasattr(dt, "strftime") else str(dt))
    return {"reply": f"{hit['emoji']} {hit['name']} is {when} — {date_str}. {hit['greeting']} "
            "(Exact dates for lunar festivals can shift by a day — confirm locally.)",
            "cards": [], "provider": "festival"}


# --- H-1B visa sponsors: another non-geographic vertical (its own table), wired into the chat.
_H1B_WORDS = ("h-1b", "h1b", "h 1b", "visa sponsor", "sponsor visa", "sponsors visa",
              "visa sponsorship", "sponsoring employer", "who sponsors", "companies that sponsor")
# Words to drop when guessing a company name from the query (word-based, so 'infosys' is preserved).
_H1B_STOP = {"visa", "visas", "sponsor", "sponsors", "sponsoring", "sponsorship", "employer", "employers",
             "company", "companies", "hire", "hires", "hiring", "who", "that", "which", "for", "the",
             "top", "best", "list", "show", "find", "near", "indians", "indian", "people", "jobs",
             "job", "and", "are", "any", "biggest", "largest", "most", "do", "does", "many",
             "applications", "h-1b", "h1b"}


_H1B_SPONSOR_HINTS = ("sponsor", "employer", "compan", "who hires", "hiring", "petition", "wage",
                      "salary", "lca")


def _is_h1b_query(query: str) -> bool:
    """A question about WHICH EMPLOYERS sponsor H-1Bs. News ("latest H-1B news") and explainers
    ("difference between H-1B and L-1", "how does the H-1B lottery work") go elsewhere."""
    ql = (query or "").lower()
    if not any(w in ql for w in _H1B_WORDS):
        return False
    if _is_news_query(ql):
        return False
    if any(w in ql for w in _H1B_SPONSOR_HINTS):
        return True
    return not re.search(r"\b(what|how|why|difference|explain|rules?|lottery|cap|process|change)\b", ql)


def _h1b_reply(query: str, filters: dict | None) -> dict:
    """Answer an H-1B sponsor query from the h1b_sponsors table."""
    from . import h1b
    _city, st = _extract_location(query)                   # robust "...in TX / in New Jersey" parsing
    words = [w for w in re.findall(r"[a-z][a-z&.]{2,}", (query or "").lower())
             if w not in _H1B_STOP]
    state_words = {k for k, v in _STATE_NAMES.items() if v == st} if st else set()
    words = [w for w in words if w not in state_words and w != (st or "").lower()]
    name = " ".join(words).strip() or None
    rows = h1b.search_sponsors(q=name, state=st, limit=12)
    if not rows and name and st:                           # too narrow -> widen
        rows = h1b.search_sponsors(state=st, limit=12)
    if not rows and name:
        rows = h1b.search_sponsors(q=name, limit=12)
    if not rows:
        return {"reply": "I don't have H-1B sponsor data loaded yet (or nothing matched). Try the "
                "Employers page.", "cards": [], "provider": "h1b"}
    cards = []
    for r in rows:
        wage = f" · ~${r['median_wage']:,}/yr median" if r.get("median_wage") else ""
        roles = ", ".join((r.get("top_titles") or [])[:3])
        cards.append({"vertical": "employers", "id": None,
                      "name": r.get("display_name") or r["employer"],
                      "description": h1b.summary(r) + "."
                      + (f" Trend: {h1b.trend(r)}." if h1b.trend(r) else "")
                      + (f" Roles: {roles}." if roles else ""),
                      "features": list((r.get("top_states") or [])[:5])})
    where = f" in {st}" if st else ""
    return {"reply": f"Top H-1B visa sponsors{where}, by approved petitions (USCIS public data). 💼",
            "cards": cards, "provider": "h1b"}


# --------------------------------------------------------------------------------- follow-ups
# After an answer, offer the next move. Generated from the results themselves rather than by the
# model: deterministic, instant, and free — it works identically when llm_provider is "search".
#
# A chip is either {"label", "send"} (ask a new question) or {"label", "action"} (change a filter
# and re-run the same query, or open the compare table client-side).
_MAX_FOLLOWUPS = 5

# Tags worth offering as a narrowing step, in the order we would suggest them. Only tags actually
# present on the results are offered, so we never promise a filter that returns nothing.
_REFINE_TAGS = ("vegetarian", "vegan", "jain", "halal", "delivery", "takeout", "catering",
                "outdoor-seating", "wheelchair-accessible", "parking")


def _distinct(values) -> list:
    seen, out = set(), []
    for v in values:
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def followups(query: str, cards: list[dict], filters: dict | None = None,
              geo: dict | None = None) -> list[dict]:
    """Contextual next steps for the answer just given. Empty list when nothing useful applies."""
    f = filters or {}
    out: list[dict] = []
    q = (query or "").strip()

    if not cards:
        # A miss is the most valuable moment to offer a wider net rather than a dead end.
        if f.get("open_now"):
            out.append({"label": "Include closed places", "action": "clear_open_now"})
        if f.get("vertical"):
            out.append({"label": "Search all categories", "action": "vertical:"})
        out.append({"label": "🗂️ Browse by category", "send": "", "href": "/browse"})
        return out[:_MAX_FOLLOWUPS]

    # Narrow by what's actually open, but only when the data can answer it.
    if not f.get("open_now") and any(c.get("open_now") is not None for c in cards):
        out.append({"label": "● Open now", "action": "open_now"})

    # Mixed result sets: let one category take over.
    verts = _distinct(c.get("vertical") for c in cards)
    if not f.get("vertical") and len(verts) > 1:
        for v in verts[:2]:
            label = v.replace("_", " ")
            out.append({"label": f"Only {label}", "action": f"vertical:{v}"})

    # Sort/narrow by quality when ratings exist.
    if any((c.get("community_rating") or c.get("rating")) for c in cards) and q:
        out.append({"label": "★ Top rated", "send": f"best rated {q}"})

    # Offer a dietary/service refinement that the results genuinely support.
    present = {t for c in cards for t in (c.get("features") or [])}
    for tag in _REFINE_TAGS:
        if len(out) >= _MAX_FOLLOWUPS - 1:
            break
        if tag in present and tag not in q.lower():
            out.append({"label": tag.replace("-", " "), "send": f"{q} {tag}".strip()})

    # Distance only helps if we do not already know where they are.
    if not _point(geo) and q and len(out) < _MAX_FOLLOWUPS:
        out.append({"label": "📍 Near me", "action": "near_me"})

    if len(cards) >= 2 and len(out) < _MAX_FOLLOWUPS:
        out.append({"label": f"⇄ Compare top {min(3, len(cards))}", "action": "compare"})

    return out[:_MAX_FOLLOWUPS]


def reply(messages: list[dict], geo: dict | None = None, filters: dict | None = None) -> dict:
    """Produce an assistant reply, then guarantee it's in the user's chosen language.

    Single choke-point: whatever branch produced the reply (movies, H-1B, clarify, knowledge, LLM,
    grounded, plain search, discovery, decline, web fallback), the visible `reply` text is localized
    to the selected language. `_localize` no-ops for English and for text already in native script,
    so LLM-authored in-language replies are untouched and only stray English gets translated."""
    out = _reply_impl(messages, geo, filters)
    lang = (filters or {}).get("lang")
    if lang in ("hi", "te") and out.get("reply"):
        out["reply"] = _localize(out["reply"], lang)
    return out


def _reply_impl(messages: list[dict], geo: dict | None = None, filters: dict | None = None) -> dict:
    """Produce an assistant reply for a chat history. Never raises into the web layer."""
    messages = [m for m in (messages or []) if m.get("role") in ("user", "assistant")][-12:]
    raw = _search_query(messages)
    # The directory AND the LLM's tool search are English. Translate a Hindi/Telugu request to
    # English and feed the ENGLISH message to the engine — so the search is reliable instead of
    # depending on the model to translate its own tool query (the part that was failing). The reply
    # still goes back in the user's language via _lang_note.
    query = _english(raw, filters)
    # Movies + H-1B sponsors are national (their own tables, not the place directory) -> answer
    # directly, before any "which city?" prompt or place search.
    if query and _is_movie_query(query):
        return _movies_reply(query, filters)
    if query and _is_news_query(query):
        return _news_reply(query, filters)
    if query and _is_today_query(query):
        return _today_reply(query, filters, geo)
    if query and _is_qa_query(query):
        return _qa_reply(query, filters)
    if query and _is_h1b_query(query):
        return _h1b_reply(query, filters)
    if query and (_is_festival_query(query) or _is_festival_query(raw)):
        return _festival_reply(query if _is_festival_query(query) else raw, filters)
    if query and _is_posting_query(query):
        return _posting_reply(query)
    if query and _is_posts_query(query):
        got = _posts_reply(query, filters, geo)
        if got:
            return got
    if query and _is_deal_query(query):
        return _deals_reply(query, filters, geo)
    if query and _is_event_query(query):
        res = _events_reply(query, filters, geo)
        try:
            from . import posters as _pp
            if _pp.enabled():
                res.setdefault("suggest_add", {"label": "📮 Organizing something? Post your poster free",
                                               "url": settings.public_web_url.rstrip("/") + "/post"})
        except Exception:
            pass
        return res
    if _needs_location(messages, geo, filters):
        return {"reply": "Which city or area should I look in? For example: “Edison, NJ”, "
                "“Jersey City”, or “Bay Area”.", "cards": [], "provider": "clarify"}
    eng_messages = _replace_last_user(messages, query) if (query and query != raw) else messages
    # Free-form knowledge question (explain/what/how, no place named) -> answer in prose from the
    # knowledge base (then the free web), instead of forcing listing cards.
    if query and is_indian_american_topic(query) and _is_knowledge_question(query, filters):
        return _knowledge_reply(query, eng_messages, geo, filters)
    if llm_active():
        try:
            engine = _llm_reply if settings.effective_llm_use_tools else _grounded_reply
            out = engine(eng_messages, geo, filters)
        except Exception as exc:  # LLM unreachable/misconfigured -> degrade to search
            out = _search_reply(eng_messages, geo, filters)
            out["reply"] = ("(Live assistant is unavailable right now — showing a direct "
                            f"search instead.) {out['reply']}")
            out["llm_error"] = type(exc).__name__
    else:
        out = _search_reply(eng_messages, geo, filters)

    # Directory found nothing for a real query. Route the dead-end into something useful:
    #  - off-topic            -> polite decline
    #  - local business/place -> a DISCOVERY conversation (ask a follow-up + invite them to add it)
    #  - general knowledge    -> answer from free web sources
    if query and not out.get("cards"):
        if not is_indian_american_topic(query):
            return _decline(query)
        if _is_local_request(query, filters):
            return _discovery_reply(query, eng_messages, geo, filters)
        return _web_fallback(query, geo, filters)
    # Thin result in a submission-fed vertical -> invite the visitor to add one they know.
    if query and out.get("cards") and "contribute" not in out:
        inv = _thin_contribute(query, filters, out["cards"])
        if inv:
            out["contribute"] = inv
    return out
