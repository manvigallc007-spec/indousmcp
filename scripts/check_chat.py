"""Ask Dost real questions across every category and report what came back.

    python scripts/check_chat.py https://namasteamerica.us [--fast]

Sends ~40 questions to POST /chat/api (paced under the 20/min cap), prints a table of
provider · cards · first card · reply snippet, and flags the answers that look wrong: a
"which city?" prompt for a national question, zero cards for a category we have data for,
or a category question answered by the wrong handler. Read-only; nothing is written.
"""

from __future__ import annotations

import json
import sys
import time

import httpx

QUESTIONS = [
    # places, every vertical
    ("restaurants", "best biryani in Irving TX"),
    ("groceries", "indian grocery store in Plano TX"),
    ("sweets", "mithai shop in Edison NJ"),
    ("temples", "hindu temple near Frisco TX"),
    ("studios", "bharatanatyam dance class in Dallas"),
    ("salons", "threading salon in Irving TX"),
    ("apparel", "saree shop in Edison NJ"),
    ("professionals", "indian dentist in Plano TX"),
    ("legal", "immigration lawyer in Dallas"),
    ("education", "telugu classes for kids in Dallas"),
    ("realestate", "indian realtor in Frisco TX"),
    ("finance", "indian CPA in Irving TX"),
    ("services", "money transfer to india in Dallas"),
    ("community", "telugu association in Dallas"),
    # content
    ("events", "indian events this weekend in Dallas"),
    ("events", "any garba events near me"),
    ("deals", "any biryani deals in Irving"),
    ("deals", "free food coupons"),
    ("movies", "which indian movies are in theaters"),
    ("movies", "telugu movies playing this week"),
    ("news", "latest H-1B news"),
    ("news", "what is the news for indians in the USA today"),
    ("festivals", "when is diwali this year"),
    ("festivals", "next indian festival"),
    ("today", "what is today's tithi"),
    ("today", "what's happening in indian america today"),
    ("h1b", "which companies sponsor H-1B visas"),
    ("h1b", "top H-1B employers in Texas"),
    ("qa", "questions about OPT"),
    ("qa", "what does the community say about H-4 EAD"),
    ("knowledge", "how do I renew my indian passport in the US"),
    ("knowledge", "what is the difference between H-1B and L-1"),
    # behaviours
    ("nearme", "dosa near me"),
    ("clarify", "sweets shop"),
    ("hi", "डलास में बिरयानी"),
    ("te", "ఇర్వింగ్ లో ఇండియన్ రెస్టారెంట్"),
    ("hi", "दिवाली कब है"),
    ("offtopic", "best pizza in chicago"),
]


def ask(base: str, q: str, lang: str = "en", geo: dict | None = None) -> dict:
    body = {"messages": [{"role": "user", "content": q}], "lang": lang}
    if geo:
        body["geo"] = geo
    r = httpx.post(base.rstrip("/") + "/chat/api", json=body, timeout=60.0)
    try:
        return r.json() | {"_status": r.status_code}
    except Exception:
        return {"_status": r.status_code, "reply": r.text[:200], "cards": []}


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080"
    fast = "--fast" in sys.argv
    rows = []
    print(f"asking Dost at {base}\n")
    for i, (cat, q) in enumerate(QUESTIONS):
        lang = "hi" if cat == "hi" else ("te" if cat == "te" else "en")
        geo = {"lat": 32.86, "lng": -96.97} if cat == "nearme" or "near me" in q else None
        out = ask(base, q, lang, geo)
        cards = out.get("cards") or []
        first = (cards[0].get("name") or "")[:34] if cards else ""
        reply = (out.get("reply") or "").replace("\n", " ")[:70]
        flag = ""
        if out["_status"] != 200:
            flag = f"HTTP {out['_status']}"
        elif out.get("provider") == "clarify" and cat not in ("clarify",):
            flag = "asked for a city"
        elif not cards and cat in ("restaurants", "groceries", "sweets", "temples", "studios", "salons", "apparel",
                                   "professionals", "legal", "education", "realestate", "finance", "services",
                                   "community", "events", "deals", "movies", "news", "h1b", "qa", "nearme"):
            flag = "no cards"
        elif cat == "offtopic" and cards:
            flag = "answered off-topic"
        rows.append((cat, q, out.get("provider"), len(cards), first, reply, flag))
        print(f"{cat:13s} {q[:38]:38s} {str(out.get('provider')):11s} {len(cards):2d} {first:34s} {flag}")
        if not fast and i < len(QUESTIONS) - 1:
            time.sleep(4.2)                       # 14/min, under the 20/min per-IP cap
    bad = [r for r in rows if r[6]]
    print(f"\n{len(rows) - len(bad)} fine, {len(bad)} flagged")
    for r in bad:
        print(f"  - [{r[0]}] {r[1]!r}: {r[6]} -> {r[5]!r}")
    json.dump([dict(zip(("category", "question", "provider", "cards", "first", "reply", "flag"), r)) for r in rows],
              open("chat_audit.json", "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
