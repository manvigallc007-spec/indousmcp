"""The one site chrome: header, search bar, menus, footer, mobile tab bar and the Dost button.

Before the 2026 redesign the site had five page shells (chat, landing, narrow card, about/legal,
marketing), each with its own copy of the menu and its own idea of spacing. This module is the single
source of truth for everything *around* the content, and ``page()`` is the document shell every
public handler renders through. Layout rules that the rest of the site relies on:

  * Header, two rows on desktop. Row 1: logo · What + Where search · language · theme · Sign in ·
    "Add your business". Row 2: Businesses ▾ (category mega-menu) · Deals · Events · News ·
    Community ▾ · More ▾. Under 760px row 2 is hidden (the tab bar + ☰ sheet take over) and the
    search drops to its own line.
  * Menus are <details>/<summary>, so they work with no JavaScript and every link is in the HTML for
    crawlers and tests. A few lines of JS close the others when one opens.
  * The viewer's city (cookie ``na_city``, else GeoIP once) and sign-in state come from
    ``ViewerMiddleware`` through a contextvar, so a shell rendered deep in a handler that never saw
    the request still knows who is looking.
  * Coupons always link out to dealsbanana.com (that rule lives in deals.py; nothing here hosts one).
"""

from __future__ import annotations

import html
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from .. import verticals
from ..config import settings
from . import i18n
from .icons import CATEGORY as _CAT_ICON_NAME, icon
from .theme import head_tags, skip_link, theme_toggle

_esc = lambda s: html.escape(str(s), quote=True) if s not in (None, "") else ""  # noqa: E731

# ------------------------------------------------------------------------------- the viewer
_VIEWER: ContextVar[dict] = ContextVar("viewer", default={})
CITY_COOKIE = "na_city"


def viewer() -> dict:
    """{email, city, state} for the current request ({} outside one)."""
    return _VIEWER.get()


def _parse_city_cookie(raw: str | None) -> tuple[str, str]:
    raw = (raw or "").strip()
    if "|" not in raw:
        return "", ""
    c, s = raw.split("|", 1)
    c, s = c.strip()[:60], s.strip().upper()[:2]
    return (c, s) if c and s.isalpha() else ("", "")


def _detect_city(request: Request) -> tuple[str, str]:
    """City from GeoIP for a first-time visitor. Cached per IP by geoip; never raises."""
    try:
        from .. import geocode
        from ..pipeline.clean import normalize_state
        from .geoip import approx_point, client_ip
        pt = approx_point(client_ip(request))
        if not pt:
            return "", ""
        city, st = geocode.city_state(*pt)
        code = normalize_state(st) or ""
        if city and len(code) == 2:
            return city, code
    except Exception:
        pass
    return "", ""


class ViewerMiddleware(BaseHTTPMiddleware):
    """Resolve who is looking (session) and roughly where (cookie, else GeoIP once) per request.
    Must sit INSIDE SessionMiddleware in the middleware list so the session is readable."""

    async def dispatch(self, request: Request, call_next):
        email = ""
        try:
            email = request.session.get("owner_email") or ""
        except Exception:
            pass
        city, state = _parse_city_cookie(request.cookies.get(CITY_COOKIE))
        detected = False
        if not city and request.method == "GET" and "text/html" in (request.headers.get("accept") or ""):
            city, state = _detect_city(request)
            detected = bool(city)
        token = _VIEWER.set({"email": email, "city": city, "state": state})
        try:
            resp = await call_next(request)
        finally:
            _VIEWER.reset(token)
        if detected:
            resp.set_cookie(CITY_COOKIE, f"{city}|{state}", max_age=180 * 86400, path="/",
                            samesite="lax")
        return resp


def _safe_next(raw: str | None) -> str:
    n = (raw or "/").strip()
    return n if n.startswith("/") and not n.startswith("//") and "\\" not in n else "/"


def set_location(request: Request) -> Response:
    """GET /loc?city=Dallas&state=TX&next=/  (or ?clear=1) — remember the viewer's city."""
    qp = request.query_params
    resp = RedirectResponse(_safe_next(qp.get("next")), status_code=303)
    if qp.get("clear"):
        resp.delete_cookie(CITY_COOKIE, path="/")
        return resp
    from ..pipeline.clean import normalize_state
    city = (qp.get("city") or "").strip()[:60]
    state = (normalize_state(qp.get("state")) or "").upper()
    if city and len(state) == 2:
        resp.set_cookie(CITY_COOKIE, f"{city}|{state}", max_age=180 * 86400, path="/", samesite="lax")
    return resp


def where_label() -> str:
    v = viewer()
    return f"{v['city']}, {v['state']}" if v.get("city") else ""


# ------------------------------------------------------------------------------- the menu
# Primary header items. (href, icon, i18n key, submenu). A submenu is a list of (href, icon, key);
# "cats" means the category mega-menu, built from verticals at render time.
TOP_CATEGORIES = ["restaurants", "groceries", "sweets", "temples", "studios", "salons", "apparel",
                  "events", "professionals"]

COMMUNITY_MENU: list[tuple[str, str, str]] = [
    ("/board", "layout", "nav_board"), ("/post", "upload", "nav_post_poster"),
    ("/today", "sun", "nav_today"), ("/questions", "message", "nav_qa"),
    ("/movies", "film", "nav_movies"), ("/festivals", "sparkles", "nav_festivals"),
    ("/insights", "bar-chart", "nav_insights"), ("/employers", "briefcase", "nav_employers"),
    ("/leaderboard", "trophy", "nav_leaderboard"),
]
MORE_MENU: list[tuple[str, str, str]] = [
    ("/for-business", "building", "nav_list_business"), ("/for-agents", "sparkles", "nav_for_agents"),
    ("/about", "info", "nav_about"), ("/faq", "message", "nav_faq"), ("/contact", "mail", "nav_contact"),
]
PRIMARY: list[tuple[str | None, str, str, object]] = [
    ("/", "message", "nav_ask_dost", None),
    ("/explore", "sparkles", "nav_explore", None),
    ("/browse", "layout", "nav_businesses", "cats"),
    ("/deals", "ticket", "nav_deals", None),
    ("/events", "calendar", "nav_events", None),
    ("/articles", "newspaper", "nav_news", None),
    (None, "users", "nav_community", COMMUNITY_MENU),
    (None, "more", "nav_more", MORE_MENU),
]

# Mobile tab bar: the five thumb-reach destinations the user chose.
TABS: list[tuple[str, str, str]] = [            # (icon, i18n key, href)
    ("message", "nav_ask", "/"), ("sparkles", "nav_explore", "/explore"), ("ticket", "nav_deals", "/deals"),
    ("heart", "nav_saved", "/account/saved"), ("user", "nav_account", "/account"),
]


def flat_nav(lang_code: str | None = None) -> list[tuple[str, str]]:
    """Every destination in the header, flattened, as (href, label) — for sitemaps, the ☰ sheet and
    tests that assert each one is reachable."""
    out: list[tuple[str, str]] = []
    for href, _ic, key, sub in PRIMARY:
        if href:
            out.append((href, i18n.tr(key, lang_code=lang_code)))
        if isinstance(sub, list):
            out += [(h, i18n.tr(k, lang_code=lang_code)) for h, _i, k in sub]
    out += [("/find", i18n.tr("nav_search", lang_code=lang_code)),
            ("/account/saved", i18n.tr("nav_saved", lang_code=lang_code)),
            ("/add-business", i18n.tr("nav_add_business", lang_code=lang_code)),
            ("/chat", f"{i18n.tr('nav_ask', lang_code=lang_code)} {settings.assistant_name}")]
    seen, uniq = set(), []
    for h, l in out:
        if h not in seen:
            seen.add(h)
            uniq.append((h, l))
    return uniq


def _is_on(active: str, href: str) -> bool:
    if not active or not href:
        return False
    return active == href if href == "/" else active.startswith(href)


def _cat_menu() -> str:
    cells = ""
    for v in TOP_CATEGORIES:
        cfg = verticals.VERTICALS.get(v)
        if not cfg:
            continue
        href = "/events" if v == "events" else f"/browse/{v}"
        cells += (f"<a href='{href}' style='--c:var(--cat-{v})'><span class='mm-ic'>"
                  f"{icon(_CAT_ICON_NAME.get(v, 'tag'), 20)}</span>{_esc(cfg['label'])}</a>")
    rest = [v for v in verticals.VERTICALS if v not in TOP_CATEGORIES]
    more = "".join(f"<a href='/browse/{v}'>{_esc(verticals.VERTICALS[v]['label'])}</a>" for v in rest)
    more += "<a href='/movies'>Movies</a><a href='/employers'>H-1B employers</a>"
    return (f"<div class='mega'><div class='mega-grid'>{cells}</div>"
            f"<div class='mega-rest'><span class='mega-l'>{_esc(i18n.tr('nav_more'))}</span>{more}"
            f"<a class='mega-all' href='/browse'>{_esc(i18n.tr('nav_all_categories'))} "
            f"{icon('arrow-right', 14)}</a></div></div>")


def _dropdown(items: list[tuple[str, str, str]]) -> str:
    return "<div class='dd'>" + "".join(
        f"<a href='{h}'>{icon(ic, 16)}<span>{_esc(i18n.tr(k))}</span></a>" for h, ic, k in items) + "</div>"


def nav_row(active: str = "") -> str:
    """Row 2 of the header: the primary menu with its dropdowns."""
    out = ""
    for href, ic, key, sub in PRIMARY:
        label = _esc(i18n.tr(key))
        on = _is_on(active, href or "") or (isinstance(sub, list) and any(_is_on(active, h) for h, _, _ in sub))
        cls = " class='on'" if on else ""
        cur = " aria-current='page'" if on else ""
        if sub is None:
            out += (f"<a href='{href}'{cls}{cur}>" + (icon(ic, 15) if href == "/" else "") + f"{label}</a>")
            continue
        body = _cat_menu() if sub == "cats" else _dropdown(sub)
        out += (f"<details class='hmenu{' is-mega' if sub == 'cats' else ''}'>"
                f"<summary{cls}{cur}>{label}{icon('chevron-down', 14, 'chev')}</summary>{body}</details>")
    return f"<nav class='site-nav hnav' aria-label='Main'>{out}</nav>"


def search_form(q: str = "", where: str | None = None, compact: bool = False) -> str:
    """The What + Where search box. `where` defaults to the viewer's remembered city."""
    w = where if where is not None else where_label()
    return (
        f"<form class='hsearch{' compact' if compact else ''}' method='get' action='/find' role='search'>"
        f"<label class='hs-what'>{icon('search', 18)}<input type='search' name='q' value='{_esc(q)}' "
        f"placeholder='{_esc(i18n.tr('search_what'))}' aria-label='{_esc(i18n.tr('search_what'))}' "
        "autocomplete='off'></label>"
        f"<label class='hs-where'>{icon('map-pin', 18)}<input type='text' name='where' value='{_esc(w)}' "
        f"placeholder='{_esc(i18n.tr('search_where'))}' aria-label='{_esc(i18n.tr('search_where'))}' "
        "autocomplete='off'>"
        f"<button type='button' class='hs-near' onclick='naNear(this)' title='{_esc(i18n.tr('near_me'))}' "
        f"aria-label='{_esc(i18n.tr('near_me'))}'>{icon('navigation', 15)}</button></label>"
        f"<button type='submit' class='hs-go'>{icon('search', 17)}<span>{_esc(i18n.tr('search_go'))}</span></button>"
        "</form>")


def _lang_menu(active: str) -> str:
    cur = i18n.lang()
    nxt = _esc(i18n._safe_next(active or "/"))
    items = "".join(
        f"<a href='/lang/{c}?next={nxt}' hreflang='{c}' lang='{c}'"
        + (" class='on' aria-current='true'" if c == cur else "") + f">{_esc(i18n.LANG_NAMES[c])}</a>"
        for c in i18n.LANGS)
    return (f"<details class='hmenu langdd'><summary aria-label='{_esc(i18n.tr('language'))}'>"
            f"{icon('globe', 17)}<span>{cur.upper()}</span></summary>"
            f"<div class='dd langsw'>{items}</div></details>")


def _account_menu() -> str:
    v = viewer()
    if not v.get("email"):
        return (f"<a class='hbtn ghost signin' href='/login'>{icon('log-in', 16)}"
                f"<span>{_esc(i18n.tr('nav_sign_in'))}</span></a>")
    initial = _esc(v["email"][:1].upper())
    return (f"<details class='hmenu acct'><summary aria-label='{_esc(i18n.tr('nav_account'))}'>"
            f"<span class='avatar'>{initial}</span></summary><div class='dd'>"
            f"<div class='dd-who'>{_esc(v['email'])}</div>"
            f"<a href='/account/saved'>{icon('heart', 16)}<span>{_esc(i18n.tr('nav_saved'))}</span></a>"
            f"<a href='/account/business'>{icon('building', 16)}<span>{_esc(i18n.tr('nav_my_businesses'))}</span></a>"
            f"<a href='/account'>{icon('settings', 16)}<span>{_esc(i18n.tr('nav_account'))}</span></a>"
            f"<a href='/logout'>{icon('log-out', 16)}<span>{_esc(i18n.tr('nav_sign_out'))}</span></a>"
            "</div></details>")


def header_html(active: str = "", *, search: bool = True, compact: bool = False, extra: str = "") -> str:
    """compact=True is the chat homepage's slim bar (ChatGPT-style): one row, no category menu row;
    every destination sits behind the ☰ sheet and the "Explore" button."""
    plat = _esc(settings.platform_name)
    if compact:
        return (
            "<header class='hdr hdr-compact'>"
            "<div class='hdr-row1 wrap'>"
            f"<button type='button' class='hburger' aria-label='{_esc(i18n.tr('nav_menu'))}' "
            f"aria-controls='na-sheet' aria-expanded='false' onclick='naSheet(true)'>{icon('menu', 22)}</button>"
            f"<a class='brand' href='/'><img src='/logo' alt='' width='36' height='36'>"
            f"<span class='brand-t'>{plat}</span></a>"
            "<div class='hsearch-gap'></div>"
            "<div class='hdr-actions'>"
            f"{extra}"
            f"<a class='hbtn ghost explore-btn' href='/explore'>{icon('sparkles', 16)}<span>{_esc(i18n.tr('nav_explore'))}</span></a>"
            f"{_lang_menu(active)}{theme_toggle()}{_account_menu()}"
            f"<a class='hbtn ghost post-btn' href='/post'>{icon('upload', 16)}<span>{_esc(i18n.tr('nav_post_poster'))}</span></a>"
            f"<a class='hbtn cta' href='/add-business'>{icon('plus', 16)}<span>{_esc(i18n.tr('nav_add_business'))}</span></a>"
            "</div></div>"
            "</header>")
    return (
        "<header class='hdr'>"
        "<div class='hdr-row1 wrap'>"
        f"<button type='button' class='hburger' aria-label='{_esc(i18n.tr('nav_menu'))}' "
        f"aria-controls='na-sheet' aria-expanded='false' onclick='naSheet(true)'>{icon('menu', 22)}</button>"
        f"<a class='brand' href='/'><img src='/logo' alt='' width='36' height='36'>"
        f"<span class='brand-t'>{plat}</span></a>"
        + (search_form() if search else "<div class='hsearch-gap'></div>") +
        "<div class='hdr-actions'>"
        f"{_lang_menu(active)}{theme_toggle()}{_account_menu()}"
        f"<a class='hbtn ghost post-btn' href='/post'>{icon('upload', 16)}<span>{_esc(i18n.tr('nav_post_poster'))}</span></a>"
        f"<a class='hbtn cta' href='/add-business'>{icon('plus', 16)}<span>{_esc(i18n.tr('nav_add_business'))}</span></a>"
        "</div></div>"
        f"<div class='hdr-row2 wrap'>{nav_row(active)}</div>"
        "</header>")


# ------------------------------------------------------------------------------- footer
def footer_html() -> str:
    plat = _esc(settings.platform_name)
    cats = "".join(f"<a href='/browse/{v}'>{_esc(verticals.VERTICALS[v]['label'])}</a>"
                   for v in TOP_CATEGORIES if v in verticals.VERTICALS and v != "events")
    cats += f"<a href='/browse'>{_esc(i18n.tr('nav_all_categories'))}</a>"
    comm = "".join(f"<a href='{h}'>{_esc(i18n.tr(k))}</a>" for h, _i, k in
                   [("/deals", "", "nav_deals"), ("/events", "", "nav_events"), ("/articles", "", "nav_news")]
                   + COMMUNITY_MENU)
    biz = (f"<a href='/add-business'>{_esc(i18n.tr('nav_add_business'))}</a>"
           f"<a href='/login'>{_esc(i18n.tr('nav_sign_in'))}</a>"
           f"<a href='/for-business'>{_esc(i18n.tr('nav_list_business'))}</a>"
           f"<a href='/for-agents'>{_esc(i18n.tr('nav_for_agents'))}</a>"
           "<a href='/api'>API</a>")
    about = (f"<a href='/about'>{_esc(i18n.tr('nav_about'))}</a><a href='/faq'>{_esc(i18n.tr('nav_faq'))}</a>"
             f"<a href='/contact'>{_esc(i18n.tr('nav_contact'))}</a><a href='/privacy'>{_esc(i18n.tr('nav_privacy'))}</a>"
             f"<a href='/terms'>{_esc(i18n.tr('nav_terms'))}</a>"
             f"<a href='/chat'>{_esc(i18n.tr('nav_ask'))} {_esc(settings.assistant_name)}</a>")
    return (
        "<footer class='sfoot'><div class='wrap'>"
        "<div class='sf-grid'>"
        f"<div class='sf-brand'><a class='brand' href='/'><img src='/logo' alt='' width='36' height='36'>"
        f"<span class='brand-t'>{plat}</span></a><p>{_esc(i18n.tr('foot_tag'))}</p>"
        f"<div class='langsw sf-lang'>{''.join(f'<a href=\"/lang/{c}?next=/\" hreflang=\"{c}\" lang=\"{c}\">{_esc(i18n.LANG_NAMES[c])}</a>' for c in i18n.LANGS)}</div></div>"
        f"<div><h4>{_esc(i18n.tr('foot_discover'))}</h4>{cats}</div>"
        f"<div><h4>{_esc(i18n.tr('foot_community'))}</h4>{comm}</div>"
        f"<div><h4>{_esc(i18n.tr('foot_business'))}</h4>{biz}</div>"
        f"<div><h4>{_esc(i18n.tr('foot_about'))}</h4>{about}</div>"
        "</div>"
        "<p class='sf-fine'><b>Information only.</b> Listings are gathered from public sources and business "
        "owners, may be incomplete or out of date, and are not legal, tax, immigration or medical advice — "
        "verify with the business before relying on anything here. Listing data from "
        "<a href='https://www.openstreetmap.org/copyright' rel='nofollow'>OpenStreetMap</a> contributors (ODbL) "
        "and Wikidata (CC0). Names and trademarks belong to their owners.</p>"
        f"<p class='sf-fine'>© {plat}</p>"
        "</div></footer>")


# ------------------------------------------------------------------------------- mobile tab bar
def tabbar_html(active: str = "", *, static: bool = False, tabs_bar: bool = True) -> str:
    tabs = ""
    for ic, key, href in TABS:
        on = _is_on(active, href)
        tabs += (f"<a href='{href}'{' class=on' if on else ''}{' aria-current=' + chr(39) + 'page' + chr(39) if on else ''}>"
                 f"<span class='tb-ic'>{icon(ic, 22)}</span><span class='tb-lb'>{_esc(i18n.tr(key))}</span></a>")
    sheet_links = "".join(f"<a href='{h}'>{_esc(l)}</a>" for h, l in flat_nav())
    cls = "tabbar is-static" if static else "tabbar"
    return (
        (f"<nav class='{cls}' aria-label='Primary'>{tabs}</nav>" if tabs_bar else "")
        + "<div class='navsheet' id='na-sheet' hidden onclick='if(event.target===this)naSheet(false)'>"
        f"<div class='navsheet-panel' role='dialog' aria-modal='true' aria-label='{_esc(i18n.tr('nav_menu'))}'>"
        "<div class='navsheet-grip' aria-hidden='true'></div>"
        f"<div class='ns-search'>{search_form(compact=True)}</div>"
        f"{sheet_links}"
        f"<div style='padding:10px 10px 2px'>{i18n.switcher_html()}</div>"
        f"<button type='button' class='navsheet-close' onclick='naSheet(false)'>{_esc(i18n.tr('nav_more'))} ✕</button>"
        "</div></div>")


def dost_fab(active: str = "") -> str:
    if active == "/" or active.startswith("/chat"):        # the chat IS the page
        return ""
    return (f"<a class='dost-fab' href='/chat' aria-label='{_esc(i18n.tr('ask_dost'))} {_esc(settings.assistant_name)}'>"
            f"{icon('message', 22)}<span>{_esc(i18n.tr('ask_dost'))} {_esc(settings.assistant_name)}</span></a>")


# ------------------------------------------------------------------------------- scripts
JS = (
    "<script>(function(){"
    # the ☰ sheet (idempotent; also used by common.tabbar_html callers)
    "window.naSheet=window.naSheet||function(open){var s=document.getElementById('na-sheet'),"
    "b=document.querySelector('.hburger');if(!s)return;s.hidden=!open;"
    "if(b)b.setAttribute('aria-expanded',open?'true':'false');document.body.style.overflow=open?'hidden':'';"
    "if(open){var f=s.querySelector('input,a,button');if(f)f.focus();}else if(b){b.focus();}};"
    "document.addEventListener('keydown',function(e){if(e.key==='Escape'){window.naSheet(false);"
    "document.querySelectorAll('details.hmenu[open]').forEach(function(d){d.open=false;});}});"
    # one dropdown open at a time; click outside closes
    "document.addEventListener('toggle',function(e){var d=e.target;if(!(d instanceof HTMLDetailsElement)||!d.open)return;"
    "document.querySelectorAll('details.hmenu[open]').forEach(function(o){if(o!==d)o.open=false;});},true);"
    "document.addEventListener('click',function(e){document.querySelectorAll('details.hmenu[open]').forEach(function(d){"
    "if(!d.contains(e.target))d.open=false;});});"
    # "near me" inside the Where box
    "window.naNear=function(b){if(!navigator.geolocation){return;}b.classList.add('busy');"
    "navigator.geolocation.getCurrentPosition(function(p){location.href='/find?lat='+p.coords.latitude.toFixed(4)"
    "+'&lng='+p.coords.longitude.toFixed(4);},function(){b.classList.remove('busy');});};"
    "})();</script>")

# ------------------------------------------------------------------------------- styles
CSS = """
 .wrap{max-width:1180px;margin:0 auto;padding:0 20px}
 .ic{display:inline-block;vertical-align:-3px;flex:0 0 auto}
 /* ---- header */
 .hdr{position:sticky;top:0;z-index:50;background:var(--panel);border-bottom:1px solid var(--line);
   box-shadow:0 1px 0 var(--line-3)}
 .hdr-row1{display:flex;align-items:center;gap:14px;min-height:64px;padding-top:8px;padding-bottom:8px}
 .hdr-row2{display:flex;align-items:center;min-height:42px;border-top:1px solid var(--line-3)}
 .brand{display:inline-flex;align-items:center;gap:10px;text-decoration:none;color:var(--ink);flex:0 0 auto}
 .brand img{width:36px;height:36px;border-radius:10px;display:block}
 .brand-t{font-weight:800;font-size:17px;letter-spacing:-.01em;white-space:nowrap}
 .hburger{display:none;border:0;background:none;color:var(--ink);padding:6px;border-radius:var(--r-md);cursor:pointer}
 .hdr-compact{box-shadow:none;border-bottom-color:var(--line-3)}
 .hdr-compact .hdr-row1{min-height:56px;padding-top:6px;padding-bottom:6px}
 .hdr-compact .hburger{display:inline-flex}
 @media(max-width:760px){.hdr-compact .hdr-row1{flex-wrap:nowrap;gap:8px}.hdr-compact .brand{flex:0 1 auto;min-width:0}
  .hdr-compact .brand-t{overflow:hidden;text-overflow:ellipsis}
  .hdr-compact .explore-btn span,.hdr-compact .newchat span,.hdr-compact .post-btn span{display:none}
  .hdr-compact .explore-btn,.hdr-compact .newchat{padding:8px 10px}}
 @media(max-width:480px){.hdr-compact .brand-t{display:none}}
 @media(max-width:760px){.hdr-compact .hsearch-gap{order:1;flex:1}}
 /* search */
 .hsearch{display:flex;flex:1 1 auto;min-width:0;align-items:stretch;background:var(--bg);border:1.5px solid var(--line-2);
   border-radius:var(--r-pill);overflow:hidden;transition:.15s}
 .hsearch:focus-within{border-color:var(--brand);box-shadow:0 0 0 4px var(--ring);background:var(--panel)}
 .hsearch label{display:flex;align-items:center;gap:8px;padding:0 12px;min-width:0;color:var(--muted)}
 .hs-what{flex:3 1 180px;border-right:1px solid var(--line-2)}
 .hs-where{flex:2 1 120px}
 .hsearch input{flex:1;min-width:0;border:0;background:transparent;font:inherit;font-size:15px;color:var(--ink);
   padding:10px 0;outline:0}
 .hsearch input::placeholder{color:var(--faint)}
 .hs-near{border:0;background:none;color:var(--brand-strong);padding:4px;cursor:pointer;border-radius:50%;display:grid;place-items:center}
 .hs-near:hover{background:var(--brand-tint)} .hs-near.busy{opacity:.5}
 .hs-go{border:0;background:var(--brand-fill);color:var(--on-brand);font:inherit;font-weight:700;font-size:14px;
   padding:0 18px;display:inline-flex;align-items:center;gap:7px;cursor:pointer}
 .hs-go:hover{background:var(--brand-strong-d)}
 .hsearch.compact .hs-go span{display:none}
 .hsearch-gap{flex:1}
 /* actions */
 .hdr-actions{display:flex;align-items:center;gap:8px;flex:0 0 auto;margin-left:auto}
 .hbtn{display:inline-flex;align-items:center;gap:7px;text-decoration:none;font-weight:700;font-size:14px;
   padding:9px 14px;border-radius:var(--r-pill);white-space:nowrap;transition:.15s}
 .hbtn.ghost{color:var(--ink-2);border:1px solid var(--line-2);background:var(--panel)}
 .hbtn.ghost:hover{border-color:var(--brand);color:var(--brand-strong)}
 .hbtn.cta{background:var(--brand-fill);color:var(--on-brand);box-shadow:var(--shadow-2)}
 .hbtn.cta:hover{background:var(--brand-strong-d)}
 .theme-toggle{border-radius:var(--r-pill);padding:8px 10px}
 .avatar{width:36px;height:36px;border-radius:50%;display:grid;place-items:center;background:var(--brand-tint-2);
   color:var(--brand-ink);font-weight:800}
 /* menus */
 details.hmenu{position:relative}
 details.hmenu>summary{list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:5px;user-select:none}
 details.hmenu>summary::-webkit-details-marker{display:none}
 details.hmenu[open]>summary .chev{transform:rotate(180deg)}
 .dd{position:absolute;top:calc(100% + 8px);left:0;min-width:230px;background:var(--panel);border:1px solid var(--line);
   border-radius:var(--r-lg);box-shadow:var(--shadow-4);padding:8px;z-index:80;display:flex;flex-direction:column}
 .dd a{display:flex;align-items:center;gap:10px;padding:9px 11px;border-radius:var(--r-md);color:var(--ink);
   text-decoration:none;font-weight:600;font-size:14px;white-space:nowrap}
 .dd a:hover{background:var(--panel-2);color:var(--brand-strong)}
 .dd-who{font-size:12.5px;color:var(--muted);padding:6px 11px 8px;border-bottom:1px solid var(--line-3);margin-bottom:4px;
   overflow:hidden;text-overflow:ellipsis;max-width:260px}
 .hdr-actions .dd{left:auto;right:0}
 .langdd>summary{border:1px solid var(--line-2);border-radius:var(--r-pill);padding:8px 11px;font-size:13px;font-weight:700;color:var(--ink-2)}
 .langdd .dd{min-width:150px}
 .langdd .dd a.on{color:var(--brand-strong);background:var(--brand-tint)}
 .acct>summary{border-radius:50%}
 /* row 2 nav */
 .hnav{display:flex;align-items:center;gap:4px;flex:1 1 auto;min-width:0}
 .hnav>a,.hnav>details>summary{color:var(--ink-2);text-decoration:none;font-weight:600;font-size:14.5px;
   padding:9px 12px;border-radius:var(--r-md);white-space:nowrap}
 .hnav>a:hover,.hnav>details>summary:hover,.hnav>details[open]>summary{background:var(--panel-2);color:var(--brand-strong)}
 .hnav>a.on,.hnav>details>summary.on{color:var(--brand-strong);box-shadow:inset 0 -2px 0 var(--brand)}
 .hnav .ic{opacity:.8} .hnav>a{display:inline-flex;align-items:center;gap:6px}
 .mega{position:absolute;top:calc(100% + 6px);left:0;background:var(--panel);border:1px solid var(--line);
   border-radius:var(--r-xl);box-shadow:var(--shadow-4);padding:14px;z-index:80;width:min(720px,calc(100vw - 40px))}
 .mega-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
 .mega-grid a{display:flex;align-items:center;gap:11px;padding:9px 10px;border-radius:var(--r-md);color:var(--ink);
   text-decoration:none;font-weight:600;font-size:14.5px}
 .mega-grid a:hover{background:color-mix(in srgb,var(--c) 10%,var(--panel));color:var(--c)}
 .mm-ic{width:36px;height:36px;border-radius:10px;display:grid;place-items:center;color:var(--c);
   background:color-mix(in srgb,var(--c) 12%,var(--panel));flex:0 0 auto}
 .mega-rest{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:center;border-top:1px solid var(--line-3);margin-top:12px;padding-top:12px}
 .mega-rest a{color:var(--ink-2);text-decoration:none;font-size:13.5px;font-weight:600;padding:4px 2px}
 .mega-rest a:hover{color:var(--brand-strong)}
 .mega-l{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--faint);font-weight:700}
 .mega-all{margin-left:auto;color:var(--brand-strong)!important;display:inline-flex;align-items:center;gap:4px}
 /* ---- footer */
 .sfoot{margin-top:56px;border-top:1px solid var(--line);background:var(--panel);padding:38px 0 calc(28px + env(safe-area-inset-bottom));
   color:var(--ink-2);font-size:14px}
 .sf-grid{display:grid;grid-template-columns:1.6fr repeat(4,1fr);gap:28px 24px}
 .sf-grid h4{margin:0 0 10px;font-size:12.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--faint)}
 .sf-grid>div>a{display:block;color:var(--ink-2);text-decoration:none;padding:4px 0;font-weight:500}
 .sf-grid>div>a:hover{color:var(--brand-strong)}
 .sf-brand p{color:var(--muted);margin:12px 0;max-width:320px;line-height:1.55}
 .sf-lang{margin-top:6px}
 .sf-fine{color:var(--muted);font-size:12.5px;line-height:1.55;margin:22px 0 0;border-top:1px solid var(--line-3);padding-top:16px}
 .sf-fine+.sf-fine{border:0;padding-top:0;margin-top:8px}
 .sf-fine a{color:var(--ink-2)}
 /* ---- Dost floating button */
 .dost-fab{position:fixed;right:18px;bottom:18px;z-index:55;display:inline-flex;align-items:center;gap:8px;
   background:var(--accent-fill);color:var(--on-accent);text-decoration:none;font-weight:700;font-size:14px;
   padding:12px 16px;border-radius:var(--r-pill);box-shadow:0 10px 28px rgba(20,60,40,.28);transition:.15s}
 .dost-fab:hover{transform:translateY(-2px);box-shadow:0 14px 32px rgba(20,60,40,.32)}
 /* ---- ☰ sheet extras */
 .ns-search{margin:4px 0 10px}
 .ns-search .hsearch{border-radius:var(--r-lg)}
 /* ---- generic vocabulary used by every page */
 .btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;border-radius:var(--r-md);padding:11px 18px;
   font:inherit;font-weight:700;font-size:14.5px;text-decoration:none;cursor:pointer;border:1px solid transparent;transition:.15s;line-height:1.2}
 .btn-primary{background:var(--brand-fill);color:var(--on-brand)} .btn-primary:hover{background:var(--brand-strong-d);text-decoration:none}
 .btn-accent{background:var(--accent-fill);color:var(--on-accent)} .btn-accent:hover{filter:brightness(1.05);text-decoration:none}
 .btn-ghost{background:var(--panel);color:var(--ink-2);border-color:var(--line-2)} .btn-ghost:hover{border-color:var(--brand);color:var(--brand-strong);text-decoration:none}
 .btn-sm{padding:7px 12px;font-size:13px}
 .card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r-xl);box-shadow:var(--shadow-1)}
 .sec{margin:34px 0}
 .sec-h{display:flex;align-items:baseline;justify-content:space-between;gap:12px;margin:0 0 14px}
 .sec-h h2{margin:0;font-size:21px;letter-spacing:-.01em;display:flex;align-items:center;gap:9px}
 .sec-h h2 .ic{color:var(--brand-strong)}
 .sec-h a{font-weight:700;font-size:14px;white-space:nowrap;display:inline-flex;align-items:center;gap:4px}
 .pill{display:inline-flex;align-items:center;gap:5px;border-radius:var(--r-pill);padding:4px 10px;font-size:12.5px;font-weight:700}
 .pill-ok{background:var(--ok-tint);color:var(--ok)} .pill-brand{background:var(--brand-tint);color:var(--brand-ink)}
 .pill-info{background:var(--info-tint);color:var(--info)} .pill-warn{background:var(--warn-tint);color:var(--warn)}
 .pill-deal{background:color-mix(in srgb,var(--cat-deals) 12%,var(--panel));color:var(--cat-deals)}
 .muted{color:var(--muted)}
 .banner{border-radius:var(--r-lg);padding:12px 16px;margin:12px 0;background:var(--info-tint);color:var(--ink);border:1px solid color-mix(in srgb,var(--info) 25%,transparent)}
 .banner.ok{background:var(--ok-tint);border-color:color-mix(in srgb,var(--ok) 25%,transparent)}
 .banner.err{background:var(--err-tint);border-color:color-mix(in srgb,var(--err) 25%,transparent)}
 .banner.warn{background:var(--warn-tint);border-color:color-mix(in srgb,var(--warn) 25%,transparent)}
 /* ---- responsive */
 @media(max-width:1380px){.hdr:not(.hdr-compact) .hbtn.post-btn span{display:none}.hdr:not(.hdr-compact) .hbtn.post-btn{padding:9px 11px}}
 @media(max-width:1100px){.hdr-compact .hbtn.post-btn span{display:none}.hdr-compact .hbtn.post-btn{padding:9px 11px}}
 @media(max-width:1060px){.hbtn.cta span{display:none}.hbtn.cta{padding:9px 11px}.hbtn.signin span{display:none}.hbtn.signin{padding:9px 11px}}
 @media(max-width:760px){
  .hdr-row1{flex-wrap:wrap;gap:10px;min-height:0;padding-top:10px;padding-bottom:10px}
  .hburger{display:inline-flex;order:0}
  .brand{order:1;flex:1 1 auto}.brand img{width:32px;height:32px}.brand-t{font-size:16px}
  .hdr-actions{order:2;margin-left:0;gap:6px}
  .langdd,.theme-toggle,.hbtn.signin{display:none}
  .hbtn.cta span{display:none}.hbtn.cta{padding:8px 10px}
  .hsearch{order:3;flex:1 1 100%;border-radius:var(--r-lg)}
  .hs-what{flex:3 1 120px}.hs-where{flex:2 1 90px}
  .hsearch input{font-size:14px;padding:9px 0}.hs-go{padding:0 13px}.hs-go span{display:none}
  .hdr-row2{display:none}
  .sf-grid{grid-template-columns:1fr 1fr}.sf-brand{grid-column:1/-1}
  .dost-fab{bottom:calc(70px + env(safe-area-inset-bottom));right:14px;padding:12px}
  .dost-fab span{display:none}
 }
"""
CSS += i18n.LANG_CSS            # the footer + ☰-sheet language links


# ------------------------------------------------------------------------------- the document
def page(title: str, body: str, *, desc: str = "", canonical: str = "", image: str = "",
         jsonld: str = "", noindex: bool = False, status: int = 200, active: str = "",
         css: str = "", head: str = "", width: str = "wide", fab: bool = True,
         header_search: bool = True, body_class: str = "") -> HTMLResponse:
    """Render a full document in the site chrome.

    `width`: 'wide' (1180px content), 'read' (760px, long text), 'card' (560px centred card for
    sign-in / forms). `css` is page-local and loads after the shell so it wins ties.
    """
    from .common import analytics_tag
    plat = html.escape(settings.platform_name)
    base = settings.public_web_url.rstrip("/")
    full_title = title if plat in title else f"{title} · {plat}"
    if not active and canonical:
        rest = canonical.split("://", 1)[-1]
        slash = rest.find("/")
        active = rest[slash:] if slash >= 0 else "/"
    img = image or f"{base}/og.png"
    dims = ('<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">'
            '<meta property="og:image:type" content="image/png">') if "/og.png" in img else ""
    can = (f'<link rel="canonical" href="{_esc(canonical)}"><meta property="og:url" content="{_esc(canonical)}">'
           if canonical else "")
    ld = (f'<script type="application/ld+json">{jsonld.replace("<", chr(92) + "u003c")}</script>' if jsonld else "")
    robots = '<meta name="robots" content="noindex,follow">' if noindex else ""
    main_cls = {"wide": "wrap", "read": "wrap wrap-read", "card": "wrap wrap-card"}.get(width, "wrap")
    doc = f"""<!doctype html><html lang="{i18n.html_lang()}"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{html.escape(full_title)}</title>
<meta name="description" content="{_esc(desc)}">
{robots}{can}<meta property="og:title" content="{html.escape(full_title)}">
<meta property="og:description" content="{_esc(desc)}"><meta property="og:type" content="website">
<meta property="og:image" content="{_esc(img)}">{dims}<meta property="og:site_name" content="{plat}">
<meta name="twitter:card" content="summary_large_image"><meta name="twitter:image" content="{_esc(img)}">
<link rel="icon" type="image/png" href="/icon.png"><link rel="apple-touch-icon" href="/apple-touch-icon.png"><link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" content="#b4530f" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#14110e" media="(prefers-color-scheme: dark)">
{head_tags()}{analytics_tag()}{head}
<script>if('serviceWorker' in navigator){{window.addEventListener('load',function(){{navigator.serviceWorker.register('/sw.js').catch(function(){{}})}})}}</script>
{ld}
<style>
 *,*::before,*::after{{box-sizing:border-box}}
 body{{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans",Arial,sans-serif;color:var(--ink);
   background:var(--bg);line-height:1.55;-webkit-font-smoothing:antialiased}}
 a{{color:var(--brand-strong);text-decoration:none}} a:hover{{text-decoration:underline}}
 h1{{font-size:clamp(26px,3.4vw,34px);line-height:1.15;letter-spacing:-.02em;margin:0 0 8px}}
 main{{padding:26px 20px 40px}} .wrap-read{{max-width:800px}} .wrap-card{{max-width:560px}}
 .wrap-card .card{{padding:28px 26px;border-top:4px solid var(--brand)}}
 .wrap-card label{{display:block;font-size:13.5px;font-weight:600;color:var(--ink-3);margin-top:6px}}
 .wrap-card input:not([type=checkbox]):not([type=radio]),.wrap-card select,.wrap-card textarea{{width:100%;padding:12px 13px;margin:6px 0 14px;
   border:1.5px solid var(--line-2);border-radius:var(--r-md);font:inherit;font-size:15px;background:var(--panel);color:var(--ink)}}
 .wrap-card input:focus,.wrap-card select:focus,.wrap-card textarea:focus{{outline:0;border-color:var(--brand);box-shadow:0 0 0 4px var(--ring)}}
 .wrap-card button[type=submit]:not(.btn){{width:100%;background:var(--brand-fill);color:var(--on-brand);border:0;padding:13px 22px;
   border-radius:var(--r-md);font:inherit;font-size:15px;font-weight:700;cursor:pointer}}
 .wrap-card h2{{margin:0 0 8px;font-size:24px;letter-spacing:-.01em}} .wrap-card h3{{margin:20px 0 8px;font-size:18px}}
 .wrap-card p{{margin:0 0 14px}} .ok{{color:var(--ok)}} .err{{color:var(--err)}}
 .wrap-card table{{width:100%;border-collapse:collapse;font-size:14px;margin:6px 0}}
 .wrap-card td,.wrap-card th{{padding:9px 6px;border-bottom:1px solid var(--line-3);text-align:left}}
{CSS}
{css}
</style></head><body class="{_esc(body_class)}">
{skip_link()}
{header_html(active, search=header_search)}
<main id="main" class="{main_cls}">{body}</main>
{footer_html()}
{tabbar_html(active)}
{dost_fab(active) if fab else ""}
{JS}</body></html>"""
    return HTMLResponse(doc, status_code=status)


routes = [Route("/loc", set_location, methods=["GET"])]
