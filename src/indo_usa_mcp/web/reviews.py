"""Public per-listing detail page + community review submission.

  GET  /listing/<vertical>/<id>          -> full listing details, community + web ratings, the
                                            published reviews, and a "Write a review" form.
  POST /listing/<vertical>/<id>/review   -> honeypot + captcha + per-IP rate-limit & daily dedupe,
                                            then reviews.submit (auto-publish clean / hold flagged).

Reuses landing._page (public shell + JSON-LD), common.captcha_field, auth.verify_captcha and the
honeypot pattern from the contact/submission forms. No email is shown anywhere.
"""

from __future__ import annotations

import html
import json

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from .. import accounts, db, owner_content, reviews as reviews_mod, tags as tagsmod, verticals
from . import mapview
from .. import photos as photos_mod
from ..config import settings
from . import i18n, seo
from .auth import portal_email, verify_captcha
from .common import captcha_field, share_html
from .landing import _FEATURED, _label, _page
from . import addbiz as _addbiz
from .cards import CSS as _CARDS_CSS

_CSS = """<style>
.lhero{display:grid;grid-template-columns:minmax(0,380px) 1fr;gap:22px;align-items:start;margin:6px 0 14px}
.lhero-media{aspect-ratio:4/3;border-radius:var(--r-xl);overflow:hidden;background:var(--panel-2)}
.lhero-media{position:relative}
.lhero-media img{width:100%;height:100%;object-fit:cover;display:block}
.stock-note{position:absolute;right:10px;bottom:10px;background:rgba(0,0,0,.55);color:var(--on-photo);font-size:11.5px;padding:3px 8px;border-radius:999px}
.lhero-media.nophoto{display:grid;place-items:center;color:var(--c);background:color-mix(in srgb,var(--c) 10%,var(--panel-2))}
.lhero-body h1{margin:6px 0 6px}
.lhero-rate{margin:0 0 8px} .lhero-rate .rate{font-size:15px} .lhero-rate .stars{font-size:16px}
.lhero-actions{border-top:0;padding-top:4px;margin-top:10px}
.lhero-actions .qa-save{margin-left:0}
.lhero .vtag{display:inline-flex;align-items:center;gap:5px}
@media(max-width:720px){.lhero{grid-template-columns:1fr}.lhero-media{aspect-ratio:16/9}}
""" + _CARDS_CSS + """

.lh{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin:2px 0 4px}
.lh .rate{color:var(--warn);font-weight:600}.lh .muted{font-size:14px}
.lmeta{color:var(--ink-2);margin:6px 0}.lmeta a{font-weight:600}
.banner{background:var(--panel);border:1px solid var(--accent-tint);border-left:4px solid var(--accent);border-radius:10px;
 padding:12px 14px;margin:12px 0;font-weight:600}.banner.ok{border-left-color:var(--ok);color:var(--ok)}
.langs{color:var(--accent-ink);font-weight:600;margin:8px 0}
.feats{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}
.fchip{background:var(--panel-2);border:1px solid var(--line);border-radius:999px;padding:4px 11px;font-size:13px;color:var(--ink-2)}
.rev{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:13px 15px;margin:10px 0}
.rev .rstars{color:var(--star);font-size:17px;letter-spacing:1px}
.rev .rbody{margin:5px 0;color:var(--ink)}.rev .meta{color:var(--muted);font-size:13px}
.ownerreply{margin:8px 0 0;padding:8px 11px;background:var(--accent-tint);border-left:3px solid var(--accent);border-radius:8px;font-size:14px;color:var(--ink)}
.rform{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin:14px 0}
.rform label{display:block;font-weight:600;font-size:14px;margin:12px 0 4px;color:var(--ink-3)}
.rform textarea,.rform input[type=text]{width:100%;padding:11px 12px;border:1.5px solid var(--line-2);
 border-radius:11px;font:inherit;font-size:15px;background:var(--panel)}
.rform textarea:focus,.rform input[type=text]:focus{outline:0;border-color:var(--brand);box-shadow:0 0 0 4px var(--ring)}
.rform .hp{position:absolute;left:-9999px}
.rform button{margin-top:14px;background:var(--brand-strong);color:var(--panel);border:0;padding:12px 22px;border-radius:11px;
 font-size:15px;font-weight:600;cursor:pointer}.rform button:hover{filter:brightness(1.05)}
.stars{display:inline-flex;flex-direction:row-reverse;border:0;padding:0;margin:4px 0;gap:3px}
.stars input{position:absolute;left:-9999px}
.stars label{font-size:32px;color:var(--line);cursor:pointer;line-height:1}
.stars input:checked~label,.stars label:hover,.stars label:hover~label{color:var(--star)}
</style>"""


def _fetch(vertical: str, listing_id: int) -> dict | None:
    table = verticals._table(vertical)
    # Vertical-specific facet columns (cuisine_type, religion, ...) if present -- needed for the
    # data-derived meta-description clause (seo.primary_facet); not in the base generic column list.
    facet_cols = seo.facet_select_cols(verticals._table_columns(table))
    facet_sel = ("," + ",".join(facet_cols)) if facet_cols else ""
    return db.query_one(
        f"SELECT id, name, address_full, city, state, lat, lng, phone, email, website, description, "
        f"tags, languages, is_claimed, rating, rating_count, community_rating, community_rating_count, "
        f"photo_url{facet_sel}, updated_at, {_FEATURED} AS is_featured FROM {table} "
        f"WHERE id = %s AND deleted_at IS NULL AND is_active", [listing_id])


_COMPLETE_FIELDS = ("phone", "email", "website", "address_full", "lat", "photo_url",
                    "description", "languages")


def _trust_html(r: dict, pct: int | None = None) -> str:
    """A small trust/freshness line: profile completeness + last-updated month + edit CTA."""
    if pct is None:
        have = sum(1 for f in _COMPLETE_FIELDS if r.get(f) not in (None, "", []))
        pct = round(100 * have / len(_COMPLETE_FIELDS))
    parts = [f"<span class='muted'>{pct}% complete</span>"]
    upd = r.get("updated_at")
    if hasattr(upd, "strftime"):
        parts.append(f"<span class='muted'>Updated {upd.strftime('%b %Y')}</span>")
    parts.append("<a href='#suggest'>Suggest an edit</a>")
    return "<p class='lmeta' style='font-size:13px'>" + " &nbsp;·&nbsp; ".join(parts) + "</p>"


_DAY_NAMES = {"Mo": "Mon", "Tu": "Tue", "We": "Wed", "Th": "Thu", "Fr": "Fri", "Sa": "Sat", "Su": "Sun"}


def _profile_html(v: str, prof: dict) -> str:
    """What the owner added through the profile wizard: hours, menu/services, payments, delivery,
    catering, socials. Empty sections are skipped."""
    out = []
    hj = prof.get("hours_json")
    raw = hj.get("raw") if isinstance(hj, dict) else None
    if raw:
        rows = []
        import re as _re
        for part in raw.split(";"):
            part = part.strip()
            if not part:
                continue
            m = _re.match(r"^([A-Za-z]{2}(?:[-,][A-Za-z]{2})*)\s+(.+)$", part)
            if not m:
                rows.append(f"<div>{html.escape(part)}</div>")
                continue
            label = _re.sub(r"[A-Za-z]{2}", lambda x: _DAY_NAMES.get(x.group(0), x.group(0)), m.group(1)).replace("-", "–")
            t = m.group(2).strip()
            rows.append(f"<div><b>{html.escape(label)}</b> {html.escape(i18n.tr('l_closed_day') if t == 'off' else t.replace('-', '–'))}</div>")
        out.append(f"<h2 style='margin-top:22px'>{html.escape(i18n.tr('l_hours'))}</h2><div class='hoursg'>" + "".join(rows) + "</div>")
    items = prof.get("menu_items") or []
    if items or prof.get("menu_url"):
        lis = "".join(f"<div class='mi'><span>{html.escape(i.get('name') or '')}"
                      + (f"<small>{html.escape(i['note'])}</small>" if i.get("note") else "")
                      + f"</span><b>{html.escape(i.get('price') or '')}</b></div>" for i in items[:24])
        more = (f"<p><a href='{html.escape(prof['menu_url'])}' rel='nofollow noopener' target='_blank'>{html.escape(i18n.tr('l_full_menu'))}</a></p>"
                if prof.get("menu_url") else "")
        out.append(f"<h2 style='margin-top:22px'>{html.escape(i18n.tr('l_menu'))}</h2>" + (f"<div class='menu'>{lis}</div>" if lis else "") + more)
    chips = []
    pays = {"cash": "Cash", "card": "Cards", "zelle": "Zelle", "venmo": "Venmo", "paypal": "PayPal", "upi": "UPI"}
    for p in prof.get("payment_methods") or []:
        chips.append(f"💳 {pays.get(p, p)}")
    if prof.get("delivery"):
        chips.append("🚚 Delivery")
    if prof.get("catering"):
        chips.append("🍱 Catering")
    if chips:
        out.append("<div class='feats' style='margin-top:12px'>" + "".join(f"<span class='fchip'>{html.escape(c)}</span>" for c in chips) + "</div>")
    soc = prof.get("socials") if isinstance(prof.get("socials"), dict) else {}
    links = [f"<a href='{html.escape(u)}' rel='nofollow noopener' target='_blank'>{html.escape(k.title())}</a>"
             for k, u in soc.items() if u and k in ("instagram", "facebook", "youtube")]
    if links:
        out.append(f"<p class='lmeta'>{html.escape(i18n.tr('l_follow'))} " + " · ".join(links) + "</p>")
    return "".join(out)


_PROFILE_CSS = """<style>
.hoursg{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:6px 14px;font-size:15px}
.hoursg b{display:inline-block;min-width:84px}
.menu{display:grid;gap:6px;max-width:640px}
.menu .mi{display:flex;justify-content:space-between;gap:12px;border-bottom:1px dashed var(--line);padding:6px 0}
.menu .mi small{display:block;color:var(--muted);font-size:13px}
</style>"""


def _suggest_form(vertical: str, listing_id: int) -> str:
    return (
        f"<details id='suggest' style='margin-top:24px'>"
        f"<summary style='cursor:pointer;font-weight:600;color:var(--brand-strong)'>✎ Suggest an edit</summary>"
        f"<form class='rform' method='post' action='/listing/{vertical}/{listing_id}/suggest'>"
        "<p class='muted' style='margin:6px 0 4px'>Spot something wrong or missing — wrong phone, "
        "closed, moved, hours? Tell us and we'll review it.</p>"
        "<input class='hp' type='text' name='website' tabindex='-1' autocomplete='off' aria-hidden='true'>"
        "<label>What should we fix?</label>"
        "<textarea name='body' rows='3' maxlength='2000' required "
        "placeholder='e.g. The phone number is wrong; new hours are 11am-9pm.'></textarea>"
        "<label>Your email <span style='font-weight:400;color:var(--muted)'>(optional, if we need to follow up)</span></label>"
        "<input type='text' name='email' maxlength='200' placeholder='you@example.com'>"
        f"{captcha_field()}"
        "<button type='submit'>Send suggestion</button></form></details>")


def _features_html(r: dict) -> str:
    feats = tagsmod.for_display(r.get("tags"), limit=10)
    if not feats:
        return ""
    chips = "".join(f"<span class='fchip'>{html.escape(f)}</span>" for f in feats)
    return f"<div class='feats'>{chips}</div>"


def _reviews_html(items: list[dict], tr: dict) -> str:
    if not items:
        return f"<p class='muted'>{html.escape(tr['no_reviews'])}</p>"
    out = []
    for r in items:
        n = int(r["rating"])
        stars = "★" * n + "☆" * (5 - n)
        who = html.escape(r.get("author_name") or "Anonymous")
        when = (r["created_at"].strftime("%b %d, %Y")
                if hasattr(r.get("created_at"), "strftime") else "")
        title = f"<b>{html.escape(r['title'])}</b><br>" if r.get("title") else ""
        body = html.escape(r.get("body") or "")
        reply = (f"<div class='ownerreply'>↳ <b>Response from the owner:</b> "
                 f"{html.escape(r['owner_reply'])}</div>" if r.get("owner_reply") else "")
        out.append(
            f"<div class='rev'><div class='rstars' aria-label='{n} out of 5'>{stars}</div>"
            f"<div class='rbody'>{title}{body}</div>"
            f"<div class='meta'>— {who}{(' · ' + when) if when else ''}</div>{reply}</div>")
    return "".join(out)


def _form_html(vertical: str, listing_id: int, tr: dict) -> str:
    stars = "".join(
        f"<input type='radio' id='star{i}' name='rating' value='{i}' required>"
        f"<label for='star{i}' aria-label='{i} star{'s' if i != 1 else ''}'>★</label>"
        for i in (5, 4, 3, 2, 1))
    opt = html.escape(tr["optional"])
    return (
        f"<h2 style='margin-top:26px'>{html.escape(tr['write_review'])}</h2>"
        f"<form class='rform' method='post' action='/listing/{vertical}/{listing_id}/review'>"
        "<input class='hp' type='text' name='website' tabindex='-1' autocomplete='off' aria-hidden='true'>"
        f"<label>{html.escape(tr['your_rating'])}</label>"
        f"<fieldset class='stars'>{stars}</fieldset>"
        f"<label>{html.escape(tr['your_review'])} <span style='font-weight:400;color:var(--muted)'>({opt})</span></label>"
        f"<textarea name='body' rows='4' maxlength='2000' placeholder='{html.escape(tr['review_placeholder'])}'></textarea>"
        f"<label>{html.escape(tr['your_name'])} <span style='font-weight:400;color:var(--muted)'>({opt})</span></label>"
        "<input type='text' name='name' maxlength='120' placeholder='Anonymous'>"
        f"{captcha_field()}"
        f"<button type='submit'>{html.escape(tr['submit_review'])}</button>"
        f"<p class='muted' style='font-size:12.5px;margin-top:10px'>{html.escape(tr['review_note'])}</p></form>")


def _jsonld(vertical: str, r: dict, items: list[dict]) -> str:
    biz: dict = {"@context": "https://schema.org", "@type": seo.schema_type(vertical), "name": r["name"],
                 "address": {"@type": "PostalAddress", "addressLocality": r.get("city"),
                             "addressRegion": r.get("state"), "streetAddress": r.get("address_full")}}
    if r.get("phone"):
        biz["telephone"] = r["phone"]
    if r.get("website"):
        biz["url"] = r["website"]
    if r.get("photo_url"):
        biz["image"] = r["photo_url"]
    if r.get("lat") and r.get("lng"):
        biz["geo"] = {"@type": "GeoCoordinates", "latitude": r["lat"], "longitude": r["lng"]}
    if r.get("community_rating"):
        biz["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": round(r["community_rating"], 1),
                                  "reviewCount": r.get("community_rating_count") or len(items),
                                  "bestRating": 5, "worstRating": 1}
    if items:
        biz["review"] = [{
            "@type": "Review",
            "reviewRating": {"@type": "Rating", "ratingValue": int(x["rating"]),
                             "bestRating": 5, "worstRating": 1},
            "author": {"@type": "Person", "name": x.get("author_name") or "Anonymous"},
            **({"reviewBody": x["body"]} if x.get("body") else {}),
        } for x in items[:20]]
    return json.dumps(biz, ensure_ascii=False, default=str)


_SAVE_CSS = ("display:inline-block;border:1.5px solid #e57373;border-radius:999px;padding:5px 14px;"
             "font-size:14px;font-weight:600;text-decoration:none;cursor:pointer;background:var(--panel);color:var(--err)")


_SENTIMENT_LABEL = {"positive": "😊 Mostly positive", "mixed": "😐 Mixed reviews",
                    "negative": "😕 Mixed-to-negative"}


def _aspects_html(ai: dict) -> str:
    """Structured 'what people mention' chips + overall sentiment, grounded in real reviews (Phase 4)."""
    aspects = ai.get("aspects") or []
    if not aspects:
        return ""
    chips = "".join(f"<span class='fchip'>{html.escape(a)}</span>" for a in aspects)
    sent = _SENTIMENT_LABEL.get(ai.get("sentiment"), "")
    tag = f"<span class='muted' style='font-size:13px;margin-left:4px'>· {sent}</span>" if sent else ""
    return (f"<div class='feats' style='margin:6px 0 2px'>"
            f"<span class='muted' style='font-size:13px;margin-right:2px'>What people mention:</span>"
            f"{chips}{tag}</div>")


def _offers_html(v: str, listing_id: int) -> str:
    """Owner-posted offers/announcements banner (Phase 5)."""
    try:
        posts = owner_content.active_posts(v, listing_id)
    except Exception:
        posts = []
    from .. import deals
    coupons = deals.for_listing(v, listing_id)        # DealsBanana coupons for this same business
    if not posts and not coupons:
        return ""
    rows = "".join(
        f"<div style='margin:4px 0'>{'🏷️' if p['kind'] == 'offer' else '📣'} "
        f"<b>{html.escape(p['title'])}</b>"
        + (f" — {html.escape(p['body'])}" if p.get("body") else "") + "</div>" for p in posts)
    rows += "".join(          # claimed on DealsBanana -> the link always goes there
        f"<div style='margin:4px 0'>🎟 <b>{html.escape(c['title'])}</b> "
        f"<span class='muted'>· {html.escape(deals.price_label(c))}"
        + (f" · {html.escape(deals.ends_label(c))}" if c.get("expires_at") else "") + "</span> "
        f"<a href='{html.escape(c['url'])}' target='_blank' rel='noopener'>Claim on DealsBanana →</a>"
        "</div>" for c in coupons)
    return ("<div style='background:var(--warm-tint);border:1px solid var(--warm-1);border-radius:12px;"
            f"padding:12px 14px;margin:10px 0'>{rows}</div>")


def _save_button(request: Request, v: str, listing_id: int) -> str:
    """♡ Save / ♥ Saved toggle. Anonymous visitors get a link to sign in first. No-JS (form POST +
    redirect back), so it works everywhere."""
    email = portal_email(request)
    back = f"/listing/{v}/{listing_id}"
    if not email:
        return (f"<a href='/portal/login' style='{_SAVE_CSS}' title='Sign in to save'>♡ Save</a>")
    hidden = (f"<input type='hidden' name='vertical' value='{v}'>"
              f"<input type='hidden' name='id' value='{listing_id}'>"
              f"<input type='hidden' name='next' value='{html.escape(back)}'>")
    if accounts.is_saved(email, v, listing_id):
        return (f"<form method='post' action='/me/unsave' style='display:inline'>{hidden}"
                f"<button style='{_SAVE_CSS};background:var(--err);color:var(--panel)'>♥ Saved</button></form>")
    return (f"<form method='post' action='/me/save' style='display:inline'>{hidden}"
            f"<button style='{_SAVE_CSS}'>♡ Save</button></form>")


def _listing_posters_html(v: str, listing_id: int, name: str) -> str:
    """'Current posters from <business>': live posters linked to this listing."""
    try:
        from .. import business_link
        from . import posts as _posts
        rows = business_link.listing_posters(v, listing_id)
    except Exception:
        return ""
    if not rows:
        return ""
    return (f"<style>{_posts.TILE_CSS}</style><h2 style='margin-top:22px'>{html.escape(i18n.tr('bz_posters_from').format(name=name))}</h2>"
            + _posts.poster_tiles(rows, row=True))


def _pretty_phone(raw: str) -> str:
    d = "".join(ch for ch in raw or "" if ch.isdigit())
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"({d[:3]}) {d[3:6]}-{d[6:]}" if len(d) == 10 else raw


def actions_save(v: str, listing_id: int, request: Request) -> str:
    from . import cards as _cards
    email = portal_email(request) or ""
    return _cards.save_button(v, listing_id, saved=bool(email and accounts.is_saved(email, v, listing_id)),
                              email=email, back=f"/listing/{v}/{listing_id}")


def _similar_html(v: str, r: dict) -> str:
    """'Similar businesses nearby': same category, same city (else state), best-rated first."""
    from . import cards as _cards
    from .. import hours as _hours
    cols = ("id, name, address_full, city, state, lat, lng, phone, website, description, tags, languages, is_claimed, "
            "rating, rating_count, community_rating, community_rating_count, photo_url, hours_json, "
            "(is_featured AND (featured_until IS NULL OR featured_until > now())) AS is_featured")
    rows: list[dict] = []
    try:
        table = verticals._table(v)
        for where, params in ((["lower(city) = lower(%s)", "state = %s"], [r.get("city"), r.get("state")]),
                              (["state = %s"], [r.get("state")])):
            if not all(params):
                continue
            rows = db.query(f"SELECT {cols} FROM {table} WHERE deleted_at IS NULL AND is_active AND id <> %s AND "
                            + " AND ".join(where) + " ORDER BY coalesce(community_rating, rating, 0) DESC, "
                            "(photo_url IS NOT NULL) DESC LIMIT 4", [r["id"], *params])
            if rows:
                break
    except Exception:
        rows = []
    if not rows:
        return ""
    _hours.annotate(rows)
    where = r.get("city") or r.get("state") or ""
    _what = _label(v).lower() if i18n.lang() == "en" else i18n.vlabel(v, _label(v))
    return (f"<section class='lp-sec lp-similar'><h2>{html.escape(i18n.tr('l_similar').format(what=_what, where=where))}</h2>"
            + _cards.cards_grid(rows, v) + "</section>")


_LP_CSS = """
 .lp-head{display:grid;grid-template-columns:168px minmax(0,1fr);gap:22px;align-items:center;margin:8px 0 18px}
 .lp-media{width:168px;height:168px;border-radius:var(--r-xl);overflow:hidden;box-shadow:var(--shadow-2);background:var(--panel-2)}
 .lp-title h1{margin:6px 0 6px;font-size:clamp(26px,3.6vw,36px);line-height:1.15;letter-spacing:-.02em}
 .lp-meta{display:flex;flex-wrap:wrap;gap:6px 16px;align-items:center;font-size:14.5px;margin-bottom:8px}
 .lp-grid{display:grid;grid-template-columns:minmax(0,1fr) 340px;gap:26px;align-items:start}
 .lp-side{position:sticky;top:84px;display:flex;flex-direction:column;gap:14px}
 .lp-card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r-lg);padding:14px;box-shadow:var(--shadow-1)}
 .lp-contact{display:flex;flex-direction:column;gap:8px}
 .lp-btn{display:flex;align-items:center;gap:10px;border:1px solid var(--line-2);border-radius:var(--r-md);padding:11px 14px;
   color:var(--ink);font-weight:700;text-decoration:none;background:var(--panel)}
 .lp-btn:hover{border-color:var(--brand);color:var(--brand-strong);text-decoration:none}
 .lp-btn.lp-primary{background:var(--brand-fill);border-color:var(--brand-fill);color:var(--on-brand);justify-content:center}
 .lp-btn.lp-wa{color:var(--accent-ink);border-color:color-mix(in srgb,var(--accent) 45%,var(--line))}
 .lp-row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:2px}
 .lp-addr{color:var(--muted);font-size:13.5px;margin:4px 0 0}
 .lp-map{padding:0;overflow:hidden} .lp-map .imap{margin:0} .lp-map .imap summary{padding:10px 14px}
 .lp-claim p{margin:6px 0 10px;font-size:14px}
 .lp-sec{margin:26px 0} .lp-sec h2{font-size:21px;margin:0 0 10px;letter-spacing:-.01em}
 .lp-main>.lp-sec:first-child{margin-top:0}
 .lp-similar{margin-top:10px}
 .lp-bar{display:none}
 @media(max-width:900px){.lp-grid{grid-template-columns:1fr}.lp-side{position:static;order:-1}.lp-contact{display:none}}
 @media(max-width:760px){
   .lp-head{grid-template-columns:96px minmax(0,1fr);gap:14px}.lp-media{width:96px;height:96px}
   .lp-bar{display:flex;position:fixed;left:0;right:0;bottom:calc(58px + env(safe-area-inset-bottom));z-index:55;
     background:var(--panel);border-top:1px solid var(--line);box-shadow:0 -2px 12px rgba(0,0,0,.08)}
   .lp-bar a{flex:1;display:flex;flex-direction:column;align-items:center;gap:2px;padding:8px 4px;font-size:12px;font-weight:700;
     color:var(--ink-2);text-decoration:none}
   .lp-bar a.lp-primary{color:var(--brand-strong)}
   body{padding-bottom:calc(120px + env(safe-area-inset-bottom))}
   .dost-fab{display:none}
 }
"""


def listing_page(request: Request) -> HTMLResponse:
    v = request.path_params["vertical"]
    if v == "events":                          # events are date-based + agent-managed -> calendar
        try:                                   # a poster's event has its own page
            from .. import db as _db, posters as _posters
            ev = _db.query_one("SELECT post_id FROM events WHERE id = %s", (int(request.path_params["id"]),))
            p = _posters.find(ev["post_id"]) if ev and ev.get("post_id") else None
            if p:
                return RedirectResponse(_posters.path_for(p), status_code=301)
        except Exception:
            pass
        return RedirectResponse("/events", status_code=307)
    if v not in verticals.VERTICALS:
        return _page("Not found", "Unknown category.", "<h1>Not found</h1>", status=404)
    try:
        listing_id = int(request.path_params["id"])
    except (ValueError, TypeError):
        return _page("Not found", "Unknown listing.", "<h1>Not found</h1>", status=404)
    r = _fetch(v, listing_id)
    from .. import spamguard as _sg
    if r:
        r = _sg.clean(r)
    try:
        from .. import business_profile as _bp
        prof = _bp.get(v, listing_id) or {}
        if prof:
            prof = _sg.clean(prof)
        prof_pct = _bp.score(prof)["pct"] if prof else None
    except Exception:
        prof, prof_pct = {}, None
    if not r:
        return _page("Listing not found", "This listing isn't available.",
                     "<h1>Listing not found</h1><p class='muted'>It may have been removed. "
                     "<a href='/browse'>Browse the directory</a> or "
                     "<a href='/chat'>ask the assistant</a>.</p>", status=404)

    items = reviews_mod.list_for_listing(v, listing_id, limit=30)
    tr = i18n.t(request)                                    # UI labels in the visitor's language
    try:                                                   # LLM-polished description + review gist
        from .. import enrich_llm
        ai = enrich_llm.get(v, listing_id) or {}
    except Exception:
        ai = {}
    loc = ", ".join(x for x in (r.get("city"), (r["state"].upper() if r.get("state") else None)) if x)
    addr = r.get("address_full") or loc
    label = _label(v)
    directions = (f"https://www.google.com/maps/dir/?api=1&destination={r['lat']},{r['lng']}"
                  if r.get("lat") and r.get("lng") else "")

    ok = request.query_params.get("ok")
    banner = ""
    if ok == "published":
        banner = f"<div class='banner ok'>✓ {html.escape(tr['review_live'])}</div>"
    elif ok == "pending":
        banner = f"<div class='banner'>✓ {html.escape(tr['review_pending'])}</div>"
    elif ok == "suggest":
        banner = "<div class='banner ok'>✓ Thanks — we'll review your suggestion.</div>"

    from . import cards as _cards
    from .icons import icon as _ic, cat_icon as _cic
    from .. import deals as _deals
    has_deal = bool(_deals.for_listing(v, listing_id))
    badges = ""
    if r.get("is_featured"):
        badges += f"<span class='pill pill-warn'>{_ic('star', 12)}{html.escape(tr['featured'])}</span>"
    if has_deal:
        badges += f"<span class='pill pill-deal'>{_ic('ticket', 12)}Deal available</span>"
    if r.get("is_claimed"):
        badges += f"<span class='pill pill-info'>{_ic('badge-check', 12)}{html.escape(tr['owner_verified'])}</span>"
    if r.get("is_claimed") and prof.get("profile_completed_at"):
        badges += f"<span class='pill pill-info'>✓ {html.escape(i18n.tr('bz_badge'))}</span>"
    actions = ""
    if r.get("phone"):
        actions += f"<a class='qa trk' data-k='call' href='tel:{html.escape(r['phone'])}'>{_ic('phone', 16)}<span>Call</span></a>"
    if directions:
        actions += f"<a class='qa trk' data-k='directions' href='{directions}' target='_blank' rel='noopener'>{_ic('navigation', 16)}<span>Directions</span></a>"
    if r.get("website"):
        actions += f"<a class='qa trk' data-k='website' href='{html.escape(r['website'])}' rel='nofollow' target='_blank'>{_ic('external', 16)}<span>Website</span></a>"
    if prof.get("whatsapp"):
        _wa = "".join(ch for ch in prof["whatsapp"] if ch.isdigit())
        if _wa:
            actions += (f"<a class='qa trk' data-k='call' href='https://wa.me/{_wa}' target='_blank' rel='noopener'>"
                        f"{_ic('message', 16)}<span>WhatsApp</span></a>")
    _email = portal_email(request) or ""
    actions += _cards.save_button(v, listing_id, saved=bool(_email and accounts.is_saved(_email, v, listing_id)),
                                  email=_email, back=f"/listing/{v}/{listing_id}")
    from . import images as _images
    from .. import hours as _hours
    _src, _stock = _images.photo_or_stock(r, v)
    if ok == "message":
        banner = "<div class='banner ok'>✓ Your message was sent to the business.</div>"
    _open = _hours.is_open(_hours.structured_of(prof.get("hours_json"))) if prof else None
    status = ("<span class='opennow'>" + _ic('clock', 14) + " Open now</span>" if _open is True else
              "<span class='closednow'>" + _ic('clock', 14) + " Closed now</span>" if _open is False else "")
    head_media = f"<div class='lp-media' style='--c:var(--cat-{v})'>{_images.media_html(_src, r['name'], v, size='lg')}</div>"
    wa = "".join(ch for ch in (prof.get("whatsapp") or "") if ch.isdigit())
    # contact card (right column) -- the primary actions, always one tap away
    contact = "<div class='lp-card lp-contact'>"
    if r.get("phone"):
        contact += (f"<a class='lp-btn lp-primary trk' data-k='call' href='tel:{html.escape(r['phone'])}'>{_ic('phone', 17)}"
                    f"<span>{html.escape(i18n.tr('l_call').format(phone=_pretty_phone(r['phone'])))}</span></a>")
    if wa:
        contact += (f"<a class='lp-btn lp-wa trk' data-k='call' href='https://wa.me/{wa}' target='_blank' rel='noopener'>"
                    f"{_ic('message', 17)}<span>WhatsApp</span></a>")
    if directions:
        contact += (f"<a class='lp-btn trk' data-k='directions' href='{directions}' target='_blank' rel='noopener'>"
                    f"{_ic('navigation', 17)}<span>Directions</span></a>")
    if r.get("website"):
        contact += (f"<a class='lp-btn trk' data-k='website' href='{html.escape(r['website'])}' rel='nofollow' target='_blank'>"
                    f"{_ic('external', 17)}<span>Website</span></a>")
    contact += f"<a class='lp-btn' href='#message'>{_ic('mail', 17)}<span>{html.escape(i18n.tr('l_message'))}</span></a>"
    contact += f"<div class='lp-row'>{actions_save(v, listing_id, request)}{share_html(f'/listing/{v}/{listing_id}', r['name'] + ' on ' + settings.platform_name)}</div>"
    if addr:
        contact += f"<p class='lp-addr'>{_ic('map-pin', 15)} {html.escape(addr)}</p>"
    contact += "</div>"
    claim = ("" if r.get("is_claimed") else
             f"<div class='lp-card lp-claim'><b>{_ic('shield-check', 16)} {html.escape(i18n.tr('l_claim_q'))}</b>"
             f"<p class='muted'>{html.escape(i18n.tr('l_claim_sub'))}</p>"
             f"<a class='btn btn-primary' href='/claim/start/{v}/{listing_id}'>{html.escape(i18n.tr('l_claim_btn'))}</a></div>")
    side = (contact
            + "<div class='lp-card lp-map'>" + mapview.render([r | {"vertical": v}], v, title=f"Map of {r['name']}",
                                                          height=220, collapsed=False) + "</div>"
            + claim)
    main = (
        _offers_html(v, listing_id)
        + photos_mod.gallery_html(v, listing_id, r["name"])
        + f"<section class='lp-sec'><h2>{html.escape(i18n.tr('l_about'))}</h2>"
        + (f"<p>{html.escape(ai.get('description') or r.get('description') or '')}</p>"
           if (ai.get("description") or r.get("description")) else "")
        + (f"<p class='langs'>{_ic('globe', 15)} {html.escape(tr['speaks'])}: {html.escape(', '.join(r['languages']))}</p>"
           if r.get("languages") else "")
        + _features_html(r) + _trust_html(r, prof_pct) + "</section>"
        + (_PROFILE_CSS + _profile_html(v, prof) if prof else "")
        + _listing_posters_html(v, listing_id, r["name"])
        + f"<section class='lp-sec'><h2>{html.escape(tr['community_reviews'])}</h2>"
        + (f"<div class='banner'>💬 {html.escape(ai['review_summary'])}</div>" if ai.get("review_summary") else "")
        + _aspects_html(ai) + _reviews_html(items, tr) + _form_html(v, listing_id, tr) + "</section>"
        + "<div id='message'>" + _addbiz.message_form(v, listing_id, r, portal_email(request) or '') + "</div>"
        + _suggest_form(v, listing_id))
    # phones: a fixed action bar (Call / WhatsApp / Directions / Message), above the tab bar
    bar = "<nav class='lp-bar' aria-label='Contact'>"
    if r.get("phone"):
        bar += f"<a class='trk lp-primary' data-k='call' href='tel:{html.escape(r['phone'])}'>{_ic('phone', 18)}<span>Call</span></a>"
    if wa:
        bar += f"<a class='trk' data-k='call' href='https://wa.me/{wa}' target='_blank' rel='noopener'>{_ic('message', 18)}<span>WhatsApp</span></a>"
    if directions:
        bar += f"<a class='trk' data-k='directions' href='{directions}' target='_blank' rel='noopener'>{_ic('navigation', 18)}<span>Directions</span></a>"
    bar += f"<a href='#message'>{_ic('mail', 18)}<span>{html.escape(i18n.tr('l_msg_short'))}</span></a></nav>"
    body = (
        _CSS.replace('<style>', '<style>' + photos_mod.CSS + _LP_CSS)
        + f"<nav class='crumbs'><a href='/browse'>{html.escape(tr['browse'])}</a> › "
        + f"<a href='/browse/{v}'>{html.escape(label)}</a>"
        + (f" › <a href='/browse/{v}/{html.escape((r.get('state') or '').lower())}/{html.escape((r.get('city') or '').lower().replace(' ', '-'))}'>{html.escape(r['city'])}</a>" if r.get("city") and r.get("state") else "")
        + f" › {html.escape(r['name'])}</nav>"
        + banner
        + f"<section class='lp-head'>{head_media}<div class='lp-title'>"
        + f"<span class='vtag'>{_cic(v, 13)} {html.escape(label)}</span>"
        + f"<h1>{html.escape(r['name'])}</h1>"
        + "<div class='lp-meta'>"
        + (_cards.rating_html(r, tr) if (r.get('community_rating') or r.get('rating')) else f"<span class='muted'>{html.escape(i18n.tr('l_no_ratings'))}</span>")
        + status + (f"<span class='muted'>{_ic('map-pin', 14)} {html.escape(loc)}</span>" if loc else "") + "</div>"
        + (f"<div class='bc-badges'>{badges}</div>" if badges else "")
        + "</div></section>"
        + f"<div class='lp-grid'><div class='lp-main'>{main}</div><aside class='lp-side'>{side}</aside></div>"
        + _similar_html(v, r)
        + bar
        # Real per-listing analytics: a human view beacon on load + tap beacons on call/website/
        # directions (sendBeacon so it survives navigation). Feeds the owner's dashboard metrics.
        + f"<script>(function(){{var v='{v}',id={listing_id};"
          "function bx(k){try{navigator.sendBeacon('/track?v='+v+'&id='+id+'&k='+k)}catch(e){}}"
          "bx('view');document.querySelectorAll('a.trk').forEach(function(a){"
          "a.addEventListener('click',function(){bx(a.dataset.k)})});})();</script>")
    facet = seo.primary_facet(r)
    # NOT pre-escaped: _page() html.escape()s the whole `desc` string once, same as the rest of it.
    facet_clause = f" {facet}." if facet else ""
    desc = (f"{r['name']} — Indian {label} in {loc}.{facet_clause} Read community reviews and ratings, "
            "contact details, and share your own experience.")
    return _page(f"{r['name']} · {label} · {settings.platform_name}", desc, body,
                 jsonld=_jsonld(v, r, items), canonical=f"{settings.public_web_url.rstrip('/')}/listing/{v}/{listing_id}",
                 image=r.get("photo_url") or "")


def _err(vertical: str, listing_id: int, msg: str) -> HTMLResponse:
    return _page("Review", msg,
                 f"<h1 class='err' style='color:var(--err)'>{html.escape(msg)}</h1>"
                 f"<p><a href='/listing/{vertical}/{listing_id}'>&#8592; Back to the listing</a></p>",
                 status=400)


async def review_post(request: Request) -> HTMLResponse:
    v = request.path_params["vertical"]
    try:
        listing_id = int(request.path_params["id"])
    except (ValueError, TypeError):
        return _page("Not found", "Unknown listing.", "<h1>Not found</h1>", status=404)
    if v not in reviews_mod.REVIEWABLE or reviews_mod._listing(v, listing_id) is None:
        return _page("Listing not found", "This listing isn't available.",
                     "<h1>Listing not found</h1>", status=404)

    form = await request.form()
    if (form.get("website") or "").strip():        # honeypot: bots fill it -> silently accept
        return RedirectResponse(f"/listing/{v}/{listing_id}?ok=pending", status_code=303)
    if not (form.get("rating") or "").strip():
        return _err(v, listing_id, "Please choose a star rating (1 to 5).")
    if not verify_captcha(form):
        return _err(v, listing_id, "The captcha answer was incorrect.")

    ip = request.client.host if request.client else None
    if ip and reviews_mod.recent_for_ip(ip, listing_id) >= 1:
        return _err(v, listing_id, "You've already reviewed this listing — thank you!")
    if ip and reviews_mod.ip_count_today(ip) >= settings.reviews_per_ip_per_day:
        return _err(v, listing_id, "You've submitted several reviews today. Please try again tomorrow.")

    res = reviews_mod.submit(v, listing_id, form.get("rating"), body=form.get("body") or "",
                             name=form.get("name") or "", ip=ip, source="web")
    if not res.get("ok"):
        msg = {"bad_rating": "Please choose a rating from 1 to 5 stars.",
               "reviews_disabled": "Reviews are currently turned off.",
               "listing_not_found": "This listing isn't available."}.get(
                   res.get("error"), "Sorry, we couldn't save your review. Please try again.")
        return _err(v, listing_id, msg)
    return RedirectResponse(f"/listing/{v}/{listing_id}?ok={res['status']}", status_code=303)


async def suggest_post(request: Request) -> HTMLResponse:
    """Crowdsourced correction -> the admin inbox (Admin → Messages). Same honeypot + captcha as the
    contact/review forms. Reuses inbox.create_message so it needs no new table or moderation flow."""
    from .. import inbox
    v = request.path_params["vertical"]
    try:
        listing_id = int(request.path_params["id"])
    except (ValueError, TypeError):
        return _page("Not found", "Unknown listing.", "<h1>Not found</h1>", status=404)
    if v not in verticals.VERTICALS:
        return _page("Not found", "Unknown category.", "<h1>Not found</h1>", status=404)
    r = _fetch(v, listing_id)
    if not r:
        return _page("Listing not found", "This listing isn't available.",
                     "<h1>Listing not found</h1>", status=404)

    form = await request.form()
    if (form.get("website") or "").strip():            # honeypot -> silently accept
        return RedirectResponse(f"/listing/{v}/{listing_id}?ok=suggest", status_code=303)
    body = (form.get("body") or "").strip()
    if not body:
        return _err(v, listing_id, "Please describe what should be fixed.")
    if not verify_captcha(form):
        return _err(v, listing_id, "The captcha answer was incorrect.")

    base = settings.public_web_url.rstrip("/")
    subject = f"Edit suggestion: {r['name']} [{base}/listing/{v}/{listing_id}]"
    ip = request.client.host if request.client else None
    try:
        inbox.create_message("(edit suggestion)", form.get("email") or "", subject, body, ip)
    except Exception:
        pass
    return RedirectResponse(f"/listing/{v}/{listing_id}?ok=suggest", status_code=303)


routes = [
    Route("/listing/{vertical}/{id}", listing_page, methods=["GET"]),
    Route("/listing/{vertical}/{id}/review", review_post, methods=["POST"]),
    Route("/listing/{vertical}/{id}/suggest", suggest_post, methods=["POST"]),
]
