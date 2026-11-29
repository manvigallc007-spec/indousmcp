"""The homepage: a balanced dashboard of Indian America, personalised to the viewer's city.

Hero (headline + the What/Where search + popular searches) → category tiles → compact rows for deals,
new businesses, events this week, news and movies → the "Add your business" banner. Every row pulls
from live data, degrades to nothing when empty, and the assembled body is cached for a few minutes per
(city, language) because this is the busiest page on the site. Nothing here can raise.
"""

from __future__ import annotations

import html
import time

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from .. import db, verticals
from ..config import settings
from . import cards, i18n, images, shell
from .icons import cat_icon, icon

_esc = lambda s: html.escape(str(s), quote=True) if s not in (None, "") else ""  # noqa: E731

_POPULAR = [("Biryani", "biryani"), ("Temples", "temple"), ("Indian grocery", "grocery"),
            ("Dentist", "dentist"), ("Sweets", "sweets"), ("Threading", "threading"),
            ("Immigration lawyer", "immigration lawyer"), ("Garba", "garba")]

_BIZ_VERTICALS = ["restaurants", "groceries", "sweets", "salons", "temples", "apparel", "studios", "professionals"]
_CARD_COLS = ("id, name, address_full, city, state, lat, lng, phone, website, description, tags, languages, "
              "is_claimed, rating, rating_count, community_rating, community_rating_count, photo_url, hours_json, "
              "created_at, (is_featured AND (featured_until IS NULL OR featured_until > now())) AS is_featured")

_CACHE: dict[tuple, tuple[float, str]] = {}
_TTL = 180.0
_COUNTS: dict[str, object] = {"at": 0.0, "v": {}}


def _counts() -> dict[str, int]:
    now = time.time()
    if now - float(_COUNTS["at"]) < 900 and _COUNTS["v"]:
        return _COUNTS["v"]                                   # type: ignore[return-value]
    out: dict[str, int] = {}
    for v in verticals.VERTICALS:
        try:
            out[v] = db.query_one(f"SELECT count(*) AS n FROM {verticals._table(v)} "
                                  f"WHERE deleted_at IS NULL AND is_active")["n"]
        except Exception:
            out[v] = 0
    _COUNTS["at"], _COUNTS["v"] = now, out
    return out


def _section(title: str, ic: str, more_href: str, more_label: str, inner: str, sub: str = "") -> str:
    if not inner:
        return ""
    return (f"<section class='sec'><div class='sec-h'><div><h2>{icon(ic, 20)}{title}</h2>"
            + (f"<div class='muted' style='font-size:13.5px'>{sub}</div>" if sub else "") +
            f"</div><a href='{more_href}'>{more_label} {icon('arrow-right', 14)}</a></div>{inner}</section>")


# ------------------------------------------------------------------------------- rows
def _hero(city: str, state: str) -> str:
    chips = "".join(f"<a class='pop' href='/find?q={_esc(q)}'>{_esc(lbl)}</a>" for lbl, q in _POPULAR)
    where = f"{city}, {state}" if city else ""
    loc_line = (f"<p class='hero-loc'>{icon('map-pin', 14)} Showing <b>{_esc(where)}</b> · "
                f"<a href='/loc?clear=1&next=/'>{_esc(i18n.tr('change_city'))}</a></p>" if city else
                f"<p class='hero-loc'>{icon('map-pin', 14)} Type a city in the search box, or use "
                f"<b>{_esc(i18n.tr('near_me'))}</b>.</p>")
    return (
        "<section class='hero'><div class='hero-in'>"
        f"<h1>Find trusted Indian businesses, temples &amp; events{(' in ' + _esc(city)) if city else ' near you'}</h1>"
        "<p class='hero-sub'>Restaurants, groceries, temples, doctors, salons, classes, events and deals for the "
        "Indian community across the USA — reviewed by the community, verified by owners.</p>"
        f"<div class='hero-search'>{shell.search_form('', where)}</div>"
        f"<div class='pops'><span class='muted'>Popular:</span>{chips}</div>"
        f"{loc_line}</div></section>")


def _categories() -> str:
    counts = _counts()
    order = list(shell.TOP_CATEGORIES) + [v for v in verticals.VERTICALS if v not in shell.TOP_CATEGORIES]
    cells = ""
    for v in order:
        cfg = verticals.VERTICALS.get(v)
        if not cfg:
            continue
        n = counts.get(v, 0)
        href = "/events" if v == "events" else f"/browse/{v}"
        cells += (f"<a class='icat' href='{href}' style='--c:var(--cat-{v})'><span class='icat-ic'>{cat_icon(v, 26)}</span>"
                  f"<b>{_esc(cfg['label'])}</b><span class='icat-n'>{n:,}</span></a>")
    return (f"<section class='sec cats'><div class='sec-h'><div><h2>{icon('layout', 20)}Browse by category</h2></div>"
            f"<a href='/browse'>{_esc(i18n.tr('nav_all_categories'))} {icon('arrow-right', 14)}</a></div>"
            f"<div class='icatgrid'>{cells}</div></section>")


def _trust() -> str:
    c = _counts()
    biz = sum(v for k, v in c.items() if k != "events")
    items = ((icon("building", 22), f"{biz:,}+ listings", "Indian businesses &amp; temples"),
             (icon("badge-check", 22), "Verified owners", "look for the badge"),
             (icon("star", 22), "Real reviews", "from the community"),
             (icon("globe", 22), "3 languages", "English · हिंदी · తెలుగు"))
    return ("<section class='trust'>" + "".join(
        f"<div><span class='tr-ic'>{ic}</span><span><b>{b}</b><span>{t}</span></span></div>" for ic, b, t in items)
        + "</section>")


def _popular(city: str, state: str) -> str:
    """Top-rated businesses near the viewer (photo-first), as Sulekha-style rows."""
    try:
        from .. import hours
        merged: list[dict] = []
        from .. import spamguard
        for v in [x for x in _BIZ_VERTICALS if x != "professionals"]:
            tbl = verticals._table(v)
            where = ("deleted_at IS NULL AND is_active AND name IS NOT NULL AND "
                     "(coalesce(community_rating_count, 0) >= 3 OR coalesce(rating_count, 0) BETWEEN 10 AND 20000)")
            params: list = []
            if city and state:
                where += " AND lower(city) = lower(%s) AND lower(state) = lower(%s)"
                params = [city, state]
            elif state:
                where += " AND lower(state) = lower(%s)"
                params = [state]
            try:
                for r in db.query(f"SELECT {_CARD_COLS} FROM {tbl} WHERE {where} ORDER BY "
                                  "(coalesce(community_rating, rating, 0) * ln(2 + coalesce(community_rating_count, rating_count, 0))) DESC, "
                                  "(photo_url IS NOT NULL) DESC LIMIT 2", params):
                    r["vertical"] = v
                    if not spamguard.compromised(r):
                        merged.append(r)
            except Exception:
                continue
        merged.sort(key=lambda r: (float(r.get("community_rating") or r.get("rating") or 0), bool(r.get("photo_url"))),
                    reverse=True)
        rows = merged[:6]
        if len(rows) < 4 and (city or state):
            return _popular("", "")
        hours.annotate(rows)
        inner = cards.cards_grid(rows, None, show_vertical=True, back="/") if rows else ""
        where = city or state
        return _section(f"Top-rated {('in ' + _esc(where)) if where else 'across the USA'}", "star", "/browse",
                        "Browse all", f"<div class='two2'>{inner}</div>" if inner else "")
    except Exception:
        return ""


def _ask_dost() -> str:
    qs = ("Best biryani near me", "Telugu-speaking dentist in Dallas", "Diwali events this weekend",
          "Indian grocery open now", "Immigration lawyer for H-1B")
    chips = "".join(f"<a class='pop' href='/chat?q={_esc(q)}'>{_esc(q)}</a>" for q in qs)
    return (f"<section class='sec askband'><div><h2>{icon('message', 20)}Not sure where to start? Ask {_esc(settings.assistant_name)}</h2>"
            "<p class='muted'>Our assistant answers in English, हिंदी or తెలుగు — by text or voice — from verified listings, "
            "events and community knowledge.</p>"
            f"<div class='pops' style='justify-content:flex-start'>{chips}</div></div>"
            f"<a class='btn btn-primary' href='/chat'>{icon('message', 16)}Ask {_esc(settings.assistant_name)}</a></section>")


def _categories_photo() -> str:
    counts = _counts()
    cells = ""
    for v in shell.TOP_CATEGORIES:
        cfg = verticals.VERTICALS.get(v)
        if not cfg:
            continue
        n = counts.get(v, 0)
        href = "/events" if v == "events" else f"/browse/{v}"
        img = images.category_image(v)
        if img:
            cells += (f"<a class='cat cat-photo' href='{href}' style='--c:var(--cat-{v})'>"
                      f"<img src='{img}' alt='' loading='lazy'><span class='cat-shade'></span>"
                      f"<span class='cat-txt'><b>{_esc(cfg['label'])}</b><span class='cat-n'>{n:,} listings</span></span></a>")
        else:
            cells += (f"<a class='cat' href='{href}' style='--c:var(--cat-{v})'><span class='cat-ic'>{cat_icon(v, 24)}</span>"
                      f"<b>{_esc(cfg['label'])}</b><span class='cat-n'>{n:,}</span></a>")
    cells += (f"<a class='cat cat-all' href='/browse'><span class='cat-ic'>{icon('layout', 24)}</span>"
              f"<b>{_esc(i18n.tr('nav_all_categories'))}</b><span class='cat-n'>{len(verticals.VERTICALS)} categories</span></a>")
    return f"<section class='sec cats'><div class='catgrid2'>{cells}</div></section>"


def _deals(city: str, state: str) -> str:
    try:
        from .. import deals, owner_content
        rows = owner_content.live_offers(city=city or None, state=state or None, limit=4)
        sub = f"in {city}" if city and rows else ""
        if len(rows) < 4:                                      # pad with national deals
            seen = {(o.get("source"), o.get("external_id"), o.get("listing_id")) for o in rows}
            for o in owner_content.live_offers(limit=12):
                k = (o.get("source"), o.get("external_id"), o.get("listing_id"))
                if k not in seen:
                    rows.append(o); seen.add(k)
                if len(rows) >= 4:
                    break
        inner = ""
        for o in rows[:4]:
            loc = ", ".join(x for x in ((o.get("city") or "").title(), (o.get("state") or "").upper()) if x)
            price = deals.price_label(o) if o.get("partner") else ""
            ends = deals.ends_label(o) if o.get("expires_at") else ""
            meta = " · ".join(x for x in (_esc(o.get("name")), _esc(loc), _esc(price), _esc(ends)) if x)
            img = (f"<img src='{_esc(o['image_url'])}' alt='' loading='lazy' onerror='this.remove()'>"
                   if o.get("image_url") else f"<span class='dc-ph'>{icon('ticket', 26)}</span>")
            if o.get("partner"):                               # coupons open on DealsBanana, never here
                inner += (f"<a class='dcard' href='{_esc(o['url'])}' target='_blank' rel='noopener'>"
                          f"<span class='dc-media'>{img}</span><span class='dc-body'><span class='pill pill-deal'>"
                          f"{icon('ticket', 12)}DealsBanana</span><b>{_esc(o.get('title'))}</b><span class='dc-meta'>{meta}</span>"
                          f"<span class='dc-cta'>Claim on DealsBanana {icon('external', 13)}</span></span></a>")
            else:
                href = o.get("url") or f"/listing/{o.get('vertical')}/{o.get('listing_id')}"
                inner += (f"<a class='dcard' href='{_esc(href)}'>"
                          f"<span class='dc-media'>{img}</span><span class='dc-body'><span class='pill pill-brand'>{icon('tag', 12)}Offer</span>"
                          f"<b>{_esc(o.get('title'))}</b><span class='dc-meta'>{meta}</span></span></a>")
        return _section("Deals &amp; offers", "ticket", "/deals", "All deals", f"<div class='dgrid'>{inner}</div>" if inner else "", sub)
    except Exception:
        return ""


def _new_businesses(city: str, state: str) -> str:
    try:
        from .. import hours
        merged: list[dict] = []
        for v in _BIZ_VERTICALS:
            try:
                tbl = verticals._table(v)
                where = "deleted_at IS NULL AND is_active AND name IS NOT NULL"
                params: list = []
                if city and state:
                    where += " AND lower(city) = lower(%s) AND lower(state) = lower(%s)"
                    params = [city, state]
                for r in db.query(f"SELECT {_CARD_COLS} FROM {tbl} WHERE {where} ORDER BY created_at DESC LIMIT 3", params):
                    r["vertical"] = v
                    merged.append(r)
            except Exception:
                continue
        merged.sort(key=lambda r: r.get("created_at") or 0, reverse=True)
        rows = merged[:3]
        if not rows and city:                                  # thin city -> national
            return _new_businesses("", "")
        hours.annotate(rows)
        inner = cards.cards_grid(rows, None, show_vertical=True, back="/") if rows else ""
        return _section("New on " + _esc(settings.platform_name), "sparkles", "/browse", "Browse all", inner,
                        f"Recently added {'in ' + _esc(city) if city else 'across the USA'}")
    except Exception:
        return ""


def _events(city: str, state: str) -> str:
    try:
        from ..events import queries as eq
        rows = eq.get_indian_events(limit=4, city=city or None, state=state or None).get("results", [])
        if not rows and city:
            rows = eq.get_indian_events(limit=4).get("results", [])
        from .. import posters as _posters
        by_event = _posters.for_events(rows)
        inner = ""
        for e in rows:
            dt = _posters.local(e.get("start_at"), e.get("state"))
            day = dt.strftime("%d") if hasattr(dt, "strftime") else ""
            mon = dt.strftime("%b") if hasattr(dt, "strftime") else ""
            when = dt.strftime("%a · %I:%M %p").replace(" 0", " ") if hasattr(dt, "strftime") else ""
            loc = ", ".join(x for x in ((e.get("venue_name") or "").split(",")[0].strip(), e.get("city")) if x)
            post = by_event.get(e["id"])
            eimg = _posters.thumb_src(post) if post and post.get("image_path") else images.event_image(e)
            href = _posters.path_for(post) if post else "/events"
            media = (f"<span class='e-img'><img src='{eimg}' alt='' loading='lazy'>"
                     f"<span class='e-date'><b>{day}</b><span>{mon}</span></span></span>" if eimg else
                     f"<span class='e-date'><b>{day}</b><span>{mon}</span></span>")
            inner += (f"<a class='ecard' href='{_esc(href)}'>{media}"
                      f"<span class='e-body'><b>{_esc(e.get('name') or 'Event')}</b>"
                      f"<span class='muted'>{_esc(when)}{' · ' if when and loc else ''}{_esc(loc)}</span></span></a>")
        return _section("Events this week", "calendar", "/events", "All events", f"<div class='egrid'>{inner}</div>" if inner else "")
    except Exception:
        return ""


def _posters_row(city: str, state: str) -> str:
    try:
        from . import posts as _pw
        rows = _pw.nearby_posters(city, state, limit=8)
        if not rows:
            return ""
        return _section("New community posters", "calendar", "/board", "Community board",
                         _pw.poster_tiles(rows, row=True),
                         "Events, classes, promotions and notices people posted this week")
    except Exception:
        return ""


def _news() -> str:
    try:
        from .. import articles, news
        inner = ""
        if articles.enabled():
            for a in articles.latest(limit=2):
                nimg = images.news_image()
                inner += (f"<a class='ncard lead' href='/article/{_esc(a['slug'])}'>"
                          + (f"<img class='n-img' src='{nimg}' alt='' loading='lazy'>" if nimg else "")
                          + "<span class='pill pill-brand'>Roundup</span>"
                          f"<b>{_esc(a.get('title'))}</b><span class='muted'>{_esc((a.get('dek') or '')[:140])}</span></a>")
        for n in news.latest(limit=4):
            when = n["published_at"].strftime("%b %d") if hasattr(n.get("published_at"), "strftime") else ""
            inner += (f"<a class='ncard' href='{_esc(n['url'])}' target='_blank' rel='noopener nofollow'>"
                      f"<b>{_esc(n['title'])}</b><span class='muted'>{_esc(n.get('source'))}{' · ' + when if when else ''}</span></a>")
        return _section("News for Indians in the USA", "newspaper", "/articles", "All news", f"<div class='ngrid'>{inner}</div>" if inner else "")
    except Exception:
        return ""


def _today_and_movies() -> str:
    today_card = ""
    try:
        from .. import festivals, today
        nf = festivals.next_festival()
        tithi = today.approx_tithi()
        parts = []
        if nf:
            d = nf["days_until"]
            when = "is today" if d == 0 else ("is tomorrow" if d == 1 else f"in {d} days")
            parts.append(f"<b>{_esc(nf.get('emoji'))} {_esc(nf['name'])}</b> {when}")
        if tithi:
            parts.append(f"{_esc(tithi.replace(' (approx.)', ''))} <span class='muted'>(tithi, approx.)</span>")
        fimg = images.festival_image(nf["name"] if nf else "")
        if parts:
            today_card = (f"<a class='tcard{' has-img' if fimg else ''}' href='/today'"
                          + (f" style=\"--bg-img:url('{fimg}')\"" if fimg else "") + ">"
                          f"<span class='pill pill-brand'>{icon('sun', 12)}Today</span>"
                          f"<span class='t-body'>{' · '.join(parts)}</span><span class='muted'>Your daily briefing →</span></a>")
    except Exception:
        pass
    movies_html = ""
    try:
        from .. import movies
        rows = movies.list_in_theaters(limit=6)
        if rows:
            posters = "".join(
                f"<a class='mv' href='/movies' title='{_esc(m.get('title'))}'>"
                + (f"<img src='{_esc(m['poster_url'])}' alt='{_esc(m.get('title'))}' loading='lazy' onerror='this.remove()'>"
                   if m.get("poster_url") else f"<span class='mv-ph'>{icon('film', 22)}</span>")
                + f"<span>{_esc(m.get('title'))}</span></a>" for m in rows)
            movies_html = (f"<div class='mvwrap'><div class='sec-h'><h2>{icon('film', 20)}Indian movies in US theaters</h2>"
                           f"<a href='/movies'>Showtimes {icon('arrow-right', 14)}</a></div><div class='mvrow'>{posters}</div></div>")
    except Exception:
        pass
    if not (today_card or movies_html):
        return ""
    return f"<section class='sec twocol'>{today_card}{movies_html}</section>"


def _owner_banner() -> str:
    return (
        "<section class='sec obanner'><div>"
        f"<span class='pill pill-ok'>{icon('badge-check', 12)}Free</span>"
        "<h2>Own an Indian business? Get found.</h2>"
        "<p>Claim or add your listing in two minutes. Appear in search, on the map, in Dost's answers and "
        "in AI assistants — with your photos, hours, deals and reviews.</p>"
        f"<a class='btn btn-primary' href='/add-business'>{icon('plus', 16)}{_esc(i18n.tr('nav_add_business'))}</a> "
        f"<a class='btn btn-ghost' href='/for-business'>How it works</a>"
        "</div><div class='ob-stats'>"
        + "".join(f"<div><b>{n}</b><span>{lbl}</span></div>" for n, lbl in _stats()) +
        "</div></section>")


def _stats() -> list[tuple[str, str]]:
    c = _counts()
    biz = sum(v for k, v in c.items() if k != "events")
    return [(f"{biz:,}", "businesses listed"), (f"{len(verticals.VERTICALS)}", "categories"),
            ("3", "languages: English · हिंदी · తెలుగు"), ("Free", "to list, forever")]


# ------------------------------------------------------------------------------- page
def _body(city: str, state: str) -> str:
    return (_hero(city, state) + _trust() + _categories() + _popular(city, state) + _deals(city, state)
            + _events(city, state) + _posters_row(city, state) + _ask_dost() + _news() + _today_and_movies()
            + _owner_banner())


_STRIP_CACHE: dict[tuple, tuple[float, str]] = {}


def strips(city: str, state: str) -> str:
    """The picture strips under the chat on "/": categories, deals, events, news, new businesses, and a
    way into /explore. Cached per (city, language); never raises."""
    key = (city.lower(), state, i18n.lang())
    now = time.time()
    hit = _STRIP_CACHE.get(key)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    try:
        body = (_categories() + _deals(city, state) + _events(city, state) + _news()
                + _new_businesses(city, state)
                + f"<p class='more-explore'><a class='btn btn-ghost' href='/explore'>{icon('sparkles', 16)}"
                  "Explore everything — categories, deals, events, news, movies</a></p>")
    except Exception:
        body = ""
    if len(_STRIP_CACHE) > 200:
        _STRIP_CACHE.clear()
    _STRIP_CACHE[key] = (now, body)
    return body


def home(request: Request) -> HTMLResponse:
    v = shell.viewer()
    city, state = v.get("city", ""), v.get("state", "")
    key = (city.lower(), state, i18n.lang(), bool(v.get("email")))
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < _TTL:
        body = hit[1]
    else:
        try:
            body = _body(city, state)
        except Exception:
            body = _hero(city, state) + _categories()
        if len(_CACHE) > 200:
            _CACHE.clear()
        _CACHE[key] = (now, body)
    base = settings.public_web_url.rstrip("/")
    desc = (f"{settings.platform_name} — the guide to Indian America. Find Indian restaurants, temples, groceries, "
            f"doctors, salons, events and deals near you across the USA, or ask {settings.assistant_name}.")
    import json
    jsonld = json.dumps([
        {"@context": "https://schema.org", "@type": "CollectionPage", "name": f"Explore {settings.platform_name}",
         "url": base + "/", "isPartOf": {"@type": "WebSite", "name": settings.platform_name, "url": base + "/"}},
        {"@context": "https://schema.org", "@type": "WebSite", "name": settings.platform_name, "url": base + "/",
         "potentialAction": {"@type": "SearchAction", "target": base + "/find?q={search_term_string}",
                             "query-input": "required name=search_term_string"}},
    ], ensure_ascii=False)
    return shell.page(f"{settings.platform_name} — Indian restaurants, temples, events & deals near you", body,
                      desc=desc, canonical=base + "/", jsonld=jsonld, css=CSS, active="/", header_search=False)


CSS = cards.CSS + """
 .hero{position:relative;margin:6px 0 0;padding:42px 20px 30px;text-align:center;border-radius:var(--r-2xl);
   background:radial-gradient(900px 300px at 50% -60px,var(--brand-tint-2),transparent 70%),
              linear-gradient(180deg,var(--brand-tint),var(--panel));border:1px solid var(--line)}
 .hero-in{max-width:880px;margin:0 auto}
 .hero h1{font-size:clamp(28px,4.2vw,44px);margin:0 0 10px;letter-spacing:-.025em;line-height:1.12}
 .trust{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0 6px}
 .trust>div{display:flex;gap:12px;align-items:center;background:var(--panel);border:1px solid var(--line);border-radius:var(--r-lg);
   padding:12px 14px;box-shadow:var(--shadow-1)}
 .tr-ic{width:42px;height:42px;border-radius:12px;display:grid;place-items:center;flex:none;color:var(--brand-strong);background:var(--brand-tint)}
 .trust b{display:block;font-size:15.5px} .trust span span{font-size:12.5px;color:var(--muted)}
 .icatgrid{display:grid;grid-template-columns:repeat(8,1fr);gap:10px}
 .icat{display:flex;flex-direction:column;align-items:center;gap:6px;text-align:center;padding:14px 6px 12px;background:var(--panel);
   border:1px solid var(--line);border-radius:var(--r-lg);color:var(--ink);text-decoration:none;transition:.15s}
 .icat:hover{transform:translateY(-2px);box-shadow:var(--shadow-3);border-color:color-mix(in srgb,var(--c) 45%,var(--line));text-decoration:none}
 .icat-ic{width:54px;height:54px;border-radius:50%;display:grid;place-items:center;color:var(--c);
   background:color-mix(in srgb,var(--c) 13%,var(--panel))}
 .icat b{font-size:13.5px;line-height:1.25} .icat-n{font-size:12px;color:var(--muted)}
 .two2 .bgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
 .two2 .bcard{grid-template-columns:104px minmax(0,1fr);align-items:start}
 .two2 .bc-media{width:104px;height:104px}
 .two2 .bc-actions{grid-column:1/-1;flex-direction:row;min-width:0} .two2 .bc-call{flex:1}
 .askband{display:flex;gap:20px;align-items:center;justify-content:space-between;background:linear-gradient(135deg,var(--accent-tint),var(--panel));
   border:1px solid var(--line);border-radius:var(--r-2xl);padding:22px 26px}
 .askband h2{margin:0 0 6px;font-size:22px;display:flex;gap:8px;align-items:center} .askband p{margin:0 0 10px}
 .askband>.btn{white-space:nowrap;flex:none}
 @media(max-width:980px){.icatgrid{grid-template-columns:repeat(4,1fr)}.trust{grid-template-columns:1fr 1fr}.two2 .bgrid{grid-template-columns:1fr}
   .askband{flex-direction:column;align-items:flex-start}}
 @media(max-width:560px){.icatgrid{grid-template-columns:repeat(3,1fr)}.icat-ic{width:46px;height:46px}.hero{padding:26px 14px 20px}
   .trust{gap:8px}.trust>div{padding:10px;gap:9px}.tr-ic{width:34px;height:34px;border-radius:10px}.trust b{font-size:14px}
   .trust span span{font-size:12px}}
 .hero-sub{color:var(--ink-2);font-size:17px;margin:0 auto 22px;max-width:640px}
 .hero-search .hsearch{border-radius:var(--r-xl);background:var(--panel);box-shadow:var(--shadow-3);border-color:var(--line)}
 .hero-search .hsearch input{font-size:16px;padding:14px 0}
 .hero-search .hs-go{padding:0 22px;font-size:15px}
 .pops{display:flex;flex-wrap:wrap;gap:6px;justify-content:center;align-items:center;margin:16px 0 6px;font-size:13.5px}
 .pop{border:1px solid var(--line-2);background:var(--panel);border-radius:var(--r-pill);padding:6px 12px;color:var(--ink-2);font-weight:600;text-decoration:none}
 .pop:hover{border-color:var(--brand);color:var(--brand-strong);text-decoration:none}
 .hero-loc{color:var(--muted);font-size:13.5px;margin:10px 0 0}
 .cats{margin-top:26px}
 .catgrid2{display:grid;grid-template-columns:repeat(5,1fr);gap:12px}
 .cat{display:flex;flex-direction:column;align-items:center;gap:6px;text-align:center;background:var(--panel);border:1px solid var(--line);
   border-radius:var(--r-xl);padding:18px 10px 14px;color:var(--ink);text-decoration:none;transition:.15s;--c:var(--brand-strong)}
 .cat:hover{transform:translateY(-3px);box-shadow:var(--shadow-3);border-color:color-mix(in srgb,var(--c) 40%,var(--line));text-decoration:none}
 .cat-ic{width:52px;height:52px;border-radius:16px;display:grid;place-items:center;color:var(--c);background:color-mix(in srgb,var(--c) 12%,var(--panel))}
 .cat b{font-size:14.5px} .cat-n{font-size:12.5px;color:var(--muted)}
 .cat-all{border-style:dashed}
 .cat-photo{position:relative;overflow:hidden;padding:0;aspect-ratio:4/3;justify-content:flex-end;align-items:stretch;border:0}
 .cat-photo img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;transition:transform .35s}
 .cat-photo:hover img{transform:scale(1.06)}
 .cat-shade{position:absolute;inset:0;background:linear-gradient(180deg,rgba(0,0,0,0) 35%,rgba(0,0,0,.72))}
 .cat-txt{position:relative;display:flex;flex-direction:column;align-items:flex-start;gap:1px;padding:12px 14px;text-align:left}
 .cat-photo b{color:var(--on-photo);font-size:15.5px;text-shadow:0 1px 3px rgba(0,0,0,.5)}
 .cat-photo .cat-n{color:var(--on-photo-2);font-size:12.5px}
 .cat-photo:hover{box-shadow:var(--shadow-4)}
 .e-img{position:relative;width:92px;height:72px;border-radius:12px;overflow:hidden;flex:0 0 auto;background:var(--panel-2)}
 .e-img img{width:100%;height:100%;object-fit:cover;display:block}
 .e-img .e-date{position:absolute;left:6px;top:6px;width:40px;height:40px;border-radius:10px;background:var(--photo-chip);
   color:var(--photo-chip-ink)}
 .e-img .e-date b{font-size:16px;color:var(--photo-chip-ink)} .e-img .e-date span{font-size:9.5px;color:var(--photo-chip-ink)}
 .n-img{width:calc(100% + 32px);margin:-14px -16px 4px;aspect-ratio:16/8;object-fit:cover;border-radius:var(--r-lg) var(--r-lg) 0 0;display:block}
 .ncard.lead{overflow:hidden}
 .tcard.has-img{position:relative;color:var(--on-photo);background:linear-gradient(180deg,rgba(20,12,4,.35),rgba(20,12,4,.82)),var(--bg-img) center/cover;
   border:0;min-height:190px;justify-content:flex-end}
 .tcard.has-img .muted{color:var(--on-photo-2)} .tcard.has-img .t-body b{color:var(--on-photo)}
 .more-explore{text-align:center;margin:26px 0 8px}
 .dgrid{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
 .dcard{display:flex;flex-direction:column;background:var(--panel);border:1px solid var(--line);border-radius:var(--r-xl);overflow:hidden;
   color:var(--ink);text-decoration:none;transition:.15s}
 .dcard:hover{transform:translateY(-2px);box-shadow:var(--shadow-3);text-decoration:none}
 .dc-media{display:block;aspect-ratio:16/9;background:color-mix(in srgb,var(--cat-deals) 10%,var(--panel-2));position:relative}
 .dc-media img{width:100%;height:100%;object-fit:cover;display:block}
 .dc-ph{position:absolute;inset:0;display:grid;place-items:center;color:var(--cat-deals)}
 .dc-body{display:flex;flex-direction:column;gap:5px;padding:12px 14px 14px;flex:1}
 .dc-body>b{font-size:15px;line-height:1.3} .dc-meta{color:var(--muted);font-size:12.5px}
 .dc-cta{margin-top:auto;padding-top:6px;color:var(--brand-strong);font-weight:700;font-size:13px;display:inline-flex;gap:4px;align-items:center}
 .dc-body .pill{align-self:flex-start;padding:3px 8px;font-size:11.5px}
 .egrid{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}
 .ecard{display:flex;gap:14px;align-items:center;background:var(--panel);border:1px solid var(--line);border-radius:var(--r-lg);padding:12px 14px;
   color:var(--ink);text-decoration:none;transition:.15s}
 .ecard:hover{box-shadow:var(--shadow-3);text-decoration:none}
 .e-date{display:flex;flex-direction:column;align-items:center;justify-content:center;width:54px;height:54px;border-radius:14px;flex:0 0 auto;
   background:color-mix(in srgb,var(--cat-events) 12%,var(--panel));color:var(--cat-events);line-height:1}
 .e-date b{font-size:20px} .e-date span{font-size:11px;font-weight:700;text-transform:uppercase}
 .e-body{display:flex;flex-direction:column;gap:2px;min-width:0} .e-body b{font-size:15px;line-height:1.3}
 .e-body .muted{font-size:13px}
 .ngrid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
 .ncard{display:flex;flex-direction:column;gap:6px;background:var(--panel);border:1px solid var(--line);border-radius:var(--r-lg);padding:14px 16px;
   color:var(--ink);text-decoration:none;transition:.15s}
 .ncard:hover{box-shadow:var(--shadow-3);text-decoration:none} .ncard b{font-size:15px;line-height:1.35}
 .ncard .muted{font-size:13px} .ncard.lead{grid-row:span 2;background:var(--brand-tint);border-color:var(--brand-tint-2)}
 .ncard .pill{align-self:flex-start;padding:3px 8px;font-size:11.5px}
 .twocol{display:grid;grid-template-columns:1fr 2fr;gap:18px;align-items:start}
 .tcard{--bg-img:none;display:flex;flex-direction:column;gap:8px;background:linear-gradient(135deg,var(--brand-tint),var(--warm-tint));border:1px solid var(--warm-line);
   border-radius:var(--r-xl);padding:18px;color:var(--ink);text-decoration:none;min-height:150px}
 .tcard .pill{align-self:flex-start} .t-body{font-size:16px;line-height:1.45}
 .mvwrap .sec-h{margin-bottom:10px}
 .mvrow{display:grid;grid-template-columns:repeat(6,1fr);gap:10px}
 .mv{display:flex;flex-direction:column;gap:6px;color:var(--ink);text-decoration:none;font-size:12.5px;font-weight:600}
 .mv img,.mv-ph{width:100%;aspect-ratio:2/3;object-fit:cover;border-radius:var(--r-md);background:var(--panel-2);display:grid;place-items:center;color:var(--muted)}
 .mv span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
 .obanner{display:grid;grid-template-columns:1.4fr 1fr;gap:24px;align-items:center;background:var(--panel);border:1px solid var(--line);
   border-radius:var(--r-2xl);padding:30px 32px;box-shadow:var(--shadow-2)}
 .obanner h2{margin:10px 0 8px;font-size:26px;letter-spacing:-.02em} .obanner p{color:var(--ink-2);margin:0 0 18px;max-width:520px}
 .ob-stats{display:grid;grid-template-columns:1fr 1fr;gap:12px}
 .ob-stats div{background:var(--bg);border-radius:var(--r-lg);padding:14px 16px;display:flex;flex-direction:column}
 .ob-stats b{font-size:24px;letter-spacing:-.02em;color:var(--brand-strong)} .ob-stats span{font-size:12.5px;color:var(--muted)}
 @media(max-width:980px){.catgrid2{grid-template-columns:repeat(3,1fr)}.dgrid{grid-template-columns:repeat(2,1fr)}.ngrid{grid-template-columns:1fr 1fr}
   .mvrow{grid-template-columns:repeat(4,1fr)}.twocol,.obanner{grid-template-columns:1fr}}
 @media(max-width:560px){.hero{padding-top:18px}.catgrid2{grid-template-columns:repeat(2,1fr)}.dgrid,.egrid,.ngrid{grid-template-columns:1fr}
   .ncard.lead{grid-row:auto}.mvrow{grid-template-columns:repeat(3,1fr)}.obanner{padding:22px 18px}.ob-stats{grid-template-columns:1fr 1fr}}
"""
# poster tiles ("New community posters" row) share their look with /board
from .posts import TILE_CSS as _TILE_CSS  # noqa: E402
CSS += _TILE_CSS

def explore_redirect(request: Request) -> RedirectResponse:
    """/explore was the portal's address while '/' was the chat; the portal is now the homepage."""
    return RedirectResponse("/", status_code=301)


routes = [Route("/", home, methods=["GET"]), Route("/explore", explore_redirect, methods=["GET"])]
