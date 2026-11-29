"""Add or claim your business — search first, then claim what's there or add what isn't.

  /add-business                 step 1 (public): "Find your business" — name + city. Matches show
                                "This is mine" (→ claim) and there is always "Not listed? Add it".
  /add-business/new             step 2 (signed in): category + basics → we pre-fill from public
                                sources → the owner checks → confirm. Clean, complete, clearly-Indian
                                listings go LIVE immediately and are owned by the account; anything
                                else waits for a human.
  /claim/start/{v}/{id}         (signed in) how to prove ownership: instantly if the account email is
                                on the business's own domain; a link to the on-file email; or upload
                                proof for admin review.
  /listing/{v}/{id}/message     a customer writes to the business (lead) — see ownership.send_message.

Everything about deals still points at dealsbanana.com; owners post offers there.
"""

from __future__ import annotations

import time
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from .. import db, onboard, ownership, submissions, verticals
from ..config import settings
from . import i18n, shell
from .auth import portal_email, verify_captcha
from .common import _page, captcha_field, esc, state_select
from .icons import cat_icon, icon
from .landing import parse_where

_CSS = """
 .ab-hero{text-align:center;max-width:720px;margin:10px auto 22px}
 .ab-hero h1{font-size:clamp(26px,3.6vw,38px)} .ab-hero p{color:var(--ink-2);font-size:16.5px;margin:0 auto 18px;max-width:560px}
 .ab-steps{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:18px auto 0;max-width:760px}
 .ab-steps div{background:var(--panel);border:1px solid var(--line);border-radius:var(--r-lg);padding:12px 14px;font-size:13.5px;color:var(--ink-2);display:flex;gap:10px;align-items:flex-start;text-align:left}
 .ab-steps .ic{color:var(--accent);flex:0 0 auto;margin-top:2px} .ab-steps b{display:block;color:var(--ink)}
 .ab-form{display:flex;gap:8px;max-width:720px;margin:0 auto;flex-wrap:wrap}
 .ab-form label{flex:1 1 220px;display:flex;align-items:center;gap:8px;background:var(--panel);border:1.5px solid var(--line-2);border-radius:var(--r-md);padding:0 12px;color:var(--muted)}
 .ab-form label:focus-within{border-color:var(--brand);box-shadow:0 0 0 4px var(--ring)}
 .ab-form input{flex:1;border:0;background:none;font:inherit;font-size:15px;padding:13px 0;color:var(--ink);outline:0;min-width:0}
 .ab-form .btn{flex:0 0 auto}
 .match{display:flex;align-items:center;gap:14px;padding:14px 16px;margin:10px 0}
 .match img,.match .ph{width:56px;height:56px;border-radius:12px;object-fit:cover;background:var(--panel-2);display:grid;place-items:center;color:var(--muted);flex:0 0 auto}
 .match .mt{flex:1;min-width:0} .match .mt b{display:block;font-size:16px} .match .mt .muted{font-size:13px}
 .match .btn{flex:0 0 auto}
 .notlisted{display:flex;align-items:center;gap:14px;padding:16px 18px;margin:18px 0;border-style:dashed}
 .notlisted .ic{color:var(--brand-strong)} .notlisted b{display:block}
 .opt{display:flex;gap:14px;padding:16px 18px;margin:12px 0}
 .opt .oi{width:42px;height:42px;border-radius:12px;display:grid;place-items:center;background:var(--brand-tint);color:var(--brand-ink);flex:0 0 auto}
 .opt .ob{flex:1} .opt h3{margin:0 0 4px;font-size:16px} .opt p{margin:0 0 10px;color:var(--ink-2);font-size:14px}
 .opt.rec{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-tint)} .opt.rec .oi{background:var(--accent-tint);color:var(--accent-ink)}
 .opt input[type=file],.opt textarea{display:block;width:100%;margin:6px 0 10px;font:inherit;font-size:14px;padding:9px;border:1.5px solid var(--line-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink)}
 .vf{max-width:720px}
 .vf label{display:block;font-size:13.5px;font-weight:600;color:var(--ink-3);margin-top:10px}
 .vf input:not([type=hidden]),.vf select{width:100%;padding:11px 12px;margin:6px 0 4px;border:1.5px solid var(--line-2);border-radius:var(--r-md);font:inherit;font-size:15px;background:var(--panel);color:var(--ink)}
 .vf input:focus,.vf select:focus{outline:0;border-color:var(--brand);box-shadow:0 0 0 4px var(--ring)}
 .vf .two{display:grid;grid-template-columns:1fr 1fr;gap:12px}
 @media(max-width:700px){.notlisted .btn{display:none}.ab-steps{grid-template-columns:1fr}.vf .two{grid-template-columns:1fr}.ab-form .btn{flex:1 1 100%}}
"""

_RATE: dict[str, list[float]] = {}


def _rate_ok(ip: str, limit: int = 20, window: int = 3600) -> bool:
    now = time.time()
    w = [t for t in _RATE.get(ip, []) if now - t < window]
    if len(w) >= limit:
        _RATE[ip] = w
        return False
    w.append(now)
    _RATE[ip] = w
    return True


def _ip(request: Request) -> str:
    from .geoip import client_ip
    return client_ip(request) or "?"


# ------------------------------------------------------------------------------- step 1: find
def _search(name: str, city: str, state: str, limit: int = 8) -> list[dict]:
    """Likely matches for a business name near a city, across every vertical."""
    try:
        res = verticals.search_all(name, city=city or None, state=state or None, limit=limit)
        rows = res.get("results", [])
    except Exception:
        rows = []
    if len(rows) < 3:                                    # loose name match as a fallback
        for v, cfg in verticals.VERTICALS.items():
            if v == "events":
                continue
            try:
                extra = db.query(
                    f"SELECT id, name, city, state, photo_url, is_claimed, address_full FROM {cfg['table']} "
                    f"WHERE deleted_at IS NULL AND is_active AND name ILIKE %s"
                    + (" AND lower(state) = lower(%s)" if state else "") + " LIMIT 3",
                    [f"%{name}%"] + ([state] if state else []))
            except Exception:
                continue
            for r in extra:
                r["vertical"] = v
                if not any(x.get("vertical") == v and x["id"] == r["id"] for x in rows):
                    rows.append(r)
    return rows[:limit]


def find_page(request: Request) -> HTMLResponse:
    qp = request.query_params
    name = (qp.get("name") or "").strip()
    where = (qp.get("where") or "").strip()
    city, state = parse_where(where) if where else ("", "")
    v = shell.viewer()
    if not where and v.get("city"):
        where = f"{v['city']}, {v['state']}"
    hero = (
        "<section class='ab-hero'>"
        f"<span class='pill pill-ok'>{icon('badge-check', 12)}Free · takes two minutes</span>"
        f"<h1>{esc(i18n.tr('nav_add_business'))}</h1>"
        f"<p>Reach the Indian community across the USA — in search, on the map, in {esc(settings.assistant_name)}'s answers "
        "and in AI assistants. First, let's see if your business is already listed.</p>"
        "<form class='ab-form' method='get' action='/add-business'>"
        f"<label>{icon('building', 18)}<input name='name' value='{esc(name)}' placeholder='Business name' required autofocus></label>"
        f"<label>{icon('map-pin', 18)}<input name='where' value='{esc(where)}' placeholder='City, ST'></label>"
        f"<button class='btn btn-primary' type='submit'>{icon('search', 16)}Find my business</button></form>"
        "<div class='ab-steps'>"
        f"<div>{icon('search', 18)}<span><b>1. Find or add</b>Search for your business; claim it or add a new listing.</span></div>"
        f"<div>{icon('shield-check', 18)}<span><b>2. Verify</b>Instant with a business email, or a link to the email on file, or upload proof.</span></div>"
        f"<div>{icon('sparkles', 18)}<span><b>3. Manage</b>Photos, hours, menu, replies to reviews, customer messages, stats.</span></div>"
        "</div></section>")
    results = ""
    if name:
        rows = _search(name, city, state)
        items = ""
        for r in rows:
            rv = r.get("vertical") or "restaurants"
            loc = ", ".join(x for x in ((r.get("city") or "").title(), (r.get("state") or "").upper()) if x)
            img = (f"<img src='{esc(r['photo_url'])}' alt='' onerror='this.remove()'>" if r.get("photo_url")
                   else f"<span class='ph'>{cat_icon(rv, 24)}</span>")
            cta = ("<span class='pill pill-info'>Already claimed</span>" if r.get("is_claimed") else
                   f"<a class='btn btn-primary btn-sm' href='/claim/start/{rv}/{r['id']}'>This is mine {icon('arrow-right', 14)}</a>")
            items += (f"<div class='card match'>{img}<div class='mt'><b>{esc(r['name'])}</b>"
                      f"<span class='muted'>{esc(verticals.VERTICALS.get(rv, {}).get('label', rv))} · {esc(r.get('address_full') or loc)}</span></div>{cta}</div>")
        q = f"?name={quote(name)}&city={quote(city)}&state={quote(state)}"
        notlisted = (f"<a class='card notlisted' href='/add-business/new{q}'>{icon('plus', 26)}<div><b>Not listed? Add “{esc(name)}”</b>"
                     f"<span class='muted'>Create a new listing{' in ' + esc(city) if city else ''} — we'll pre-fill what we can find.</span></div>"
                     f"<span class='btn btn-ghost btn-sm'>Add it {icon('arrow-right', 14)}</span></a>")
        heading = (f"<h2 style='font-size:19px;margin:6px 0 2px'>{len(rows)} possible match{'es' if len(rows) != 1 else ''} for “{esc(name)}”"
                   + (f" near {esc(city)}" if city else "") + "</h2>" if rows else
                   f"<h2 style='font-size:19px;margin:6px 0 2px'>We couldn't find “{esc(name)}”{' near ' + esc(city) if city else ''}</h2>")
        results = f"<section style='max-width:760px;margin:0 auto'>{heading}{items}{notlisted}</section>"
    return shell.page(i18n.tr("nav_add_business"), hero + results, css=_CSS, active="/add-business",
                      desc="List your Indian business free on Namaste America — claim an existing listing or add a new one.",
                      canonical=settings.public_web_url.rstrip("/") + "/add-business")


# ------------------------------------------------------------------------------- step 2: add
def _need_login(request: Request):
    email = portal_email(request)
    if email:
        return email, None
    nxt = str(request.url.path) + (("?" + str(request.url.query)) if request.url.query else "")
    return None, RedirectResponse(f"/signup?next={quote(nxt, safe='/?=&')}", status_code=303)


def new_get(request: Request) -> HTMLResponse:
    email, resp = _need_login(request)
    if resp:
        return resp
    qp = request.query_params
    opts = "".join(f"<option value='{v}'>{esc(verticals.VERTICALS[v]['label'])}</option>" for v in submissions.SUBMITTABLE)
    body = (
        f"<h1>Add your business</h1><p class='muted'>Tell us the name and where it is — we'll fill in the rest from public sources "
        "for you to check.</p>"
        "<form class='vf' method='post' action='/add-business/new'>"
        f"<label>Category</label><select name='vertical'>{opts}</select>"
        f"<label>Business name</label><input name='name' value='{esc(qp.get('name') or '')}' required>"
        "<label>Website <span class='muted' style='font-weight:400'>(optional — helps us auto-fill and verify)</span></label>"
        "<input name='website' placeholder='https://'>"
        f"<div class='two'><div><label>City</label><input name='city' value='{esc(qp.get('city') or '')}' required placeholder='e.g. Plano'></div>"
        f"<div><label>State</label>{state_select('state', qp.get('state') or '', required=True)}</div></div>"
        f"<p><button type='submit' class='btn btn-primary'>Continue {icon('arrow-right', 16)}</button> "
        "<a class='btn btn-ghost' href='/add-business'>‹ Back</a></p></form>")
    return shell.page("Add your business", body, css=_CSS, noindex=True, active="/add-business")


def _fld(label: str, key: str, cand: dict, ph: str = "") -> str:
    return (f"<label>{esc(label)}</label><input name='{key}' value='{esc(cand.get(key) or '')}' placeholder='{esc(ph)}'>")


def _dup_warning(name: str, city: str, state: str, phone: str | None, website: str | None) -> tuple[str, str]:
    """If this business already looks listed: a banner offering to claim it instead, plus a required
    'it's a different business' checkbox for the form. ('', '') when nothing matches."""
    try:
        from .. import business_link
        d = business_link.find_existing(name, city, state, phone, website)
    except Exception:
        d = None
    if not d:
        return "", ""
    where = ", ".join(x for x in (d.get("city"), d.get("state")) if x)
    why = {"phone": "the same phone number", "website": "the same website"}.get(d.get("why"), "the same name in the same city")
    banner = (f"<div class='banner' style='border-left:4px solid var(--brand)'>⚠️ <b>This looks like "
              f"{esc(d['name'])}{(' · ' + esc(where)) if where else ''}</b>, which is already listed ({why}). "
              "If it's yours, claim it instead — you keep its reviews and history, and avoid a duplicate. "
              f"<p style='margin:8px 0 0'><a class='btn btn-primary' href='/claim/start/{esc(d['vertical'])}/{int(d['id'])}'>"
              f"Claim {esc(d['name'])}</a> <a class='btn btn-ghost' href='/listing/{esc(d['vertical'])}/{int(d['id'])}' "
              "target='_blank'>View it</a></p></div>")
    check = ("<label style='display:flex;gap:8px;align-items:center;margin:4px 0 10px'>"
             "<input type='checkbox' name='confirm_new' value='1' required style='width:auto;margin:0'> "
             "This is a different business — add it as new</label>")
    return banner, check


def _check_page(vertical: str, name: str, city: str, state: str, website: str, cand: dict,
                from_post: int | None = None) -> HTMLResponse:
    """The editable 'Check the details' form (shared by the normal flow and 'add from my poster')."""
    cfg = verticals.VERTICALS[vertical]
    photo = (f"<img src='{esc(cand['photo_url'])}' alt='' onerror='this.remove()' style='width:100%;max-height:240px;"
             f"object-fit:cover;border-radius:var(--r-lg);margin:6px 0'>" if cand.get("photo_url") else "")
    _fixed = {"phone", "email", "website", "address_full", "city", "state"}
    extra = "".join(_fld(f.replace("_", " ").title(), f, cand) for f in cfg["edit_fields"] if f not in _fixed)
    if cfg.get("has_dietary"):
        extra += (f"<label>Dietary (comma-separated)</label><input name='dietary_csv' "
                  f"value='{esc(','.join(cand.get('dietary_tags') or []))}' placeholder='vegetarian, vegan, halal'>")
    will_live = submissions._high_confidence({**cand, "name": cand.get("name") or name, "city": cand.get("city") or city,
                                               "state": cand.get("state") or state})
    dup_html, dup_check = _dup_warning(cand.get("name") or name, cand.get("city") or city, cand.get("state") or state,
                                       cand.get("phone"), cand.get("website") or website)
    note = ("<div class='banner ok'>✓ Looks complete — this listing will go <b>live immediately</b> when you confirm.</div>"
            if will_live else
            "<div class='banner'>We'll give this one a quick look before it goes live (usually within a day). Adding a phone, "
            "website or address and a clear description speeds it up.</div>")
    body = (
        f"<h1>Check the details</h1><p class='muted'>We pre-filled what we found for <b>{esc(name)}</b>. Fix anything that's off, then confirm.</p>"
        + photo + dup_html + note +
        "<form class='vf' method='post' action='/add-business/confirm'>" + dup_check
        + ((f"<input type='hidden' name='from_post' value='{int(from_post)}'><label>Category</label><select name='vertical'>"
            + "".join(f"<option value='{k}'{' selected' if k == vertical else ''}>{esc(verticals.VERTICALS[k]['label'])}</option>"
                      for k in submissions.SUBMITTABLE) + "</select>")
           if from_post else f"<input type='hidden' name='vertical' value='{esc(vertical)}'>")
        + f"<input type='hidden' name='photo_url' value='{esc(cand.get('photo_url') or '')}'>"
        + _fld("Business name", "name", {**cand, "name": cand.get("name") or name})
        + _fld("Address", "address_full", cand)
        + f"<div class='two'><div>{_fld('City', 'city', {**cand, 'city': cand.get('city') or city})}</div>"
        f"<div><label>State</label>{state_select('state', cand.get('state') or state)}</div></div>"
        + f"<div class='two'><div>{_fld('Phone', 'phone', cand)}</div><div>{_fld('Business email', 'email', {**cand, 'email': cand.get('email') or ''})}</div></div>"
        + _fld("Website", "website", {**cand, "website": cand.get("website") or website})
        + _fld("Opening hours", "hours", cand, "e.g. Mon-Sun 11am-9pm")
        + _fld("Languages spoken", "languages", cand, "Telugu, Hindi, English")
        + _fld("Short description", "description", cand, "What you're known for")
        + extra +
        f"<p style='margin-top:16px'><button type='submit' class='btn btn-primary'>{icon('check', 16)}"
        f"{'Publish my listing' if will_live else 'Submit for review'}</button> <a class='btn btn-ghost' href='/add-business/new'>‹ Start over</a></p>"
        "<p class='muted' style='font-size:13px'>By publishing you confirm you're authorised to represent this business. Listings are free; "
        "you can edit or remove yours any time.</p></form>")
    return shell.page(f"Check {name}", body, css=_CSS, noindex=True, active="/add-business")


async def new_post(request: Request) -> HTMLResponse:
    email, resp = _need_login(request)
    if resp:
        return resp
    form = await request.form()
    vertical = (form.get("vertical") or "").strip()
    name = (form.get("name") or "").strip()
    state = (form.get("state") or "").strip()
    city = (form.get("city") or "").strip()
    if vertical not in submissions.SUBMITTABLE or not name:
        return _page("Add your business", "<h2 class='err'>Please enter a business name and category</h2>"
                     "<p><a href='/add-business/new'>‹ back</a></p>", status=400)
    website = (form.get("website") or "").strip()
    try:
        cand = onboard.lookup(name, city, state, vertical, website=website or None)
        cand = onboard.ai_fill(vertical, cand)
    except Exception:
        cand = {"name": name, "city": city, "state": state, "website": website}
    return _check_page(vertical, name, city, state, website, cand)


def from_poster(request: Request) -> HTMLResponse:
    """'Add my business' straight from a poster: the check-the-details form, pre-filled from what was
    read off the poster (name, phone, website, address, city, category)."""
    from .. import business_link, posters
    email, resp = _need_login(request)
    if resp:
        return resp
    p = posters.get_owned(int(request.path_params["id"]), email)
    if not p:
        return _page("Not found", "<h2>Poster not found</h2><p><a href='/account/posts'>My posters</a></p>", status=404)
    if p.get("listing_id"):
        return RedirectResponse(f"/listing/{p['listing_vertical']}/{p['listing_id']}", status_code=303)
    cand = business_link.prefill(p)
    return _check_page(cand["vertical"], cand["name"], cand["city"], cand["state"], cand["website"], cand,
                       from_post=p["id"])


async def confirm_post(request: Request) -> HTMLResponse:
    email, resp = _need_login(request)
    if resp:
        return resp
    form = await request.form()
    vertical = (form.get("vertical") or "").strip()
    payload = {k: (form.get(k) or "").strip() for k in
               ("name", "address_full", "city", "state", "phone", "email", "website", "languages", "description")}
    cfg = verticals.VERTICALS.get(vertical, {})
    _fixed = {"phone", "email", "website", "address_full", "city", "state"}
    for f in cfg.get("edit_fields", []):
        if f not in _fixed and form.get(f) is not None:
            payload[f] = (form.get(f) or "").strip()
    if cfg.get("has_dietary") and form.get("dietary_csv") is not None:
        payload["dietary_tags"] = [t.strip() for t in (form.get("dietary_csv") or "").split(",") if t.strip()]
    if (form.get("photo_url") or "").strip():
        payload["photo_url"] = form.get("photo_url").strip()
    if (form.get("hours") or "").strip():
        payload["hours_json"] = {"raw": form.get("hours").strip()}
    # Already listed? Unless they ticked "different business", show the check page again with the
    # claim-it-instead offer rather than creating a duplicate.
    if not form.get("confirm_new"):
        try:
            from .. import business_link
            dup = business_link.find_existing(payload.get("name"), payload.get("city"), payload.get("state"),
                                              payload.get("phone"), payload.get("website"))
        except Exception:
            dup = None
        if dup and vertical in submissions.SUBMITTABLE:
            fp = (form.get("from_post") or "").strip()
            return _check_page(vertical, payload.get("name") or "", payload.get("city") or "", payload.get("state") or "",
                               payload.get("website") or "", payload, from_post=int(fp) if fp.isdigit() else None)
    # Judge "clean enough to publish now" on what the PUBLIC will see -- before the owner's own sign-in
    # email is filled in below, so that alone never counts as the listing's contact details.
    instant = submissions._high_confidence(payload)
    # The owner's own email on the listing is what links it to their account (ownership.owned_by).
    if not payload.get("email"):
        payload["email"] = email
    res = submissions.submit(vertical, payload, contact_email=email, note="owner onboarding (redesign)")
    if not res.get("ok"):
        return _page("Couldn't submit", "<h2 class='err'>Please add a business name and category</h2>"
                     "<p><a href='/add-business/new'>‹ back</a></p>", status=400)
    # Clean + complete + clearly Indian -> live now, owned by this account. Otherwise a human looks first.
    if instant:
        ap = submissions.approve(res["id"])
        if ap.get("ok"):
            try:
                db.execute("UPDATE submissions SET auto_published = TRUE WHERE id = %s", (res["id"],))
                ownership._grant(vertical, ap["record_id"], email, "admin", "self-added listing")
                from .. import indexnow
                indexnow.submit([f"{settings.public_web_url.rstrip('/')}/listing/{vertical}/{ap['record_id']}"])
            except Exception:
                pass
            fp = (form.get("from_post") or "").strip()
            if fp.isdigit():
                try:
                    from .. import business_link
                    business_link.link_new_listing(int(fp), email, vertical, ap["record_id"])
                except Exception:
                    pass
                return RedirectResponse(f"/account/business/{vertical}/{ap['record_id']}/complete?new=1",
                                        status_code=303)
            return RedirectResponse(f"/account/business?live=1&v={vertical}&id={ap['record_id']}", status_code=303)
        if ap.get("error") == "duplicate":
            submissions.reject(res["id"])
            return _page("Already listed", "<h2>This business is already listed</h2>"
                         "<p>Search for it and claim it instead: <a href='/add-business'>Find my business</a>.</p>")
    return RedirectResponse("/account/business?pending=1", status_code=303)


# ------------------------------------------------------------------------------- claim
def claim_start(request: Request) -> HTMLResponse:
    v = request.path_params["vertical"]
    try:
        rid = int(request.path_params["id"])
    except (ValueError, TypeError):
        return _page("Not found", "<h2>Unknown listing</h2>", status=404)
    rec = ownership.listing(v, rid)
    if not rec:
        return _page("Not found", "<h2>Listing not found</h2>", status=404)
    email, resp = _need_login(request)
    if resp:
        return resp
    name = esc(rec["name"])
    if rec.get("is_claimed"):
        if ownership.owns(email, v, rid):
            return RedirectResponse(f"/portal/listing/{v}/{rid}", status_code=303)
        return _page("Already claimed", f"<h2>{name} is already managed by someone</h2>"
                     "<p class='muted'>If this is your business and you've lost access, <a href='/contact'>contact us</a>.</p>")
    loc = ", ".join(x for x in ((rec.get("city") or "").title(), (rec.get("state") or "").upper()) if x)
    img = (f"<img src='{esc(rec['photo_url'])}' alt='' onerror='this.remove()'>" if rec.get("photo_url")
           else f"<span class='ph'>{cat_icon(v, 24)}</span>")
    head = (f"<h1>Claim {name}</h1><div class='card match' style='max-width:720px'>{img}<div class='mt'><b>{name}</b>"
            f"<span class='muted'>{esc(verticals.VERTICALS[v]['label'])} · {esc(loc)}</span></div></div>"
            f"<p class='muted'>Signed in as <b>{esc(email)}</b>. Pick the quickest way to prove this is your business:</p>")
    opts = ""
    dom = ownership.site_domain(rec.get("website"))
    if ownership.domain_matches(email, rec.get("website")):
        opts += (f"<form class='card opt rec' method='post' action='/claim/domain/{v}/{rid}'><span class='oi'>{icon('badge-check', 22)}</span>"
                 f"<div class='ob'><h3>Verify instantly</h3><p>Your email is on <b>{esc(dom)}</b>, the business's own website domain. That's proof enough.</p>"
                 f"<button class='btn btn-accent'>{icon('check', 16)}Claim now</button></div></form>")
    elif dom and dom not in ownership.GENERIC_DOMAINS:
        opts += (f"<div class='card opt'><span class='oi'>{icon('badge-check', 22)}</span><div class='ob'><h3>Instant with a business email</h3>"
                 f"<p>Sign in with an email on <b>@{esc(dom)}</b> and this listing is yours immediately. "
                 f"<a href='/logout'>Sign out</a> and sign back in with that address.</p></div></div>")
    on_file = (rec.get("email") or "").strip()
    if on_file:
        from .public import _mask_email
        opts += (f"<form class='card opt{' rec' if not opts else ''}' method='post' action='/claim/email/{v}/{rid}'><span class='oi'>{icon('mail', 22)}</span>"
                 f"<div class='ob'><h3>Email the address on file</h3><p>We'll send a one-time link to <b>{esc(_mask_email(on_file))}</b>. "
                 f"Open it and you're verified.</p><button class='btn btn-primary'>{icon('mail', 16)}Send the link</button></div></form>")
    opts += (f"<form class='card opt{' rec' if not opts else ''}' method='post' action='/claim/proof/{v}/{rid}' enctype='multipart/form-data'>"
             f"<span class='oi'>{icon('upload', 22)}</span><div class='ob'><h3>Upload proof</h3>"
             "<p>A business licence, utility bill, menu with your name, or a photo of you at the premises. Our team checks it, usually within a day.</p>"
             f"<input type='file' name='proof' accept='image/jpeg,image/png,image/webp,application/pdf' required>"
             "<textarea name='note' rows='2' maxlength='500' placeholder='Anything that helps us verify (your role, phone number…)'></textarea>"
             f"<button class='btn btn-ghost'>{icon('upload', 16)}Send for review</button></div></form>")
    opts += ("<p class='muted' style='font-size:13.5px'>None of these work for you? <a href='/contact'>Contact us</a> and we'll sort it out by hand.</p>")
    return shell.page(f"Claim {rec['name']}", head + f"<div style='max-width:720px'>{opts}</div>", css=_CSS, noindex=True,
                      active="/add-business")


async def claim_domain(request: Request) -> HTMLResponse:
    v, rid = request.path_params["vertical"], int(request.path_params["id"])
    email, resp = _need_login(request)
    if resp:
        return resp
    res = ownership.claim_by_domain(v, rid, email)
    if res.get("ok"):
        return RedirectResponse("/account/business?claimed=1", status_code=303)
    return _page("Couldn't verify", f"<h2 class='err'>Couldn't verify by email domain</h2><p>{esc(res.get('error'))}. "
                 f"<a href='/claim/start/{v}/{rid}'>Try another way</a>.</p>", status=400)


async def claim_email(request: Request) -> HTMLResponse:
    v, rid = request.path_params["vertical"], int(request.path_params["id"])
    email, resp = _need_login(request)
    if resp:
        return resp
    if not _rate_ok(_ip(request), limit=10):
        return _page("Slow down", "<h2>Too many requests</h2><p class='muted'>Please try again later.</p>", status=429)
    res = ownership.start_email_claim(v, rid, email)
    if not res.get("ok"):
        return _page("Couldn't send", f"<h2 class='err'>Couldn't send the link</h2><p>{esc(res.get('error'))}. "
                     f"<a href='/claim/start/{v}/{rid}'>Try another way</a>.</p>", status=400)
    from .public import _mask_email
    dev = "" if res.get("sent") or settings.email_enabled else \
        f"<p class='muted'>Dev mode (no SMTP): <a href='{esc(res['link'])}'>verification link</a></p>"
    return _page("Check the business inbox", "<h2 class='ok'>✓ Link sent</h2>"
                 f"<p>We emailed a one-time link to <b>{esc(_mask_email(res['on_file']))}</b>. Open it to finish — you'll be taken "
                 "straight to your dashboard.</p>" + dev +
                 f"<p class='muted'><a href='/claim/start/{v}/{rid}'>Use a different method</a></p>")


async def claim_proof(request: Request) -> HTMLResponse:
    v, rid = request.path_params["vertical"], int(request.path_params["id"])
    email, resp = _need_login(request)
    if resp:
        return resp
    if not _rate_ok(_ip(request), limit=10):
        return _page("Slow down", "<h2>Too many uploads</h2><p class='muted'>Please try again later.</p>", status=429)
    form = await request.form()
    up = form.get("proof")
    if up is None or not getattr(up, "filename", None):
        return _page("Upload proof", "<h2 class='err'>Please attach a file</h2>"
                     f"<p><a href='/claim/start/{v}/{rid}'>‹ back</a></p>", status=400)
    data = await up.read()
    path = ownership.store_proof(data, up.content_type or "")
    if not path:
        return _page("Upload proof", "<h2 class='err'>That file type or size isn't accepted</h2>"
                     f"<p>JPG, PNG, WebP or PDF up to {settings.max_upload_mb}MB. <a href='/claim/start/{v}/{rid}'>‹ back</a></p>", status=400)
    res = ownership.claim_with_proof(v, rid, email, path, form.get("note") or "")
    if not res.get("ok"):
        return _page("Couldn't submit", f"<h2 class='err'>{esc(res.get('error'))}</h2>", status=400)
    return RedirectResponse("/account/business?proof=1", status_code=303)


# ------------------------------------------------------------------------------- messages / leads
async def message_post(request: Request) -> HTMLResponse:
    v = request.path_params["vertical"]
    try:
        rid = int(request.path_params["id"])
    except (ValueError, TypeError):
        return _page("Not found", "<h2>Unknown listing</h2>", status=404)
    form = await request.form()
    back = f"/listing/{v}/{rid}"
    if (form.get("company") or "").strip():                       # honeypot
        return RedirectResponse(back + "?ok=message", status_code=303)
    if not _rate_ok(_ip(request), limit=8):
        return _page("Slow down", "<h2>Too many messages</h2><p class='muted'>Please try again later.</p>", status=429)
    if not verify_captcha(form):
        return _page("Couldn't send", "<h2 class='err'>The captcha answer was incorrect</h2>"
                     f"<p><a href='{back}#message'>‹ try again</a></p>", status=400)
    res = ownership.send_message(v, rid, name=form.get("name") or "", email=(form.get("email") or portal_email(request) or ""),
                                 phone=form.get("phone") or "", body=form.get("body") or "", ip=_ip(request))
    if not res.get("ok"):
        return _page("Couldn't send", "<h2 class='err'>Please include your email and a message</h2>"
                     f"<p><a href='{back}#message'>‹ try again</a></p>", status=400)
    return RedirectResponse(back + "?ok=message", status_code=303)


def message_form(v: str, rid: int, rec: dict, viewer_email: str) -> str:
    """The 'Message this business' block for the listing page (only when someone can receive it)."""
    if not (rec.get("is_claimed") or rec.get("email")):
        return ""
    return (
        f"<details id='message' class='card' style='padding:14px 18px;margin:16px 0'>"
        f"<summary style='cursor:pointer;font-weight:700;color:var(--brand-strong);list-style:none;display:flex;align-items:center;gap:8px'>"
        f"{icon('message', 18)} Message this business <span class='muted' style='font-weight:400;font-size:13px'>· ask about catering, bookings, prices</span></summary>"
        f"<form method='post' action='/listing/{v}/{rid}/message' class='rform' style='margin:10px 0 0;border:0;padding:0'>"
        "<input type='text' name='company' tabindex='-1' autocomplete='off' style='position:absolute;left:-9999px' aria-hidden='true'>"
        "<label>Your message</label><textarea name='body' rows='3' maxlength='3000' required placeholder='Hi, do you cater for 40 people on Dec 14?'></textarea>"
        "<div style='display:grid;grid-template-columns:1fr 1fr;gap:10px'><div><label>Your name</label><input type='text' name='name' maxlength='120'></div>"
        f"<div><label>Your email</label><input type='text' name='email' value='{esc(viewer_email)}' required maxlength='200' placeholder='you@example.com'></div></div>"
        "<label>Phone <span class='muted' style='font-weight:400'>(optional)</span></label><input type='text' name='phone' maxlength='40'>"
        + captcha_field() +
        f"<button type='submit'>{icon('mail', 16)} Send message</button>"
        "<p class='muted' style='font-size:12.5px;margin-top:8px'>Goes to the business owner. We never show your email publicly.</p></form></details>")


routes = [
    Route("/add-business", find_page, methods=["GET"]),
    Route("/add-business/new", new_get, methods=["GET"]),
    Route("/add-business/new", new_post, methods=["POST"]),
    Route("/add-business/confirm", confirm_post, methods=["POST"]),
    Route("/add-business/from-poster/{id:int}", from_poster, methods=["GET"]),
    Route("/claim/start/{vertical}/{id}", claim_start, methods=["GET"]),
    Route("/claim/domain/{vertical}/{id:int}", claim_domain, methods=["POST"]),
    Route("/claim/email/{vertical}/{id:int}", claim_email, methods=["POST"]),
    Route("/claim/proof/{vertical}/{id:int}", claim_proof, methods=["POST"]),
    Route("/listing/{vertical}/{id}/message", message_post, methods=["POST"]),
]
