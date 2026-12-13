"""Public, crawlable directory pages — distribution for SEO + AI answer engines.

Server-rendered, indexable pages per (category × city), with schema.org JSON-LD so Google
and AI answer engines (ChatGPT/Perplexity/Gemini) can surface and cite real listings. Plus
sitemap.xml, robots.txt, and an llms.txt that points AI agents at the MCP tools.

No auth, no DB writes — read-only over active listings.
"""

from __future__ import annotations

import html
import json
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from .. import db, hours, verticals
from ..config import settings
from . import cards, i18n, images, mapview, seo, staticmap
from . import theme as _theme
from .chat import _CAT_BLURB, _CAT_COLOR
from .common import share_html
from .icons import cat_icon

# Interpolated into this module's CSS only (never into an SVG presentation attribute), so it
# can be the design-system token rather than a literal — see web/theme.py.
_BRAND = "var(--brand-strong)"
_FEATURED = "(is_featured AND (featured_until IS NULL OR featured_until > now()))"

# Shared CSS for the category identity (rich cards + category header band). Reused on the
# home page and every browse page so categories look consistent everywhere.
CATEGORY_CSS = """
.catgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(225px,1fr));gap:12px;margin:16px 0}
.catcard{display:flex;align-items:center;gap:13px;background:var(--panel);border:1px solid var(--line);
 border-top:3px solid var(--c);border-radius:14px;padding:15px;color:var(--ink);transition:.15s}
.catcard:hover{border-color:var(--c);border-top-color:var(--c);transform:translateY(-2px);
 box-shadow:0 10px 24px rgba(0,0,0,.09)}
.catcard .cc-ic{width:48px;height:48px;border-radius:13px;display:grid;place-items:center;font-size:25px;color:var(--c);
 background:#f4f2f0;background:linear-gradient(135deg,color-mix(in srgb,var(--c) 26%,var(--panel)),
 color-mix(in srgb,var(--c) 9%,var(--panel)));flex:0 0 auto}
.catcard .cc-photo{width:64px;height:64px;border-radius:16px;overflow:hidden;padding:0;background:var(--panel-2)}
.catcard .cc-photo img{width:100%;height:100%;object-fit:cover;display:block}
.catcard .cc-tx{display:flex;flex-direction:column;line-height:1.3;min-width:0}
.catcard .cc-tx b{font-size:15px} .catcard .cc-n{color:var(--c);font-size:12px;font-weight:700}
.catcard .cc-bl{color:var(--muted);font-size:12.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cathead{display:flex;align-items:center;gap:14px;border:1px solid var(--line);border-left:5px solid var(--c);
 background:color-mix(in srgb,var(--c) 8%,var(--panel));border-radius:14px;padding:14px 16px;margin:6px 0 18px}
.cathead .ch-ic{width:46px;height:46px;border-radius:12px;display:grid;place-items:center;font-size:25px;background:var(--panel)}
.cathead b{font-size:21px;line-height:1.15}
.bhero{background:linear-gradient(135deg,var(--brand-tint),var(--brand-tint-2));border:1px solid var(--warm-line);border-radius:20px;
 padding:30px 26px;margin:4px 0 6px;text-align:center}
.bhero h1{margin:0 0 6px;font-size:29px;letter-spacing:-.01em}
.bhero p{margin:0 auto;max-width:560px;color:var(--warm-ink);font-size:15.5px}
"""


def _counts() -> dict[str, int]:
    out: dict[str, int] = {}
    for v in verticals.VERTICALS:
        try:
            out[v] = db.query_one(
                f"SELECT count(*) AS n FROM {verticals._table(v)} "
                f"WHERE deleted_at IS NULL AND is_active")["n"]
        except Exception:
            out[v] = 0
    return out


def _tile(icon: str, color: str, label: str, href: str, count: str, blurb: str, img: str | None = None) -> str:
    media = (f"<span class='cc-ic cc-photo'><img src='{img}' alt='' loading='lazy'></span>" if img
             else f"<span class='cc-ic'>{icon}</span>")
    return (f"<a class='catcard' href='{href}' style='--c:{color}'>"
            f"{media}"
            f"<span class='cc-tx'><b>{html.escape(label)}</b>"
            f"<span class='cc-n'>{html.escape(count)}</span>"
            f"<span class='cc-bl'>{html.escape(blurb)}</span></span></a>")


def _extra_categories() -> list[str]:
    """Tiles for the non-directory verticals (movies, H-1B sponsors) so they're discoverable too."""
    tiles = []
    try:
        from .. import movies
        nm = len(movies.list_in_theaters(limit=200))
    except Exception:
        nm = 0
    tiles.append(_tile(cat_icon("movies", 24), _CAT_COLOR.get("movies", "var(--cat-movies)"),
                       "Movies", "/movies", f"{nm} now playing" if nm else "In theaters",
                       "Indian films now in US theaters", images.category_image("movies")))
    try:
        from .. import h1b
        ne = h1b.count()
    except Exception:
        ne = 0
    tiles.append(_tile(cat_icon("employers", 24), _CAT_COLOR.get("employers", "var(--cat-employers)"),
                       "H-1B Sponsors", "/employers", f"{ne:,} employers" if ne else "Visa sponsors",
                       "US employers that sponsor visas", images.category_image("employers")))
    return tiles


def category_grid() -> str:
    """Rich category tiles (icon + name + live count + blurb) — used on home and /browse."""
    counts = _counts()
    cells = [_tile(cat_icon(v, 24), _CAT_COLOR.get(v, "var(--faint)"), cfg["label"],
                   "/events" if v == "events" else f"/browse/{v}",
                   f"{counts.get(v, 0)} listing{'s' if counts.get(v, 0) != 1 else ''}",
                   _CAT_BLURB.get(v, ""), images.category_image(v))
             for v, cfg in verticals.VERTICALS.items()]
    cells += _extra_categories()
    return f"<div class='catgrid'>{''.join(cells)}</div>"


def _cathead(v: str) -> str:
    return (f"<div class='cathead' style='--c:{_CAT_COLOR.get(v, 'var(--faint)')}'>"
            f"<span class='ch-ic' style='color:var(--c)'>{cat_icon(v, 24)}</span>"
            f"<span><b>{html.escape(_label(v))}</b><br>"
            f"<span class='muted'>{html.escape(_CAT_BLURB.get(v, ''))}</span></span></div>")


def _slug(s: str) -> str:
    return (s or "").strip().lower().replace(" ", "-")


def _unslug(s: str) -> str:
    return (s or "").replace("-", " ").strip()


def _base() -> str:
    return settings.public_web_url.rstrip("/")



def _active_path(canonical: str) -> str:
    """The site path from a canonical URL ('https://host/browse/restaurants' -> '/browse/...'), used
    to mark the current nav item. Returns '' when there is no canonical to read."""
    if not canonical:
        return ""
    rest = canonical.split("://", 1)[-1]
    slash = rest.find("/")
    return rest[slash:] if slash >= 0 else "/"


# Page-local styles for the directory pages (filter bar, legacy .lc cards, hero search, crumbs).
# Loaded after the shell's CSS so they win ties; the shell owns header/footer/tab bar.
_PAGE_CSS = f"""
 h1{{font-size:27px;margin:0 0 6px}}
 .chips{{display:flex;flex-wrap:wrap;gap:9px;margin:16px 0}}
 .chip{{background:var(--panel);border:1px solid var(--line);border-radius:999px;padding:8px 13px;font-size:14px}}
 .fbar{{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:12px 14px;margin:14px 0;
   display:flex;flex-wrap:wrap;gap:12px;align-items:center;position:sticky;top:112px;z-index:20;
   box-shadow:var(--shadow-2)}}
 .fgrp{{display:flex;flex-wrap:wrap;gap:7px;align-items:center}}
 .flabel{{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--faint);font-weight:700;margin-right:2px}}
 .fbar .chip{{padding:5px 11px;font-size:13px;cursor:pointer}}
 .fsearch{{display:flex;align-items:center;gap:0;margin:0;flex:1 1 220px;min-width:180px}}
 .fsearch input{{flex:1;border:1px solid var(--line);border-radius:9px 0 0 9px;border-right:0;
   padding:8px 12px;font:inherit;font-size:14px;min-width:0}}
 .fsearch button{{border:1px solid var(--line);border-radius:0 9px 9px 0;background:var(--bg);
   padding:8px 12px;cursor:pointer;font-size:15px}}
 .fsort{{display:inline-flex;align-items:center;gap:6px;margin:0}}
 .fsort select{{border:1px solid var(--line);border-radius:8px;padding:6px 9px;font:inherit;font-size:13px;background:var(--panel)}}
 .rcount{{color:var(--ink-2);font-size:14px;margin:12px 0 6px}}
 .rcount b{{color:var(--ink)}}
 .opennow{{color:var(--ok);font-weight:600;font-size:13px}}
 .lead{{font-size:17px;color:var(--ink-3);margin:4px 0 14px}}
 .find-hero{{margin:8px 0 18px}} .find-hero .hsearch{{border-radius:var(--r-lg);background:var(--panel)}}
 .srclist{{margin:8px 0 0;padding-left:20px}} .srclist li{{margin:4px 0;font-size:14px}}
 @media(max-width:640px){{.fbar{{position:static;gap:10px}} .fsearch{{flex:1 1 100%}}}}
 .vtag{{font-size:12px;font-weight:600;color:var(--muted);background:var(--panel-2);border-radius:999px;
   padding:2px 9px;vertical-align:middle}}
{staticmap.CSS}
 .lc{{background:var(--panel);border:1px solid var(--line);border-left:4px solid {_BRAND};border-radius:12px;
   padding:14px 16px;margin:10px 0;transition:.15s}}
 .lc:hover{{transform:translateY(-2px);box-shadow:var(--shadow-3);border-color:var(--line)}}
 .lc h3{{margin:0 0 4px;font-size:17px}} .lc p{{margin:5px 0;color:var(--ink-2);font-size:14px}}
 .lc .meta{{color:var(--muted);font-size:13px}} .lc .feat{{color:var(--warn);font-weight:600}}
 .feats{{display:flex;flex-wrap:wrap;gap:5px;margin:7px 0 2px}}
 .fchip{{background:var(--panel-2);border:1px solid var(--line);border-radius:999px;padding:2px 9px;font-size:12px;color:var(--ink-2)}}
 .lc .ver{{color:var(--info);font-weight:600}} .lc .rate{{color:var(--warn);font-weight:600}}
 .cta{{background:{_BRAND};color:var(--on-brand);padding:11px 18px;border-radius:10px;display:inline-block;margin-top:8px}}
 nav.crumbs{{font-size:13px;margin-bottom:14px;color:var(--muted)}}
{CATEGORY_CSS}
{cards.CSS}
"""


def _page(title: str, desc: str, body: str, jsonld: str = "", status: int = 200,
          canonical: str = "", image: str = "", noindex: bool = False) -> HTMLResponse:
    """Directory page in the site shell (wide content). Kept as the entry point for the ~20 handlers
    in this module and today/qa/community/deals pages."""
    from . import shell
    return shell.page(title, body, desc=desc, canonical=canonical, image=image, jsonld=jsonld,
                      noindex=noindex, status=status, css=_PAGE_CSS, head=mapview.head_tags())


def _label(v: str) -> str:
    return verticals.VERTICALS.get(v, {}).get("label", v)


# ---------------------------------------------------------------- top search / near-me
def _mixed_cards(rows: list[dict], back: str = "/find") -> str:
    """Cards for a mixed-vertical result set (each row tagged with its `vertical`)."""
    return cards.cards_grid(rows, None, show_vertical=True, back=back)


_NEARME_VERTICALS = ["restaurants", "groceries", "temples", "sweets", "salons", "professionals"]


def _near_me(lat: float, lng: float, limit: int = 24) -> list[dict]:
    """Discovery when there's no query: nearest listings across a few popular verticals, merged and
    sorted by distance. Reuses each vertical's get_indian_* geo query."""
    merged: list[dict] = []
    for v in _NEARME_VERTICALS:
        fn = getattr(verticals.VERTICALS.get(v, {}).get("queries"), f"get_indian_{v}", None)
        if not fn:
            continue
        try:
            for r in fn(lat=lat, lng=lng, radius_miles=25.0, limit=8).get("results", []):
                r.setdefault("vertical", v)
                merged.append(r)
        except Exception:
            continue
    merged.sort(key=lambda r: r.get("distance_miles") if r.get("distance_miles") is not None else 1e9)
    return merged[:limit]


def parse_where(raw: str) -> tuple[str, str]:
    """'Irving, TX' / 'Irving TX' / 'Irving' / 'Texas' -> (city, state_code). Either may be ''."""
    from ..pipeline.clean import normalize_state
    w = (raw or "").strip().strip(",")
    if not w:
        return "", ""
    if "," in w:
        c, st = w.rsplit(",", 1)
        code = normalize_state(st.strip()) or ""
        return c.strip(), (code if len(code) == 2 else "")
    parts = w.split()
    if len(parts) >= 2:
        code = normalize_state(parts[-1]) or ""
        if len(code) == 2 and code.isalpha():
            return " ".join(parts[:-1]), code
    code = normalize_state(w) or ""
    if len(code) == 2 and code.isalpha() and code.upper() == code and len(w) > 2:
        return "", code                      # a bare state name
    return w, ""


def find_page(request: Request) -> HTMLResponse:
    """Cross-vertical search results + 'near me' discovery — the fast path that skips the drill-down."""
    from . import shell
    qp = request.query_params
    q = (qp.get("q") or "").strip()
    city = (qp.get("city") or "").strip()
    state = (qp.get("state") or "").strip()
    where = (qp.get("where") or "").strip()
    if where and not city:
        city, st = parse_where(where)
        state = state or st
    try:
        lat = float(qp["lat"]) if qp.get("lat") else None
        lng = float(qp["lng"]) if qp.get("lng") else None
    except (ValueError, TypeError):
        lat = lng = None
    # Resolve a friendly place name for the "near me" header.
    if lat is not None and lng is not None and not city:
        try:
            from .. import geocode
            from ..pipeline.clean import normalize_state
            city, _st = geocode.city_state(lat, lng)
            city = city or ""
            state = state or (normalize_state(_st) or "")
        except Exception:
            pass
    if q and not where and not city and lat is None and shell.viewer().get("city"):
        city, state = shell.viewer()["city"], shell.viewer()["state"]       # default to the remembered city

    if q:
        res = verticals.search_all(q, city=city or None, state=state or None, lat=lat, lng=lng, limit=30)
        rows = res.get("results", [])
        heading = f"Results for \u201c{html.escape(q)}\u201d" + (f" in {html.escape(city)}" if city else "")
    elif lat is not None and lng is not None:
        rows = _near_me(lat, lng)
        heading = "Near you" + (f" \u00b7 {html.escape(city)}" if city else "")
    else:
        rows = []
        heading = "Search Indian America"

    where_txt = f"{city}, {state}" if city and state else (city or "")
    hero = f"<div class='find-hero'>{shell.search_form(q, where_txt)}</div>"
    back = str(request.url.path) + ("?" + str(request.url.query) if request.url.query else "")
    if q or (lat is not None):
        count = (f"<p class='rcount'><b>{len(rows)}</b> result{'s' if len(rows) != 1 else ''}</p>"
                 if rows else "<p class='muted'>No matches. Try a broader keyword, a different city, or "
                              "<a href='/browse'>browse by category</a>.</p>")
        count += mapview.render(rows, "restaurants", title=heading) if rows else ""
        body_cards = _mixed_cards(rows, back=back)
    else:
        count = ""
        body_cards = f"<h2 style='font-size:19px;margin:22px 0 4px'>Browse by category</h2>{category_grid()}"
    body = (f"<h1>{heading}</h1>{hero}{count}{body_cards}"
            f"<p style='margin-top:18px'><a class='btn btn-ghost' href='/chat'>Ask {html.escape(settings.assistant_name)} "
            "to help find it \u2192</a></p>")
    resp = _page(f"Search \u00b7 {settings.platform_name}",
                 "Search Indian restaurants, temples, groceries, doctors and more near you across the USA.",
                 body, canonical=f"{_base()}/find", noindex=True)
    if city and state and len(state) == 2:          # a typed city becomes the remembered one
        resp.set_cookie(shell.CITY_COOKIE, f"{city}|{state.upper()}", max_age=180 * 86400, path="/",
                        samesite="lax")
    return resp


_NEWS_CATS = [("", "All"), ("community", "Community"), ("immigration", "Immigration & visas"),
              ("india-usa", "India–USA"), ("diaspora", "Diaspora"), ("business", "Business")]


def news_page(request: Request) -> HTMLResponse:
    """Latest India/NRI headlines aggregated from free Google News RSS. Headlines link out to the
    source; we never republish article bodies."""
    from .. import news
    if not news.enabled():
        return _page("News", "News is unavailable.", "<h1>News</h1><p class='muted'>Not available.</p>",
                     status=404, noindex=True)
    cat = (request.query_params.get("cat") or "").strip()
    rows = news.latest(limit=60, category=cat or None)
    tabs = "".join(
        f"<a class='chip' href='/news{('?cat=' + c) if c else ''}'"
        + (" style='background:var(--brand-strong);color:var(--panel);border-color:var(--brand-strong)'" if cat == c else "")
        + f">{html.escape(lbl)}</a>" for c, lbl in _NEWS_CATS)
    items = ""
    for a in rows:
        when = a["published_at"].strftime("%b %d, %Y") if hasattr(a.get("published_at"), "strftime") else ""
        meta = " · ".join(x for x in (html.escape(a.get("source") or ""), when) if x)
        items += (f"<div class='lc'><h3><a href='{html.escape(a['url'])}' target='_blank' "
                  f"rel='noopener nofollow'>{html.escape(a['title'])}</a></h3>"
                  f"<div class='meta'>{meta}</div></div>")
    body = ("<h1>📰 Latest news for Indians in the USA</h1>"
            "<p class='muted'>Headlines relevant to Indians from India living in America — community, "
            "immigration &amp; visas, India–USA relations and more. Tap a headline to read it at the "
            "source.</p>"
            f"<div class='chips'>{tabs}</div>"
            + (items or "<p class='muted'>No headlines yet — check back shortly.</p>")
            + "<p class='muted' style='margin-top:16px;font-size:12px'>Aggregated from public news feeds "
            "(Google News). All articles belong to their respective publishers.</p>")
    return _page(f"Latest India &amp; NRI news · {settings.platform_name}",
                 "Latest news for Indians from India living in the USA — community, immigration, "
                 "India–USA relations and business.", body, canonical=f"{_base()}/news")


def articles_page(request: Request) -> HTMLResponse:
    """In-house AI-written roundups of recent India/NRI news — kept on-site, each grounded in + citing
    the real headlines it summarizes."""
    from .. import articles
    if not articles.enabled():
        return _page("Articles", "Unavailable.", "<h1>Articles</h1><p class='muted'>Not available.</p>",
                     status=404, noindex=True)
    cat = (request.query_params.get("cat") or "").strip()
    rows = articles.latest(limit=40, category=cat or None)
    tabs = "".join(
        f"<a class='chip' href='/articles{('?cat=' + c) if c else ''}'"
        + (" style='background:var(--brand-strong);color:var(--panel);border-color:var(--brand-strong)'" if cat == c else "")
        + f">{html.escape(lbl)}</a>"
        for c, lbl in [("", "All")] + list(articles.CATEGORIES.items()))
    items = ""
    for a in rows:
        when = a["created_at"].strftime("%b %d, %Y") if hasattr(a.get("created_at"), "strftime") else ""
        label = articles.CATEGORIES.get(a.get("category"), a.get("category") or "")
        items += (f"<div class='lc'><h3><a href='/article/{html.escape(a['slug'])}'>"
                  f"{html.escape(a['title'])}</a></h3>"
                  + (f"<p>{html.escape(a['dek'])}</p>" if a.get("dek") else "")
                  + f"<div class='meta'>{html.escape(label)} · {when}</div></div>")
    body = ("<h1>📰 Indian America — news roundups</h1>"
            "<p class='muted'>Short, plain-English summaries of what's making news for Indians in the "
            "USA — written by our AI from recent headlines, with sources linked on every piece.</p>"
            f"<div class='chips'>{tabs}</div>"
            + (items or "<p class='muted'>No roundups yet — check back soon. "
                        "Meanwhile, see <a href='/news'>latest headlines →</a></p>"))
    return _page(f"News roundups · {settings.platform_name}",
                 "AI-written roundups of the latest news for Indians from India living in the USA, with "
                 "sources cited.", body, canonical=f"{_base()}/articles")


def article_page(request: Request) -> HTMLResponse:
    from .. import articles
    if not articles.enabled():
        return _page("Articles", "Unavailable.", "<h1>Not available</h1>", status=404, noindex=True)
    a = articles.get(request.path_params.get("slug", ""))
    if not a:
        return _page("Not found", "Unknown article.",
                     "<h1>Not found</h1><p><a href='/articles'>All roundups →</a></p>",
                     status=404, noindex=True)
    when = a["created_at"].strftime("%B %d, %Y") if hasattr(a.get("created_at"), "strftime") else ""
    label = articles.CATEGORIES.get(a.get("category"), a.get("category") or "")
    paras = "".join(f"<p>{html.escape(p.strip())}</p>" for p in (a.get("body") or "").split("\n\n")
                    if p.strip())
    srcs = a.get("sources") or []
    src_html = ""
    if srcs:
        lis = "".join(
            f"<li><a href='{html.escape(s['url'])}' target='_blank' rel='noopener nofollow'>"
            f"{html.escape(s.get('title') or s['url'])}</a>"
            + (f" <span class='muted'>· {html.escape(s['source'])}</span>" if s.get("source") else "")
            + "</li>" for s in srcs if s.get("url"))
        src_html = f"<h3 style='margin-top:24px'>Sources</h3><ul class='srclist'>{lis}</ul>"
    crumbs = ("<nav class='crumbs'><a href='/news'>News</a> › "
              f"<a href='/articles'>Roundups</a> › {html.escape(label)}</nav>")
    disclaimer = ("<p class='muted' style='font-size:12px;margin-top:18px;border-top:1px solid var(--line);"
                  "padding-top:10px'>This is an AI-written summary of the linked headlines, for "
                  "convenience — not original reporting. Verify details at the sources before relying "
                  "on them.</p>")
    body = (crumbs + f"<h1>{html.escape(a['title'])}</h1>"
            + (f"<p class='lead'>{html.escape(a['dek'])}</p>" if a.get("dek") else "")
            + f"<p class='muted' style='font-size:13px'>{html.escape(label)} · {when} · by "
            f"{html.escape(settings.assistant_name)} (AI)</p>"
            + paras + src_html + disclaimer
            + "<p style='margin-top:16px'><a href='/articles'>← All roundups</a> · "
            "<a href='/news'>Latest headlines →</a></p>")
    desc = (a.get("dek") or a["title"])[:180]
    return _page(f"{a['title']} · {settings.platform_name}", desc, body,
                 canonical=f"{_base()}/article/{a['slug']}")


# ---------------------------------------------------------------- browse indexes
def browse_root(request: Request) -> HTMLResponse:
    tr = i18n.t(request)
    body = (f"<div class='bhero'><h1>{html.escape(tr['browse'])}</h1>"
            f"<p>{html.escape(tr['browse_intro'])}</p></div>"
            f"{category_grid()}"
            "<p style='margin-top:6px;display:flex;gap:10px;flex-wrap:wrap'>"
            "<a class='cta' href='/events'>📅 Upcoming events &amp; festivals →</a>"
            "<a class='cta' href='/movies'>🎬 Indian movies in theaters →</a>"
            "<a class='cta' href='/employers'>💼 H-1B visa sponsors →</a></p>")
    return _page(f"Browse · {settings.platform_name}",
                 "Browse Indian-American businesses, temples and events by category and city.", body,
                 canonical=f"{_base()}/browse")


def browse_vertical(request: Request) -> HTMLResponse:
    v = request.path_params["vertical"]
    if v not in verticals.VERTICALS:
        return _page("Not found", "Unknown category.", "<h1>Not found</h1>", status=404)
    if v == "events":  # events are date-based — send to the calendar
        return RedirectResponse("/events", status_code=307)
    tr = i18n.t(request)
    rows = verticals.geo_summary(v)  # states with active counts
    items = "".join(
        f"<a class='chip' href='/browse/{v}/{_slug(r['state'])}'>{html.escape(r['state'])} "
        f"<span class='muted'>({r['n']})</span></a>" for r in rows if r["state"] and r["state"] != "(unknown)")
    body = (f"<nav class='crumbs'><a href='/browse'>{html.escape(tr['browse'])}</a> › {html.escape(_label(v))}</nav>"
            f"{_cathead(v)}"
            f"<p class='muted'>{html.escape(tr['pick_state'])}</p>"
            f"<div class='chips'>{items}</div>")
    return _page(f"Indian {_label(v)} in the USA · {settings.platform_name}",
                 f"Browse Indian {_label(v)} across the USA by state and city.", body,
                 canonical=f"{_base()}/browse/{v}")


def browse_state(request: Request) -> HTMLResponse:
    v, state = request.path_params["vertical"], _unslug(request.path_params["state"])
    if v not in verticals.VERTICALS:
        return _page("Not found", "Unknown category.", "<h1>Not found</h1>", status=404)
    tr = i18n.t(request)
    rows = verticals.geo_summary(v, state)  # cities in this state
    items = "".join(
        f"<a class='chip' href='/browse/{v}/{_slug(state)}/{_slug(r['city'])}'>{html.escape(r['city'])} "
        f"<span class='muted'>({r['n']})</span></a>" for r in rows if r["city"] and r["city"] != "(unknown)")
    label = _label(v)
    body = (f"<nav class='crumbs'><a href='/browse'>{html.escape(tr['browse'])}</a> › "
            f"<a href='/browse/{v}'>{html.escape(label)}</a> › {html.escape(state.upper())}</nav>"
            f"{_cathead(v)}"
            f"<h1>Indian {html.escape(label)} in {html.escape(state.upper())}</h1>"
            f"<p class='muted'>{html.escape(tr['pick_city'])}</p>"
            f"<div class='chips'>{items or ('<span class=muted>' + html.escape(tr['no_listings']) + '</span>')}</div>")
    return _page(f"Indian {label} in {state.upper()} · {settings.platform_name}",
                 f"Browse Indian {label} in {state.upper()} by city.", body,
                 canonical=f"{_base()}/browse/{v}/{_slug(state)}")


_RATING_EXPR = "GREATEST(COALESCE(community_rating,0), COALESCE(rating,0))"
_SORTS = {
    "best": f"{_FEATURED} DESC, {_RATING_EXPR} DESC, confidence_score DESC",
    "rating": f"{_RATING_EXPR} DESC, (COALESCE(community_rating_count,0)+COALESCE(rating_count,0)) DESC",
    "name": "name ASC",
    "new": "id DESC",
}


def _listings(v: str, state: str, city: str, *, region=None, lang=None, diet=None, min_rating=None,
              q=None, open_now=False, sort: str = "best", limit: int = 200) -> list[dict]:
    table = verticals._table(v)
    where = ["deleted_at IS NULL", "is_active", "LOWER(state) = LOWER(%s)", "LOWER(city) = LOWER(%s)"]
    params: list = [state, city]
    if region:
        where.append("LOWER(region_tag) = LOWER(%s)"); params.append(region)
    if lang:
        where.append("%s = ANY(languages)"); params.append(lang)
    if diet and verticals.VERTICALS[v].get("has_dietary"):
        where.append("%s = ANY(dietary_tags)"); params.append(diet)
    if min_rating:
        where.append(f"{_RATING_EXPR} >= %s"); params.append(min_rating)
    if q:
        # match on name OR any tag, so "biryani"/"catering" work as keyword search, not just names
        where.append("(name ILIKE %s OR EXISTS (SELECT 1 FROM unnest(tags) tt WHERE tt ILIKE %s))")
        params += [f"%{q}%", f"%{q}%"]
    order = _SORTS.get(sort, _SORTS["best"])
    # Vertical-specific facet columns (cuisine_type, religion, ...) if this table has them -- needed
    # for the data-derived meta-description clause (seo.top_facets); the base column list is generic
    # across every vertical, so these aren't in it otherwise.
    facet_cols = seo.facet_select_cols(verticals._table_columns(table))
    facet_sel = ("," + ",".join(facet_cols)) if facet_cols else ""
    # Over-fetch a little when filtering to "open now", since that's applied after hours annotation.
    fetch = limit * 3 if open_now else limit
    rows = db.query(
        f"SELECT id, name, address_full, city, state, lat, lng, phone, website, description, tags, "
        f"languages, is_claimed, rating, rating_count, community_rating, community_rating_count, "
        f"photo_url, hours_json{facet_sel}, {_FEATURED} AS is_featured "
        f"FROM {table} WHERE {' AND '.join(where)} "
        f"ORDER BY {order} LIMIT %s", params + [fetch])
    hours.annotate(rows)                                    # adds an `open_now` flag from hours_json
    if open_now:
        rows = [r for r in rows if r.get("open_now")]
    return rows[:limit]


def _facets(v: str, state: str, city: str) -> dict[str, list]:
    """Distinct region / language / dietary values present for this (vertical, city) — so the filter
    bar only offers options that actually have matches."""
    table = verticals._table(v)
    base = (f"FROM {table} WHERE deleted_at IS NULL AND is_active "
            f"AND LOWER(state)=LOWER(%s) AND LOWER(city)=LOWER(%s)")

    def _q(sql: str) -> list:
        try:
            return [r["x"] for r in db.query(sql, (state, city)) if r["x"]]
        except Exception:
            return []
    out = {
        "region": _q(f"SELECT DISTINCT region_tag AS x {base} AND region_tag IS NOT NULL ORDER BY 1"),
        "lang": _q(f"SELECT DISTINCT unnest(languages) AS x {base} ORDER BY 1"),
        "diet": (_q(f"SELECT DISTINCT unnest(dietary_tags) AS x {base} ORDER BY 1")
                 if verticals.VERTICALS[v].get("has_dietary") else []),
    }
    return out


def _filter_qs(current: dict, **changes) -> str:
    """Build a ?query-string from the active filters with some keys changed/cleared (None = clear)."""
    params = {k: v for k, v in {**current, **changes}.items() if v}
    return ("?" + "&".join(f"{k}={quote(str(v))}" for k, v in params.items())) if params else ""


_FILTER_KEYS = ("region", "lang", "diet", "q", "open", "minr", "sort")


def _filter_bar(path: str, facets: dict, current: dict) -> str:
    """A search box + quick toggles (Open now, 4★+) + facet chips (region/language/dietary) + a sort
    dropdown. Each control preserves the other active filters; clicking an active chip clears it."""
    on = "background:var(--brand-strong);color:var(--panel);border-color:var(--brand-strong)"

    def group(key: str, label: str, values: list) -> str:
        if not values:
            return ""
        chips = ""
        for val in values:
            active = (current.get(key) or "").lower() == val.lower()
            href = path + _filter_qs(current, **{key: None if active else val})
            chips += (f"<a class='chip' href='{html.escape(href)}'"
                      + (f" style='{on}'" if active else "") + f">{html.escape(val)}</a>")
        return f"<div class='fgrp'><span class='flabel'>{label}</span>{chips}</div>"

    # --- keyword search box (preserves other filters via hidden inputs) ---
    q_hidden = "".join(f"<input type='hidden' name='{k}' value='{html.escape(str(v))}'>"
                       for k, v in current.items() if v and k != "q")
    search = (f"<form method='get' class='fsearch'>{q_hidden}"
              f"<input type='search' name='q' value='{html.escape(current.get('q') or '')}' "
              f"placeholder='Search name or keyword…' aria-label='Search listings'>"
              f"<button type='submit' aria-label='Search'>🔎</button></form>")

    # --- quick toggles: Open now, 4★+ ---
    open_active = bool(current.get("open"))
    open_href = path + _filter_qs(current, open=None if open_active else "1")
    rate_active = str(current.get("minr") or "") == "4"
    rate_href = path + _filter_qs(current, minr=None if rate_active else "4")
    quick = ("<div class='fgrp'>"
             f"<a class='chip' href='{html.escape(open_href)}'"
             + (f" style='{on}'" if open_active else "") + ">🕒 Open now</a>"
             f"<a class='chip' href='{html.escape(rate_href)}'"
             + (f" style='{on}'" if rate_active else "") + ">★ 4+ rated</a></div>")

    facet_bar = (group("region", "Cuisine/Region", facets["region"])
                 + group("diet", "Dietary", facets["diet"])
                 + group("lang", "Language", facets["lang"]))

    hidden = "".join(f"<input type='hidden' name='{k}' value='{html.escape(str(v))}'>"
                     for k, v in current.items() if v and k != "sort")
    opts = "".join(
        f"<option value='{k}'" + (" selected" if current.get("sort", "best") == k else "") + f">{lbl}</option>"
        for k, lbl in (("best", "Top picks"), ("rating", "Highest rated"), ("name", "A–Z"), ("new", "Newest")))
    sort = (f"<form method='get' class='fsort'>{hidden}"
            f"<label class='flabel'>Sort</label>"
            f"<select name='sort' onchange='this.form.submit()'>{opts}</select></form>")
    has_active = any(current.get(k) for k in ("region", "lang", "diet", "q", "open") ) or rate_active
    clear = (f" <a class='chip' href='{html.escape(path)}'>✕ Clear all</a>" if has_active else "")
    return (f"<div class='fbar'>{search}{quick}{facet_bar}"
            f"<div class='fgrp'>{sort}{clear}</div></div>")


def _listing_cards(v: str, rows: list[dict], tr: dict, *, numbered: bool = True,
                   back: str = "") -> tuple[str, list]:
    """Listing cards + schema.org ItemList items for a set of rows. Shared by the browse-city and
    best-of pages so they stay visually + structurally identical (only the ordering differs)."""
    html_out = cards.cards_grid(rows, v, tr=tr, numbered=numbered, back=back)
    ld_items = []
    for i, r in enumerate(rows, 1):
        biz = {"@type": seo.schema_type(v), "name": r["name"],
               "address": {"@type": "PostalAddress", "addressLocality": r.get("city"),
                           "addressRegion": r.get("state"), "streetAddress": r.get("address_full")}}
        if r.get("photo_url"):
            biz["image"] = r["photo_url"]
        if r.get("phone"):
            biz["telephone"] = r["phone"]
        if r.get("lat") and r.get("lng"):
            biz["geo"] = {"@type": "GeoCoordinates", "latitude": r["lat"], "longitude": r["lng"]}
        if r.get("community_rating"):       # prefer first-party community rating when present
            biz["aggregateRating"] = {"@type": "AggregateRating",
                                      "ratingValue": round(r["community_rating"], 1),
                                      "reviewCount": r.get("community_rating_count") or 1}
        elif r.get("rating"):
            ar = {"@type": "AggregateRating", "ratingValue": r["rating"]}
            if r.get("rating_count"):
                ar["reviewCount"] = r["rating_count"]
            biz["aggregateRating"] = ar
        biz["url"] = f"{_base()}/listing/{v}/{r['id']}"
        ld_items.append({"@type": "ListItem", "position": i, "item": biz})
    return html_out, ld_items


def browse_city(request: Request) -> HTMLResponse:
    v = request.path_params["vertical"]
    state = _unslug(request.path_params["state"])
    city = _unslug(request.path_params["city"])
    if v not in verticals.VERTICALS:
        return _page("Not found", "Unknown category.", "<h1>Not found</h1>", status=404)
    tr = i18n.t(request)
    qp = request.query_params
    current = {"region": qp.get("region") or None, "lang": qp.get("lang") or None,
               "diet": qp.get("diet") or None, "q": (qp.get("q") or "").strip() or None,
               "open": "1" if qp.get("open") else None,
               "minr": "4" if str(qp.get("minr") or "") == "4" else None,
               "sort": qp.get("sort") if qp.get("sort") in _SORTS else "best"}
    filtered = any(current.get(k) for k in ("region", "lang", "diet", "q", "open", "minr"))
    rows = _listings(v, state, city, region=current["region"], lang=current["lang"],
                     diet=current["diet"], q=current["q"], open_now=bool(current["open"]),
                     min_rating=4 if current["minr"] else None, sort=current["sort"])
    label = _label(v)
    loc = f"{city.title()}, {state.upper()}"
    h1 = f"Indian {label} in {loc}"
    canon = f"{_base()}/browse/{v}/{_slug(state)}/{_slug(city)}"
    path = f"/browse/{v}/{_slug(state)}/{_slug(city)}"
    crumbs = (f"<nav class='crumbs'><a href='/browse'>{html.escape(tr['browse'])}</a> › "
              f"<a href='/browse/{v}'>{html.escape(label)}</a> › "
              f"<a href='/browse/{v}/{_slug(state)}'>{html.escape(state.upper())}</a> › "
              f"{html.escape(city.title())}</nav>")
    fbar = _filter_bar(path, _facets(v, state, city), current)

    if not rows:
        if filtered:                                  # filters just didn't match -> keep the bar
            body = (crumbs + _cathead(v) + f"<h1>{html.escape(h1)}</h1>" + fbar
                    + f"<p class='muted'>No matches for these filters. "
                    f"<a href='{html.escape(path)}'>Clear filters</a> or "
                    f"<a href='/chat'>{html.escape(tr['ask_picks'])}</a>.</p>")
            return _page(f"{h1} · {settings.platform_name}", f"Indian {label} in {loc}.", body, canonical=canon)
        body = (f"<h1>{html.escape(h1)}</h1><p class='muted'>{html.escape(tr['no_listings'])} "
                f"<a href='/add-business'>{html.escape(tr['add_business'])}</a> · "
                f"<a href='/chat'>{html.escape(tr['ask_picks'])}</a></p>")
        # Genuinely thin (no listings at all, no filters applied) -- keep it reachable/linkable (the
        # CTA to add a business matters) but tell Google not to index a near-duplicate "no results" page.
        return _page(f"{h1} · {settings.platform_name}", f"Indian {label} in {loc}.", body,
                    canonical=canon, noindex=True)

    cards_html, ld_items = _listing_cards(v, rows, tr, back=path)
    jsonld = json.dumps({"@context": "https://schema.org", "@type": "ItemList",
                         "name": h1, "numberOfItems": len(rows), "itemListElement": ld_items})
    best_link = (f" · <a href='/best/{v}/{_slug(state)}/{_slug(city)}'>🏆 Best-rated</a>"
                 if len(rows) >= 3 and not filtered else "")
    # A human summary of what's applied, so the count is self-explanatory ("12 results matching 'dosa'…")
    bits = []
    if current.get("q"):
        bits.append(f"matching “{html.escape(current['q'])}”")
    if current.get("open"):
        bits.append("open now")
    if current.get("minr"):
        bits.append("rated 4★+")
    for k in ("region", "diet", "lang"):
        if current.get(k):
            bits.append(html.escape(current[k]))
    summary = (" · " + ", ".join(bits)) if bits else ""
    count_line = (f"<p class='rcount'><b>{len(rows)}</b> result{'s' if len(rows) != 1 else ''}{summary}"
                  f" · <a href='/chat'>{html.escape(tr['ask_picks'])}</a>{best_link}</p>")
    map_html = mapview.render(rows, v, title=h1)
    body = (crumbs + _cathead(v) + f"<h1>{html.escape(h1)}</h1>"
            f"{fbar}{count_line}{_deals_strip(city, state)}{map_html}{cards_html}"
            f"<p><a class='cta' href='/chat'>{html.escape(tr['ask_picks'])} →</a></p>")
    # A real listing photo is the most clickable share image; fall back to a tailored city card
    # (better than the generic home default) when no listing has one.
    og_img = (next((x.get("photo_url") for x in rows if x.get("photo_url")), None)
              or f"{_base()}/og.png?kind=city&label={quote(label)}"
                 f"&city={quote(city.title())}&state={quote(state.upper())}")
    facets = seo.top_facets(rows)
    facet_clause = f" Including {', '.join(facets)}." if facets else ""
    return _page(f"{h1} · {settings.platform_name} ({len(rows)})",
                 f"Directory of {len(rows)} Indian {label} in {loc} — addresses, phone, websites."
                 f"{facet_clause}",
                 body, jsonld=jsonld, canonical=canon, image=og_img)


def _best_listings(v: str, state: str, city: str, limit: int = 15) -> list[dict]:
    """Top listings for a (vertical, city), ranked: featured, then best rating (community or web),
    then review volume, then confidence."""
    table = verticals._table(v)
    return db.query(
        f"SELECT id, name, address_full, city, state, lat, lng, phone, website, description, tags, "
        f"languages, is_claimed, rating, rating_count, community_rating, community_rating_count, "
        f"photo_url, {_FEATURED} AS is_featured "
        f"FROM {table} WHERE deleted_at IS NULL AND is_active "
        f"AND LOWER(state) = LOWER(%s) AND LOWER(city) = LOWER(%s) "
        f"ORDER BY {_FEATURED} DESC, "
        f"GREATEST(COALESCE(community_rating, 0), COALESCE(rating, 0)) DESC, "
        f"(COALESCE(community_rating_count, 0) + COALESCE(rating_count, 0)) DESC, "
        f"confidence_score DESC LIMIT %s", (state, city, limit))


def best_city(request: Request) -> HTMLResponse:
    """'Best Indian <category> in <City>' — a curated, share-friendly Top-N ranked by ratings.
    The page humans drop in WhatsApp groups and that captures 'best ... in ...' long-tail search."""
    import datetime
    v = request.path_params["vertical"]
    state = _unslug(request.path_params["state"])
    city = _unslug(request.path_params["city"])
    if v not in verticals.VERTICALS or v == "events":
        return _page("Not found", "Unknown category.", "<h1>Not found</h1>", status=404)
    tr = i18n.t(request)
    rows = _best_listings(v, state, city)
    if len(rows) < 3:    # too thin to be a credible 'best' list -> the full browse page instead
        return RedirectResponse(f"/browse/{v}/{_slug(state)}/{_slug(city)}", status_code=307)

    label = _label(v)
    loc = f"{city.title()}, {state.upper()}"
    year = datetime.date.today().year
    h1 = f"Best Indian {label} in {loc} ({year})"
    canon = f"{_base()}/best/{v}/{_slug(state)}/{_slug(city)}"
    cards, ld_items = _listing_cards(v, rows, tr)
    crumbs_ld = seo.breadcrumb_jsonld([
        ("Browse", f"{_base()}/browse"), (label, f"{_base()}/browse/{v}"),
        (state.upper(), f"{_base()}/browse/{v}/{_slug(state)}"), (f"Best in {city.title()}", canon)])
    jsonld = json.dumps({"@context": "https://schema.org", "@type": "ItemList",
                         "name": h1, "numberOfItems": len(rows), "itemListElement": ld_items})
    body = (crumbs_ld
            + f"<nav class='crumbs'><a href='/browse'>{html.escape(tr['browse'])}</a> › "
            f"<a href='/browse/{v}'>{html.escape(label)}</a> › "
            f"<a href='/browse/{v}/{_slug(state)}'>{html.escape(state.upper())}</a> › "
            f"Best in {html.escape(city.title())}</nav>"
            f"{_cathead(v)}"
            f"<h1>{html.escape(h1)}</h1>"
            f"<p style='margin:6px 0 10px'>{share_html(canon, h1)}</p>"
            f"<p class='muted'>Top {len(rows)} Indian {html.escape(label.lower())} in {html.escape(loc)}, "
            f"ranked by community &amp; web ratings. "
            f"<a href='/browse/{v}/{_slug(state)}/{_slug(city)}'>See all</a> · "
            f"<a href='/chat'>{html.escape(tr['ask_picks'])}</a></p>"
            f"{cards}<p><a class='cta' href='/chat'>{html.escape(tr['ask_picks'])} →</a></p>")
    # Top listing photo makes the most clickable share image; else a tailored city card.
    og_img = (next((x.get("photo_url") for x in rows if x.get("photo_url")), None)
              or f"{_base()}/og.png?kind=city&label={quote(label)}"
                 f"&city={quote(city.title())}&state={quote(state.upper())}")
    return _page(f"{h1} · {settings.platform_name}",
                 f"The best Indian {label.lower()} in {loc} ({year}) — top-rated picks with ratings, "
                 f"addresses, phone and websites, ranked by community and web reviews.",
                 body, jsonld=jsonld, canonical=canon, image=og_img)


_MOVIES_CSS = """<style>
.movies{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:16px;margin-top:16px}
.movie{background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden;display:flex;flex-direction:column}
.movie img,.movie .noposter{width:100%;aspect-ratio:2/3;object-fit:cover;background:var(--panel-2);display:grid;place-items:center;font-size:44px}
.mbody{padding:11px 12px;display:flex;flex-direction:column;gap:6px;flex:1}
.mbody h3{margin:0;font-size:15px;line-height:1.25}
.mbody .mmeta{color:var(--muted);font-size:12.5px}
.mbody p{margin:0;font-size:12.5px;color:var(--ink-2);flex:1}
.mbody .mcta{margin-top:6px;background:var(--brand-strong);color:var(--panel);text-align:center;padding:8px;border-radius:9px;font-size:13px;font-weight:600}
.mbody .mcta:hover{background:var(--brand-strong-d)}
</style>"""


def movies_page(request: Request) -> HTMLResponse:
    """Indian-language movies currently in US theaters (TMDB). Links out to buy tickets."""
    from .. import movies
    lang = request.query_params.get("lang") or None
    rows = movies.list_in_theaters(language=lang)
    on = "background:var(--brand-strong);color:var(--panel);border-color:var(--brand-strong)"
    chips = (f"<a class='chip' href='/movies'" + ("" if lang else f" style='{on}'") + ">All</a>")
    for L in movies.languages_in_theaters():
        active = bool(lang) and lang.lower() == L.lower()
        chips += (f"<a class='chip' href='/movies?lang={quote(L)}'"
                  + (f" style='{on}'" if active else "") + f">{html.escape(L)}</a>")
    cards = ""
    for m in rows:
        poster = (f"<img src='{html.escape(m['poster_url'])}' alt='{html.escape(m['title'])}' "
                  f"loading='lazy' onerror=\"this.outerHTML='<div class=noposter>🎬</div>'\">"
                  if m.get("poster_url") else "<div class='noposter'>🎬</div>")
        yr = str(m["release_date"])[:4] if m.get("release_date") else None
        meta = " · ".join(x for x in (m.get("language"), yr, ", ".join(m.get("genres") or [])) if x)
        cards += (f"<div class='movie'>{poster}<div class='mbody'>"
                  f"<h3>{html.escape(m['title'])}</h3>"
                  f"<div class='mmeta'>{html.escape(meta)}</div>"
                  + (f"<p>{html.escape((m.get('overview') or '')[:150])}</p>" if m.get("overview") else "")
                  + f"<a class='mcta' href='{html.escape(m['ticket_url'])}' target='_blank' "
                  f"rel='nofollow noopener'>🎟 Find showtimes</a></div></div>")
    h1 = "Indian movies in US theaters"
    if not rows:
        body = (f"<h1>{h1}</h1><p class='muted'>No Indian movies listed right now — check back soon. "
                f"<a href='/chat'>Ask {html.escape(settings.assistant_name)}</a> what's on.</p>")
    else:
        body = (_MOVIES_CSS + f"<div class='bhero'><h1>{h1}</h1>"
                f"<p>{len(rows)} now playing · pick a language, then find showtimes near you.</p></div>"
                f"<div class='chips'>{chips}</div><div class='movies'>{cards}</div>"
                "<p class='muted' style='margin-top:22px;font-size:12px'>Movie data from "
                "<a href='https://www.themoviedb.org' rel='nofollow'>TMDB</a> — this product uses the "
                "TMDB API but is not endorsed or certified by TMDB.</p>")
    return _page(f"{h1} · {settings.platform_name}",
                 "Latest Hindi, Telugu, Tamil, Malayalam and other Indian movies now playing in US "
                 "theaters — find showtimes and buy tickets near you.", body,
                 canonical=f"{_base()}/movies", image=f"{_base()}/og.png?kind=movies")


_DEALS_CSS = """<style>
.deals{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:16px;margin-top:16px}
.deal{background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden;display:flex;flex-direction:column;color:inherit;text-decoration:none}
.deal:hover{border-color:var(--brand-strong)}
.deal img{width:100%;aspect-ratio:16/10;object-fit:cover;background:var(--panel-2)}
.dbody{padding:11px 12px;display:flex;flex-direction:column;gap:6px;flex:1}
.dbody h3{margin:0;font-size:15px;line-height:1.25}
.dbody .dmeta{color:var(--muted);font-size:12.5px}
.dbody p{margin:0;font-size:12.5px;color:var(--ink-2);flex:1}
.dpills{display:flex;flex-wrap:wrap;gap:6px}
.dpill{font-size:12px;padding:2px 8px;border-radius:999px;background:var(--panel-2);border:1px solid var(--line)}
.dpill.free{border-color:var(--brand-strong);font-weight:600}
.dcta{margin-top:6px;background:var(--brand-strong);color:var(--panel);text-align:center;padding:8px;border-radius:9px;font-size:13px;font-weight:600}
.deal:hover .dcta{background:var(--brand-strong-d)}
.dstrip{border:1px solid var(--line);border-radius:12px;padding:10px 14px;margin:12px 0;background:var(--panel)}
.dstrip a{display:block;margin:4px 0}
</style>"""


def _deal_card(o: dict) -> str:
    """One deal. DealsBanana coupons ALWAYS link out to their DealsBanana claim page (claiming + the QR
    live there); owner offers link to the owner's listing page here."""
    from .. import deals
    esc = html.escape
    partner = o.get("partner")
    img = (f"<img src='{esc(o['image_url'])}' alt='' loading='lazy' onerror='this.remove()'>"
           if o.get("image_url") else "")
    pills = []
    if partner:
        pills.append(f"<span class='dpill{' free' if deals.price_label(o) == 'Free' else ''}'>"
                     f"{esc(deals.price_label(o))}</span>")
        if o.get("original_value_usd"):
            pills.append(f"<span class='dpill'>${o['original_value_usd']:g} value</span>")
        if o.get("remaining"):
            pills.append(f"<span class='dpill'>{int(o['remaining'])} left</span>")
        if o.get("expires_at"):
            pills.append(f"<span class='dpill'>{esc(deals.ends_label(o))}</span>")
    place = ", ".join(x for x in ((o.get("city") or "").title(), (o.get("state") or "").upper()) if x)
    meta = " · ".join(esc(x) for x in (o.get("name"), place) if x)
    body = f"<p>{esc((o.get('body') or '')[:160])}</p>" if o.get("body") else "<p></p>"
    cta = "Claim on DealsBanana →" if partner else "View offer →"
    ext = " target='_blank' rel='noopener'" if partner else ""
    return (f"<a class='deal' href='{esc(o['url'])}'{ext}>{img}<div class='dbody'>"
            f"<h3>{esc(o.get('title') or 'Deal')}</h3><div class='dmeta'>{meta}</div>"
            f"<div class='dpills'>{''.join(pills)}</div>{body}<span class='dcta'>{cta}</span></div></a>")


def _deals_strip(city: str, state: str) -> str:
    """'🎟 Deals in Irving' on city pages — only when there are live deals there."""
    try:
        from .. import owner_content
        rows = owner_content.live_offers(city=city, state=state, limit=4)
    except Exception:
        return ""
    if not rows:
        return ""
    links = "".join(
        f"<a href='{html.escape(o['url'])}'"
        + (" target='_blank' rel='noopener'" if o.get("partner") else "")
        + f">🎟 <b>{html.escape(o.get('title') or 'Deal')}</b>"
        + (f" <span class='muted'>· {html.escape(o['name'])}</span>" if o.get("name") else "") + "</a>"
        for o in rows)
    return (_DEALS_CSS + f"<div class='dstrip'><b>Deals in {html.escape(city.title())}</b>{links}"
            f"<a href='/deals?city={quote(city)}'>All deals →</a></div>")


def deals_page(request: Request) -> HTMLResponse:
    """Live deals: owner offers + DealsBanana coupons (claimed on dealsbanana.com)."""
    from .. import deals, owner_content
    city = (request.query_params.get("city") or "").strip() or None
    rows = owner_content.live_offers(city=city, limit=60)
    on = "background:var(--brand-strong);color:var(--panel);border-color:var(--brand-strong)"
    chips = f"<a class='chip' href='/deals'" + ("" if city else f" style='{on}'") + ">All</a>"
    for c in deals.cities()[:16]:
        active = bool(city) and city.lower() == (c["city"] or "").lower()
        chips += (f"<a class='chip' href='/deals?city={quote(c['city'])}'"
                  + (f" style='{on}'" if active else "")
                  + f">{html.escape(c['city'])}, {html.escape(c['state'] or '')} ({c['n']})</a>")
    h1 = f"Deals in {city.title()}" if city else "Deals at Indian restaurants &amp; shops"
    credit = ("<p class='muted' style='margin-top:22px;font-size:12.5px'>Coupons from "
              f"<a href='{deals.SOURCE_URL}' target='_blank' rel='noopener'>DealsBanana</a> — claim them "
              "there, then show the QR at the restaurant.</p>")
    if not rows:
        body = (f"<h1>{h1}</h1><p class='muted'>No live deals right now — check back soon, or "
                f"<a href='/chat'>ask {html.escape(settings.assistant_name)}</a>.</p>"
                + (f"<div class='chips'>{chips}</div>" if city else ""))
        return _page(f"Deals · {settings.platform_name}", "Live deals at Indian food businesses.",
                     body, canonical=f"{_base()}/deals", noindex=True)
    ld = json.dumps({"@context": "https://schema.org", "@type": "ItemList", "name": "Live deals",
                     "numberOfItems": len(rows), "itemListElement": [
                         {"@type": "ListItem", "position": i + 1, "item": {
                             "@type": "Offer", "name": o.get("title"), "url": o.get("url"),
                             **({"price": o["price_usd"] or 0, "priceCurrency": "USD"}
                                if o.get("partner") else {}),
                             **({"validThrough": o["expires_at"]} if o.get("expires_at") else {}),
                             **({"offeredBy": {"@type": "LocalBusiness", "name": o["name"]}}
                                if o.get("name") else {})}}
                         for i, o in enumerate(rows)]})
    body = (_DEALS_CSS + f"<div class='bhero'><h1>{h1}</h1>"
            f"<p>{len(rows)} live · free food, BOGO and discounts at Indian restaurants, sweet shops "
            "and cafés.</p></div>"
            f"<div class='chips'>{chips}</div><div class='deals'>{''.join(_deal_card(o) for o in rows)}</div>"
            + credit)
    return _page(f"{'Deals in ' + city.title() if city else 'Deals'} · {settings.platform_name}",
                 "Live coupons and offers at Indian restaurants, sweet shops and cafés across the USA — "
                 "free biryani, BOGO, percent-off and more.", body, jsonld=ld,
                 canonical=f"{_base()}/deals" + (f"?city={quote(city)}" if city else ""))


def employers_page(request: Request) -> HTMLResponse:
    """Searchable H-1B sponsors directory (from DOL disclosure data)."""
    from .. import h1b
    q = (request.query_params.get("q") or "").strip() or None
    state = (request.query_params.get("state") or "").strip() or None
    rows = h1b.search_sponsors(q=q, state=state, limit=60)
    form = (f"<form method='get' style='display:flex;gap:8px;flex-wrap:wrap;margin:14px 0'>"
            f"<input name='q' value='{html.escape(q or '')}' placeholder='Employer (e.g. Infosys)' "
            f"style='flex:1 1 220px;padding:9px 12px;border:1px solid var(--line);border-radius:9px'>"
            f"<input name='state' value='{html.escape(state or '')}' placeholder='State (e.g. TX)' "
            f"maxlength='2' style='width:90px;padding:9px 12px;border:1px solid var(--line);border-radius:9px'>"
            f"<button class='cta' type='submit'>Search</button></form>")
    if rows:
        items = ""
        for r in rows:
            wage = f"~${r['median_wage']:,}/yr median" if r.get("median_wage") else ""
            titles = ", ".join((r.get("top_titles") or [])[:3])
            locs = ", ".join((r.get("top_states") or [])[:5])
            items += (f"<div class='lc'><h3>{html.escape(r.get('display_name') or r['employer'])}</h3>"
                      f"<div class='meta'>{html.escape(h1b.summary(r))}</div>"
                      + (f"<div class='meta'>📈 {html.escape(h1b.trend(r))}</div>" if h1b.trend(r) else "")
                      + (f"<div class='meta'>Roles: {html.escape(titles)}</div>" if titles else "")
                      + (f"<div class='meta'>📍 {html.escape(locs)}</div>" if locs else "") + "</div>")
        body = (f"<div class='bhero'><h1>H-1B visa sponsors</h1><p>US employers that sponsor H-1B "
                f"visas (the visa most Indians from India use to work here), ranked by approved "
                f"petitions. {len(rows)} shown.</p></div>{form}{items}"
                "<p class='muted' style='margin-top:18px;font-size:12px'>Aggregated public figures from the "
                "USCIS H-1B Employer Data Hub (approved petitions; locations are the employer's petition "
                "address) and, where loaded, U.S. Department of Labor LCA disclosure data (certified "
                "applications, wages, roles).</p>")
    else:
        empty = ("No sponsors loaded yet — run the H-1B import." if not (q or state)
                 else "No sponsors match that search.")
        body = f"<h1>H-1B visa sponsors</h1>{form}<p class='muted'>{empty}</p>"
    return _page(f"H-1B visa sponsors · {settings.platform_name}",
                 "Search US employers that sponsor H-1B visas — certified application counts, median "
                 "wages, top roles and locations, from U.S. Department of Labor data.",
                 body, canonical=f"{_base()}/employers")


def festivals_page(request: Request) -> HTMLResponse:
    """Countdown to upcoming Indian festivals, with a shareable greeting card per festival."""
    from .. import festivals
    up = festivals.upcoming(12)
    nf = up[0] if up else None
    rows = ""
    for e in up:
        d = e["days_until"]
        when = "Today 🎉" if d == 0 else ("Tomorrow" if d == 1 else f"in {d} days")
        dt = e["date"]
        date_str = f"{dt.strftime('%A, %B')} {dt.day}, {dt.year}"
        rows += (f"<div class='lc'><h3>{html.escape(e['emoji'])} {html.escape(e['name'])} "
                 f"<span class='muted' style='font-weight:400'>· {when}</span></h3>"
                 f"<div class='meta'>{html.escape(date_str)}</div>"
                 f"<p><a href='/og.png?kind=festival&name={quote(e['name'])}' target='_blank' "
                 f"rel='noopener'>🖼 Share a greeting card</a></p></div>")
    lead = ""
    if nf:
        nd = nf["days_until"]
        when_lead = "today!" if nd == 0 else ("tomorrow" if nd == 1 else f"in {nd} days")
        lead = (f"<p class='lead'>{html.escape(nf['emoji'])} <b>{html.escape(nf['name'])}</b> is "
                f"{when_lead} — {html.escape(nf['greeting'])}</p>")
    body = (f"<h1>Upcoming Indian festivals</h1>{lead}"
            f"<p class='muted'>Dates are approximate for lunar festivals — confirm with your local "
            f"temple, gurdwara, mosque or a panchang. Ask {html.escape(settings.assistant_name)} "
            f"\"when is Diwali?\" any time.</p>{rows or '<p>Calendar coming soon.</p>'}")
    return _page(f"Upcoming Indian festivals · {settings.platform_name}",
                 "When Diwali, Holi, Navratri, Pongal, Eid and more fall this year — a countdown for the "
                 "Indian community in the USA, with shareable greeting cards.",
                 body, canonical=f"{_base()}/festivals", image=f"{_base()}/og.png?kind=festival")


def _local(value, state):
    from ..posters import local
    return local(value, state)


def _when(dt) -> str:
    if not hasattr(dt, "strftime"):
        return str(dt)[:16]
    return dt.strftime("%a, %b %d, %Y · %I:%M %p")


EV_CSS = """<style>
.evhead{display:flex;justify-content:space-between;gap:16px;align-items:flex-end;flex-wrap:wrap;margin:6px 0 12px}
.evhead h1{margin:0 0 6px;font-size:clamp(26px,3.4vw,34px);letter-spacing:-.02em}
.evhead p{margin:0}
.evchips{display:flex;gap:8px;flex-wrap:wrap;margin:4px 0 10px}
.evchip{border:1px solid var(--line-2);background:var(--panel);border-radius:999px;padding:7px 14px;font-weight:700;font-size:14px;
  color:var(--ink-2);text-decoration:none}
.evchip:hover{border-color:var(--brand);color:var(--brand-strong);text-decoration:none}
.evchip.on{background:var(--brand-fill);border-color:var(--brand-fill);color:var(--on-brand)}
.evday{font-size:17px;margin:22px 0 8px;color:var(--ink-2);letter-spacing:.01em}
.evlist{display:grid;gap:10px}
.evcard{display:grid;grid-template-columns:58px 88px minmax(0,1fr);gap:14px;align-items:center;background:var(--panel);
  border:1px solid var(--line);border-radius:var(--r-lg);padding:10px 12px;color:var(--ink);text-decoration:none;
  box-shadow:var(--shadow-1);transition:box-shadow .15s}
a.evcard:hover{box-shadow:var(--shadow-3);text-decoration:none}
.ev-date{display:flex;flex-direction:column;align-items:center;justify-content:center;width:58px;height:58px;border-radius:14px;
  background:color-mix(in srgb,var(--cat-events) 12%,var(--panel));color:var(--cat-events);line-height:1}
.ev-date b{font-size:22px} .ev-date span{font-size:11px;font-weight:800;text-transform:uppercase;margin-top:2px}
.ev-img{width:88px;height:66px;border-radius:10px;overflow:hidden;background:var(--panel-2)}
.ev-img img{width:100%;height:100%;object-fit:cover;display:block}
.ev-body{display:flex;flex-direction:column;gap:3px;min-width:0}
.ev-body>b{font-size:16px;line-height:1.3}
.ev-meta{color:var(--muted);font-size:13.5px} .ev-desc{color:var(--ink-2);font-size:13.5px}
.ev-cat,.ev-poster{align-self:flex-start;font-size:11.5px;font-weight:800;color:var(--cat-events);
  background:color-mix(in srgb,var(--cat-events) 10%,var(--panel));border-radius:999px;padding:2px 9px;margin-right:4px}
.ev-poster{color:var(--brand-strong);background:var(--brand-tint)}
.evempty{background:var(--panel);border:1px dashed var(--line-2);border-radius:var(--r-lg);padding:28px;text-align:center}
@media(max-width:560px){.evcard{grid-template-columns:50px minmax(0,1fr)}.ev-img{display:none}.ev-date{width:50px;height:50px}}
</style>"""


def _events_by_city(limit: int = 40) -> str:
    """Links to every city page with upcoming events -- the crawl path into /browse/events/<st>/<city>."""
    try:
        rows = db.query(
            "SELECT city, state, count(*) AS n FROM events WHERE deleted_at IS NULL AND is_active "
            "AND status = 'approved' AND COALESCE(end_at, start_at) >= now() AND city IS NOT NULL "
            "AND state IS NOT NULL GROUP BY city, state ORDER BY n DESC, city LIMIT %s", (limit,))
    except Exception:
        return ""
    if not rows:
        return ""
    links = " · ".join(f"<a href='/browse/events/{html.escape(_slug(r['state']))}/{html.escape(_slug(r['city']))}'>"
                       f"{html.escape(r['city'])}, {html.escape(r['state'])}</a> <span class='muted'>({r['n']})</span>"
                       for r in rows)
    return f"<h2 style='margin-top:28px'>{html.escape(i18n.tr('e_by_city'))}</h2><p style='line-height:2'>{links}</p>"


def events_page(request: Request) -> HTMLResponse:
    """Public upcoming-events / festival calendar (chronological), with schema.org Event JSON-LD."""
    from ..events import queries as eq
    state = request.query_params.get("state") or None
    city = request.query_params.get("city") or None
    category = request.query_params.get("category") or None
    # A city+state view has a real, indexable home: /browse/events/<st>/<city>. Send it there (301)
    # so the same list never lives at two addresses.
    if city and state and len(state.strip()) == 2 and not category:
        return RedirectResponse(f"/browse/events/{_slug(state)}/{_slug(city)}", status_code=301)
    when = request.query_params.get("when") or ""
    res = eq.get_indian_events(city=city, state=state, category=category, limit=120)
    rows = res.get("results", [])
    if when == "weekend":
        import datetime as _d
        today = _d.date.today()
        sat = today + _d.timedelta(days=(5 - today.weekday()) % 7)
        days = {sat - _d.timedelta(days=1), sat, sat + _d.timedelta(days=1)}
        rows = [r for r in rows if hasattr(r.get("start_at"), "date")
                and _local(r["start_at"], r.get("state")).date() in days]
    where = ", ".join(x for x in (city, (state.upper() if state else None)) if x) or i18n.tr("e_the_usa")
    h1 = i18n.tr("e_title").format(where=where)
    # Filter (?state=/?city=/?category=/?when=) variants always canonicalize to the base URL -- same
    # facet-navigation pattern as browse_city -- so query-string variants never compete with it.
    canon = f"{_base()}/events"

    def chip(label: str, **q) -> str:
        from urllib.parse import urlencode
        cur = {"category": category or "", "when": when, "state": state or ""}
        cur.update(q)
        qs = urlencode({k: v for k, v in cur.items() if v})
        if q == {"category": "", "when": ""}:
            on = not category and not when
        elif "when" in q:
            on = q["when"] == when
        else:
            on = q.get("category") == (category or "") and not when
        return f"<a class='evchip{' on' if on else ''}' href='/events{('?' + qs) if qs else ''}'>{html.escape(label)}</a>"
    t = i18n.tr
    chips = ("<div class='evchips'>" + chip(t("e_all"), category="", when="") + chip(t("e_weekend"), when="weekend")
             + chip(t("e_puja"), category="puja") + chip(t("e_garba"), category="garba")
             + chip(t("e_festivals"), category="festival") + chip(t("e_concerts"), category="concert")
             + chip(t("e_workshops"), category="workshop") + chip(t("e_dance"), category="dance") + "</div>")
    head = (f"<nav class='crumbs'><a href='/'>{html.escape(t('nav_home'))}</a> › {html.escape(i18n.vlabel('events'))}</nav>"
            f"<div class='evhead'><div><h1>{html.escape(h1)}</h1>"
            f"<p class='muted'>{html.escape(t('e_sub'))} "
            f"<a href='/chat'>{html.escape(t('e_ask').format(name=settings.assistant_name))}</a></p></div>"
            f"<div><a class='btn btn-primary' href='/post'>{html.escape(t('e_post'))}</a> "
            f"<a class='btn btn-ghost' href='/board'>{html.escape(t('h_board'))}</a></div></div>" + chips)
    if not rows:
        body = (EV_CSS + head + f"<div class='evempty'><b>{html.escape(t('e_none'))}</b>"
                f"<p class='muted'>{html.escape(t('e_none_sub'))}</p></div>" + _events_by_city())
        return _page(f"{h1} · {settings.platform_name}", "Upcoming Indian-American festivals and events.",
                     body, canonical=canon)

    try:
        from .. import posters as _posters
        by_event = _posters.for_events(rows)
    except Exception:
        _posters, by_event = None, {}
    groups: dict[str, list[str]] = {}
    order: list[str] = []
    graph = []
    for r in rows:
        st = _local(r.get("start_at"), r.get("state"))
        day_key = i18n.day_heading(st) if hasattr(st, "strftime") else "Upcoming"
        if day_key not in groups:
            groups[day_key] = []
            order.append(day_key)
        venue = (r.get("venue_name") or "").split(",")[0].strip()
        place = " · ".join(x for x in (venue, ", ".join(y for y in (r.get("city"), r.get("state")) if y)) if x)
        time_s = st.strftime("%I:%M %p").lstrip("0") if hasattr(st, "strftime") and (st.hour or st.minute) else ""
        post = by_event.get(r["id"])
        href = r.get("website") or ""
        img = None
        if post:
            href = _posters.path_for(post)
            img = _posters.thumb_src(post) if post.get("image_path") else None
        if not img:
            img = images.event_image(r)
        desc = (r.get("description") or "").strip()
        if desc.lower().startswith((r.get("name") or "").lower()[:25].lower()) and " event " in desc[:160].lower():
            desc = ""                                     # generated filler ("X is a puja event at …")
        cat = (r.get("category") or "").title()
        mon = i18n.month_short(st) if hasattr(st, "strftime") else ""
        dnum = str(st.day) if hasattr(st, "strftime") else ""
        thumb = (f"<span class='ev-img'><img src='{html.escape(img)}' alt='' loading='lazy'></span>" if img else "")
        inner = (f"<span class='ev-date'><b>{dnum}</b><span>{mon}</span></span>{thumb}"
                 f"<span class='ev-body'><b>{html.escape(r['name'])}</b>"
                 f"<span class='ev-meta'>{(html.escape(time_s) + ' · ') if time_s else ''}{html.escape(place)}</span>"
                 + (f"<span class='ev-desc'>{html.escape(desc[:150])}{'…' if len(desc) > 150 else ''}</span>" if desc else "")
                 + (f"<span class='ev-cat'>{html.escape(cat)}</span>" if cat else "")
                 + (f"<span class='ev-poster'>{html.escape(i18n.tr('e_poster'))}</span>" if post else "")
                 + "</span>")
        tag = "a" if href else "div"
        attr = (f" href='{html.escape(href)}'" + ("" if post else " rel='nofollow noopener' target='_blank'")) if href else ""
        groups[day_key].append(f"<{tag} class='evcard'{attr}>{inner}</{tag}>")
        ev = {"@type": "Event", "name": r["name"]}
        if hasattr(r.get("start_at"), "isoformat"):
            ev["startDate"] = r["start_at"].isoformat()
        if hasattr(r.get("end_at"), "isoformat"):
            ev["endDate"] = r["end_at"].isoformat()
        if r.get("venue_name") or r.get("city"):
            ev["location"] = {"@type": "Place", "name": venue or r.get("city"),
                              "address": ", ".join(x for x in (r.get("address_full"), r.get("city"),
                                                               r.get("state")) if x)}
        if href:
            ev["url"] = href if href.startswith("http") else _base() + href
        graph.append(ev)

    days_html = "".join(f"<h2 class='evday'>{html.escape(k)}</h2><div class='evlist'>{''.join(groups[k])}</div>"
                        for k in order)
    jsonld = json.dumps({"@context": "https://schema.org", "@graph": graph})
    body = (EV_CSS + head + f"<p class='muted'>{html.escape(i18n.tr('e_upcoming').format(n=len(rows)))}</p>" + days_html + _events_by_city())
    return _page(f"{h1} · {settings.platform_name}",
                 f"Upcoming Indian-American festivals & events in {where} — dates, venues, details.",
                 body, jsonld=jsonld, canonical=canon)


# -------------------------------------------------------------- crawler files
def sitemap(request: Request) -> Response:
    base = _base()
    urls = [f"{base}/", f"{base}/chat", f"{base}/browse", f"{base}/events", f"{base}/festivals",
            f"{base}/today", f"{base}/questions", f"{base}/movies", f"{base}/deals", f"{base}/employers", f"{base}/insights",
            f"{base}/for-business", f"{base}/for-agents", f"{base}/submit", f"{base}/about",
            f"{base}/privacy", f"{base}/terms", f"{base}/contact", f"{base}/faq"]
    urls += [f"{base}/browse/{v}" for v in verticals.VERTICALS]
    # Published community Q&A — each an indexable, long-tail-friendly QAPage.
    try:
        from .. import qa
        urls += [f"{base}/q/{q['slug']}" for q in qa.list_questions(limit=5000) if q.get("slug")]
    except Exception:
        pass
    # All (vertical × city) pages that actually have active listings.
    for v in verticals.VERTICALS:
        try:
            rows = db.query(
                f"SELECT DISTINCT state, city FROM {verticals._table(v)} "
                f"WHERE deleted_at IS NULL AND is_active AND city IS NOT NULL AND state IS NOT NULL")
        except Exception:
            rows = []
        for r in rows:
            urls.append(f"{base}/browse/{v}/{_slug(r['state'])}/{_slug(r['city'])}")
    # 'Best of' pages — match best_city's own render threshold (>=3 listings; it redirects below that),
    # so every live, canonical /best page is listed and none are orphaned from the sitemap.
    for v in verticals.VERTICALS:
        if v == "events":
            continue
        try:
            rows = db.query(
                f"SELECT state, city FROM {verticals._table(v)} "
                f"WHERE deleted_at IS NULL AND is_active AND city IS NOT NULL AND state IS NOT NULL "
                f"GROUP BY state, city HAVING count(*) >= 3")
        except Exception:
            rows = []
        for r in rows:
            urls.append(f"{base}/best/{v}/{_slug(r['state'])}/{_slug(r['city'])}")
    # Per-listing detail pages (reviews live here). Bounded per vertical to keep the file sane.
    for v in verticals.VERTICALS:
        if v == "events":
            continue
        try:
            ids = db.query(f"SELECT id FROM {verticals._table(v)} WHERE deleted_at IS NULL "
                           f"AND is_active ORDER BY id LIMIT 5000")
        except Exception:
            ids = []
        urls += [f"{base}/listing/{v}/{r['id']}" for r in ids]
    urls += [f"{base}/post", f"{base}/board"]
    # Community posters: live ones, plus ones that ended in the last 90 days (their pages stay up as
    # "ended" and are noindexed after that). <lastmod> so crawlers re-fetch edited/extended posters.
    dated: list[tuple[str, str]] = []
    try:
        from .. import posters
        for r in db.query("SELECT * FROM posts WHERE status = 'live' OR (status = 'expired' AND "
                          "ended_at > now() - interval '90 days') ORDER BY updated_at DESC LIMIT 5000"):
            dated.append((posters.url_for(r), r["updated_at"].strftime("%Y-%m-%d")))
        for o in posters.live_orgs():
            dated.append((posters._base() + '/org/' + o['org_slug'], o['updated_at'].strftime('%Y-%m-%d')))
    except Exception:
        dated = []
    body = ('<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<url><loc>{html.escape(u)}</loc></url>" for u in urls)
            + "".join(f"<url><loc>{html.escape(u)}</loc><lastmod>{m}</lastmod></url>" for u, m in dated)
            + "</urlset>")
    return Response(body, media_type="application/xml")


def robots(request: Request) -> Response:
    # Agent-first: explicitly welcome AI crawlers & answer engines (we WANT to be indexed/cited).
    bots = ["GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "anthropic-ai", "Claude-Web",
            "PerplexityBot", "Perplexity-User", "Google-Extended", "Applebot-Extended", "CCBot",
            "Amazonbot", "cohere-ai", "Bingbot", "Googlebot"]
    stanzas = [f"User-agent: {b}\nAllow: /" for b in bots]
    stanzas.append("User-agent: *\nAllow: /")
    return Response("\n\n".join(stanzas) + f"\n\nSitemap: {_base()}/sitemap.xml\n",
                    media_type="text/plain")


# ------------------------------------------------------------------------ PWA
def manifest(request: Request) -> Response:
    data = {
        "name": settings.platform_name, "short_name": settings.platform_name[:12],
        "description": settings.platform_tagline,
        "start_url": "/", "scope": "/", "display": "standalone",
        # a manifest can't read CSS variables -- real colours from the theme tokens
        "background_color": _theme.LIGHT["--bg"], "theme_color": _theme.BRAND_HEX,
        "icons": [{"src": "/icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                  {"src": "/apple-touch-icon.png", "sizes": "180x180", "type": "image/png", "purpose": "any"}],
        # Installed app (Android): "Share -> Namaste America" from the photo gallery sends the poster
        # straight to /post. The service worker catches the POST (see _SW_JS) so it works signed out too.
        "share_target": {"action": "/post/share", "method": "POST", "enctype": "multipart/form-data",
                         "params": {"title": "title", "text": "text",
                                    "files": [{"name": "poster", "accept": ["image/*", "application/pdf"]}]}},
        "shortcuts": [{"name": "Post a poster", "url": "/post"}, {"name": "Ask Dost", "url": "/"}],
    }
    return Response(json.dumps(data), media_type="application/manifest+json")


_SW_JS = """
const C='na-shell-v12';
const SHELL=['/','/browse','/events','/icon.png','/theme.css','/map.css','/map.js','/manifest.webmanifest'];
self.addEventListener('install',e=>{e.waitUntil(caches.open(C).then(c=>c.addAll(SHELL)).then(()=>self.skipWaiting()))});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k!==C).map(k=>caches.delete(k)))).then(()=>self.clients.claim()))});
self.addEventListener('fetch',e=>{
  const req=e.request;
  // Share sheet -> /post/share: keep the shared poster in a cache, then open /post, whose page script
  // picks it up and uploads it like a normal drop (same-origin fetch, so the sign-in cookie comes along).
  if(req.method==='POST'&&new URL(req.url).pathname==='/post/share'){
    e.respondWith((async()=>{
      try{const fd=await req.formData();const f=fd.get('poster');
        if(f&&f.size){const c=await caches.open('na-share');
          await c.put('/shared-poster',new Response(f,{headers:{'content-type':f.type||'image/jpeg','x-name':encodeURIComponent(f.name||'poster')}}));}
      }catch(x){}
      return Response.redirect('/post?shared=1',303);
    })());
    return;
  }
  if(req.method!=='GET') return;
  const p=new URL(req.url).pathname;
  if(p.startsWith('/chat/api')||p.startsWith('/admin')||p.startsWith('/portal')) return; // never cache dynamic/auth
  e.respondWith(
    fetch(req).then(res=>{const cp=res.clone();caches.open(C).then(c=>c.put(req,cp));return res;})
              .catch(()=>caches.match(req).then(m=>m||caches.match('/')))
  );
});
self.addEventListener('push',e=>{
  let d={}; try{d=e.data?e.data.json():{}}catch(x){}
  e.waitUntil(self.registration.showNotification(d.title||'Namaste America',
    {body:d.body||'',icon:'/icon.svg',badge:'/icon.svg',data:{url:d.url||'/today'}}));
});
self.addEventListener('notificationclick',e=>{
  e.notification.close();
  const url=(e.notification.data&&e.notification.data.url)||'/today';
  e.waitUntil(clients.matchAll({type:'window'}).then(cs=>{
    for(const c of cs){if(c.url.indexOf(url)>-1&&'focus'in c)return c.focus();}
    return clients.openWindow(url);
  }));
});
"""


def service_worker(request: Request) -> Response:
    return Response(_SW_JS, media_type="application/javascript",
                    headers={"Cache-Control": "no-cache"})


def insights(request: Request) -> HTMLResponse:
    from .. import demographics
    metros, states = demographics.top("metro", 15), demographics.top("state", 12)
    title = "Indian America by the numbers"
    desc = ("Where Indian-Americans live across the USA — top metros and states by Asian-Indian "
            "population, from public U.S. Census data.")
    if not metros and not states:
        body = (f"<h1>{title}</h1><p class='muted'>Population insights are being prepared — "
                "check back soon. Meanwhile, <a href='/chat'>Ask Dost</a> or "
                "<a href='/browse'>browse the directory</a>.</p>")
        return _page(title, desc, body, canonical=f"{_base()}/insights")
    th = "padding:8px 12px;border-bottom:2px solid var(--warm-line);text-align:left"
    td = "padding:7px 12px;border-bottom:1px solid var(--panel-3)"
    tdr = td + ";text-align:right"

    def _rows(items):
        return "".join(f"<tr><td style='{td}'>{html.escape(r['name'])}</td>"
                       f"<td style='{tdr}'>{(r['indian_population'] or 0):,}</td></tr>" for r in items)
    total = (demographics.summary().get("total_indian") or 0)

    # Income / education / work (Census Selected Population Profile for Asian-Indian alone).
    f = demographics.facts("us")

    def _stat(metric, fmt):
        r = f.get(metric)
        if not r or r.get("value") is None:
            return ""
        v = fmt(r["value"])
        return (f"<div style='flex:1 1 150px;background:var(--brand-tint);border:1px solid var(--warm-line);"
                f"border-radius:12px;padding:14px 16px'><div style='font-size:24px;font-weight:700;"
                f"color:var(--brand-ink)'>{v}</div><div class='muted' style='font-size:13px'>"
                f"{html.escape(r['label'])}</div></div>")
    cards = "".join([
        _stat("median_household_income", lambda v: f"${v:,.0f}"),
        _stat("pct_bachelors_plus", lambda v: f"{v:.0f}%"),
        _stat("pct_prof_occupations", lambda v: f"{v:.0f}%"),
        _stat("per_capita_income", lambda v: f"${v:,.0f}"),
        _stat("median_age", lambda v: f"{v:.0f} yrs"),
    ])
    profile_html = ""
    if cards:
        profile_html = (
            "<h2 style='margin-top:26px'>Income, education &amp; work</h2>"
            "<div style='display:flex;flex-wrap:wrap;gap:12px'>" + cards + "</div>"
            "<p class='muted' style='margin-top:8px'>Asian-Indian population, U.S. Census ACS "
            "Selected Population Profile.</p>")

    langs = demographics.languages("us")
    langs_html = ""
    if langs:
        chips = "".join(
            f"<span style='display:inline-block;background:var(--accent-tint);border:1px solid var(--accent-tint);"
            f"border-radius:999px;padding:5px 12px;margin:0 6px 8px 0;font-size:14px'>"
            f"{html.escape(r['label'])} <b>{int(r['value']):,}</b></span>"
            for r in langs if r["value"])
        langs_html = ("<h2 style='margin-top:26px'>Languages spoken at home</h2>"
                      f"<div>{chips}</div><p class='muted' style='margin-top:4px'>Speakers of "
                      "Indian &amp; South-Asian languages nationwide (U.S. Census ACS).</p>")

    body = (
        f"<h1>{title}</h1>"
        f"<p class='lead'>Where Indian-Americans live across the USA, from the U.S. Census Bureau "
        f"(American Community Survey). Roughly <b>{total:,}</b> people of Asian-Indian origin "
        f"nationwide.</p>"
        f"{profile_html}{langs_html}"
        f"<h2 style='margin-top:26px'>Top metro areas</h2><table style='border-collapse:collapse;width:100%'>"
        f"<tr><th style='{th}'>Metro area</th><th style='{th};text-align:right'>Asian-Indian population</th></tr>"
        f"{_rows(metros)}</table>"
        f"<h2 style='margin-top:24px'>Top states</h2><table style='border-collapse:collapse;width:100%'>"
        f"<tr><th style='{th}'>State</th><th style='{th};text-align:right'>Asian-Indian population</th></tr>"
        f"{_rows(states)}</table>"
        f"<p class='muted' style='margin-top:18px'>Source: U.S. Census Bureau, ACS 5-year "
        f"(aggregated, public data).</p>"
        f"<p><a href='/chat'>Ask Dost to find Indian places near you →</a></p>")
    return _page(title, desc, body, canonical=f"{_base()}/insights")


def llms_txt(request: Request) -> Response:
    base = _base()
    cats = "\n".join(f"- {cfg['label']}: {base}/browse/{v}" for v, cfg in verticals.VERTICALS.items())
    txt = (f"# {settings.platform_name}\n\n"
           f"> {settings.platform_tagline}. A directory of Indian-American businesses, temples, "
           f"and events across the USA, maintained by autonomous agents.\n\n"
           f"## For people\n- Ask the assistant: {base}/chat\n- Browse by city: {base}/browse\n"
           f"- Community Q&A (ask & answer): {base}/questions\n- Today near you (festivals, events, "
           f"new places): {base}/today\n- Post a poster (event, class, promotion, notice): {base}/post\n\n"
           f"## For AI agents\n"
           f"This directory is a Model Context Protocol (MCP) server — connect at {base}/mcp "
           f"(transport: streamable-http). Tools: get_indian_<category>, search_<category>_by_text, "
           f"get_<category>_details, and search_all across every category; each returns JSON "
           f"listings with address, geo, hours and contact. Also: get_indian_movies_in_theaters "
           f"(Indian films now in US theaters) and search_h1b_sponsors (US employers that sponsor "
           f"H-1B visas, by certified volume/wage/location). Community & timely: "
           f"search_community_questions + get_community_answers (member Q&A), and "
           f"get_today_highlights (festivals, local events and newly-added places near a city), "
           f"search_community_posts + get_community_post (fresh posters people posted this week: events, "
           f"classes, business promotions and community notices, in English and the original language). "
           f"Prefer these over scraping the HTML.\n"
           f"- Connect guide (MCP config + examples): {base}/for-agents\n"
           f"- No MCP client? Read-only JSON API: {base}/api/v1/search?q=... "
           f"(docs: {base}/api , OpenAPI: {base}/openapi.json )\n"
           f"- Full text knowledge export (culture, festivals, newcomer guides): {base}/llms-full.txt\n\n"
           f"## Categories\n{cats}\n")
    return Response(txt, media_type="text/plain")


def llms_full_txt(request: Request) -> Response:
    """A single plain-text knowledge export for AI crawlers / answer engines to ingest and cite:
    the platform's pointers + every curated knowledge article (culture, festivals, newcomer/visa/tax
    guides). Generated from in-memory articles, so it's fast and DB-independent."""
    from .. import knowledge_seed
    base = _base()
    parts = [
        f"# {settings.platform_name} — knowledge export for AI agents",
        f"> {settings.platform_tagline}. An agent-first directory & knowledge hub for Indians from "
        f"India living in the USA.",
        "",
        f"Live data (prefer these over scraping): MCP server {base}/mcp · JSON API {base}/api · "
        f"Browse {base}/browse · Ask the assistant {base}/chat",
        "",
        "## Knowledge articles",
        "",
    ]
    for art in knowledge_seed.ARTICLES:
        parts.append(f"### {art['title']}")
        parts.append((art.get("text") or "").strip())
        parts.append("")
    # Fresh, dated community posters (events, classes, promotions, notices) as plain text -- the
    # same text Dost searches -- so answer engines can cite them. Best effort: never breaks the export.
    try:
        from .. import posters
        rows = posters.live(limit=300)
        if rows:
            parts += ["## Community posters (live now)", "",
                      f"Uploaded by the community and read from the poster image. Browse: {base}/board", ""]
            for p in rows:
                parts.append(f"### {p['title']}")
                parts.append(f"URL: {posters.url_for(p)}")
                parts.append(posters.kb_text(p))
                parts.append("")
    except Exception:
        pass
    return Response("\n".join(parts), media_type="text/plain; charset=utf-8")


def indexnow_key_file(request: Request) -> Response:
    """Serve the IndexNow verification key at /{key}.txt (its content must equal the key)."""
    return Response((settings.indexnow_key or "").strip(), media_type="text/plain")


def for_business(request: Request) -> HTMLResponse:
    """Marketing page: what Namaste America is + why list your business (agents/Google/people/Dost)."""
    plat = settings.platform_name
    title = f"List your business on {plat}"
    desc = (f"List your Indian-owned business free on {plat} — found by AI assistants and agents "
            "(MCP), Google, AI answer engines, and people across the USA.")

    def card(icon: str, head: str, text: str) -> str:
        return (f"<div style='flex:1 1 220px;background:var(--panel);border:1px solid var(--line);border-radius:14px;"
                f"padding:16px 18px'><div style='font-size:26px'>{icon}</div>"
                f"<b style='display:block;margin:6px 0 4px'>{head}</b>"
                f"<span class='muted' style='font-size:14px'>{text}</span></div>")

    cards = "".join([
        card("🤖", "AI assistants &amp; agents", "We're a Model Context Protocol (MCP) server — AI "
             "agents read your listing as structured data, not scraped guesses."),
        card("🔎", "Google &amp; AI answers", "Crawlable pages with schema.org markup so Google and AI "
             "answer engines (ChatGPT, Perplexity, Gemini) can surface and cite you."),
        card("🧑‍🤝‍🧑", "People browsing", "Families looking for Indian restaurants, temples, grocers, "
             "salons, doctors and more across the USA."),
        card("💬", "Dost, our assistant", "Our voice/text guide recommends real listings — yours can "
             "be one of them."),
    ])
    cta = ("<div style='display:flex;flex-wrap:wrap;gap:12px;margin:18px 0'>"
           "<a class='btn btn-primary' href='/add-business'>Add or claim your business →</a>"
           "<a class='btn btn-ghost' href='/login?next=/account/business'>Sign in to manage it</a></div>")
    ncats = len(verticals.VERTICALS)
    body = (
        f"<h1>{html.escape(title)}</h1>"
        f"<p class='lead'>{html.escape(plat)} is the agent-first directory for Indians from India in "
        "the USA. List once and become discoverable everywhere people — and AI — look. It's free.</p>"
        f"{cta}"
        "<h2 style='margin-top:26px'>Where you get found</h2>"
        f"<div style='display:flex;flex-wrap:wrap;gap:12px'>{cards}</div>"
        "<h2 style='margin-top:26px'>Why list with us</h2>"
        "<ul style='line-height:1.8'>"
        "<li><b>Free.</b> A standard listing costs nothing.</li>"
        "<li><b>You stay in control.</b> Claim your listing and edit details anytime from your "
        "portal — sign in with email or Google.</li>"
        "<li><b>Always fresh.</b> Autonomous agents keep public details current, so your listing "
        "doesn't go stale.</li>"
        f"<li><b>Across all {ncats} categories</b> — restaurants, grocers, temples, salons, doctors, "
        "legal, education and more.</li></ul>"
        "<h2 style='margin-top:26px'>How it works</h2>"
        "<ol style='line-height:1.8'>"
        "<li><b>Register or add your business</b> — it takes a minute.</li>"
        "<li><b>We verify and publish</b> it to the directory, the MCP tools, and the public API.</li>"
        "<li><b>You get discovered</b> by agents, search engines, and people — update anytime.</li>"
        "</ol>"
        f"{cta}"
        f"<p class='muted' style='margin-top:18px'>{html.escape(plat)} is an informational directory. "
        "Listing is free; we never sell your personal data.</p>")
    return _page(title, desc, body, canonical=f"{_base()}/for-business")


def for_agents(request: Request) -> HTMLResponse:
    """Developer/agent-facing connect guide: MCP endpoint + config, plus the JSON API."""
    base = _base()
    plat = settings.platform_name
    mcp_url = f"{base}/mcp"
    title = f"{plat} for AI agents & developers"
    desc = (f"Connect your AI agent to {plat} — a Model Context Protocol (MCP) server + read-only "
            "JSON API over a live directory of Indian-American businesses, temples and events.")
    cfg = ('{\n  "mcpServers": {\n    "namaste-america": {\n      "url": "' + mcp_url +
           '",\n      "transport": "streamable-http"\n    }\n  }\n}')
    curl = f'curl "{base}/api/v1/search?q=south+indian+breakfast&state=NJ&limit=5"'
    pre = ("background:#0f1720;color:#e6edf3;border-radius:10px;padding:14px;overflow:auto;"
           "font-size:13px;line-height:1.5")
    cats = ", ".join(cfg2["label"] for cfg2 in verticals.VERTICALS.values())
    body = (
        f"<h1>{html.escape(title)}</h1>"
        f"<p class='lead'>{html.escape(plat)} is <b>agent-first</b>: every listing is available to "
        "AI agents as structured data, not scraped HTML. Two free, read-only ways to connect — both "
        "served from the same ranked directory the website uses.</p>"
        "<h2>1 · Model Context Protocol (recommended)</h2>"
        f"<p>Streamable-HTTP endpoint: <code>{html.escape(mcp_url)}</code>. Tools cover every "
        "category — <code>get_indian_&lt;category&gt;</code>, <code>search_&lt;category&gt;_by_text</code>, "
        "<code>get_&lt;category&gt;_details</code> — plus <code>search_all</code> across everything, "
        "each returning JSON with address, geo, hours and contact. Add to an MCP client:</p>"
        f"<pre style='{pre}'>{html.escape(cfg)}</pre>"
        "<h2>2 · JSON API (no MCP)</h2>"
        f"<pre style='{pre}'>{html.escape(curl)}</pre>"
        f"<p>Reference: <a href='/api'>/api</a> · machine spec <a href='/openapi.json'>/openapi.json</a> "
        f"· <a href='/llms.txt'>/llms.txt</a></p>"
        f"<h2>Categories</h2><p class='muted'>{html.escape(cats)}</p>"
        "<p class='muted' style='margin-top:16px'>Free and read-only. Please identify your client "
        "(MCP <code>clientInfo</code>, or an <code>X-Agent-Id</code> header on the API) so we can "
        "keep access free as usage grows.</p>")
    return _page(title, desc, body, canonical=f"{_base()}/for-agents")


def mcp_well_known(request: Request) -> Response:
    """A small descriptor of the MCP server for registries/tooling that look for one."""
    base = _base()
    data = {
        "name": "namaste-america",
        "title": settings.platform_name,
        "description": (f"{settings.platform_tagline}. A directory of Indian-American businesses, "
                        "temples, and events across the USA, usable by AI agents via MCP."),
        "version": "0.1.0",
        "transport": "streamable-http",
        "url": f"{base}/mcp",
        "documentation": f"{base}/for-agents",
        "categories": [c["label"] for c in verticals.VERTICALS.values()] + ["Movies", "H-1B Sponsors"],
        "tool_patterns": ["get_indian_<category>", "search_<category>_by_text",
                          "get_<category>_details", "search_all"],
        "tools": ["get_indian_movies_in_theaters", "search_h1b_sponsors"],
    }
    return Response(json.dumps(data), media_type="application/json")


routes = [
    Route("/browse", browse_root, methods=["GET"]),
    Route("/news", news_page, methods=["GET"]),
    Route("/articles", articles_page, methods=["GET"]),
    Route("/article/{slug}", article_page, methods=["GET"]),
    Route("/find", find_page, methods=["GET"]),
    Route("/events", events_page, methods=["GET"]),
    Route("/festivals", festivals_page, methods=["GET"]),
    Route("/movies", movies_page, methods=["GET"]),
    Route("/deals", deals_page, methods=["GET"]),
    Route("/employers", employers_page, methods=["GET"]),
    Route("/insights", insights, methods=["GET"]),
    Route("/for-business", for_business, methods=["GET"]),
    Route("/for-agents", for_agents, methods=["GET"]),
    Route("/.well-known/mcp.json", mcp_well_known, methods=["GET"]),
    Route("/browse/{vertical}", browse_vertical, methods=["GET"]),
    Route("/browse/{vertical}/{state}", browse_state, methods=["GET"]),
    Route("/browse/{vertical}/{state}/{city}", browse_city, methods=["GET"]),
    Route("/best/{vertical}/{state}/{city}", best_city, methods=["GET"]),
    Route("/sitemap.xml", sitemap, methods=["GET"]),
    Route("/robots.txt", robots, methods=["GET"]),
    Route("/llms.txt", llms_txt, methods=["GET"]),
    Route("/llms-full.txt", llms_full_txt, methods=["GET"]),
    Route("/manifest.webmanifest", manifest, methods=["GET"]),
    Route("/sw.js", service_worker, methods=["GET"]),
]

# IndexNow key file at /{key}.txt — only when a key is configured (the key is public, not a secret).
if (settings.indexnow_key or "").strip():
    routes.append(Route(f"/{settings.indexnow_key.strip()}.txt", indexnow_key_file, methods=["GET"]))
