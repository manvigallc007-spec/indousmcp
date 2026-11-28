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


def business_card(r: dict, v: str | None = None, *, tr: dict | None = None, rank: int | None = None,
                  has_deal: bool = False, saved: bool = False, email: str = "", back: str = "",
                  show_vertical: bool = False) -> str:
    """One listing as a card. `r` is a row from any vertical table (plus optional distance_miles,
    open_now from hours.annotate, is_featured, is_claimed)."""
    tr = tr or {}
    v = v or r.get("vertical") or "restaurants"
    href = f"/listing/{v}/{r['id']}"
    name = _esc(r.get("name") or "")
    loc = ", ".join(x for x in ((r.get("city") or "").title(), (r.get("state") or "").upper()) if x)
    addr = (r.get("address_full") or "").strip() or loc

    from . import images
    src, stock = images.photo_or_stock(r, v)
    photo = (f"<img src='{_esc(src)}' alt='' loading='lazy'{' class=stock' if stock else ''} "
             "onerror=\"this.parentNode.classList.add('nophoto');this.remove()\">" if src else "")
    media = (f"<a class='bc-media{'' if photo else ' nophoto'}' href='{href}' tabindex='-1' aria-hidden='true' "
             f"style='--c:var(--cat-{v})'>{photo}<span class='bc-ph'>{cat_icon(v, 28)}</span></a>")

    badges = ""
    if r.get("is_featured"):
        badges += f"<span class='pill pill-warn'>{icon('star', 12)}{_esc(tr.get('featured', 'Featured'))}</span>"
    if has_deal:
        badges += f"<span class='pill pill-deal'>{icon('ticket', 12)}Deal</span>"
    if r.get("is_claimed"):
        badges += f"<span class='pill pill-info'>{icon('badge-check', 12)}{_esc(tr.get('owner_verified', 'Owner-verified'))}</span>"

    status = []
    if r.get("open_now") is True:
        status.append(f"<span class='opennow'>{icon('clock', 13)} Open now</span>")
    elif r.get("open_now") is False:
        status.append(f"<span class='closednow'>{icon('clock', 13)} Closed</span>")
    if r.get("distance_miles") is not None:
        status.append(f"<span>{icon('map-pin', 13)} {float(r['distance_miles']):.1f} mi</span>")
    if show_vertical:
        status.append(f"<span class='vtag'>{_esc(verticals.VERTICALS.get(v, {}).get('label', v))}</span>")

    if r.get("lat") and r.get("lng"):
        directions = f"https://www.google.com/maps/dir/?api=1&destination={r['lat']},{r['lng']}"
    elif addr:
        directions = "https://www.google.com/maps/search/?api=1&query=" + quote(f"{r.get('name') or ''} {addr}")
    else:
        directions = ""
    actions = ""
    if r.get("phone"):
        actions += f"<a class='qa' href='tel:{_esc(r['phone'])}'>{icon('phone', 16)}<span>Call</span></a>"
    if directions:
        actions += (f"<a class='qa' href='{_esc(directions)}' target='_blank' rel='noopener'>{icon('navigation', 16)}"
                    "<span>Directions</span></a>")
    if r.get("website"):
        actions += (f"<a class='qa' href='{_esc(r['website'])}' target='_blank' rel='nofollow noopener'>{icon('external', 16)}"
                    "<span>Website</span></a>")
    actions += save_button(v, int(r["id"]), saved=saved, email=email, back=back or href)

    feats = tagsmod.for_display(r.get("tags"), limit=4) if r.get("tags") else []
    chips = ("<div class='bc-chips'>" + "".join(f"<span class='fchip'>{_esc(x)}</span>" for x in feats) + "</div>") if feats else ""
    desc = (r.get("description") or "").strip()
    desc_html = f"<p class='bc-desc'>{_esc(desc[:150])}{'…' if len(desc) > 150 else ''}</p>" if desc else ""
    langs = (f"<div class='bc-langs'>{icon('globe', 13)} {_esc(', '.join(r['languages'][:4]))}</div>"
             if r.get("languages") else "")
    rank_html = f"<span class='bc-rank'>{rank}</span>" if rank else ""

    return (
        f"<article class='bcard'>{media}<div class='bc-body'>"
        f"<div class='bc-top'><h3><a href='{href}'>{rank_html}{name}</a></h3>{rating_html(r, tr)}</div>"
        + (f"<div class='bc-badges'>{badges}</div>" if badges else "")
        + f"<div class='bc-meta'>{' · '.join(status + ([_esc(addr)] if addr else []))}</div>"
        + desc_html + langs + chips
        + f"<div class='bc-actions'>{actions}</div>"
        "</div></article>")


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


CSS = """
 .bgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px;margin:12px 0}
 .bcard{display:flex;flex-direction:column;background:var(--panel);border:1px solid var(--line);border-radius:var(--r-xl);
   overflow:hidden;box-shadow:var(--shadow-1);transition:.15s}
 .bcard:hover{transform:translateY(-2px);box-shadow:var(--shadow-3)}
 .bc-media{display:block;position:relative;aspect-ratio:16/9;background:color-mix(in srgb,var(--c) 10%,var(--panel-2));overflow:hidden}
 .bc-media img{width:100%;height:100%;object-fit:cover;display:block}
 .bc-media img.stock{filter:saturate(.85) brightness(.92)}
 .bc-ph{display:none;position:absolute;inset:0;place-items:center;color:var(--c);opacity:.8}
 .bc-media.nophoto .bc-ph{display:grid}
 .bc-body{padding:12px 14px 12px;display:flex;flex-direction:column;gap:6px;flex:1}
 .bc-top{display:flex;justify-content:space-between;gap:10px;align-items:flex-start}
 .bc-top h3{margin:0;font-size:16.5px;line-height:1.3;letter-spacing:-.01em}
 .bc-top h3 a{color:var(--ink)} .bc-top h3 a:hover{color:var(--brand-strong);text-decoration:none}
 .bc-rank{display:inline-grid;place-items:center;min-width:22px;height:22px;border-radius:7px;background:var(--brand-tint);
   color:var(--brand-ink);font-size:12.5px;font-weight:800;margin-right:7px;vertical-align:2px;padding:0 5px}
 .rate{display:inline-flex;align-items:center;gap:5px;font-size:13.5px;white-space:nowrap;color:var(--ink-2)}
 .rate b{color:var(--ink)}
 .stars{--p:0%;position:relative;display:inline-block;font-size:13px;line-height:1;color:var(--line-2);letter-spacing:1px}
 .stars-on{position:absolute;left:0;top:0;width:var(--p);overflow:hidden;white-space:nowrap;color:var(--star)}
 .bc-badges{display:flex;flex-wrap:wrap;gap:6px}
 .bc-badges .pill{padding:3px 8px;font-size:11.5px}
 .bc-meta{color:var(--muted);font-size:13px;display:flex;flex-wrap:wrap;gap:4px 6px;align-items:center}
 .bc-meta .ic{vertical-align:-2px}
 .opennow{color:var(--ok);font-weight:700} .closednow{color:var(--muted);font-weight:600}
 .bc-desc{margin:0;color:var(--ink-2);font-size:13.5px;line-height:1.45}
 .bc-langs{color:var(--accent-ink);font-size:12.5px;font-weight:600}
 .bc-chips{display:flex;flex-wrap:wrap;gap:5px}
 .fchip{background:var(--panel-2);border:1px solid var(--line);border-radius:999px;padding:2px 9px;font-size:12px;color:var(--ink-2)}
 .bc-actions{display:flex;flex-wrap:wrap;gap:6px;margin-top:auto;padding-top:8px;border-top:1px solid var(--line-3)}
 .qa-form{display:contents}
 .qa{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line-2);background:var(--panel);color:var(--ink-2);
   border-radius:var(--r-pill);padding:6px 11px;font:inherit;font-size:13px;font-weight:700;text-decoration:none;cursor:pointer;line-height:1}
 .qa:hover{border-color:var(--brand);color:var(--brand-strong);text-decoration:none}
 .qa-save{margin-left:auto} .qa-save.is-on{background:var(--err-tint);color:var(--err);border-color:transparent}
 .qa-save.is-on .ic{fill:currentColor}
 .vtag{font-size:12px;font-weight:600;color:var(--muted);background:var(--panel-2);border-radius:999px;padding:2px 9px}
 @media(max-width:560px){.bgrid{grid-template-columns:1fr}.bc-media{aspect-ratio:2/1}}
"""
