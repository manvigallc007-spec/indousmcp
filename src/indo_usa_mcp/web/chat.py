"""Human-facing chat front-end: a conversational search over the directory.

GET  /chat       -> the chat page (vanilla JS, no build step)
POST /chat/api   -> {messages, geo, filters} -> {reply, cards, provider}  (calls assistant.reply)
"""

from __future__ import annotations

import html
import json
import time

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from starlette.routing import Route

from .. import assistant, flyer, verticals
from . import i18n, icons, images, mapview, shell
from ..config import settings
from .auth import portal_email
from .common import analytics_tag, tabbar_html
from .theme import head_tags, skip_link, theme_toggle

# --- tiny in-memory per-IP rate limiter (abuse guard; LLM calls cost CPU or money) ---
_HITS: dict[str, list[float]] = {}


def _rate_ok(ip: str) -> bool:
    now = time.time()
    window = [t for t in _HITS.get(ip, []) if now - t < 60]
    if len(window) >= settings.chat_rate_per_min:
        _HITS[ip] = window
        return False
    window.append(now)
    _HITS[ip] = window
    return True


# The question library under the chat box (ChatGPT-style topic pills -> ready-to-ask questions).
# Every question is answered by a dedicated handler or the live directory, so none dead-ends.
QUESTION_TOPICS: list[tuple[str, str, str, list[tuple[str, str]]]] = [
    ("food", "🍛", "Food", [
        ("🍛", "Best biryani near me"),
        ("🥗", "Vegetarian South Indian restaurants open now"),
        ("🛒", "Indian grocery store near me"),
        ("🍬", "Sweets shop for Diwali in Edison NJ"),
        ("🎉", "Indian catering for a party of 50"),
        ("🥘", "Dosa and idli in Dallas"),
        ("🍜", "Indo-Chinese restaurant in Chicago"),
        ("🍲", "Punjabi dhaba-style food in Houston"),
    ]),
    ("faith", "🛕", "Temples & festivals", [
        ("🛕", "Hindu temple near me"),
        ("🪔", "When is Diwali this year?"),
        ("📿", "What is today's tithi?"),
        ("🙏", "Gurudwara in the Bay Area"),
        ("🐘", "Ganesh Chaturthi celebrations near me"),
        ("🕉️", "Jain temple in New Jersey"),
        ("📅", "What's happening today?"),
    ]),
    ("events", "🎉", "Events & movies", [
        ("🎉", "Indian events this weekend"),
        ("💃", "Garba and dandiya near me"),
        ("🎬", "Telugu movies playing near me"),
        ("🎞️", "Bollywood movies in theaters now"),
        ("🎤", "Indian concerts this month"),
        ("🩰", "Bharatanatyam dance class for kids"),
        ("🧘", "Yoga classes near me"),
        ("📮", "Community notices near me"),
        ("🛍️", "Indian store sales and promotions near me"),
        ("🖼️", "How do I post my event poster?"),
    ]),
    ("services", "🩺", "Doctors & services", [
        ("🩺", "Telugu-speaking doctor near me"),
        ("🦷", "Hindi-speaking dentist in New Jersey"),
        ("⚖️", "Immigration lawyer in Houston"),
        ("🧾", "Indian CPA for taxes near me"),
        ("🏡", "Desi realtor in Atlanta"),
        ("💇", "Eyebrow threading salon open now"),
        ("🌿", "Bridal mehndi artist near me"),
        ("👗", "Saree and lehenga shops near me"),
    ]),
    ("visas", "💼", "Jobs & visas", [
        ("💼", "Companies that sponsor H-1B in Texas"),
        ("📰", "Latest H-1B news"),
        ("🛂", "Difference between H-1B and L-1"),
        ("🎓", "Community questions about OPT"),
        ("🇮🇳", "How do I renew my Indian passport in the US?"),
        ("🪪", "How do I get an OCI card?"),
    ]),
    ("news", "📰", "News & deals", [
        ("📰", "Latest Indian-American news"),
        ("🎟️", "Deals at Indian restaurants near me"),
        ("💬", "Trending community questions"),
        ("✨", "New Indian businesses near me"),
        ("🏆", "Top-rated Indian restaurants in New York"),
    ]),
]
_SUGGESTIONS = [q for _k, _i, _l, qs in QUESTION_TOPICS for _e, q in qs]


def _question_library() -> tuple[str, str]:
    """(tab pills, question lists) for the chat's question library; first topic open."""
    tabs, lists = "", ""
    for n, (key, ic, label, qs) in enumerate(QUESTION_TOPICS):
        tabs += (f"<button type='button' class='qtab' role='tab' aria-controls='ql-{key}' "
                 f"aria-selected='{'true' if n == 0 else 'false'}' onclick='qtab(this)'>{ic} {html.escape(label)}</button>")
        lists += (f"<div class='qlist' id='ql-{key}' role='tabpanel'{'' if n == 0 else ' hidden'}>"
                  + "".join(f"<button type='button' class='qbtn chip' onclick='askQ(this)'><span class='qi'>{e}</span>"
                            f"<span>{html.escape(q)}</span></button>" for e, q in qs)
                  + "</div>")
    return tabs, lists

# Per-category icon + accent colour for the result cards.
_CAT_ICON = {"restaurants": "🍛", "temples": "🛕", "groceries": "🛒", "professionals": "🩺",
             "salons": "💇", "events": "🎉", "apparel": "👗", "sweets": "🍬", "studios": "🧘",
             "services": "💸", "community": "🤝", "legal": "⚖️", "education": "📚",
             "realestate": "🏡", "finance": "🧾", "movies": "🎬", "employers": "💼", "deals": "🎟", "news": "📰", "qa": "💬", "posts": "📮"}
# Category identity colours. These are design-system TOKENS, not literals, so each category
# gets a hue that stays readable in dark mode too (see --cat-* in web/theme.py). They are
# emitted into inline styles and assigned from JS, both of which resolve var() fine.
_CAT_COLOR = {k: f"var(--cat-{k})" for k in (
    "restaurants", "temples", "groceries", "professionals", "salons", "events", "apparel",
    "sweets", "studios", "services", "community", "legal", "education", "realestate",
    "finance", "movies", "employers", "deals", "news", "qa")}
_CAT_COLOR["posts"] = "var(--cat-community)"
# One-line descriptor per category — the shared "identity" used on cards/headers everywhere.
_CAT_BLURB = {"restaurants": "Dosa, biryani, thali & more", "temples": "Hindu · Sikh · Jain",
              "groceries": "Spices, produce, frozen", "professionals": "Doctors, dentists, clinics",
              "salons": "Threading, henna, bridal", "events": "Festivals, garba, concerts",
              "apparel": "Sarees, lehengas, jewelry", "sweets": "Mithai & Indian bakeries",
              "studios": "Yoga, dance & music", "services": "Money transfer, travel, visa",
              "community": "Associations & cultural orgs", "legal": "Immigration & attorneys",
              "education": "Tutoring, language & heritage", "realestate": "Realtors & home loans",
              "finance": "CPAs, tax & advisors"}

# Modern chat UI. Placeholders (__NAME__) are filled by .replace() so the CSS/JS braces
# don't need f-string escaping.
_CHAT_HTML = """<!doctype html><html lang="__LANG__"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>__PLAT__ — __PTAG__</title>
<meta name="description" content="__OGDESC__">
<meta name="keywords" content="__KEYWORDS__">
<meta property="og:title" content="__PLAT__ — __PTAG__">
<meta property="og:description" content="__OGDESC__">
<meta property="og:type" content="website">
<meta property="og:url" content="__OGURL__">
<meta property="og:image" content="__OGIMG__">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:type" content="image/png">
<meta property="og:image:alt" content="__PLAT__ — __PTAG__">
<meta property="og:site_name" content="__PLAT__">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="__PLAT__ — __PTAG__">
<meta name="twitter:description" content="__OGDESC__">
<meta name="twitter:image" content="__OGIMG__">
<link rel="canonical" href="__OGURL__">
<link rel="icon" type="image/png" href="/icon.png"><link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" content="#b4530f" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#14110e" media="(prefers-color-scheme: dark)">
__THEMEHEAD__
__MAPHEAD__
__GA__
<script type="application/ld+json">__JSONLD__</script>
<script>if('serviceWorker' in navigator){window.addEventListener('load',function(){navigator.serviceWorker.register('/sw.js').catch(function(){})})}</script>
<style>
/* Colour tokens come from the design system (/theme.css, see web/theme.py). */
*{box-sizing:border-box}html,body{height:100%}html{font-size:16.5px}
body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;
 color:var(--ink);background:var(--bg);display:flex;flex-direction:column;height:100dvh;
 line-height:1.55;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
a{color:var(--brand);text-decoration:none}
.chatbar{display:flex;justify-content:flex-end;padding:8px 20px;background:var(--panel);border-bottom:1px solid var(--line-3)}
__SHELLCSS__
.brand{display:flex;align-items:center;gap:11px;color:var(--ink)}
.brand .logo{width:46px;height:46px;border-radius:13px;display:grid;place-items:center;
 background:linear-gradient(135deg,var(--warm-1),var(--warm-2));font-size:24px}
.brand .brandlogo{height:46px;width:auto;max-width:200px;border-radius:10px;display:block}
.brand b{font-size:18px;line-height:1.15;display:block;font-weight:800;letter-spacing:-.01em}
.brand i{font-style:normal;font-size:12.5px;color:var(--muted)}
.actions{display:flex;align-items:center;gap:10px}
.newchat{background:var(--panel);border:1px solid var(--line);color:var(--ink);border-radius:10px;padding:8px 13px;
 font-size:14px;font-weight:600;cursor:pointer;display:flex;align-items:center;gap:6px;transition:.15s}
.newchat:hover{border-color:var(--brand);color:var(--brand)}
.langsel{border:1px solid var(--line);border-radius:10px;padding:8px 9px;font-size:14px;background:var(--panel);color:var(--ink);cursor:pointer}
.iconbtn{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:8px 10px;font-size:16px;cursor:pointer;line-height:1;transition:.15s}
.iconbtn:hover{border-color:var(--accent)}.iconbtn.on{border-color:var(--accent);background:var(--accent-tint)}
.micbtn{flex:0 0 auto;width:44px;height:44px;border:1.5px solid var(--line-2);border-radius:13px;background:var(--panel);
 cursor:pointer;font-size:19px;line-height:1;transition:.15s}.micbtn:hover{border-color:var(--accent)}
.micbtn.rec{background:var(--err-tint);border-color:var(--err);animation:micpulse 1s infinite}
@keyframes micpulse{0%,100%{opacity:1}50%{opacity:.45}}
.voicebtn{flex:0 0 auto;display:inline-flex;align-items:center;gap:7px;height:44px;padding:0 16px;border-radius:13px;
 border:1.5px solid var(--accent);background:var(--accent-tint);color:var(--accent-d);font-size:15px;font-weight:600;
 cursor:pointer;transition:.15s;line-height:1}.voicebtn svg{width:18px;height:18px}
.voicebtn:hover{background:var(--accent-fill);color:var(--on-accent)}
.voicebtn.on{background:var(--accent-fill);border-color:var(--accent-fill);color:var(--on-accent);animation:micpulse 1.4s infinite}
.convobar{max-width:820px;margin:0 auto;display:flex;align-items:center;justify-content:center;gap:16px;
 padding:13px 18px;background:var(--accent-tint);border-top:1px solid var(--line);color:var(--accent-d);font-weight:600;font-size:15px}
.convobar .cstop{background:var(--panel);border:1px solid var(--accent);color:var(--accent);border-radius:10px;
 padding:7px 16px;font-size:14px;font-weight:600;cursor:pointer}.convobar .cstop:hover{background:var(--accent-fill);color:var(--on-accent)}
.status{display:flex;align-items:center;gap:7px;font-size:13px;color:var(--muted)}
.status .dot{width:9px;height:9px;border-radius:50%;background:var(--ok);box-shadow:0 0 0 3px var(--ok-tint)}
@media(max-width:680px){.status{display:none}}
.filterbar{display:flex;gap:9px;overflow-x:auto;white-space:nowrap;padding:11px 18px;
 background:var(--panel);border-bottom:1px solid var(--line);-webkit-overflow-scrolling:touch}
.filterbar::-webkit-scrollbar{display:none}
.fchip{flex:0 0 auto;background:var(--panel);border:1px solid var(--line);color:var(--ink-2);border-radius:999px;
 padding:8px 15px;font-size:14px;cursor:pointer;transition:.15s}
.fchip:hover{border-color:var(--line-2)}.fchip.on{background:var(--brand-fill);color:var(--on-brand);border-color:var(--brand)}
.fchip.open.on{background:var(--ok);border-color:var(--ok)}
.fchip.loc{color:var(--brand);border-color:var(--warm-line)}
#log{flex:1;overflow-y:auto;scroll-behavior:smooth}
.wrap{max-width:820px;margin:0 auto;padding:22px 18px 10px;width:100%}
.welcome{max-width:660px;margin:3vh auto 0;padding:0 20px;text-align:center}
.hdr{width:100%;flex:0 0 auto}
.hero-avatar img{width:52px;height:52px;border-radius:14px;display:block}
.hero-avatar{width:76px;height:76px;border-radius:22px;margin:0 auto 18px;display:grid;
 place-items:center;font-size:38px;background:linear-gradient(135deg,var(--warm-1),var(--warm-2));box-shadow:0 10px 30px var(--ring)}
.welcome h1{font-size:30px;line-height:1.2;margin:0 0 10px;letter-spacing:-.01em}
.welcome p{color:var(--muted);font-size:17px;margin:0 0 22px;line-height:1.55}
.herocard{background:linear-gradient(135deg,var(--brand-tint),var(--brand-tint-2));border:1px solid var(--warm-line);
 border-radius:24px;padding:28px 26px 24px;margin:0 0 20px}
.herocard h1{margin:0 0 8px} .herocard .heroSub{color:var(--warm-ink);margin:0}
.herocard .hero-avatar{margin-bottom:16px}
.herocard.has-photo{position:relative;overflow:hidden;border:0;color:var(--on-photo);padding:44px 26px 34px;min-height:250px;
 display:flex;flex-direction:column;justify-content:flex-end;box-shadow:0 18px 40px rgba(60,30,5,.22)}
.herobg{position:absolute;inset:0;z-index:0;--hbt:30s}
.herobg img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:0;animation:hbfade var(--hbt) infinite}
.herobg img:first-child{opacity:1}
.herobg::after{content:'';position:absolute;inset:0;background:linear-gradient(180deg,rgba(25,12,2,.25) 0%,rgba(25,12,2,.78) 100%)}
.herocard.has-photo>*:not(.herobg){position:relative;z-index:1}
.herocard.has-photo h1{color:var(--on-photo);text-shadow:0 2px 12px rgba(0,0,0,.45)}
.herocard.has-photo .heroSub{color:var(--on-photo-2)!important;text-shadow:0 1px 6px rgba(0,0,0,.5)}
.herocard.has-photo .hero-avatar{background:rgba(255,255,255,.18);backdrop-filter:blur(4px);box-shadow:none}
.cstrips{width:min(1140px,94vw);position:relative;left:50%;transform:translateX(-50%);text-align:left;margin-top:30px;
 border-top:1px solid var(--line);padding-top:6px}
.disclaimer-note{background:var(--warn-tint);border:1px solid var(--warm-line);border-radius:12px;color:var(--warn) !important;
 font-size:13.5px !important;line-height:1.5;padding:10px 14px;margin:0 auto 20px !important;max-width:560px}
.chips{display:flex;flex-wrap:wrap;gap:10px;justify-content:center}
.chip{background:var(--panel);border:1px solid var(--line);color:var(--ink-3);border-radius:999px;padding:10px 16px;
 font-size:14px;cursor:pointer;transition:.15s}.chip:hover{border-color:var(--brand);color:var(--brand)}
.voicecta{margin:26px auto 4px;display:inline-flex;align-items:center;gap:9px;background:var(--accent-fill);
 color:var(--on-accent);border:0;border-radius:999px;padding:14px 28px;font-size:17px;font-weight:600;cursor:pointer;
 box-shadow:0 8px 22px var(--ring-accent);transition:.15s}.voicecta:hover{background:var(--accent-fill);filter:brightness(.92);transform:translateY(-1px)}
.voicetip{color:var(--muted);font-size:14px;margin:8px 0 0}
.browsecat{margin:16px auto 0;display:inline-flex;align-items:center;gap:8px;background:var(--panel);border:1.5px solid var(--brand);
 color:var(--brand);border-radius:999px;padding:11px 24px;font-size:15px;font-weight:600;cursor:pointer;transition:.15s}
.browsecat:hover{background:var(--brand-fill);color:var(--on-brand);text-decoration:none}
.browselink{margin:18px 0 0;font-size:15px}.browselink a{color:var(--accent);font-weight:600}
.welcome-contrib{margin-top:26px;color:var(--muted);font-size:15px}
.topnav{display:flex;gap:16px;font-size:14px;overflow-x:auto;scrollbar-width:none;-webkit-overflow-scrolling:touch;flex:1 1 auto;min-width:0}
.topnav::-webkit-scrollbar{display:none}
.topnav a{color:var(--ink);font-weight:500;white-space:nowrap}
.topnav a:hover{color:var(--brand)}
@media(max-width:880px){.topnav{gap:14px}}
.trustrow{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;margin:2px 0 20px}
.tpill{background:var(--panel);border:1px solid var(--line);border-radius:999px;padding:5px 12px;font-size:12.5px;color:var(--ink-2)}
.homefoot{margin:32px auto 4px;max-width:640px;border-top:1px solid var(--line);padding-top:16px;text-align:center}
.homefoot .disclaim{font-size:12.5px;color:var(--muted);line-height:1.55;margin:0 0 10px}
.homefoot .footnav{font-size:13px;margin:0 0 8px;line-height:1.9}.homefoot .footnav a{color:var(--accent);font-weight:500}
.homefoot .copyr{font-size:12px;color:var(--faint);margin:0}
.msg{display:flex;gap:11px;margin:18px 0;align-items:flex-start}.msg.user{justify-content:flex-end}
.avatar{flex:0 0 auto;width:34px;height:34px;border-radius:10px;display:grid;place-items:center;
 font-size:18px;background:linear-gradient(135deg,var(--warm-1),var(--warm-2))}
.content{max-width:calc(100% - 48px)}
.bubble{padding:13px 17px;border-radius:16px;line-height:1.6;font-size:16px;white-space:pre-wrap;word-wrap:break-word}
.bot .bubble{background:var(--panel);border:1px solid var(--line);border-top-left-radius:6px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.user .bubble{background:var(--brand-fill);color:var(--on-brand);border-top-right-radius:6px;max-width:82%}
.typing{display:inline-flex;gap:5px;padding:4px 2px}
.typing span{width:8px;height:8px;border-radius:50%;background:var(--faint);animation:bl 1.2s infinite}
.typing span:nth-child(2){animation-delay:.15s}.typing span:nth-child(3){animation-delay:.3s}
@keyframes bl{0%,80%,100%{opacity:.3;transform:translateY(0)}40%{opacity:1;transform:translateY(-3px)}}
.cards{margin-top:12px;display:grid;gap:12px}
.lc{background:var(--panel);border:1px solid var(--line);border-left:4px solid var(--faint);border-radius:14px;
 padding:15px 17px;transition:.15s;overflow:hidden}.lc:hover{box-shadow:0 6px 20px rgba(16,24,40,.08)}
.lc-photo{display:block;width:calc(100% + 34px);height:160px;object-fit:cover;margin:-15px -17px 12px;
 background:var(--panel-2)}
.lc-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px}
.badge{color:var(--panel);background:var(--faint);border-radius:999px;font-size:12px;font-weight:600;padding:4px 11px;
 text-transform:capitalize;letter-spacing:.02em}
.pill{font-size:12px;font-weight:600;border-radius:999px;padding:4px 10px}
.pill.feat{background:var(--warn-tint);color:var(--warn)}.pill.open{background:var(--ok-tint);color:var(--ok)}
.pill.claimed{background:var(--info-tint);color:var(--info)}
.lc h4{margin:0;font-size:17.5px;line-height:1.25}.lc-loc{color:var(--muted);font-size:14px;margin-top:4px}
.lc-rate{color:var(--warn);font-size:14px;font-weight:600;margin-top:4px}
.lc-fresh{color:var(--ok);font-size:13px;margin-top:6px}
.lc-desc{color:var(--ink-2);font-size:15px;margin:9px 0 0;line-height:1.5}
.lc-langs{color:var(--accent-ink);font-size:13.5px;font-weight:600;margin:7px 0 0}
.lc-feats{display:flex;flex-wrap:wrap;gap:5px;margin:8px 0 0}
.feat-chip{background:var(--panel-2);border:1px solid var(--line);border-radius:999px;padding:2px 9px;font-size:11.5px;color:var(--ink-2)}
.lc-act{display:flex;gap:9px;margin-top:13px;flex-wrap:wrap}
.lc-btn{border:1px solid var(--line);border-radius:10px;padding:8px 14px;font-size:14px;font-weight:500;
 color:var(--ink);transition:.15s}.lc-btn:hover{border-color:var(--brand);color:var(--brand)}
.addcta{display:inline-block;margin-top:12px;background:var(--brand-fill);color:var(--on-brand);border-radius:11px;
 padding:10px 16px;font-size:14px;font-weight:600;transition:.15s}.addcta:hover{background:var(--brand-strong-d);color:var(--panel)}
.morebtn{display:block;margin-top:12px;background:var(--panel);border:1px solid var(--accent);color:var(--accent);
 border-radius:11px;padding:10px 16px;font-size:14px;font-weight:600;cursor:pointer;transition:.15s}
.morebtn:hover{background:var(--accent-fill);color:var(--on-accent)}
.contrib{margin-top:12px;display:flex;flex-wrap:wrap;gap:9px}
.contrib .cin{flex:1 1 190px;border:1px solid var(--line);border-radius:10px;padding:11px 13px;font:inherit;font-size:15px}
.contrib .cin:focus{outline:0;border-color:var(--accent)}
.contrib .csend{background:var(--accent-fill);color:var(--on-accent);border:0;border-radius:10px;padding:11px 18px;
 font-size:15px;font-weight:600;cursor:pointer}.contrib .csend:hover{background:var(--accent-fill);filter:brightness(.92)}
.composer{background:var(--panel);border-top:1px solid var(--line);padding:14px 18px;
 padding-bottom:max(14px,env(safe-area-inset-bottom))}
.composer-inner{max-width:820px;margin:0 auto;display:flex;align-items:flex-end;gap:9px;background:var(--panel);
 border:1.5px solid var(--line-2);border-radius:18px;padding:7px 8px 7px 16px;box-shadow:0 1px 3px rgba(16,24,40,.05)}
.composer-inner:focus-within{border-color:var(--brand);box-shadow:0 0 0 4px var(--ring)}
#q{flex:1;min-width:0;border:0;outline:0;resize:none;font:inherit;font-size:16px;line-height:1.5;padding:9px 0;
 max-height:150px;background:transparent;color:var(--ink)}
.send{flex:0 0 auto;width:44px;height:44px;border:0;border-radius:13px;background:var(--brand-fill);color:var(--on-brand);
 display:grid;place-items:center;cursor:pointer;transition:.15s}.send:hover{background:var(--brand-strong-d)}
.hint{max-width:820px;margin:9px auto 0;text-align:center;color:var(--faint);font-size:12.5px}
/* The design system reserves room at the bottom of the page for the FIXED tab bar. This page
   is a 100dvh flex column whose bar is a static child, so that reservation would leave 58px
   of dead space under the composer. Page styles load after /theme.css, so this wins. */
@media(max-width:760px){body{padding-bottom:0}}
@media (prefers-reduced-motion: reduce){.herobg img{animation:none}}
@media(max-width:680px){.welcome{margin-top:4vh}.welcome h1{font-size:25px}.welcome p{font-size:16px}
 #mic{display:none}.voicebtn{padding:0 14px}}
.fups{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.fup{background:var(--panel);border:1px solid var(--line);color:var(--ink-3);border-radius:999px;
 padding:8px 14px;font-size:13.5px;font-weight:600;cursor:pointer;transition:.15s;min-height:38px}
.fup:hover{border-color:var(--accent);color:var(--accent-ink)}
.fup.act{border-color:var(--accent);background:var(--accent-tint);color:var(--accent-ink)}
.cmp{margin-top:12px;overflow-x:auto;border:1px solid var(--line);border-radius:var(--r-lg);
 background:var(--panel)}
.cmp table{border-collapse:collapse;width:100%;font-size:13.5px;min-width:440px}
.cmp th,.cmp td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--line-3);vertical-align:top}
.cmp th{color:var(--muted);font-weight:600;font-size:11.5px;text-transform:uppercase;letter-spacing:.04em;
 white-space:nowrap}
.cmp td:first-child{font-weight:700;color:var(--ink)}
.cmp .y{color:var(--ok);font-weight:600}.cmp .n{color:var(--muted)}
.ansmap{margin-top:12px}
/* ---- chat-first layout (ChatGPT / Claude style) -------------------------------------------- */
#log{position:relative}
.wrap{max-width:880px}
.welcome{max-width:720px;margin:0 auto;padding:0 20px;text-align:center}
.wl-logo{width:220px;height:auto;border-radius:18px;display:block;margin:0 auto 16px;background:var(--logo-bg);padding:8px 14px;box-shadow:0 8px 24px var(--ring)}
.welcome h1{font-size:32px;font-weight:750;letter-spacing:-.02em;margin:0 0 8px}
.welcome .heroSub{color:var(--muted);font-size:16.5px;margin:0 0 6px}
/* empty state: greeting + composer + questions, centred on the screen */
body.empty #log{flex:0 0 auto;overflow:visible;margin-top:auto;padding-bottom:6px}
body.empty .wrap{padding-top:10px}
.composer{order:2;border-top:0;background:var(--bg);padding:6px 18px 12px}
.below{order:1;display:none;min-height:0;overflow-y:auto}
body.empty .below{display:block;order:3;margin-bottom:auto}
.below.open{display:block;max-height:46vh;border-top:1px solid var(--line);background:var(--panel)}
.below-in{max-width:880px;margin:0 auto;padding:6px 18px 16px}
.composer-inner{max-width:880px;flex-direction:column;align-items:stretch;gap:4px;border-radius:26px;
 padding:10px 10px 8px 18px;box-shadow:0 4px 22px rgba(16,24,40,.08)}
body.empty .composer-inner{box-shadow:0 8px 34px rgba(16,24,40,.12)}
#q{font-size:17px;padding:6px 0;min-height:30px}
.ctools{display:flex;align-items:center;gap:6px;flex-wrap:nowrap}
.ct-gap{flex:1}
.ctools .langsel,.ctools .iconbtn,.tbtn{height:38px;border-radius:999px;font-size:13.5px}
.tbtn{display:inline-flex;align-items:center;gap:6px;background:var(--panel);border:1px solid var(--line);color:var(--ink-2);
 padding:0 13px;font-weight:600;cursor:pointer;transition:.15s}
.tbtn:hover,.tbtn.on{border-color:var(--accent);color:var(--accent-ink);background:var(--accent-tint)}
.ctools .micbtn{width:40px;height:40px;border-radius:999px;font-size:17px}
.ctools #flyerbtn{font-size:13.5px}
.voicebtn{height:42px;border-radius:999px;background:var(--accent-fill);border-color:var(--accent-fill);color:var(--on-accent);padding:0 18px}
.voicebtn:hover{filter:brightness(.93)}
.send{width:42px;height:42px;border-radius:999px}
.hint{max-width:880px;font-size:12px;margin-top:7px}
body.empty .hint{display:none}
/* the question library */
.today{display:flex;flex-wrap:wrap;gap:8px;justify-content:center;margin:6px 0 12px}
.today .chip{background:var(--warm-tint);border-color:var(--warm-1);color:var(--brand-ink);font-weight:600;white-space:nowrap}
.qtabs{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;margin:8px 0 12px}
.qtab{display:inline-flex;align-items:center;gap:6px;background:var(--panel);border:1px solid var(--line);color:var(--ink-2);
 border-radius:999px;padding:8px 15px;font-size:14px;font-weight:600;cursor:pointer;transition:.15s}
.qtab:hover{border-color:var(--line-2);color:var(--ink)}
.qtab[aria-selected=true]{background:var(--ink);border-color:var(--ink);color:var(--bg)}
.qlist{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.qlist[hidden]{display:none}
.qbtn{display:flex;align-items:center;gap:10px;text-align:left;background:var(--panel);border:1px solid var(--line);
 border-radius:14px;padding:12px 14px;font:inherit;font-size:15px;color:var(--ink);cursor:pointer;transition:.15s;min-height:48px}
.qbtn:hover{border-color:var(--brand);background:var(--brand-tint)}
.qbtn .qi{flex:0 0 auto;font-size:17px}
.belowlinks{text-align:center;font-size:13.5px;color:var(--muted);margin:16px 0 0;line-height:1.9}
.belowlinks a{color:var(--muted);text-decoration:underline;text-underline-offset:3px}
.belowlinks a:first-child{color:var(--accent-ink);font-weight:600}
/* conversation: assistant text sits on the page, full column width; user turns are soft bubbles */
.msg{margin:22px 0}
.bot .bubble{background:none;border:0;box-shadow:none;padding:4px 0 0;font-size:16.5px;line-height:1.7}
.user .bubble{background:var(--panel-2);color:var(--ink);border:1px solid var(--line);border-radius:20px;border-top-right-radius:6px;max-width:78%}
.msg .avatar{width:32px;height:32px;border-radius:10px;font-size:16px;background:none}
.msg .avatar img{width:32px;height:32px;border-radius:10px;display:block}
.content{flex:1;min-width:0;max-width:none}
.cards{grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr))}
.lc-photo{height:150px}
@media(max-width:680px){
 body.empty #log{flex:1 1 auto;margin-top:0;display:flex;flex-direction:column;justify-content:flex-end}
 body.empty .below{order:1;margin-bottom:0;flex:0 1 auto;max-height:46vh}
 .welcome h1{font-size:25px}.welcome .heroSub{font-size:15px}.wl-logo{width:170px;margin-bottom:10px}
 .qlist{grid-template-columns:1fr}.qbtn{font-size:14.5px;padding:10px 12px;min-height:44px}
 .qtabs{flex-wrap:nowrap;overflow-x:auto;justify-content:flex-start;scrollbar-width:none}.qtab{flex:0 0 auto}
 .today{flex-wrap:nowrap;overflow-x:auto;justify-content:flex-start;scrollbar-width:none}.today .chip{flex:0 0 auto}
 .tbtn span{display:none}.tbtn{padding:0 11px}.voicebtn{padding:0 14px}
 .composer{padding:4px 10px 10px}.composer-inner{padding:8px 8px 6px 14px}
 .bot .bubble{font-size:16px}
}
body.dropping::after{content:'Drop your poster to post it';position:fixed;inset:12px;border:3px dashed var(--brand);
  border-radius:20px;background:var(--brand-tint);opacity:.94;display:flex;align-items:center;justify-content:center;
  font-size:22px;font-weight:800;color:var(--brand-strong);z-index:99;pointer-events:none}
__TILECSS__
.cposters{margin:6px 0 14px}
.cposters .cp-h{font-weight:800;font-size:14px;margin:0 0 8px;color:var(--ink-2)}
.cposters .cp-h a{font-weight:700;margin-left:6px}
.cposters .ptiles.row{grid-auto-columns:minmax(130px,150px)}
.cposters .ptile .pt-b{padding:8px 10px 10px}.cposters .ptile b{font-size:13.5px}
</style></head><body class="empty">
__HEADER__
__SKIPLINK__
<main id="log"><div class="wrap" id="thread" aria-live="polite" aria-atomic="false">
 <section id="welcome" class="welcome">
  <img class="wl-logo" src="/logo-full" alt="Namaste America" width="220" height="129">
  <h1>Namaste! What are you looking for today?</h1>
  <p class="heroSub">Ask __ANAME__ by voice or text — restaurants, groceries, temples, events, doctors, visas and more, anywhere in the USA.</p>
 </section>
</div></main>
<div id="convobar" class="convobar" style="display:none">
 <span id="convostatus">🎙️ Listening…</span>
 <button class="cstop" type="button" onclick="stopConvo()">■ Stop</button>
</div>
<form class="composer" onsubmit="return submitForm(event)">
 <div class="composer-inner">
  <textarea id="q" rows="1" autocomplete="off" aria-label="Message __ANAME__" placeholder="Ask anything… e.g. vegetarian thali in Jersey City"></textarea>
  <div class="ctools">
   __FLYERBTN__
   <select id="lang" class="langsel" onchange="setLang(this.value)" aria-label="Chat language">
    <option value="en">English</option><option value="hi">हिंदी</option><option value="te">తెలుగు</option>
   </select>
   <button class="iconbtn" id="spk" type="button" onclick="toggleSpeak()" title="Read answers aloud" aria-label="Read answers aloud">🔊</button>
   <button class="tbtn" id="ideas" type="button" onclick="toggleIdeas()" aria-controls="below" aria-expanded="false">💡 <span>Questions</span></button>
   <span class="ct-gap"></span>
   <button class="micbtn" id="mic" type="button" onclick="startMic()" title="Dictate your question" aria-label="Dictate">🎤</button>
   <button class="voicebtn" id="convo" type="button" onclick="toggleConvo()" title="Hands-free voice chat — speak your question and hear the answer" aria-label="Start voice conversation">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v1a7 7 0 0 1-14 0v-1"/><line x1="12" y1="19" x2="12" y2="22"/></svg>
    <span class="vlabel">Talk</span></button>
   <button class="send" type="submit" aria-label="Send">
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="20" x2="12" y2="5"/><polyline points="5 12 12 5 19 12"/></svg>
   </button>
  </div>
 </div>
 <div class="hint">__ANAME__ searches a live directory · <b>info only — verify independently</b> · Enter to send</div>
</form>
<section id="below" class="below" aria-label="Questions you can ask">
 <div class="below-in">
  __TODAY__
  __POSTERS__
  <div class="qtabs" role="tablist">__QTABS__</div>
  __QLISTS__
  <p class="belowlinks"><a href="/explore">Prefer to browse? Explore categories, deals &amp; events →</a>
   · <a href='/post'>Post a poster free</a> · <a href='/add-business'>List your business free</a> · <a href='/terms'>Info only — verify before relying</a> · <a href='/about'>About</a> · <a href='/faq'>FAQ</a></p>
 </div>
</section>
__TABBAR__
__SHELLJS__
<script>
const ICON=__ICONS__, COLOR=__COLORS__;
const STT_ON=__STT__, STT_MAX=__STTMAX__;  // server speech-to-text for iPhone/Safari & Firefox
const TTS_PROVIDER="__TTS__";  // "browser" today; a paid native-voice provider can hook in via speak()
const log=document.getElementById('log'), thread=document.getElementById('thread'), ta=document.getElementById('q');
const WELCOME=thread.innerHTML;
let history=[], geo=null, lastQuery='', lastBot=null;
let filters={vertical:null, open_now:false};
// --- language + voice (free: browser Web Speech API; Dost replies via the multilingual LLM) ---
let lang=localStorage.getItem('dost_lang')||'en';
let speakOn=localStorage.getItem('dost_speak')==='1';
const LOCALE={en:'en-US',hi:'hi-IN',te:'te-IN'};
const I18N={
 en:{hero:"Namaste! What are you looking for today?",
  heroSub:"Ask Dost by voice or text — restaurants, groceries, temples, events, doctors, visas and more, anywhere in the USA.",
  contribLine:"New here? Add a place you love so others can find it too:",
  cRest:"➕ A restaurant I love",cGro:"➕ My go-to grocery",cTemple:"➕ My temple",
  placeholder:"Ask anything… e.g. vegetarian thali in Jersey City",
  hint:"Dost searches a live directory · Enter to send",
  nearme:"Near me",opennow:"Open now",newchat:"New chat",mic:"Speak",spk:"Read answers aloud",
  voiceBtn:"Talk to Dost",voiceTip:"Hands-free voice — speak in English, हिंदी or తెలుగు",
  voiceLabel:"Talk",voiceStop:"Stop",
  browse:"Browse by category"},
 hi:{hero:"नमस्ते! आज आप क्या ढूँढ़ रहे हैं?",
  heroSub:"दोस्त से बोलकर या लिखकर पूछें — रेस्टोरेंट, ग्रोसरी, मंदिर, इवेंट, डॉक्टर, वीज़ा और बहुत कुछ, पूरे अमेरिका में।",
  contribLine:"नए हैं? अपनी पसंदीदा जगह जोड़ें ताकि और लोग भी उसे पा सकें:",
  cRest:"➕ मेरा पसंदीदा रेस्टोरेंट",cGro:"➕ मेरी रोज़ की ग्रोसरी",cTemple:"➕ मेरा मंदिर",
  placeholder:"कुछ भी पूछें… जैसे जर्सी सिटी में वेज थाली",
  hint:"दोस्त एक लाइव डायरेक्टरी खोजता है · भेजने के लिए Enter",
  nearme:"मेरे पास",opennow:"अभी खुला",newchat:"नई चैट",mic:"बोलें",spk:"जवाब सुनाएँ",
  voiceBtn:"दोस्त से बात करें",voiceTip:"हैंड्स-फ़्री आवाज़ — अंग्रेज़ी, हिंदी या तेलुगु में बोलें",
  voiceLabel:"बोलें",voiceStop:"रोकें",
  browse:"श्रेणी के अनुसार ब्राउज़ करें"},
 te:{hero:"నమస్తే! ఈరోజు మీరు ఏమి వెతుకుతున్నారు?",
  heroSub:"దోస్త్‌ను మాట్లాడి లేదా టైప్ చేసి అడగండి — రెస్టారెంట్లు, గ్రోసరీ, ఆలయాలు, ఈవెంట్లు, డాక్టర్లు, వీసాలు ఇంకా ఎన్నో, అమెరికా అంతటా.",
  contribLine:"కొత్తగా వచ్చారా? మీకు నచ్చిన ప్రదేశాన్ని జోడించండి, ఇతరులూ కనుగొంటారు:",
  cRest:"➕ నాకు ఇష్టమైన రెస్టారెంట్",cGro:"➕ నా రోజువారీ గ్రోసరీ",cTemple:"➕ నా ఆలయం",
  placeholder:"ఏదైనా అడగండి… ఉదా: జెర్సీ సిటీలో వెజ్ తాలి",
  hint:"దోస్త్ లైవ్ డైరెక్టరీని వెతుకుతుంది · పంపడానికి Enter",
  nearme:"నా దగ్గర",opennow:"ఇప్పుడు తెరిచి ఉంది",newchat:"కొత్త చాట్",mic:"మాట్లాడండి",spk:"సమాధానాలు చదవండి",
  voiceBtn:"దోస్త్‌తో మాట్లాడండి",voiceTip:"హ్యాండ్స్-ఫ్రీ వాయిస్ — ఇంగ్లీష్, హిందీ లేదా తెలుగులో మాట్లాడండి",
  voiceLabel:"మాట్లాడండి",voiceStop:"ఆపు",
  browse:"వర్గం వారీగా బ్రౌజ్ చేయండి"}
};
function T(){return I18N[lang]||I18N.en;}
function setLang(v){lang=I18N[v]?v:'en';localStorage.setItem('dost_lang',lang);document.cookie='lang='+lang+';path=/;max-age=31536000;samesite=lax';applyLang();}
function applyLang(){const t=T();
 const set=(sel,val)=>{const e=document.querySelector(sel);if(e)e.textContent=val;};
 set('#welcome h1',t.hero);set('#welcome .heroSub',t.heroSub);set('#welcome .welcome-contrib',t.contribLine);
 const cc=document.querySelectorAll('#welcome .contribchip');if(cc[0])cc[0].textContent=t.cRest;if(cc[1])cc[1].textContent=t.cGro;if(cc[2])cc[2].textContent=t.cTemple;
 const vb=document.querySelector('#welcome .voicebtn-t');if(vb)vb.textContent=t.voiceBtn;
 const vt=document.querySelector('#welcome .voicetip');if(vt)vt.textContent=t.voiceTip;
 const bl=document.querySelector('#welcome .browselink-t');if(bl)bl.textContent=t.browse;
 if(ta)ta.placeholder=t.placeholder;
 const hint=document.querySelector('.hint');if(hint)hint.textContent=t.hint;
 const loc=document.querySelector('.fchip.loc');if(loc)loc.textContent='📍 '+t.nearme;
 const opn=document.querySelector('.fchip.open');if(opn)opn.textContent='● '+t.opennow;
 const nc=document.querySelector('.newchat span');if(nc)nc.textContent=t.newchat;
 const mic=document.getElementById('mic');if(mic)mic.title=t.mic;
 const spk=document.getElementById('spk');if(spk){spk.title=t.spk;spk.classList.toggle('on',speakOn);}
 const vl=document.querySelector('#convo .vlabel');if(vl)vl.textContent=convoMode?t.voiceStop:t.voiceLabel;
 const sel=document.getElementById('lang');if(sel)sel.value=lang;
}
function isIOS(){return /iPad|iPhone|iPod/.test(navigator.userAgent||"")||((navigator.platform==='MacIntel')&&navigator.maxTouchPoints>1);}
async function micPermState(){
 // 'granted' | 'denied' | 'prompt' | 'unknown' — lets us guide instead of failing blindly.
 try{if(navigator.permissions&&navigator.permissions.query){return (await navigator.permissions.query({name:'microphone'})).state;}}catch(e){}
 return 'unknown';
}
// The universal easy path: every phone keyboard has a 🎤 (dictation) that needs no site permission.
function keyboardMicTip(){return isIOS()
 ? '🎤 Easiest on iPhone: tap the message box, then tap the 🎤 on your keyboard and just speak — that always works. (In-app voice is limited on iPhone/Safari.)'
 : '🎤 Easiest way: tap the message box, then tap the 🎤 on your phone keyboard (or press Windows + H on a PC) and just speak — no permission needed.';}
async function ensureMic(){
 // Trigger the browser's native "Allow microphone?" popup (cleaner/more reliable than letting
 // SpeechRecognition request it). Returns false if blocked/denied.
 try{if(navigator.mediaDevices&&navigator.mediaDevices.getUserMedia){
   var s=await navigator.mediaDevices.getUserMedia({audio:true});s.getTracks().forEach(function(t){t.stop();});}
   return true;}catch(e){return false;}
}
// ---- recorded voice (iPhone/Safari, Firefox): record a short clip -> server Whisper -> text -------
let recState=null;
function canRecord(){return STT_ON&&window.MediaRecorder&&navigator.mediaDevices&&navigator.mediaDevices.getUserMedia;}
function recMime(){var c=['audio/mp4','audio/webm;codecs=opus','audio/webm','audio/ogg'];
  for(var i=0;i<c.length;i++){try{if(MediaRecorder.isTypeSupported(c[i]))return c[i];}catch(e){}}return '';}
async function recordVoice(){
  const mic=document.getElementById('mic');
  if(recState){recState.stop();return;}                       // second tap = done, send it
  let stream;try{stream=await navigator.mediaDevices.getUserMedia({audio:true});}
  catch(e){fillBot(addBot(),micError('not-allowed'),[]);return;}
  const mt=recMime();let rec;try{rec=mt?new MediaRecorder(stream,{mimeType:mt}):new MediaRecorder(stream);}
  catch(e){stream.getTracks().forEach(t=>t.stop());fillBot(addBot(),keyboardMicTip(),[]);return;}
  const chunks=[];const ph=ta.placeholder;
  rec.ondataavailable=function(e){if(e.data&&e.data.size)chunks.push(e.data);};
  const timer=setTimeout(function(){if(recState)recState.stop();},STT_MAX*1000);
  recState={stop:function(){try{rec.stop();}catch(e){}}};
  if(mic)mic.classList.add('rec');ta.placeholder='🎙️ Listening… tap 🎤 again when you’re done';
  rec.onstop=function(){clearTimeout(timer);recState=null;stream.getTracks().forEach(t=>t.stop());
    if(mic)mic.classList.remove('rec');ta.placeholder='✍️ Turning your voice into text…';
    const blob=new Blob(chunks,{type:(rec.mimeType||mt||'audio/webm')});
    const fd=new FormData();fd.append('audio',blob,'voice');fd.append('lang',lang||'en');
    fetch('/chat/transcribe',{method:'POST',body:fd}).then(r=>r.json()).then(function(d){ta.placeholder=ph;
      if(d.ok&&d.text){ta.value=d.text;submitForm(new Event('submit'));}
      else fillBot(addBot(),'🎤 '+(d.message||'I didn’t catch that.')+' '+keyboardMicTip(),[]);})
     .catch(function(){ta.placeholder=ph;fillBot(addBot(),keyboardMicTip(),[]);});};
  try{rec.start();}catch(e){recState=null;clearTimeout(timer);stream.getTracks().forEach(t=>t.stop());
    if(mic)mic.classList.remove('rec');ta.placeholder=ph;fillBot(addBot(),keyboardMicTip(),[]);}
}
async function startMic(){
 const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
 if(!window.isSecureContext){fillBot(addBot(),'🎤 Voice needs a secure (https) connection — you can still type.',[]);return;}
 if(!SR||isIOS()){if(canRecord()){recordVoice();return;}fillBot(addBot(),keyboardMicTip(),[]);return;}   // iPhone -> record + Whisper
 // Request the mic FIRST, directly in the click — this is what pops the browser's permission
 // prompt (the 🔒 / mic icon). Don't await anything before it or the gesture can be lost (Safari).
 if(!(await ensureMic())){fillBot(addBot(),micError('not-allowed'),[]);return;}
 let r;try{r=new SR();}catch(e){return;}
 r.lang=LOCALE[lang]||'en-US';r.interimResults=true;r.maxAlternatives=1;
 const mic=document.getElementById('mic');if(mic)mic.classList.add('rec');
 r.onresult=function(e){var fin='',intr='';for(var i=e.resultIndex;i<e.results.length;i++){var t=e.results[i][0].transcript;if(e.results[i].isFinal)fin+=t;else intr+=t;}
   ta.value=fin||intr;                                  // live words appear as you speak
   if(fin&&fin.trim()){submitForm(new Event('submit'));}};
 r.onerror=function(ev){if(mic)mic.classList.remove('rec');var m=micError(ev.error);if(m)fillBot(addBot(),m,[]);};
 r.onend=function(){if(mic)mic.classList.remove('rec');};
 try{r.start();}catch(e){if(mic)mic.classList.remove('rec');}
}
function micError(code){var m={
 'not-allowed':'🎤 The mic isn’t allowed for this site yet. Tap the 🔒 (or “aA”) next to the web address → Microphone → Allow, then reload. ',
 'service-not-allowed':'🎤 Microphone access is turned off in your browser settings — switch it on and retry. ',
 'no-speech':'🎤 I didn’t catch that — tap Voice and speak again. ',
 'audio-capture':'🎤 No microphone found — check your device’s mic. ',
 'language-not-supported':'🎤 Voice isn’t available for this language on your device — switch to English and try again. ',
 'network':'🎤 Voice recognition needs an internet connection — please check your network. '}[code];
 return m?(m+keyboardMicTip()):null;}
function pickVoice(loc){
  // Pick the best available on-device voice for this locale. Hindi/Telugu device voices vary a lot
  // in quality, so we score: exact locale > higher-quality engines (neural/natural/Google) > on-device.
  var vs=(window.speechSynthesis?speechSynthesis.getVoices():[])||[];if(!vs.length)return null;
  var base=loc.slice(0,2).toLowerCase();
  var cand=vs.filter(function(v){return v.lang&&v.lang.replace('_','-').slice(0,2).toLowerCase()===base;});
  if(!cand.length)return null;
  function score(v){var s=0,L=(v.lang||'').replace('_','-').toLowerCase(),n=(v.name||'').toLowerCase();
    if(L===loc.toLowerCase())s+=40;                       // exact locale (te-IN) beats generic (te)
    if(/natural|neural|premium|enhanced|wavenet/.test(n))s+=12; // higher-quality TTS engines
    if(/google/.test(n))s+=8;                              // Google voices sound better for hi/te
    if(/microsoft/.test(n))s+=5;
    if(v.localService)s+=3;                                // on-device: reliable, no network gaps
    if(v.default)s+=1;return s;}
  cand.sort(function(a,b){return score(b)-score(a);});
  return cand[0];
}
function speak(text){
  if(!speakOn||!text){if(convoMode)convoListen();return;}
  // PROVISION: when TTS_PROVIDER!=='browser', a paid native voice (better Hindi/Telugu) would be
  // fetched server-side here and played; until then we use the free on-device Web Speech voices.
  if(!('speechSynthesis' in window)){if(convoMode)convoListen();return;}
  try{speechSynthesis.cancel();const u=new SpeechSynthesisUtterance(text);u.lang=LOCALE[lang]||'en-US';
    const v=pickVoice(u.lang);if(v)u.voice=v;
    u.rate=(lang==='en')?1:0.93;u.pitch=1;   // a touch slower for clearer Hindi/Telugu narration
    u.onstart=function(){if(convoMode){convoStatus('speaking');barged=false;bargeListen();}};
    u.onend=function(){stopBarge();if(convoMode&&!barged)convoListen();};   // barge handles its own re-listen
    speechSynthesis.speak(u);
  }catch(e){if(convoMode)convoListen();}
}
function toggleSpeak(){speakOn=!speakOn;localStorage.setItem('dost_speak',speakOn?'1':'0');const spk=document.getElementById('spk');if(spk)spk.classList.toggle('on',speakOn);if(!speakOn&&'speechSynthesis' in window){try{speechSynthesis.cancel();}catch(e){}}}

// ---- hands-free voice conversation: talk -> hear answer -> auto-listen for the next question ----
let convoMode=false, convoRecog=null, bargeRecog=null, barged=false;
// Barge-in: while Dost speaks, listen so the user can talk OVER him to cut him off. Final-result-only
// + length>1 to avoid TTS echo (echoCancellation is on by default via getUserMedia) falsely triggering.
function bargeListen(){
  var SR=window.SpeechRecognition||window.webkitSpeechRecognition;if(!SR)return;
  try{bargeRecog=new SR();}catch(e){return;}
  bargeRecog.lang=LOCALE[lang]||'en-US';bargeRecog.interimResults=false;bargeRecog.maxAlternatives=1;
  bargeRecog.onresult=function(e){var fin='';for(var i=e.resultIndex;i<e.results.length;i++){if(e.results[i].isFinal)fin+=e.results[i][0].transcript;}
    if(fin&&fin.trim().length>1){barged=true;stopBarge();try{speechSynthesis.cancel();}catch(_){}convoStatus('thinking');send(fin.trim(),false);}};
  bargeRecog.onerror=function(){};
  try{bargeRecog.start();}catch(e){}
}
function stopBarge(){if(bargeRecog){try{bargeRecog.abort();}catch(e){}bargeRecog=null;}}
function convoStatus(s){var bar=document.getElementById('convobar'),txt=document.getElementById('convostatus');
  if(bar)bar.style.display=convoMode?'flex':'none';
  if(txt)txt.textContent=s==='listening'?'🎙️ Listening…':(s==='thinking'?'💭 Thinking…':'🔊 Speaking…');}
function toggleConvo(){convoMode?stopConvo():startConvo();}
async function startConvo(){
  var SR=window.SpeechRecognition||window.webkitSpeechRecognition;
  if(!window.isSecureContext){fillBot(addBot(),'🎙️ Voice needs a secure (https) connection.',[]);return;}
  if(!SR||isIOS()){fillBot(addBot(),keyboardMicTip(),[]);return;}   // unsupported / iPhone -> keyboard mic
  // Request the mic FIRST, in the click gesture, so the browser's permission prompt actually pops.
  if(!(await ensureMic())){fillBot(addBot(),micError('not-allowed'),[]);return;}
  convoMode=true;speakOn=true;localStorage.setItem('dost_speak','1');
  var cb=document.getElementById('convo');if(cb){cb.classList.add('on');var vl=cb.querySelector('.vlabel');if(vl)vl.textContent=T().voiceStop;}
  var spk=document.getElementById('spk');if(spk)spk.classList.add('on');
  hideWelcome();convoListen();
}
function stopConvo(){convoMode=false;stopBarge();try{if(convoRecog)convoRecog.abort();}catch(e){}
  if('speechSynthesis' in window){try{speechSynthesis.cancel();}catch(e){}}
  var cb=document.getElementById('convo');if(cb){cb.classList.remove('on');var vl=cb.querySelector('.vlabel');if(vl)vl.textContent=T().voiceLabel;}
  var bar=document.getElementById('convobar');if(bar)bar.style.display='none';}
function convoListen(){
  if(!convoMode)return;
  var SR=window.SpeechRecognition||window.webkitSpeechRecognition;
  try{convoRecog=new SR();}catch(e){return;}
  convoRecog.lang=LOCALE[lang]||'en-US';convoRecog.interimResults=true;convoRecog.maxAlternatives=1;
  var got=false;convoStatus('listening');
  convoRecog.onresult=function(e){var fin='',intr='';for(var i=e.resultIndex;i<e.results.length;i++){var t=e.results[i][0].transcript;if(e.results[i].isFinal)fin+=t;else intr+=t;}
    if(intr&&!fin){var st=document.getElementById('convostatus');if(st)st.textContent='🎙️ '+intr;}   // live
    if(fin&&fin.trim()){got=true;convoStatus('thinking');send(fin.trim(),false);}};
  convoRecog.onerror=function(ev){
    if(ev.error==='not-allowed'||ev.error==='service-not-allowed'||ev.error==='language-not-supported'||ev.error==='audio-capture'){
      stopConvo();var m=micError(ev.error);if(m)fillBot(addBot(),m,[]);return;}
    if(convoMode&&ev.error!=='aborted'&&ev.error!=='no-speech')setTimeout(convoListen,700);};
  convoRecog.onend=function(){if(convoMode&&!got&&!(window.speechSynthesis&&speechSynthesis.speaking))setTimeout(convoListen,500);};
  try{convoRecog.start();}catch(e){}
}
function newChat(){
  history=[];lastQuery='';lastBot=null;filters={vertical:null,open_now:false};
  document.querySelectorAll('.fchip').forEach(c=>c.classList.remove('on'));
  const all=document.querySelector('.fchip[data-v=""]');if(all)all.classList.add('on');
  thread.innerHTML=WELCOME;document.body.classList.add('empty');toggleIdeas(false);ta.value='';ta.style.height='auto';applyLang();ta.focus();log.scrollTop=0;
}
navigator.geolocation && navigator.geolocation.getCurrentPosition(
  p=>{geo={lat:p.coords.latitude,lng:p.coords.longitude};}, ()=>{}, {timeout:4000});
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e;}
function scroll(){log.scrollTop=log.scrollHeight;}
// Keep the start of the newest answer (and the question above it) in view, like ChatGPT/Claude:
// a long reply with cards reads from the top instead of jumping to its last card.
function reveal(content){var m=content&&content.closest?content.closest('.msg'):null;if(!m)return scroll();
  var prev=m.previousElementSibling,top=(prev&&prev.classList.contains('user')?prev:m).offsetTop-12;
  log.scrollTop=Math.max(0,top);}
function toggleIdeas(force){var b=document.getElementById('below'),btn=document.getElementById('ideas');
  if(document.body.classList.contains('empty')){var q=document.querySelector('.qbtn');if(q)q.focus();return;}
  var open=(force===undefined)?!b.classList.contains('open'):force;b.classList.toggle('open',open);
  if(btn){btn.classList.toggle('on',open);btn.setAttribute('aria-expanded',open?'true':'false');}}
function qtab(btn){document.querySelectorAll('.qtab').forEach(function(t){t.setAttribute('aria-selected',t===btn?'true':'false');});
  document.querySelectorAll('.qlist').forEach(function(l){l.hidden=(l.id!==btn.getAttribute('aria-controls'));});}
function askQ(btn){toggleIdeas(false);send(btn.dataset.q||btn.textContent.trim(),false);}
function hideWelcome(){const w=document.getElementById('welcome');if(w)w.style.display='none';document.body.classList.remove('empty');}
function typing(){const t=el('div','typing');for(let i=0;i<3;i++)t.appendChild(el('span'));return t;}
// Placeholder result cards shown while the answer is in flight, so the thread has the shape of
// the answer before it has the content (a place-finding reply is nearly always cards).
function skeletons(n){const w=el('div','cards');
  for(let i=0;i<(n||2);i++){const c=el('div','sk-card');
    ['sk-line sk-w45','sk-line sk-w70','sk-line sk-w90','sk-line sk-w30'].forEach(function(cl){
      c.appendChild(el('div','sk '+cl));});
    w.appendChild(c);}
  w.setAttribute('aria-hidden','true');return w;}
function setVertical(b){document.querySelectorAll('.fchip:not(.open)').forEach(c=>c.classList.remove('on'));b.classList.add('on');filters.vertical=b.dataset.v||null;if(lastQuery)rerun();}
function syncChip(v){document.querySelectorAll('.fchip:not(.open):not(.loc)').forEach(c=>c.classList.toggle('on',(c.dataset.v||'')===(v||'')));filters.vertical=v||null;}
function toggleOpen(b){filters.open_now=!filters.open_now;b.classList.toggle('on',filters.open_now);if(lastQuery)rerun();}
function rerun(){if(lastQuery&&lastBot)send(lastQuery,true);}
function useLocation(){
  if(!navigator.geolocation){fillBot(addBot(),'Location isn’t available — type a city like “Edison, NJ”.',[]);return;}
  navigator.geolocation.getCurrentPosition(
    function(p){geo={lat:p.coords.latitude,lng:p.coords.longitude};
      if(lastQuery){rerun();} else {fillBot(addBot(),'📍 Got your location — what are you looking for nearby?',[]);}},
    function(){fillBot(addBot(),'Couldn’t get your location — just type a city like “Edison, NJ”.',[]);},
    {timeout:8000});
}
function lnk(href,label,blank){const a=el('a','lc-btn',label);a.href=href;if(blank){a.target='_blank';a.rel='noopener';}return a;}
function card(c){
  const v=c.vertical||'',color=COLOR[v]||'var(--faint)',icon=ICON[v]||'•';
  const d=el('div','lc');d.style.borderLeftColor=color;
  if(c.photo_url){const im=el('img','lc-photo');im.src=c.photo_url;im.alt=c.name||'';im.loading='lazy';im.onerror=function(){im.remove();};d.appendChild(im);}
  const head=el('div','lc-head');
  const badge=el('span','badge',icon+' '+v);badge.style.background=color;head.appendChild(badge);
  if(c.is_featured)head.appendChild(el('span','pill feat','★ Featured'));
  if(c.is_claimed)head.appendChild(el('span','pill claimed','✓ Owner-verified'));
  if(c.open_now)head.appendChild(el('span','pill open','● Open now'));
  d.appendChild(head);d.appendChild(el('h4',null,c.name||''));
  if(c.community_rating){const rc=el('div','lc-rate','★ '+c.community_rating.toFixed(1)+' ('+(c.community_rating_count||0)+' community review'+((c.community_rating_count==1)?'':'s')+')');d.appendChild(rc);}
  if(c.rating){const rt=el('div','lc-rate',(c.community_rating?'web ':'')+'★ '+c.rating+(c.rating_count?(' ('+c.rating_count+')'):'')+'/5');if(c.community_rating)rt.style.opacity='.65';d.appendChild(rt);}
  const loc=[c.city,c.state].filter(Boolean).join(', ');
  let locline=loc;
  if(c.distance_miles!=null) locline+=(loc?' · ':'')+c.distance_miles+' mi';
  if(locline)d.appendChild(el('div','lc-loc','📍 '+locline));
  if(c.description)d.appendChild(el('p','lc-desc',c.description));
  if(c.languages&&c.languages.length)d.appendChild(el('div','lc-langs','🗣 Speaks '+c.languages.join(', ')));
  if(c.features&&c.features.length){const f=el('div','lc-feats');c.features.forEach(function(x){f.appendChild(el('span','feat-chip',x));});d.appendChild(f);}
  if(c.verified_ago)d.appendChild(el('div','lc-fresh','✓ '+c.verified_ago));
  const act=el('div','lc-act');
  if(c.id&&c.vertical)act.appendChild(lnk('/listing/'+c.vertical+'/'+c.id,'Details & reviews'));
  if(c.phone)act.appendChild(lnk('tel:'+c.phone,'Call'));
  if(c.website)act.appendChild(lnk(c.website,c.cta_label||'Visit website',true));
  if(loc)act.appendChild(lnk('https://maps.google.com/?q='+encodeURIComponent((c.name||'')+' '+loc),'Map',true));
  if(act.children.length)d.appendChild(act);
  return d;
}
function addUser(text){const m=el('div','msg user');m.appendChild(el('div','bubble',text));thread.appendChild(m);scroll();}
function addBot(){const m=el('div','msg bot');const av=el('div','avatar');const ai=document.createElement('img');ai.src='/logo';ai.alt='';av.appendChild(ai);m.appendChild(av);
  const content=el('div','content');const b=el('div','bubble');b.appendChild(typing());content.appendChild(b);
  content.appendChild(skeletons(2));
  m.appendChild(content);thread.appendChild(m);scroll();return content;}
function fillBot(content,reply,cards,suggest,contribute,mapData,fups){content.innerHTML='';content.appendChild(el('div','bubble',reply||'…'));
  if(mapData&&mapData.cfg)content.appendChild(answerMap(mapData));
  if(cards&&cards.length){const w=el('div','cards');const N=6;
    cards.slice(0,N).forEach(c=>w.appendChild(card(c)));content.appendChild(w);
    if(cards.length>N){const b=el('button','morebtn','Show '+(cards.length-N)+' more');
      b.onclick=function(){cards.slice(N).forEach(c=>w.appendChild(card(c)));b.remove();scroll();};content.appendChild(b);}
    const vs=[...new Set(cards.map(c=>c.vertical).filter(Boolean))];syncChip(vs.length===1?vs[0]:'');}
  if(fups&&fups.length)content.appendChild(followupRow(fups,cards,content));
  if(contribute){const a=el('button','addcta','➕ Add a place you know');
    a.onclick=function(){openContribute(contribute.vertical||'',contribute.city||'');};content.appendChild(a);}
  else if(suggest&&suggest.url){const a=el('a','addcta',suggest.label||'➕ Add to directory');a.href=suggest.url;a.target='_blank';a.rel='noopener';content.appendChild(a);}
  reveal(content);}
// ---- generative UI: an answer renders components, not just prose + cards --------------------
// An inline map of exactly these results, built from the server's mapview config -- so panning,
// pin behaviour and the OSM tile-politeness rules are the same code as the listing pages use.
function answerMap(m){
  var d=el('div','ansmap');
  var det=document.createElement('details');det.className='imap';
  var sum=document.createElement('summary');
  sum.innerHTML='🗺️ <span class="imap-lbl">Show these on a map</span>'
    +'<span class="imap-n">'+m.count+' pin'+(m.count===1?'':'s')+'</span>';
  det.appendChild(sum);
  var host=document.createElement('div');host.innerHTML=m.box+(m.attr||'');
  while(host.firstChild)det.appendChild(host.firstChild);
  d.appendChild(det);
  // naMap defers every tile fetch until the <details> is opened, so this stays free until asked for.
  setTimeout(function(){try{naMap(m.id,m.cfg);}catch(e){}},0);
  return d;
}

function followupRow(fups,cards,content){
  var row=el('div','fups');
  fups.forEach(function(f){
    if(f.href){var a=el('a','fup',f.label);a.href=f.href;row.appendChild(a);return;}
    var b=el('button','fup',f.label);
    b.onclick=function(){
      if(f.send){send(f.send,false);return;}
      if(f.action==='compare'){showCompare(cards,content,b);return;}
      applyRefinement(f.action,b);
    };
    row.appendChild(b);
  });
  return row;
}

// A refinement changes the active filter and re-runs the SAME question instead of asking a new one,
// so "open now" costs one search rather than a round of conversation.
function applyRefinement(action,btn){
  if(!action)return;
  if(action==='open_now'){filters.open_now=true;}
  else if(action==='clear_open_now'){filters.open_now=false;}
  else if(action.indexOf('vertical:')===0){var v=action.slice(9);filters.vertical=v||null;syncChip(v);}
  else if(action==='near_me'){
    if(!navigator.geolocation)return;
    if(btn){btn.disabled=true;btn.textContent='Locating…';}
    navigator.geolocation.getCurrentPosition(function(pos){
      geo={lat:pos.coords.latitude,lng:pos.coords.longitude};rerun();
    },function(){if(btn){btn.disabled=false;btn.textContent='📍 Near me';}},{timeout:8000});
    return;
  }
  var ob=document.querySelector('.fchip.open');if(ob)ob.classList.toggle('on',filters.open_now);
  rerun();
}

// Side by side on the attributes people actually decide on, built from the cards already in hand --
// no extra request. Clicking again closes it.
function showCompare(cards,content,btn){
  var old=content.querySelector('.cmp');
  if(old){old.remove();if(btn)btn.classList.remove('act');return;}
  if(btn)btn.classList.add('act');
  var picks=(cards||[]).slice(0,3);if(!picks.length)return;
  var rows=[
    ['Where',function(c){return [c.city,c.state].filter(Boolean).join(', ')||'—';}],
    ['Rating',function(c){var r=c.community_rating||c.rating;return r?('★ '+r):'—';}],
    ['Open now',function(c){return c.open_now===true?'<span class="y">● yes</span>'
      :(c.open_now===false?'<span class="n">closed</span>':'<span class="n">—</span>');}],
    ['Phone',function(c){return c.phone?('<a href="tel:'+cesc(c.phone)+'">'+cesc(c.phone)+'</a>'):'—';}],
    ['Highlights',function(c){return cesc((c.features||[]).slice(0,3).join(', '))||'—';}],
    ['',function(c){return '<a href="/listing/'+cesc(c.vertical)+'/'+encodeURIComponent(c.id)+'">Details →</a>';}]
  ];
  var h='<table><thead><tr><th>Compare</th>';
  picks.forEach(function(c){h+='<th>'+cesc(c.name||'')+'</th>';});
  h+='</tr></thead><tbody>';
  rows.forEach(function(r){
    h+='<tr><td>'+cesc(r[0])+'</td>';
    picks.forEach(function(c){h+='<td>'+r[1](c)+'</td>';});
    h+='</tr>';
  });
  h+='</tbody></table>';
  var box=el('div','cmp');box.innerHTML=h;content.appendChild(box);scroll();
}
// Listing text is user/scraper data, so it is escaped before it ever reaches innerHTML.
function cesc(s){var d=document.createElement('span');d.textContent=(s==null?'':s);return d.innerHTML;}
function openContribute(vertical,city){
  hideWelcome();const content=addBot();content.innerHTML='';
  content.appendChild(el('div','bubble','Wonderful — share a place you love and I’ll send it to our team to verify and add. 🙏'));
  const f=el('div','contrib');
  const nm=el('input','cin');nm.placeholder='Place name (e.g. Saravana Bhavan)';
  const ct=el('input','cin');ct.placeholder='City, ST (e.g. Edison, NJ)';if(city)ct.value=city;
  const ws=el('input','cin');ws.placeholder='Website (optional — we fill in the rest)';
  const send=el('button','csend','Add it');
  send.onclick=function(){submitContribute(content,nm.value,ct.value,vertical,ws.value);};
  f.appendChild(nm);f.appendChild(ct);f.appendChild(ws);f.appendChild(send);content.appendChild(f);scroll();nm.focus();
}
function submitContribute(content,name,city,vertical,website){
  name=(name||'').trim();if(!name){return;}
  content.innerHTML='';content.appendChild(el('div','bubble','Sending… 🙏'));
  fetch('/chat/contribute',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({name:name,city:city,vertical:vertical,website:website})})
    .then(r=>r.json()).then(d=>{content.innerHTML='';
      content.appendChild(el('div','bubble',d.message||'Thanks! We’ll review and add it.'));scroll();})
    .catch(function(){content.innerHTML='';
      content.appendChild(el('div','bubble','Sorry, that didn’t go through — please try again.'));scroll();});
}
// The proven blocking path (unchanged behavior) — also the fallback for anything streaming can't handle.
function sendBlocking(content,isRerun){
  return fetch('/chat/api',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({messages:history,geo:geo,filters:filters,lang:lang})})
    .then(function(r){return r.json();})
    .then(function(data){fillBot(content,data.reply,data.cards,data.suggest_add,data.contribute,data.map,data.followups);
      speak(data.reply);if(!isRerun)history.push({role:'assistant',content:data.reply||''});})
    .catch(function(){fillBot(content,'Sorry, something went wrong. Please try again.',[]);});
}
async function send(text,isRerun){
  hideWelcome();let content;
  if(!isRerun){addUser(text);history.push({role:'user',content:text});lastQuery=text;content=addBot();lastBot=content;}
  else{content=lastBot;content.innerHTML='';const b=el('div','bubble');b.appendChild(typing());content.appendChild(b);content.appendChild(skeletons(2));scroll();}
  // Try streaming first (English + grounded model); ANY hiccup degrades to the blocking path.
  try{
    const r=await fetch('/chat/stream',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({messages:history,geo:geo,filters:filters,lang:lang})});
    if(!r.ok||(r.headers.get('content-type')||'').indexOf('text/event-stream')<0||!r.body){
      return sendBlocking(content,isRerun);
    }
    const reader=r.body.getReader(),dec=new TextDecoder();
    let buf='',acc='',cards=null,fin={},started=false,fell=false,bubble=null;
    while(true){
      const rd=await reader.read(); if(rd.done)break;
      buf+=dec.decode(rd.value,{stream:true});
      let i;
      while((i=buf.indexOf('\\n\\n'))>=0){
        const raw=buf.slice(0,i);buf=buf.slice(i+2);
        const d=raw.indexOf('data:'); if(d<0)continue;
        let obj;try{obj=JSON.parse(raw.slice(d+5).trim());}catch(e){continue;}
        if(obj.fallback){fell=true;break;}
        if(obj.delta!=null){
          if(!started){content.innerHTML='';bubble=el('div','bubble');content.appendChild(bubble);started=true;}
          acc+=obj.delta;bubble.textContent=acc;reveal(content);
        }
        if(obj.final){fin=obj.final||{};cards=fin.cards||null;}
      }
      if(fell)break;
    }
    if(fell||!started){return sendBlocking(content,isRerun);}
    fillBot(content,acc,cards,fin.suggest_add,fin.contribute,fin.map,fin.followups);speak(acc);
    if(!isRerun)history.push({role:'assistant',content:acc});
  }catch(e){return sendBlocking(content,isRerun);}
}
function submitForm(e){if(e&&e.preventDefault)e.preventDefault();const t=ta.value.trim();if(!t)return false;
  ta.value='';ta.style.height='auto';if(typeof posterPending!=='undefined'&&posterPending){answerPoster(t);return false;}
  send(t,false);return false;}
function ask(text){send(text,false);}
ta.addEventListener('input',()=>{ta.style.height='auto';ta.style.height=Math.min(ta.scrollHeight,140)+'px';});
ta.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();submitForm(e);}});
// --- posters: drop / attach / paste a poster; Dost reads it and asks for anything missing ---
let posterPending=null;
const flyerFile=document.getElementById('flyerfile');
function posterReply(content,d){content.innerHTML='';
  const pv=d.preview;
  const b=el('div','bubble',(d.message||'Something went wrong.')+(d.question?'\\n\\n'+d.question:'')
    +(pv?'\\n\\n'+[pv.title,[pv.kind,pv.category].filter(Boolean).join(' · '),pv.when,pv.where,pv.price].filter(Boolean).join('\\n'):''));
  b.style.whiteSpace='pre-line';content.appendChild(b);
  if(pv&&pv.image){const im=document.createElement('img');im.src=pv.image;im.alt='';
    im.style.cssText='max-width:220px;border-radius:12px;margin-top:8px;display:block';content.appendChild(im);}
  (d.signin||[]).forEach(function(s,i){const a=el('a','addcta',s.label);a.href=s.url;if(i)a.style.marginLeft='8px';content.appendChild(a);});
  if(d.share){const w=el('a','addcta','📣 Share on WhatsApp');w.href=d.share.whatsapp;w.target='_blank';w.rel='noopener';content.appendChild(w);
    const f=el('a','addcta','Facebook');f.href=d.share.facebook;f.target='_blank';f.rel='noopener';f.style.marginLeft='8px';content.appendChild(f);}
  if(d.post&&d.post.image){const im=document.createElement('img');im.src=d.post.image;im.alt='';
    im.style.cssText='max-width:220px;border-radius:12px;margin-top:8px;display:block';content.appendChild(im);}
  if(d.url){const a=el('a','addcta','View your poster →');a.href=d.url;content.appendChild(a);}
  if(d.ok){const a=el('a','addcta','My posters');a.href='/account/posts';a.style.marginLeft='8px';content.appendChild(a);}
  if(d.business&&d.post)bizChat(content,d.business,d.post.id);
  posterPending=(d.ok&&d.question&&d.post)?d.post.id:null;
  if(posterPending){ta.placeholder=d.question;}else{ta.placeholder=ta.dataset.ph||ta.placeholder;}
  reveal(content);}
// After a business poster: ONE follow-up per poster in this chat -- confirm the listing / add it /
// claim it / finish the profile. Buttons either open a page or post an action and show the next card.
let bizShown={};
function bizChat(content,b,pid){if(!b||bizShown[pid])return;bizShown[pid]=1;
  const box=el('div','bubble','💼 '+b.text+(b.sub?' — '+b.sub:''));box.style.marginTop='10px';content.appendChild(box);
  (b.buttons||[]).forEach(function(x,i){
    if(x.href){const a=el('a','addcta',x.label);a.href=x.href;if(i)a.style.marginLeft='8px';content.appendChild(a);return;}
    const a=el('button','addcta',x.label);a.type='button';if(i)a.style.marginLeft='8px';
    a.onclick=function(){a.disabled=true;fetch(x.action,{method:'POST',headers:{'Accept':'application/json'}}).then(r=>r.json())
      .then(function(d){bizShown[pid]=0;const c2=addBot();c2.innerHTML='';if(d.message)c2.appendChild(el('div','bubble',d.message));
        if(d.business)bizChat(c2,d.business,pid);reveal(c2);}).catch(function(){a.disabled=false;});};
    content.appendChild(a);});}
function sendPoster(file){if(!file)return;hideWelcome();addUser('📎 '+(file.name||'poster'));const content=addBot();
  content.innerHTML='';content.appendChild(el('div','bubble','Reading your poster… 🔍'));scroll();
  const fd=new FormData();fd.append('poster',file);
  const ac=new AbortController();const kill=setTimeout(()=>ac.abort(),100000);
  const slow=setTimeout(()=>{const b=content.querySelector('.bubble');if(b)b.textContent='Still reading… busy posters can take up to a minute. ⏳';},12000);
  fetch('/post/upload?from=chat',{method:'POST',body:fd,signal:ac.signal}).then(r=>r.json()).then(d=>{clearTimeout(kill);clearTimeout(slow);posterReply(content,d);})
    .catch(function(e){clearTimeout(kill);clearTimeout(slow);content.innerHTML='';content.appendChild(el('div','bubble',
      e&&e.name==='AbortError'?'That took too long — the poster reader is busy. Please try again in a minute.':'Sorry, that upload didn’t go through — please try again.'));scroll();});}
function answerPoster(text){addUser(text);const content=addBot();content.innerHTML='';
  content.appendChild(el('div','bubble','…'));
  fetch('/post/'+posterPending+'/answer',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:text})})
    .then(r=>r.json()).then(d=>posterReply(content,d)).catch(function(){posterPending=null;content.innerHTML='';
      content.appendChild(el('div','bubble','Sorry, that didn’t go through.'));});}
if(__POSTERCLAIM__){hideWelcome();const content=addBot();content.innerHTML='';
  content.appendChild(el('div','bubble','Publishing the poster you dropped in… 📮'));
  fetch('/post/claim?from=chat',{method:'POST'}).then(r=>r.json()).then(d=>{if(d.ok||d.error!=='draft_expired')posterReply(content,d);else content.remove();})
    .catch(function(){content.remove();});}
if(flyerFile){ta.dataset.ph=ta.placeholder;
  flyerFile.addEventListener('change',function(){const f=flyerFile.files&&flyerFile.files[0];flyerFile.value='';sendPoster(f);});
  ['dragenter','dragover'].forEach(e=>document.addEventListener(e,ev=>{if([...(ev.dataTransfer||{}).types||[]].includes('Files')){ev.preventDefault();document.body.classList.add('dropping');}}));
  ['dragleave','drop'].forEach(e=>document.addEventListener(e,ev=>{if(e==='drop'||ev.target===document.documentElement||!ev.relatedTarget)document.body.classList.remove('dropping');}));
  document.addEventListener('drop',ev=>{const f=ev.dataTransfer&&ev.dataTransfer.files&&ev.dataTransfer.files[0];if(f){ev.preventDefault();sendPoster(f);}});
  ta.addEventListener('paste',ev=>{const it=[...((ev.clipboardData||{}).items||[])].find(i=>i.kind==='file');if(it){ev.preventDefault();sendPoster(it.getAsFile());}});
}
setLang(lang);  // apply saved language to the UI + selector
if('speechSynthesis' in window){speechSynthesis.onvoiceschanged=function(){};speechSynthesis.getVoices();}
ta.focus();
// Deep-link / SEO SearchAction: /chat?q=... prefills and runs the search automatically.
(function(){var q=new URLSearchParams(location.search).get('q');if(q&&q.trim()){send(q.trim(),false);}})();
</script></body></html>"""


def chat_page(request: Request) -> HTMLResponse:
    if not assistant.enabled():
        return HTMLResponse("<h2>Chat is disabled.</h2>", status_code=503)
    from .pages import _KEYWORDS
    plat = html.escape(settings.platform_name)
    aname = html.escape(settings.assistant_name)
    mode = "live assistant" if assistant.llm_active() else "smart search"
    qtabs, qlists = _question_library()
    base = settings.public_web_url.rstrip("/")
    # "Today" strip in the hero: festival countdown + one upcoming event + one community question.
    # A daily-habit hook right on the homepage; each pill links deeper. Degrades to empty gracefully.
    def _pill(question: str, inner: str) -> str:          # asks Dost, keeps the visitor in the chat
        return (f"<button type='button' class='chip' data-q='{html.escape(question)}' onclick='askQ(this)'>{inner}</button>")
    _pills = []
    try:
        from .. import festivals
        _nf = festivals.next_festival()
        if _nf:
            _d = _nf["days_until"]
            _when = "today! 🎉" if _d == 0 else ("tomorrow" if _d == 1 else f"in {_d} days")
            _pills.append(_pill(
                f"When is {_nf['name']}?", f"{html.escape(_nf['emoji'])}&nbsp;<b>{html.escape(_nf['name'])}</b>&nbsp;is {_when}"))
    except Exception:
        pass
    try:
        from ..events import queries as eq
        _ev = eq.get_indian_events(limit=1).get("results", [])
        if _ev:
            _pills.append(_pill("Indian events this weekend", f"📅 {html.escape((_ev[0].get('name') or '')[:44])}"))
    except Exception:
        pass
    try:
        from .. import qa
        if qa.enabled():
            _tq = qa.trending(limit=1)
            if _tq:
                _pills.append(_pill(_tq[0]['title'] or "Trending community questions",
                                    f"💬 {html.escape((_tq[0]['title'] or '')[:44])}"))
    except Exception:
        pass
    festival_html = (f"<div class='today'>{''.join(_pills)}</div>" if _pills else "")
    from . import posts as _pw
    _v = shell.viewer()
    _prow = _pw.nearby_posters(_v.get('city') or '', _v.get('state') or '', limit=8)
    posters_html = ("<div class='cposters'><div class='cp-h'>📮 New community posters"
                    "<a href='/board'>See all →</a></div>" + _pw.poster_tiles(_prow, row=True) + "</div>"
                    if _prow else "")
    from .. import posters as _posters
    flyerbtn_html = (
        '<button class="tbtn" id="flyerbtn" type="button" onclick="document.getElementById(\'flyerfile\').click()" '
        'title="Post a poster: event, class, promotion or notice" aria-label="Post a poster">📎 <span>Post a poster</span></button>'
        f'<input type="file" id="flyerfile" accept="{_posters.ACCEPT_ATTR}" style="display:none">'
        if _posters.enabled() else "")
    og_url = base + "/"          # the chat is the homepage
    og_img = f"{base}/og.png"    # raster card (SVG OG images don't render on FB/LinkedIn/WhatsApp/X)
    aname_raw = settings.assistant_name
    og_desc = (f"{settings.platform_name} — your guide to Indian America. Find Indian restaurants, "
               f"sweets, temples, doctors, events, classes, salons and jewelry near you across the "
               f"USA, or ask {aname_raw}, our friendly assistant, by text or voice.")
    # JSON-LD so Google indexes the app under its real brand, with a search box pointing at /chat.
    jsonld = json.dumps([
        {"@context": "https://schema.org", "@type": "WebApplication", "name": settings.platform_name,
         "alternateName": f"{settings.platform_name} — Indian America directory", "url": og_url,
         "applicationCategory": "TravelApplication", "operatingSystem": "Web",
         "description": og_desc,
         "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"}},
        {"@context": "https://schema.org", "@type": "WebSite", "name": settings.platform_name, "url": og_url,
         "potentialAction": {"@type": "SearchAction",
                             "target": f"{og_url}?q={{search_term_string}}",
                             "query-input": "required name=search_term_string"}},
    ], ensure_ascii=False).replace("<", "\\u003c")  # can't break out of the <script> block
    repl = {
        "__PLAT__": plat, "__ANAME__": aname, "__MODE__": html.escape(mode),
        "__ATAG__": html.escape(settings.assistant_tagline),
        "__PTAG__": html.escape(settings.platform_tagline),
        "__AMEAN__": html.escape(settings.assistant_meaning),
        "__QTABS__": qtabs, "__QLISTS__": qlists, "__TODAY__": festival_html, "__POSTERS__": posters_html, "__TILECSS__": _pw.TILE_CSS, "__FLYERBTN__": flyerbtn_html,
        "__OGURL__": html.escape(og_url),
        "__OGIMG__": html.escape(og_img), "__OGDESC__": html.escape(og_desc),
        "__JSONLD__": jsonld,
        "__ICONS__": json.dumps(_CAT_ICON, ensure_ascii=False),
        "__COLORS__": json.dumps(_CAT_COLOR),
        "__TTS__": html.escape(settings.tts_provider),
        "__STT__": "true" if settings.stt_enabled else "false", "__STTMAX__": str(int(settings.stt_max_seconds)),
        "__KEYWORDS__": html.escape(_KEYWORDS),
        "__GA__": analytics_tag(),
        "__THEMEHEAD__": head_tags(), "__THEMEBTN__": theme_toggle(),
        "__SKIPLINK__": skip_link("#log"), "__LANG__": i18n.html_lang(), "__TABBAR__": shell.tabbar_html("/", tabs_bar=False),
                "__MAPHEAD__": mapview.head_tags(),
        "__POSTERCLAIM__": "true" if (portal_email(request) and request.session.get("poster_draft")) else "false",
        "__HEADER__": shell.header_html("/", compact=True, extra=(            # the chat box IS the search here
            "<button type='button' class='hbtn ghost newchat' onclick='newChat()' aria-label='Start a new chat'>"
            f"{icons.icon('edit', 16)}<span>New chat</span></button>")),
        "__SHELLCSS__": shell.CSS,
        "__SHELLJS__": shell.JS,
    }
    doc = _CHAT_HTML
    for k, v in repl.items():
        doc = doc.replace(k, v)
    return HTMLResponse(doc)


def _augment(result: dict, query: str = "", filters: dict | None = None,
              geo: dict | None = None) -> dict:
    """Add the generative-UI payload to a reply: an inline map config and contextual follow-ups.

    Applied in ONE place so the streaming and blocking paths cannot drift. The map reuses
    `mapview.config`/`box_html`, i.e. the same implementation the server-rendered pages use, so a
    fix to panning or pin behaviour lands everywhere at once. Never raises into the response.
    """
    cards = result.get("cards") or []
    for c in cards:
        if isinstance(c, dict) and not c.get("photo_url"):
            v = c.get("vertical")
            c["photo_url"] = (images.event_image(c) if v == "events" else
                              images.news_image() if v == "news" else
                              images.category_image("community") if v == "qa" else
                              images.category_image(v))
            if c["photo_url"]:
                c["photo_stock"] = True
    try:
        cfg = mapview.config(cards, (cards[0].get("vertical") if cards else "") or "restaurants")
        if cfg:
            mid = f"cm{int(time.time() * 1000) % 10**9}"
            result["map"] = {"id": mid, "cfg": cfg,
                             "box": mapview.box_html(mid, height=300, label="Map of these results"),
                             "attr": mapview.ATTRIBUTION,
                             "count": len(cfg["pins"])}
    except Exception:
        pass
    try:
        result["followups"] = assistant.followups(query, cards, filters, geo)
    except Exception:
        pass
    return result


async def chat_api(request: Request) -> JSONResponse:
    if not assistant.enabled():
        return JSONResponse({"reply": "Chat is disabled.", "cards": []}, status_code=503)
    ip = (request.client.host if request.client else "?") or "?"
    if not _rate_ok(ip):
        return JSONResponse(
            {"reply": "You're sending messages a bit fast — please wait a moment.", "cards": []},
            status_code=429)
    try:
        body = await request.json()
    except Exception:
        body = {}
    messages = body.get("messages") or []
    geo = body.get("geo") if isinstance(body.get("geo"), dict) else None
    if geo is None:  # browser didn't share GPS -> approximate from IP so we can still go nearest-first
        from . import geoip
        pt = geoip.approx_point(geoip.client_ip(request))
        if pt:
            geo = {"lat": pt[0], "lng": pt[1], "approx": True}
    raw = body.get("filters") if isinstance(body.get("filters"), dict) else {}
    lang = body.get("lang") if body.get("lang") in ("en", "hi", "te") else "en"
    filters = {
        "vertical": raw.get("vertical") if isinstance(raw.get("vertical"), str) else None,
        "open_now": bool(raw.get("open_now")),
        "lang": lang,
    }
    if not isinstance(messages, list):
        messages = []
    # clamp lengths defensively
    for m in messages:
        if isinstance(m, dict) and isinstance(m.get("content"), str):
            m["content"] = m["content"][:1000]
    result = assistant.reply(messages, geo=geo, filters=filters)
    last_user = next((m["content"] for m in reversed(messages)
                      if isinstance(m, dict) and m.get("role") == "user"), "")
    _augment(result, last_user, filters, geo)
    # Log EVERY chat turn (search, knowledge, clarify, discovery...) so the admin Traffic page
    # reflects real usage — not just listing searches. Best-effort; never breaks the response.
    try:
        from .. import analytics
        q = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
        analytics.log_call("chat", {"query": q[:200], "provider": result.get("provider"),
                                    "vertical": filters.get("vertical"),
                                    "city": filters.get("city"), "state": filters.get("state")},
                           len(result.get("cards") or []), "web-chat")
    except Exception:
        pass
    return JSONResponse(result)


async def chat_stream(request: Request) -> "JSONResponse | StreamingResponse":
    """Server-Sent-Events streaming of a chat reply, ONLY for the clean case (English + grounded model +
    a directory hit). Any other case returns {"fallback": true} so the browser calls the proven blocking
    /chat/api instead — that endpoint is untouched. The blocking LLM read runs in a worker thread that
    feeds an asyncio.Queue, so the event loop is never blocked."""
    import asyncio

    from starlette.concurrency import run_in_threadpool

    if not assistant.enabled():
        return JSONResponse({"fallback": True})
    ip = (request.client.host if request.client else "?") or "?"
    if not _rate_ok(ip):
        return JSONResponse({"fallback": True})
    try:
        body = await request.json()
    except Exception:
        body = {}
    messages = body.get("messages") or []
    geo = body.get("geo") if isinstance(body.get("geo"), dict) else None
    raw = body.get("filters") if isinstance(body.get("filters"), dict) else {}
    lang = body.get("lang") if body.get("lang") in ("en", "hi", "te") else "en"
    filters = {"vertical": raw.get("vertical") if isinstance(raw.get("vertical"), str) else None,
               "open_now": bool(raw.get("open_now")), "lang": lang}
    if not isinstance(messages, list):
        messages = []
    for m in messages:
        if isinstance(m, dict) and isinstance(m.get("content"), str):
            m["content"] = m["content"][:1000]
    if not assistant.can_stream(filters):
        return JSONResponse({"fallback": True})

    q: "asyncio.Queue" = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def worker():
        try:
            for item in assistant.stream_reply(messages, geo, filters):
                loop.call_soon_threadsafe(q.put_nowait, item)
        except Exception:
            loop.call_soon_threadsafe(q.put_nowait, ("fallback", None))
        finally:
            loop.call_soon_threadsafe(q.put_nowait, None)

    async def sse():
        task = asyncio.create_task(run_in_threadpool(worker))
        cards = None
        try:
            while True:
                item = await q.get()
                if item is None:
                    break
                kind, val = item
                if kind == "fallback":
                    yield "data: " + json.dumps({"fallback": True}) + "\n\n"
                    break
                if kind == "delta":
                    yield "data: " + json.dumps({"delta": val}) + "\n\n"
                elif kind == "final":
                    cards = (val or {}).get("cards")
                    uq = next((m["content"] for m in reversed(messages)
                               if isinstance(m, dict) and m.get("role") == "user"), "")
                    _augment(val or {}, uq, filters, geo)
                    yield "data: " + json.dumps({"final": val}) + "\n\n"
        finally:
            await task
        try:                                              # best-effort turn log (mirrors /chat/api)
            from .. import analytics
            uq = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
            analytics.log_call("chat", {"query": uq[:200], "provider": "llm-stream"},
                               len(cards or []), "web-chat")
        except Exception:
            pass

    return StreamingResponse(sse(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def chat_contribute(request: Request) -> JSONResponse:
    """In-chat contribution: a visitor names a place they know -> a pending submission for the
    portal (admin moderates). This is how the discovery conversation + 'add your favorite' turn
    into real data the agents can verify and grow."""
    if not assistant.enabled():
        return JSONResponse({"ok": False, "message": "Unavailable right now."}, status_code=503)
    ip = (request.client.host if request.client else "?") or "?"
    if not _rate_ok(ip):
        return JSONResponse({"ok": False, "message": "A bit too fast — try again in a moment."},
                            status_code=429)
    try:
        body = await request.json()
    except Exception:
        body = {}
    name = (body.get("name") or "").strip()[:120]
    if not name:
        return JSONResponse({"ok": False, "message": "Please add the place's name."}, status_code=400)
    raw_city = (body.get("city") or "").strip()[:120]
    city, state = raw_city or None, None
    if "," in raw_city:                                   # "Edison, NJ" -> city + state
        c, s = raw_city.rsplit(",", 1)
        city, state = c.strip() or None, (s.strip()[:2].upper() or None)
    v = body.get("vertical") if body.get("vertical") in verticals.VERTICALS else None
    if not v or v == "events":                            # guess, default to restaurants (admin recategorizes)
        v = assistant._guess_vertical(f"{name} {raw_city}") or "restaurants"
    if v == "events":
        v = "restaurants"
    website = (body.get("website") or "").strip()[:300] or None
    # Enrich the bare name/city into a full candidate (OSM + the site + LLM category-fill) so a
    # chat-contributed place arrives rich -> better data + more likely to clear auto-approve.
    from .. import onboard, submissions
    try:
        payload = onboard.lookup(name, city or "", state or "", v, website=website)
        payload = onboard.ai_fill(v, payload)
    except Exception:
        payload = {"name": name, "city": city, "state": state}
    payload.setdefault("name", name)
    res = submissions.submit(v, payload, note="Suggested by a visitor via Dost chat")
    if res.get("ok"):
        return JSONResponse({"ok": True, "message":
                             f"🎉 Thank you! I've sent “{name}” to our team to verify and add to the "
                             "directory. Anything else I can help you find?"})
    return JSONResponse({"ok": False, "message": "Hmm, that didn't go through — please try again."},
                        status_code=400)


_STT_ERR = {"disabled": "Voice isn't switched on here yet.", "empty": "I didn't hear anything — try again.",
            "too_long": "That was a bit long — keep it under 20 seconds.", "no_speech": "I didn't catch that — try again.",
            "busy": "Voice is busy right now — try again in a minute.", "unavailable": "Voice isn't working right now.",
            "limit": "That's a lot of voice messages — please type for a little while."}


async def chat_transcribe(request: Request) -> JSONResponse:
    """POST multipart 'audio' (+ 'lang') -> {"ok", "text"}. Free Groq Whisper; throttled per visitor."""
    from starlette.concurrency import run_in_threadpool
    from .. import stt
    from .security import record_attempt, throttle_ip, too_many_attempts
    key = "stt:" + throttle_ip(request)
    if too_many_attempts(key, limit=40, window=3600.0):
        return JSONResponse({"ok": False, "error": "limit", "message": _STT_ERR["limit"]}, status_code=429)
    record_attempt(key)
    form = await request.form()
    f = form.get("audio")
    if f is None or not hasattr(f, "read"):
        return JSONResponse({"ok": False, "error": "empty", "message": _STT_ERR["empty"]}, status_code=400)
    data = await f.read(stt.MAX_BYTES + 1)
    res = await run_in_threadpool(stt.transcribe, data, getattr(f, "content_type", "") or "audio/webm",
                                  str(form.get("lang") or "en"))
    if not res.get("ok"):
        res["message"] = _STT_ERR.get(res.get("error"), "Voice isn't working right now.")
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


async def chat_flyer(request: Request) -> JSONResponse:
    """In-chat flyer upload: extract, then hand off to the SAME review form the portal upload uses --
    deliberately NOT a multi-turn conversation (see the flyer-upload plan's clarify-UX decision)."""
    email = portal_email(request)
    if not email:
        return JSONResponse({"reply": "Please sign in to upload a flyer.", "needs_login": True},
                            status_code=401)
    if not settings.flyer_uploads_enabled:
        return JSONResponse({"reply": "Flyer upload isn't available right now."}, status_code=503)
    form = await request.form()
    upload = form.get("image")
    if upload is None or not getattr(upload, "filename", None):
        return JSONResponse({"reply": "Please attach an image."}, status_code=400)
    data = await upload.read()
    res = flyer.create_upload(email, data, upload.content_type or "")
    if not res.get("ok"):
        msg = {"unsupported_image_type": "Please upload a JPG, PNG, or WEBP image.",
               "image_too_large": f"That image is too large (max {settings.max_upload_mb}MB)."}.get(
            res.get("error"), "Couldn't read that image.")
        return JSONResponse({"reply": msg}, status_code=400)
    link = f"/portal/flyer/{res['id']}/review"
    guess = (res.get("vertical_guess") or "").replace("_", " ").title() or "your flyer"
    return JSONResponse({"reply": f"Got it! I read your flyer — looks like {guess}. "
                                  f"Review and confirm the details here: {link}", "link": link})


def chat_redirect(request: Request) -> RedirectResponse:
    q = str(request.url.query)
    return RedirectResponse("/" + (f"?{q}" if q else ""), status_code=301)


routes = [
    Route("/", chat_page, methods=["GET"]),           # the chatbot is the homepage
    Route("/chat", chat_redirect, methods=["GET"]),
    Route("/chat/api", chat_api, methods=["POST"]),
    Route("/chat/stream", chat_stream, methods=["POST"]),
    Route("/chat/contribute", chat_contribute, methods=["POST"]),
    Route("/chat/flyer", chat_flyer, methods=["POST"]),
    Route("/chat/transcribe", chat_transcribe, methods=["POST"]),
]
