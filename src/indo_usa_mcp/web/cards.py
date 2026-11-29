"""The business card: one component for browse pages, search results and the home page.

Order of information on the card follows what the user asked for: photo · name · rating · open now /
distance · badges (Deal · Owner-verified · Featured) · quick actions (Call · Directions · Website ·
Save). Everything is server-rendered; the Save button is a plain form so it works without JS and
sends anonymous visitors to sign in.
"""

from __future__ import annotations

import html
from urllib.parse import quote

from .. import tags as tagsmod, verticals
from . import i18n, shell
from .icons import cat_icon, icon

_esc = lambda s: html.escape(str(s), quote=True) if s not in (None, "") else ""  # noqa: E731


def _stars(value: float) -> str:
    """★★★★☆ with the fractional star rendered by width, so 4.3 looks like 4.3."""
    v = max(0.0, min(5.0, float(value)))
    pct = round(v / 5 * 100)
    return (f"<span class='stars' style='--p:{pct}%' aria-hidden='true'><span>★★★★★</span>"
            f"<span class='stars-on'>★★★★★</span></span>")


def rating_html(r: dict, tr: dict | None = None) -> str:
    """Community rating first (first-party), web rating as the fallback. '' when neither."""
    tr = tr or {}
    if r.get("community_rating"):
        n = r.get("community_rating_count") or 0
        return (f"<span class='rate'>{_stars(r['community_rating'])}<b>{float(r['community_rating']):.1f}</b>"
                f"<span class='muted'>({n})</span></span>")
    if r.get("rating"):
        n = r.get("rating_count")
        return (f"<span class='rate'>{_stars(r['rating'])}<b>{float(r['rating']):.1f}</b>"
                + (f"<span class='muted'>({n})</span>" if n else "") + "</span>")
    return ""


def save_button(v: str, listing_id: int, *, saved: bool, email: str, back: str) -> str:
    if not email:
        nxt = quote(back, safe="/?=&")
        return (f"<a class='qa qa-save' href='/login?next={nxt}' title='{_esc(i18n.tr('nav_sign_in'))}'>"
                f"{icon('heart', 16)}<span>Save</span></a>")
    hidden = (f"<input type='hidden' name='vertical' value='{_esc(v)}'><input type='hidden' name='id' value='{listing_id}'>"
              f"<input type='hidden' name='next' value='{_esc(back)}'>")
    if saved:
        return (f"<form method='post' action='/me/unsave' class='qa-form'>{hidden}"
                f"<button class='qa qa-save is-on' title='Saved'>{icon('heart', 16)}<span>Saved</span></button></form>")
    return (f"<form method='post' action='/me/save' class='qa-form'>{hidden}"
            f"<button class='qa qa-save' title='Save'>{icon('heart', 16)}<span>Save</span></button></form>")


_BOILERPLATE_RE = None


def _real_desc(r: dict) -> str:
    """The description only when it says something: generated '<Name> is an Indian restaurant in
    <City>. Cuisine: …' lines are dropped (the chips already say it)."""
    import re
    global _BOILERPLATE_RE
    if _BOILERPLATE_RE is None:
        _BOILERPLATE_RE = re.compile(r"^.{0,120}? is (?:an? |the )?(?:indian|hindu|sikh|jain|south asian|desi)?\s?[a-z &/-]{0,40}"
                                     r"(?:restaurant|grocery|store|temple|shop|salon|studio|bakery|clinic|dentist|"
                                     r"practice|office|organization|association|event|business|service)", re.I)
    d = (r.get("description") or "").strip()
    if not d or _BOILERPLATE_RE.match(d):
        return ""
    return d


def business_card(r: dict, v: str | None = None, *, tr: dict | None = None, rank: int | None = None,
                  has_deal: bool = False, saved: bool = False, email: str = "", back: str = "",
                  show_vertical: bool = False) -> str:
    """One listing as a Sulekha-style row: photo/logo (or monogram) on the left; name, rating, badges,
    open-now/distance/address and a line of chips in the middle; one primary action (Call) plus icon
    actions on the right (stacked under the body on phones)."""
    from . import images
    from .. import spamguard
    r = spamguard.clean(r)
    tr = tr or {}
    v = v or r.get("vertical") or "restaurants"
    href = f"/listing/{v}/{r['id']}"
    name = _esc(r.get("name") or "")
    loc = ", ".join(x for x in ((r.get("city") or "").title(), (r.get("state") or "").upper()) if x)
    addr = (r.get("address_full") or "").strip() or loc

    src, _stock = images.photo_or_stock(r, v)
    media = (f"<a class='bc-media' href='{href}' tabindex='-1' aria-hidden='true' style='--c:var(--cat-{v})'>"
             f"{images.media_html(src, r.get('name'), v)}</a>")

    badges = ""
    if r.get("is_featured"):
        badges += f"<span class='pill pill-warn'>{icon('star', 12)}{_esc(tr.get('featured', 'Featured'))}</span>"
    if r.get("is_claimed"):
        badges += f"<span class='pill pill-info'>{icon('badge-check', 12)}{_esc(tr.get('owner_verified') or i18n.tr('c_verified'))}</span>"
    if has_deal:
        badges += f"<span class='pill pill-deal'>{icon('ticket', 12)}{_esc(i18n.tr('c_deal'))}</span>"
    if r.get("profile_complete") or (r.get("profile_completed_at") and r.get("is_claimed")):
        badges += f"<span class='pill pill-ok'>{icon('check', 12)}{_esc(i18n.tr('c_complete'))}</span>"

    meta = []
    if show_vertical:
        meta.append(f"<span class='vtag'>{_esc(i18n.vlabel(v, verticals.VERTICALS.get(v, {}).get('label', v)))}</span>")
    if r.get("open_now") is True:
        meta.append(f"<span class='opennow'>{icon('clock', 13)} {_esc(i18n.tr('c_open'))}</span>")
    elif r.get("open_now") is False:
        meta.append(f"<span class='closednow'>{icon('clock', 13)} {_esc(i18n.tr('c_closed'))}</span>")
    if r.get("distance_miles") is not None:
        meta.append(f"<span>{icon('navigation', 13)} {float(r['distance_miles']):.1f} mi</span>")

    if r.get("lat") and r.get("lng"):
        directions = f"https://www.google.com/maps/dir/?api=1&destination={r['lat']},{r['lng']}"
    elif addr:
        directions = "https://www.google.com/maps/search/?api=1&query=" + quote(f"{r.get('name') or ''} {addr}")
    else:
        directions = ""
    t_dir, t_web = _esc(i18n.tr("c_directions")), _esc(i18n.tr("c_website"))
    primary = (f"<a class='bc-call' href='tel:{_esc(r['phone'])}'>{icon('phone', 16)}<span>{_esc(i18n.tr('c_call'))}</span></a>"
               if r.get("phone") else f"<a class='bc-call bc-view' href='{href}'>{icon('arrow-right', 16)}"
                                      f"<span>{_esc(i18n.tr('c_view'))}</span></a>")
    icons_ = ""
    if directions:
        icons_ += (f"<a class='qa qa-ic' href='{_esc(directions)}' target='_blank' rel='noopener' title='{t_dir}' "
                   f"aria-label='{t_dir}'>{icon('navigation', 16)}<span>{t_dir}</span></a>")
    if r.get("website"):
        icons_ += (f"<a class='qa qa-ic' href='{_esc(r['website'])}' target='_blank' rel='nofollow noopener' title='{t_web}' "
                   f"aria-label='{t_web}'>{icon('external', 16)}<span>{t_web}</span></a>")
    icons_ += save_button(v, int(r["id"]), saved=saved, email=email, back=back or href)

    feats = tagsmod.for_display(r.get("tags"), limit=3) if r.get("tags") else []
    if not feats and r.get("languages"):
        feats = [", ".join(r["languages"][:3])]
    desc = _real_desc(r)
    line = (f"<p class='bc-desc'>{_esc(desc[:140])}{'…' if len(desc) > 140 else ''}</p>" if desc else
            ("<div class='bc-chips'>" + "".join(f"<span class='fchip'>{_esc(x)}</span>" for x in feats) + "</div>"
             if feats else ""))
    rank_html = f"<span class='bc-rank'>{rank}</span>" if rank else ""

    return (
        f"<article class='bcard'>{media}<div class='bc-body'>"
        f"<div class='bc-top'><h3><a href='{href}'>{rank_html}{name}</a></h3></div>"
        f"<div class='bc-line'>{rating_html(r, tr)}{''.join(meta)}</div>"
        + (f"<div class='bc-badges'>{badges}</div>" if badges else "")
        + (f"<div class='bc-addr'>{icon('map-pin', 13)} {_esc(addr)}</div>" if addr else "")
        + line
        + f"</div><div class='bc-actions'>{primary}<div class='bc-ics'>{icons_}</div></div></article>")


def cards_grid(rows: list[dict], v: str | None, *, tr: dict | None = None, numbered: bool = False,
               back: str = "", show_vertical: bool = False) -> str:
    """A results list. Looks up deal + saved state once per vertical, not per row."""
    from .. import accounts, deals
    email = shell.viewer().get("email", "")
    deal_ids: dict[str, set[int]] = {}
    saved: dict[str, set[int]] = {}
    out = ""
    for i, r in enumerate(rows, 1):
        rv = v or r.get("vertical") or "restaurants"
        if rv not in deal_ids:
            deal_ids[rv] = deals.listing_ids_with_deals(rv)
            saved[rv] = accounts.saved_ids(email, rv) if email else set()
        out += business_card(r, rv, tr=tr, rank=i if numbered else None, has_deal=int(r["id"]) in deal_ids[rv],
                             saved=int(r["id"]) in saved[rv], email=email, back=back, show_vertical=show_vertical)
    return f"<div class='bgrid'>{out}</div>"


from . import images as _images  # noqa: E402  (placeholder/monogram styles travel with the card)

CSS = """
 .bgrid{display:flex;flex-direction:column;gap:12px;margin:12px 0}
 .bcard{display:grid;grid-template-columns:112px minmax(0,1fr) auto;gap:16px;align-items:center;background:var(--panel);
   border:1px solid var(--line);border-radius:var(--r-lg);padding:12px;box-shadow:var(--shadow-1);transition:box-shadow .15s,border-color .15s}
 .bcard:hover{box-shadow:var(--shadow-3);border-color:var(--line-2)}
 .bc-media{display:block;width:112px;height:112px;border-radius:var(--r-md);overflow:hidden;background:var(--panel-2);text-decoration:none}
 .bc-body{display:flex;flex-direction:column;gap:5px;min-width:0}
 .bc-top h3{margin:0;font-size:17px;line-height:1.3;letter-spacing:-.01em}
 .bc-top h3 a{color:var(--ink)} .bc-top h3 a:hover{color:var(--brand-strong);text-decoration:none}
 .bc-rank{display:inline-grid;place-items:center;min-width:22px;height:22px;border-radius:7px;background:var(--brand-tint);
   color:var(--brand-ink);font-size:12.5px;font-weight:800;margin-right:8px;vertical-align:2px;padding:0 5px}
 .bc-line{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:center;font-size:13.5px;color:var(--ink-2)}
 .rate{display:inline-flex;align-items:center;gap:5px;font-size:13.5px;white-space:nowrap;color:var(--ink-2)}
 .rate b{color:var(--ink)}
 .stars{--p:0%;position:relative;display:inline-block;font-size:13px;line-height:1;color:var(--line-2);letter-spacing:1px}
 .stars-on{position:absolute;left:0;top:0;width:var(--p);overflow:hidden;white-space:nowrap;color:var(--star)}
 .bc-badges{display:flex;flex-wrap:wrap;gap:6px}
 .bc-badges .pill{padding:2px 8px;font-size:11.5px}
 .bc-addr{color:var(--muted);font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
 .bc-addr .ic,.bc-line .ic{vertical-align:-2px}
 .opennow{color:var(--ok);font-weight:700} .closednow{color:var(--muted);font-weight:600}
 .bc-desc{margin:0;color:var(--ink-2);font-size:13.5px;line-height:1.45;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
 .bc-chips{display:flex;flex-wrap:wrap;gap:5px}
 .fchip{background:var(--panel-2);border:1px solid var(--line);border-radius:999px;padding:2px 9px;font-size:12px;color:var(--ink-2)}
 .bc-actions{display:flex;flex-direction:column;gap:8px;align-items:stretch;min-width:150px}
 .bc-call{display:inline-flex;align-items:center;justify-content:center;gap:8px;background:var(--brand-fill);color:var(--on-brand);
   border-radius:var(--r-md);padding:10px 16px;font-weight:800;font-size:14.5px;text-decoration:none}
 .bc-call:hover{filter:brightness(1.06);text-decoration:none}
 .bc-call.bc-view{background:var(--panel);color:var(--brand-strong);border:1.5px solid var(--brand)}
 .bc-call.bc-view:hover{background:var(--brand-tint)}
 .bc-ics{display:flex;gap:6px;justify-content:center}
 .qa-form{display:contents}
 .qa{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line-2);background:var(--panel);color:var(--ink-2);
   border-radius:var(--r-pill);padding:6px 11px;font:inherit;font-size:13px;font-weight:700;text-decoration:none;cursor:pointer;line-height:1}
 .qa:hover{border-color:var(--brand);color:var(--brand-strong);text-decoration:none}
 .bc-ics .qa{width:40px;height:40px;padding:0;justify-content:center;border-radius:var(--r-md)}
 .bc-ics .qa span{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
 .qa-save.is-on{background:var(--err-tint);color:var(--err);border-color:transparent}
 .qa-save.is-on .ic{fill:currentColor}
 .vtag{font-size:12px;font-weight:700;color:var(--ink-2);background:var(--panel-2);border-radius:999px;padding:2px 9px}
 @media(max-width:640px){
   .bcard{grid-template-columns:92px minmax(0,1fr);gap:12px;align-items:start}
   .bc-media{width:92px;height:92px}
   .bc-actions{grid-column:1/-1;flex-direction:row;min-width:0}
   .bc-call{flex:1}
   .bc-addr{white-space:normal}
 }
""" + _images.PH_CSS + _images.MONO_CSS
