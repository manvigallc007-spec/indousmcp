"""'Complete your profile' wizard for a business listing (5 short, skippable steps with a progress bar),
the AI fill-from-a-photo helper, the done screen (rewards + soft Featured mention), the review kit
(printable QR card + WhatsApp link), the calendar-feed hook-up, and the "Grow your listing" checklist
shown on My businesses. Owners' changes go live; anyone else's become a suggestion (business_profile.save).
"""

from __future__ import annotations

import io
import json

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from .. import business_profile as bp
from .. import db, ownership, verticals
from ..config import settings
from . import i18n, shell
from .auth import portal_email
from .common import esc


def _t(key: str, **kw) -> str:
    s = i18n.tr(key)
    return s.format(**kw) if kw else s


_CSS = """
 .wz{max-width:760px}
 .wz .bar{height:10px;border-radius:99px;background:var(--panel-2);overflow:hidden;margin:6px 0 4px}
 .wz .bar i{display:block;height:100%;background:var(--brand);transition:width .3s}
 .wz .steps{display:flex;gap:6px;flex-wrap:wrap;margin:14px 0 18px}
 .wz .steps a{border:1px solid var(--line-2);border-radius:99px;padding:6px 12px;font-size:13px;font-weight:700;
   text-decoration:none;color:var(--ink-2);background:var(--panel)}
 .wz .steps a.on{background:var(--brand-fill);border-color:var(--brand-fill);color:var(--on-brand)}
 .wz .steps a.ok::before{content:'✓ '}
 .wz form.st{display:grid;gap:8px}
 .wz label{font-size:14px;color:var(--ink-2)}
 .wz input[type=text],.wz input[type=url],.wz input[type=tel],.wz input[type=time]{padding:9px 11px;border:1px solid var(--line);
   border-radius:10px;background:var(--bg);color:var(--ink);font:inherit;font-size:15px;width:100%;box-sizing:border-box}
 .wz .hrow{display:grid;grid-template-columns:44px 1fr 1fr auto;gap:6px;align-items:center}
 .wz .hrow label{font-size:13px;display:flex;gap:4px;align-items:center;white-space:nowrap}
 .wz .hrow label input{width:auto;margin:0}
 @media(max-width:480px){.wz .hrow{grid-template-columns:40px 1fr 1fr}.wz .hrow label{grid-column:2/-1}}
 .wz .mrow{display:grid;grid-template-columns:2fr 1fr 2fr;gap:8px}
 @media(max-width:560px){.wz .mrow{grid-template-columns:1fr 1fr}.wz .mrow input:last-child{grid-column:1/-1}}
 .wz .chips{display:flex;gap:8px;flex-wrap:wrap}
 .wz .chips label{border:1px solid var(--line-2);border-radius:99px;padding:6px 12px;display:flex;gap:6px;align-items:center;cursor:pointer}
 .wz .chips input{width:auto;margin:0}
 .wz .acts{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}
 .wz .fill{border:1px dashed var(--line-2);border-radius:12px;padding:10px 12px;margin:4px 0 12px;font-size:14px}
 .wz .fill input{width:auto}
 .kit{border:2px solid var(--ink);border-radius:18px;padding:22px;text-align:center;max-width:420px;background:var(--logo-bg);color:#111}
"""

_BRANDS = {"zelle": "Zelle", "venmo": "Venmo", "paypal": "PayPal", "upi": "UPI"}   # same in every language
GL_CSS = """<style>
.gl{display:grid;gap:8px;margin:14px 0 4px}
.gl>b{font-size:15px}
.gl a,.gl>div{display:flex;gap:10px;align-items:center;border:1px solid var(--line);border-radius:10px;padding:10px 12px;
  background:var(--panel);text-decoration:none;color:var(--ink);font-size:14px}
.gl .n{margin-left:auto;font-weight:800;color:var(--brand-strong)}
.gl form input{padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink)}
</style>"""
_STEP_KEYS = {"hours": "bw_s_hours", "photos": "bw_s_photos", "menu": "bw_s_menu", "extras": "bw_s_extras",
              "contact": "bw_s_contact"}


def _owner_listing(request: Request) -> tuple[str | None, dict | None, Response | None]:
    v = request.path_params["vertical"]
    lid = int(request.path_params["id"])
    email = portal_email(request)
    if not email:
        return None, None, RedirectResponse(f"/login?next={request.url.path}", status_code=303)
    r = bp.get(v, lid)
    if not r:
        return email, None, shell.page("Not found", "<h1>Listing not found</h1>", status=404, noindex=True)
    if not ownership.owns(email, v, lid):
        claim = (f"<p><a class='btn btn-primary' href='/claim/start/{v}/{lid}'>{esc(_t('bz_claim_btn'))}</a></p>"
                 if not r.get("is_claimed") else "")
        return email, None, shell.page(_t("bw_title"), f"<h1>{esc(r['name'])}</h1><p>{esc(_t('bw_not_owner'))}</p>{claim}"
                                       f"<p><a href='/listing/{v}/{lid}#suggest'>{esc(_t('bw_suggest'))}</a></p>",
                                       noindex=True, width="read")
    return email, r, None


def _hours_rows(r: dict) -> str:
    st = (r.get("hours_json") or {}).get("structured") if isinstance(r.get("hours_json"), dict) else None
    rows = []
    for i, d in enumerate(bp.DAYS):
        span = (st or {}).get(str(i)) or []
        o = c = ""
        if span:
            a, b = span[0]
            o, c = f"{a // 60:02d}:{a % 60:02d}", f"{(b % 1440) // 60:02d}:{b % 60:02d}"
        closed = bool(st) and not span
        rows.append(f"<div class='hrow'><b>{esc(_t('day_' + d))}</b>"
                    f"<input type='time' name='{d}_open' value='{o}' aria-label='open'>"
                    f"<input type='time' name='{d}_close' value='{c}' aria-label='close'>"
                    f"<label><input type='checkbox' name='{d}_closed' {'checked' if closed else ''}> {esc(_t('bw_closed'))}</label></div>")
    return "".join(rows) + ("<p class='muted' style='font-size:13px'>" + esc(_t("bw_hours_tip")) + "</p>")


def _menu_rows(r: dict) -> str:
    items = r.get("menu_items") or []
    n = max(len(items) + 3, 6)
    rows = []
    for i in range(min(n, 40)):
        it = items[i] if i < len(items) else {}
        rows.append(f"<div class='mrow'><input type='text' name='item_{i}_name' value='{esc(it.get('name') or '')}' "
                    f"placeholder='{esc(_t('bw_item'))}'><input type='text' name='item_{i}_price' value='{esc(it.get('price') or '')}' "
                    f"placeholder='$'><input type='text' name='item_{i}_note' value='{esc(it.get('note') or '')}' "
                    f"placeholder='{esc(_t('bw_item_note'))}'></div>")
    return ("<div id='mrows'>" + "".join(rows) + "</div>"
            f"<label>{esc(_t('bw_menu_url'))}</label><input type='url' name='menu_url' value='{esc(r.get('menu_url') or '')}' placeholder='https://'>")


def _extras(r: dict) -> str:
    langs = set(r.get("languages") or [])
    pays = set(r.get("payment_methods") or [])

    def yn(name: str, cur) -> str:
        return "".join(f"<label><input type='radio' name='{name}' value='{val}' {'checked' if cur is want else ''}> {esc(_t(lbl))}</label>"
                       for val, want, lbl in (("yes", True, "bw_yes"), ("no", False, "bw_no"), ("", None, "bw_unsure")))
    return (f"<label>{esc(_t('bw_langs'))}</label><div class='chips'>"
            + "".join(f"<label><input type='checkbox' name='languages' value='{l}' {'checked' if l in langs else ''}> {l}</label>" for l in bp.LANGS)
            + f"</div><label>{esc(_t('bw_pay'))}</label><div class='chips'>"
            + "".join(f"<label><input type='checkbox' name='payment_methods' value='{p}' {'checked' if p in pays else ''}> {esc(_t('pay_' + p) if p in ('cash', 'card') else _BRANDS.get(p, p))}</label>"
                      for p in bp.PAYMENTS)
            + f"</div><label>{esc(_t('bw_delivery'))}</label><div class='chips'>{yn('delivery', r.get('delivery'))}</div>"
            + f"<label>{esc(_t('bw_catering'))}</label><div class='chips'>{yn('catering', r.get('catering'))}</div>")


def _contact(r: dict) -> str:
    s = r.get("socials") if isinstance(r.get("socials"), dict) else {}
    return "".join(f"<label>{esc(lbl)}</label><input type='text' name='{k}' value='{esc(val)}' placeholder='{esc(ph)}'>" for k, lbl, val, ph in (
        ("whatsapp", "WhatsApp", r.get("whatsapp") or "", "+1 732 555 0100"),
        ("instagram", "Instagram", s.get("instagram") or "", "@yourshop"),
        ("facebook", "Facebook", s.get("facebook") or "", "facebook.com/yourshop"),
        ("youtube", "YouTube", s.get("youtube") or "", "youtube.com/@yourshop")))


def _fill_box(step: str) -> str:
    if step not in ("hours", "menu", "contact"):
        return ""
    return (f"<div class='fill'>📸 {esc(_t('bw_fill_' + step))} "
            f"<input type='file' accept='image/*,application/pdf' data-fill='{step}'> <span class='fs muted'></span></div>")


_JS = r"""
(function(){
const L=__L__;
document.querySelectorAll('[data-fill]').forEach(inp=>inp.addEventListener('change',()=>{
  const f=inp.files&&inp.files[0];if(!f)return;const st=inp.parentNode.querySelector('.fs');st.textContent=L.reading;
  const fd=new FormData();fd.append('photo',f);
  fetch(location.pathname.replace(/\/complete$/,'/fill')+'?step='+inp.dataset.fill,{method:'POST',body:fd})
   .then(r=>r.json()).then(d=>{if(!d.ok){st.textContent=d.message||L.failed;return;}
     const F=d.fields||{};
     if(F.days){Object.entries(F.days).forEach(([k,v])=>{const o=document.querySelector(`[name=${k}_open]`),c=document.querySelector(`[name=${k}_close]`),x=document.querySelector(`[name=${k}_closed]`);
       if(v){o.value=v[0];c.value=v[1];x.checked=false;}else{x.checked=true;}});}
     if(F.items){F.items.forEach((it,i)=>{['name','price','note'].forEach(k=>{const el=document.querySelector(`[name=item_${i}_${k}]`);if(el)el.value=it[k]||'';});});}
     ['whatsapp','instagram','facebook','youtube'].forEach(k=>{if(F[k]){const el=document.querySelector(`[name=${k}]`);if(el)el.value=F[k];}});
     st.textContent=L.filled;}).catch(()=>{st.textContent=L.failed;});
}));
})();
"""


def wizard(request: Request) -> Response:
    email, r, resp = _owner_listing(request)
    if resp:
        return resp
    v, lid = r["vertical"], r["id"]
    s = bp.score(r)
    q = request.query_params
    if q.get("done") or s["pct"] >= 100 and not q.get("step"):
        return _done_page(r, s)
    step = q.get("step")
    step = bp.STEPS[int(step) - 1] if (step or "").isdigit() and 1 <= int(step) <= len(bp.STEPS) else (
        s["next_step"] if s["next_step"] in bp.STEPS else "hours")
    n = bp.step_number(step)
    base = f"/account/business/{v}/{lid}/complete"
    missing = set(s["missing"])
    step_ok = {"hours": "hours" not in missing, "photos": "photos" not in missing, "menu": "menu" not in missing,
               "extras": not ({"languages", "payments"} & missing), "contact": "contact" not in missing}
    tabs = "".join(f"<a href='{base}?step={i + 1}' class='{'on' if st == step else ''} {'ok' if step_ok[st] else ''}'>"
                   f"{i + 1} · {esc(_t(_STEP_KEYS[st]))}</a>" for i, st in enumerate(bp.STEPS))
    intro = ""
    if q.get("new"):
        intro = f"<div class='msg ok'>{esc(_t('bw_new'))}</div>"
    if q.get("saved"):
        intro = f"<div class='msg ok'>{esc(_t('mp_saved'))}</div>"
    head = (f"<div class='wz'>{intro}<h1 style='margin-bottom:4px'>{esc(r['name'])}</h1>"
            f"<div class='muted'>{esc(_t('bw_progress', pct=s['pct']))} · {esc(_t('bz_reward'))}</div>"
            f"<div class='bar'><i style='width:{s['pct']}%'></i></div><div class='steps'>{tabs}</div>"
            f"<h2>{esc(_t(_STEP_KEYS[step]))}</h2><p class='muted'>{esc(_t('bw_why_' + step))}</p>")
    nxt = f"{base}?step={n + 1}" if n < len(bp.STEPS) else f"{base}?done=1"
    if step == "photos":
        form = (f"<form class='st' method='post' action='/account/business/{v}/{lid}/photos' enctype='multipart/form-data'>"
                f"<p>{esc(_t('bw_photo_count', n=r.get('photo_count') or 0))}</p>"
                "<input type='file' name='photos' accept='image/*' multiple>"
                f"<div class='acts'><button class='btn btn-primary' type='submit'>{esc(_t('bw_upload'))}</button>"
                f"<a class='btn btn-ghost' href='{nxt}'>{esc(_t('bw_skip'))}</a></div></form>")
    else:
        fields = {"hours": _hours_rows, "menu": _menu_rows, "extras": _extras, "contact": _contact}[step](r)
        form = (_fill_box(step) + f"<form class='st' method='post' action='{base}'>"
                f"<input type='hidden' name='step' value='{step}'>{fields}"
                f"<div class='acts'><button class='btn btn-primary' type='submit'>{esc(_t('bw_save_next'))}</button>"
                f"<a class='btn btn-ghost' href='{nxt}'>{esc(_t('bw_skip'))}</a></div></form>")
    basics = ""
    if {"phone", "address", "description", "web_or_email"} & missing:
        basics = (f"<p class='muted' style='margin-top:18px'>{esc(_t('bw_basics'))} "
                  f"<a href='/portal/edit/{v}/{lid}'>{esc(_t('bw_basics_link'))}</a></p>")
    js_l = {"reading": _t("js_reading"), "failed": _t("e_extraction_failed"), "filled": _t("bw_filled")}
    js = _JS.replace("__L__", json.dumps(js_l, ensure_ascii=False).replace("<", "\\u003c"))
    return shell.page(_t("bw_title"), head + form + basics + "</div>" + f"<script>{js}</script>", noindex=True,
                      css=_CSS, width="read", active="/account")


def _done_page(r: dict, s: dict) -> Response:
    v, lid = r["vertical"], r["id"]
    rewards = ""
    if r.get("profile_completed_at"):
        bits = [_t("bw_rw_badge"), _t("bw_rw_rank"), _t("bw_rw_limits")]
        if r.get("is_featured"):
            bits.insert(0, _t("bw_rw_featured"))
        rewards = "<ul>" + "".join(f"<li>{esc(b)}</li>" for b in bits) + "</ul>"
    upsell = ""
    if settings.featured_sales_enabled:
        upsell = (f"<p class='muted'>{esc(_t('bw_upsell'))} <a href='/for-business'>{esc(_t('bw_upsell_link'))}</a></p>")
    body = (f"<div class='wz'><h1>🎉 {esc(_t('bz_done', name=r['name']))}</h1>{rewards}"
            f"<p><a class='btn btn-primary' href='/listing/{v}/{lid}'>{esc(_t('bz_view_listing'))}</a> "
            f"<a class='btn btn-ghost' href='/account/business'>{esc(_t('bw_grow'))}</a></p>{upsell}</div>")
    return shell.page(_t("bw_title"), body, noindex=True, css=_CSS, width="read", active="/account")


async def wizard_save(request: Request) -> Response:
    v, lid = request.path_params["vertical"], int(request.path_params["id"])
    email = portal_email(request)
    if not email:
        return RedirectResponse(f"/login?next=/account/business/{v}/{lid}/complete", status_code=303)
    form = await request.form()
    step = form.get("step") or ""
    fields = {k: form.get(k) for k in form.keys()}
    fields["languages"] = form.getlist("languages")
    fields["payment_methods"] = form.getlist("payment_methods")
    ip = request.client.host if request.client else None
    res = await run_in_threadpool(bp.save, v, lid, email, step, fields, ip=ip)
    if res.get("suggested"):
        return RedirectResponse(f"/listing/{v}/{lid}?ok=suggest", status_code=303)
    if not res.get("ok"):
        return RedirectResponse(f"/account/business/{v}/{lid}/complete", status_code=303)
    if res.get("rewarded") or res.get("pct", 0) >= 100:
        return RedirectResponse(f"/account/business/{v}/{lid}/complete?done=1", status_code=303)
    n = bp.step_number(step)
    nxt = n + 1 if n < len(bp.STEPS) else n
    return RedirectResponse(f"/account/business/{v}/{lid}/complete?step={nxt}&saved=1", status_code=303)


async def wizard_photos(request: Request) -> Response:
    from .. import photos as photos_mod
    email, r, resp = _owner_listing(request)
    if resp:
        return resp
    v, lid = r["vertical"], r["id"]
    form = await request.form()
    for up in form.getlist("photos")[:8]:
        if hasattr(up, "read"):
            data = await up.read()
            if data:
                await run_in_threadpool(photos_mod.ingest, v, lid, email, data, up.content_type or "")
    s = await run_in_threadpool(bp.recompute, v, lid)
    if s.get("pct", 0) >= 100:
        await run_in_threadpool(bp.check_rewards, v, lid, email)
        return RedirectResponse(f"/account/business/{v}/{lid}/complete?done=1", status_code=303)
    return RedirectResponse(f"/account/business/{v}/{lid}/complete?step=3&saved=1", status_code=303)


async def wizard_fill(request: Request) -> JSONResponse:
    """Photo -> suggested values for the current step (the owner still reviews + saves)."""
    from .posts import err_text
    email, r, resp = _owner_listing(request)
    if resp:
        return JSONResponse({"ok": False, "message": _t("e_needs_login")}, status_code=401)
    from .security import record_attempt, too_many_attempts
    key = "bizfill:" + email
    if too_many_attempts(key, limit=20, window=3600.0):
        return JSONResponse({"ok": False, "message": _t("e_daily_limit")}, status_code=429)
    record_attempt(key)
    form = await request.form()
    up = form.get("photo")
    if up is None or not hasattr(up, "read"):
        return JSONResponse({"ok": False, "message": err_text("empty")}, status_code=400)
    res = await run_in_threadpool(bp.ai_fill, request.query_params.get("step") or "", await up.read())
    if not res.get("ok"):
        return JSONResponse({"ok": False, "message": err_text(res.get("error"))}, status_code=400)
    return JSONResponse(res)


# ============================================================================ review kit
def _review_url(v: str, lid: int) -> str:
    return f"{settings.public_web_url.rstrip('/')}/listing/{v}/{lid}?utm_source=reviewkit#review"


def review_qr(request: Request) -> Response:
    import segno
    v, lid = request.path_params["vertical"], int(request.path_params["id"])
    if v not in verticals.VERTICALS:
        return Response(status_code=404)
    buf = io.BytesIO()
    segno.make(_review_url(v, lid), error="m").save(buf, kind="svg", scale=8, border=2, dark="#000000", light="#ffffff")
    return Response(buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


def review_kit(request: Request) -> Response:
    from urllib.parse import quote
    email, r, resp = _owner_listing(request)
    if resp:
        return resp
    v, lid = r["vertical"], r["id"]
    msg = _t("rk_whatsapp", name=r["name"], url=_review_url(v, lid))
    body = (f"<div class='wz'><h1>{esc(_t('rk_title'))}</h1><p class='muted'>{esc(_t('rk_intro'))}</p>"
            f"<div class='kit'><div style='font-size:22px;font-weight:800'>{esc(r['name'])}</div>"
            f"<div style='margin:6px 0 12px'>{esc(_t('rk_card'))}</div>"
            f"<img src='/listing/{v}/{lid}/review-qr.svg' width='220' height='220' alt='QR'>"
            f"<div style='margin-top:10px;font-size:13px'>{esc(settings.platform_name)}</div></div>"
            f"<div class='acts'><a class='btn btn-primary' href='/listing/{v}/{lid}/review-qr.svg' download>{esc(_t('rk_download'))}</a>"
            f"<a class='btn btn-ghost' target='_blank' rel='noopener' href='https://wa.me/?text={quote(msg)}'>{esc(_t('rk_share'))}</a></div>"
            f"<p class='muted' style='font-size:13px'>{esc(_t('rk_note'))}</p></div>")
    return shell.page(_t("rk_title"), body, noindex=True, css=_CSS, width="read", active="/account")


# ============================================================================ calendar feed
async def calendar_feed(request: Request) -> Response:
    """A venue's public .ics calendar -> every event auto-lists (validated: must parse as VCALENDAR)."""
    import httpx
    email, r, resp = _owner_listing(request)
    if resp:
        return resp
    v, lid = r["vertical"], r["id"]
    url = ((await request.form()).get("ics_url") or "").strip()[:500]
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    ok = False
    if url.startswith(("http://", "https://")):
        try:
            resp_ = await run_in_threadpool(lambda: httpx.get(url, timeout=20.0, follow_redirects=True,
                                                              headers={"User-Agent": "NamasteAmerica/1.0 (+https://namasteamerica.us)"}))
            ok = resp_.status_code == 200 and "BEGIN:VCALENDAR" in resp_.text[:2000]
        except Exception:
            ok = False
    if ok:
        site = r.get("website") or f"listing:{v}:{lid}"
        db.execute("INSERT INTO event_feed_sources (site_url, ics_url, found, active) VALUES (%s,%s,true,true) "
                   "ON CONFLICT (site_url) DO UPDATE SET ics_url = EXCLUDED.ics_url, found = true, active = true",
                   (site, url))
    return RedirectResponse(f"/account/business?cal={'ok' if ok else 'bad'}", status_code=303)


# ============================================================================ "Grow your listing"
def checklist_html(x: dict, email: str) -> str:
    """Per owned listing on My businesses: profile %, messages, reviews to answer, questions nearby,
    calendar feed (event-type places), review kit."""
    v, lid = x["vertical"], x["id"]
    r = bp.get(v, lid) or {}
    s = bp.score(r) if r else {"pct": 0, "next_key": None}
    rows = []
    if s["pct"] < 100:
        rows.append(f"<a href='/account/business/{v}/{lid}/complete'>📋 {esc(_t('gl_profile', pct=s['pct']))}"
                    + (f" — {esc(_t('nk_' + s['next_key']))}" if s.get("next_key") else "") + "<span class='n'>→</span></a>")
    else:
        rows.append(f"<div>✅ {esc(_t('gl_complete'))}</div>")
    try:
        unread = ownership.unread_count(v, lid)
    except Exception:
        unread = 0
    if unread:
        rows.append(f"<a href='/portal/listing/{v}/{lid}#messages'>✉️ {esc(_t('gl_messages'))}<span class='n'>{unread}</span></a>")
    try:
        unreplied = db.query_one("SELECT count(*) AS n FROM reviews WHERE vertical = %s AND listing_id = %s "
                                 "AND status = 'published' AND owner_reply IS NULL", (v, lid))["n"]
    except Exception:
        unreplied = 0
    if unreplied:
        rows.append(f"<a href='/portal/listing/{v}/{lid}#reviews'>⭐ {esc(_t('gl_reviews'))}<span class='n'>{unreplied}</span></a>")
    try:
        from .. import qa
        qs = qa.unanswered(limit=3, vertical=v, city=r.get("city"))
    except Exception:
        qs = []
    for q in qs[:2]:
        rows.append(f"<a href='/q/{esc(q['slug'])}?as={v}:{lid}'>💬 {esc(_t('gl_question'))}: {esc(q['title'][:70])}<span class='n'>→</span></a>")
    if v in ("temples", "studios", "community", "education"):
        cal = (f"<form method='post' action='/account/business/{v}/{lid}/calendar' style='display:flex;gap:8px;flex-wrap:wrap;"
               f"border:1px solid var(--line);border-radius:10px;padding:10px 12px;background:var(--panel)'>"
               f"📅 {esc(_t('gl_calendar'))} <input name='ics_url' placeholder='https://…/calendar.ics' "
               f"style='flex:1;min-width:180px'><button class='btn btn-ghost btn-sm'>{esc(_t('gl_connect'))}</button></form>")
        rows.append(cal)
    rows.append(f"<a href='/account/business/{v}/{lid}/review-kit'>🧾 {esc(_t('gl_kit'))}<span class='n'>→</span></a>")
    return GL_CSS + f"<div class='gl'><b>{esc(_t('gl_title'))}</b>{''.join(rows)}</div>"


routes = [
    Route("/account/business/{vertical}/{id:int}/complete", wizard, methods=["GET"]),
    Route("/account/business/{vertical}/{id:int}/complete", wizard_save, methods=["POST"]),
    Route("/account/business/{vertical}/{id:int}/photos", wizard_photos, methods=["POST"]),
    Route("/account/business/{vertical}/{id:int}/fill", wizard_fill, methods=["POST"]),
    Route("/account/business/{vertical}/{id:int}/review-kit", review_kit, methods=["GET"]),
    Route("/account/business/{vertical}/{id:int}/calendar", calendar_feed, methods=["POST"]),
    Route("/listing/{vertical}/{id:int}/review-qr.svg", review_qr, methods=["GET"]),
]
