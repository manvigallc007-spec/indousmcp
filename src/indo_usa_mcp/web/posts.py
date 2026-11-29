"""Community posters on the web: the /post upload page, one public page per poster (with Event
structured data for Google, a calendar file, map, share buttons), the owner's "My posters", the
one-click extend link from the reminder email, and Admin -> Posters. The logic lives in posters.py.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import time
from urllib.parse import quote

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from .. import db, posters
from ..config import settings
from . import i18n, shell
from .auth import portal_email, require_admin, verify_captcha
from .common import admin_page, captcha_field, esc, share_html, state_select

_ERR = {
    "needs_login": "Please sign in to post a poster.",
    "vision_unavailable": "Poster reading isn't switched on yet — please check back soon.",
    "disabled": "Posting is switched off right now.",
    "daily_limit": "You've reached today's limit of new posters — please try again tomorrow.",
    "live_limit": "You already have the maximum number of posters up. End one in My posters first.",
    "unsupported_type": "Please choose a JPG, PNG, WEBP or HEIC photo, or a 1-page PDF.",
    "file_too_large": "That file is too large (max {mb} MB).",
    "image_too_small": "That image is too small to read — please use a larger photo.",
    "image_too_large": "That image is too large to process.",
    "not_an_image": "That file couldn't be opened as an image or PDF.",
    "empty": "That file was empty.",
    "pdf_unsupported": "PDF posters aren't supported on this server yet — please upload a photo.",
    "extraction_failed": "I couldn't read that poster. Please try a clearer, straight-on photo.",
    "vision_error": "The poster reader isn't responding right now — please try again in a few minutes.",
    "not_found": "That poster wasn't found.",
    "internal_error": "Something went wrong on our side reading that poster — please try again.",
    "draft_expired": "That poster preview has expired — please drop the poster in again.",
    "guest_limit": "You've read several posters without an account — please sign in to keep going.",
}


def _t(key: str, **kw) -> str:
    """UI string in the visitor's language (Hindi / Telugu / English); poster CONTENT is never translated."""
    s = i18n.tr(key)
    return s.format(**kw) if kw else s


def kind_label(kind: str, *, long: bool = False) -> str:
    return _t(("pkl_" if long else "pk_") + kind) if kind in posters.KINDS else ""


def cat_label(cat: str) -> str:
    return _t("pc_" + cat) if cat in posters.CATEGORIES else ""


def err_text(code: str | None) -> str:
    if i18n.lang() != "en":
        key = "e_" + (code or "")
        return _t(key if key in i18n._T else "e_generic", mb=settings.max_upload_mb)
    return _ERR.get(code or "", "Sorry, that didn't work.").format(mb=settings.max_upload_mb)


def _status_msg(p: dict, msg_en: str | None) -> str | None:
    """posters.describe_status in the visitor's language (English passes through unchanged)."""
    if i18n.lang() == "en":
        return msg_en
    title = p.get("title") or "…"
    st = p.get("status")
    if st == "live" and p.get("expires_at"):
        e = p["expires_at"].astimezone(posters._tz(p.get("state")))
        out = _t("st_live", title=title, until=f"{e:%a %b} {e.day}", days=settings.posts_max_days)
    elif st == "pending":
        why = ", ".join(_t("rr_" + r) for r in (p.get("review_reason") or "").split(",") if r)
        out = _t("st_pending", title=title, why=why)
    elif st == "needs_info":
        out = _t("st_needs", title=title)
    else:
        return msg_en
    if (msg_en or "").startswith("You've already sent this poster."):
        out = _t("st_already") + " " + out
    return out


def _question(p: dict, ask: str | None, q_en: str | None) -> str | None:
    if not ask or i18n.lang() == "en":
        return q_en
    q = _t("q_" + ask)
    if p.get("review_reason") == "past" and ask == "date":
        q = _t("q_past") + q
    return q


def _json_post(p: dict) -> dict:
    """What the browser needs to show the preview / edit card."""
    tz = posters._tz(p.get("state"))
    s, e = p.get("start_at"), p.get("end_at")
    return {
        "id": p["id"], "status": p["status"], "kind": p["kind"], "category": p["category"],
        "title": p.get("title") or "", "description": p.get("description") or "",
        "title_orig": p.get("title_orig") or "", "lang": p.get("lang") or "en",
        "start_date": s.astimezone(tz).date().isoformat() if s else "",
        "start_time": s.astimezone(tz).strftime("%H:%M") if s and s.astimezone(tz).time() != dt.time(0) else "",
        "end_date": e.astimezone(tz).date().isoformat() if e else "",
        "recurrence": p.get("recurrence") or "", "online": bool(p.get("online")),
        "venue": p.get("venue") or "", "address": p.get("address") or "", "city": p.get("city") or "",
        "state": p.get("state") or "", "phone": p.get("phone") or "", "website": p.get("website") or "",
        "organizer": p.get("organizer") or "", "missing": list(p.get("missing") or []),
        "image": f"/uploads/{p['image_path']}" if p.get("image_path") else "",
        "url": posters.path_for(p) if p["status"] in ("live", "expired") else "",
        "expires": p["expires_at"].astimezone(tz).strftime("%a %b %d") if p.get("expires_at") else "",
    }


def business_card(p: dict, email: str | None) -> dict | None:
    """The 'grow your business' card after a poster: confirm the listing match / add it pre-filled /
    claim it / complete the profile (+ weekly repeat). Text is in the viewer's language."""
    try:
        from .. import business_link
        ns = business_link.next_steps(p, email)
    except Exception:
        return None
    if not ns:
        return None
    pid = p["id"]
    if ns["state"] == "match":
        where = ", ".join(x for x in (ns.get("city"), ns.get("state_code")) if x)
        return {"state": "match", "text": _t("bz_match_q", name=ns["name"] + (f" ({where})" if where else "")),
                "sub": _t("bz_match_sub"),
                "buttons": [{"label": _t("bz_yes"), "action": f"/post/{pid}/link/confirm", "primary": True},
                            {"label": _t("bz_no"), "action": f"/post/{pid}/link/dismiss"}]}
    if ns["state"] == "add":
        return {"state": "add", "text": _t("bz_add", name=ns.get("name") or ""), "sub": _t("bz_add_sub"),
                "buttons": [{"label": _t("bz_add_btn"), "href": ns["add_url"], "primary": True}]}
    if ns["state"] == "claim":
        return {"state": "claim", "text": _t("bz_claim", name=ns["name"]), "sub": _t("bz_claim_sub"),
                "buttons": [{"label": _t("bz_claim_btn"), "href": ns["claim_url"], "primary": True}]}
    # owned
    done = ns["pct"] >= 100
    card = {"state": "owned", "pct": ns["pct"],
            "text": _t("bz_done", name=ns["name"]) if done else _t("bz_owned", name=ns["name"], pct=ns["pct"]),
            "sub": "" if done else (_t("bz_next", what=_t("nk_" + ns["next_key"])) + " " + _t("bz_reward")),
            "buttons": ([] if done else [{"label": _t("bz_complete_btn"), "href": ns["wizard_url"], "primary": True}])
            + [{"label": _t("bz_view_listing"), "href": ns["listing_url"]}],
            "repeat": {"on": ns["repeat"], "label": _t("bz_repeat"), "action": f"/post/{pid}/repeat"}}
    return card


def share_links(p: dict) -> dict:
    """Ready-made share links shown right after a poster goes live -- every share is free reach."""
    url = posters.url_for(p)
    when = ""
    if p.get("start_at"):
        s = p["start_at"].astimezone(posters._tz(p.get("state")))
        when = f" · {s:%a %b} {s.day}"
    where = f" · {p['city']}" if p.get("city") else ""
    text = f"{p.get('title') or 'Check this out'}{when}{where}\n{url}"
    return {"url": url, "text": text, "whatsapp": "https://wa.me/?text=" + quote(text),
            "facebook": "https://www.facebook.com/sharer/sharer.php?u=" + quote(url, safe=""),
            "x": "https://twitter.com/intent/tweet?text=" + quote(text)}


def signin_links(nxt: str) -> list[dict]:
    q = "?next=" + quote(nxt, safe="/")
    out = []
    if settings.google_oauth_enabled:
        out.append({"label": _t("si_google"), "url": "/portal/google" + q, "primary": True})
    if getattr(settings, "facebook_login_enabled", False):
        out.append({"label": _t("si_facebook"), "url": "/auth/facebook" + q})
    out.append({"label": _t("si_email"), "url": "/login" + q})
    out.append({"label": _t("si_new"), "url": "/signup" + q})
    return out


def result_json(res: dict, status: int = 200, *, nxt: str = "/post") -> JSONResponse:
    if not res.get("ok"):
        code = res.get("error")
        body = {"ok": False, "error": code, "message": err_text(code)}
        if code in ("needs_login", "guest_limit"):
            body["signin"] = signin_links(nxt)
        return JSONResponse(body, status_code=401 if code in ("needs_login", "guest_limit") else
                            400 if status == 200 else status)
    if res.get("guest"):
        pv = dict(res["preview"])
        if pv.get("kind_key"):
            pv["kind"] = kind_label(pv["kind_key"], long=True)
        if pv.get("category_key"):
            pv["category"] = cat_label(pv["category_key"])
        if pv.get("missing"):
            pv["missing_text"] = _t("g_after", fields=", ".join(_t("f_" + ("date" if m == "date" else m))
                                                                 for m in pv["missing"]))
        return JSONResponse({"ok": True, "guest": True, "preview": pv, "signin": signin_links(nxt),
                             "message": _t("g_msg")})
    p = res["post"]
    return JSONResponse({"ok": True, "status": p["status"], "message": _status_msg(p, res.get("message")),
                         "question": _question(p, res.get("ask"), res.get("question")), "ask": res.get("ask"),
                         "post": _json_post(p),
                         "url": posters.path_for(p) if p["status"] == "live" else None,
                         "share": share_links(p) if p["status"] == "live" else None,
                         "business": business_card(p, p.get("owner_email"))})


# =============================================================================== upload API
async def _read_upload(request: Request) -> bytes | None:
    form = await request.form()
    f = form.get("poster") or form.get("image") or form.get("file")
    if f is None or not hasattr(f, "read"):
        return None
    return await f.read()


_GUEST_READS_PER_HOUR = 4


async def upload_api(request: Request) -> JSONResponse:
    """POST multipart 'poster' -> read + decide. Used by /post and by Dost's chat.

    Signed out: the poster is still read and previewed (post first, sign in after) -- throttled per
    visitor, since each read is an AI call -- and publishes the moment they sign in (see claim_api)."""
    email = portal_email(request)
    channel = "chat" if request.query_params.get("from") == "chat" else "web"
    nxt = "/" if channel == "chat" else "/post"
    data = await _read_upload(request)
    if not data:
        return result_json({"ok": False, "error": "empty"}, nxt=nxt)
    if not email:
        from .security import record_attempt, throttle_ip, too_many_attempts
        key = "guestposter:" + throttle_ip(request)
        if too_many_attempts(key, limit=_GUEST_READS_PER_HOUR, window=3600.0):
            return result_json({"ok": False, "error": "guest_limit"}, nxt=nxt)
        record_attempt(key)
        res = await run_in_threadpool(posters.preview, data, channel=channel)
        if res.get("ok"):
            request.session["poster_draft"] = res["token"]
        return result_json(res, nxt=nxt)
    # reading a poster takes seconds (an AI call): run it off the event loop so the site stays responsive
    return result_json(await run_in_threadpool(posters.process, email, data, channel=channel), nxt=nxt)


async def share_fallback(request: Request) -> Response:
    """The share sheet posted here without the service worker (first launch / old cache): read it
    the normal way and land on the result."""
    email = portal_email(request)
    data = await _read_upload(request)
    if not data:
        return RedirectResponse("/post", status_code=303)
    if not email:
        from .security import record_attempt, throttle_ip, too_many_attempts
        key = "guestposter:" + throttle_ip(request)
        if too_many_attempts(key, limit=_GUEST_READS_PER_HOUR, window=3600.0):
            return RedirectResponse("/login?next=/post", status_code=303)
        record_attempt(key)
        res = await run_in_threadpool(posters.preview, data, channel="web")
        if res.get("ok"):
            request.session["poster_draft"] = res["token"]
            return RedirectResponse("/login?next=/post", status_code=303)
        return RedirectResponse("/post", status_code=303)
    res = await run_in_threadpool(posters.process, email, data, channel="web")
    if res.get("ok") and res["post"]["status"] == "live":
        return RedirectResponse(posters.path_for(res["post"]), status_code=303)
    return RedirectResponse("/account/posts", status_code=303)


async def link_confirm(request: Request) -> JSONResponse:
    from .. import business_link
    email = portal_email(request)
    if not email:
        return result_json({"ok": False, "error": "needs_login"})
    res = await run_in_threadpool(business_link.confirm, int(request.path_params["id"]), email)
    if not res.get("ok"):
        return result_json(res)
    p = posters.get(res["post"]["id"])
    msg = _t("bz_claimed_now") if res.get("claimed_now") else (_t("bz_linked") if res.get("owned") else "")
    if "application/json" not in (request.headers.get("accept") or ""):
        return RedirectResponse(res.get("claim_url") or "/account/posts?saved=1", status_code=303)
    return JSONResponse({"ok": True, "message": msg, "business": business_card(p, email)})


async def link_dismiss(request: Request) -> JSONResponse:
    from .. import business_link
    email = portal_email(request)
    if not email:
        return result_json({"ok": False, "error": "needs_login"})
    res = await run_in_threadpool(business_link.dismiss, int(request.path_params["id"]), email)
    if not res.get("ok"):
        return result_json(res)
    p = posters.get(res["post"]["id"])
    if "application/json" not in (request.headers.get("accept") or ""):
        return RedirectResponse("/account/posts?saved=1", status_code=303)
    return JSONResponse({"ok": True, "business": business_card({**p, "link_suggested": None}, email)})


async def repeat_toggle(request: Request) -> Response:
    """JSON {on: bool} from the success card, or a plain form post from My posters."""
    from .. import business_link
    email = portal_email(request)
    if not email:
        return result_json({"ok": False, "error": "needs_login"})
    is_json = "application/json" in (request.headers.get("content-type") or "")
    if is_json:
        try:
            on = bool((await request.json()).get("on"))
        except Exception:
            on = False
    else:
        on = (await request.form()).get("on") == "1"
    res = await run_in_threadpool(business_link.set_repeat, int(request.path_params["id"]), email, on)
    if is_json:
        return JSONResponse({"ok": res.get("ok", False), "on": on,
                             "message": _t("bz_repeat_on" if on else "bz_repeat_off") if res.get("ok") else err_text(res.get("error"))})
    return RedirectResponse("/account/posts?saved=1", status_code=303)


def has_draft(request: Request) -> bool:
    return bool(request.session.get("poster_draft"))


async def claim_api(request: Request) -> JSONResponse:
    """After sign-in: publish the poster read while signed out (token from this browser's session)."""
    email = portal_email(request)
    channel = "chat" if request.query_params.get("from") == "chat" else "web"
    if not email:
        return result_json({"ok": False, "error": "needs_login"})
    token = request.session.pop("poster_draft", None)
    if not token:
        return result_json({"ok": False, "error": "draft_expired"})
    return result_json(await run_in_threadpool(posters.claim, token, email, channel=channel))


async def answer_api(request: Request) -> JSONResponse:
    email = portal_email(request)
    if not email:
        return result_json({"ok": False, "error": "needs_login"})
    try:
        body = await request.json()
    except Exception:
        body = {}
    text = str(body.get("text") or "")[:500]
    return result_json(await run_in_threadpool(posters.answer, int(request.path_params["id"]), email, text))


async def save_api(request: Request) -> Response:
    """The preview/edit form. JSON in/out from the /post page; a plain form post redirects."""
    email = portal_email(request)
    if not email:
        return result_json({"ok": False, "error": "needs_login"})
    is_json = "application/json" in (request.headers.get("content-type") or "")
    if is_json:
        try:
            raw = await request.json()
        except Exception:
            raw = {}
    else:
        raw = dict(await request.form())
        raw["online"] = raw.get("online") in ("on", "1", "true")
    pid = int(request.path_params["id"])
    res = await run_in_threadpool(posters.update_fields, pid, email, raw)
    if is_json:
        return result_json(res)
    return RedirectResponse(f"/account/posts?saved={pid}", status_code=303)


# =============================================================================== /post page
_CSS = """
 .pz{border:2px dashed var(--line-2);border-radius:var(--r-lg,16px);padding:34px 18px;text-align:center;
   background:var(--panel);cursor:pointer;transition:border-color .15s,background .15s}
 .pz.drag{border-color:var(--brand);background:var(--brand-tint)}
 .pz h2{margin:6px 0 4px;font-size:22px}
 .pz .big{font-size:42px;line-height:1}
 .pz .btns{display:flex;gap:10px;justify-content:center;flex-wrap:wrap;margin-top:14px}
 .pz input{display:none}
 .steps{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr));gap:10px;margin:18px 0}
 .steps div{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px;font-size:14px;color:var(--ink-2)}
 .steps b{display:block;color:var(--ink);margin-bottom:2px}
 .prog{height:6px;border-radius:99px;background:var(--panel-2);overflow:hidden;margin:14px 0 4px}
 .prog i{display:block;height:100%;width:0;background:var(--brand);transition:width .3s}
 .pv{display:grid;grid-template-columns:minmax(0,320px) minmax(0,1fr);gap:20px;align-items:start;margin-top:18px}
 @media(max-width:760px){.pv{grid-template-columns:1fr}}
 .pv img{width:100%;border-radius:12px;border:1px solid var(--line)}
 .pv form{display:grid;grid-template-columns:1fr 1fr;gap:4px 12px}
 .pv form .full{grid-column:1/-1}
 @media(max-width:520px){.pv form{grid-template-columns:1fr}}
 .pv label{font-size:13px;color:var(--muted);margin-top:6px;display:block}
 .pv .miss input,.pv .miss select{border-color:var(--danger,#c0392b);background:var(--danger-tint,#fdecea)}
 .pv .miss label::after{content:' — ' attr(data-need);color:var(--danger,#c0392b);font-weight:700}
 .msg{padding:12px 14px;border-radius:12px;margin:12px 0;background:var(--panel-2)}
 .msg.ok{background:var(--ok-tint,#e8f6ee)}
 .msg.err{background:var(--danger-tint,#fdecea)}
 .chans{display:flex;gap:10px;flex-wrap:wrap;margin-top:12px;font-size:14px;color:var(--ink-2)}
 .chans span{background:var(--panel-2);border-radius:99px;padding:6px 12px}
 .sgn{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0 4px}
 .biz{border:1px solid var(--line);border-left:4px solid var(--brand);border-radius:12px;padding:12px 14px;margin:10px 0 16px;background:var(--panel)}
 .biz .bar{height:8px;border-radius:99px;background:var(--panel-2);overflow:hidden;margin-top:8px}
 .biz .bar i{display:block;height:100%;background:var(--brand)}
 .biz .rep{display:flex;gap:8px;align-items:center;margin-top:8px;font-size:14px}
 .biz .rep input{width:auto;margin:0}
 .gfacts{display:grid;gap:6px;margin:10px 0}
 .shr{border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin:10px 0 16px;background:var(--panel)}
"""

_JS = r"""
(function(){
const zone=document.getElementById('pz'),inp=document.getElementById('pf'),cam=document.getElementById('pc'),
  out=document.getElementById('pout'),prog=document.getElementById('prog');
if(!zone)return;
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
['dragenter','dragover'].forEach(e=>zone.addEventListener(e,ev=>{ev.preventDefault();zone.classList.add('drag');}));
['dragleave','drop'].forEach(e=>zone.addEventListener(e,ev=>{ev.preventDefault();zone.classList.remove('drag');}));
zone.addEventListener('drop',ev=>{const f=ev.dataTransfer.files&&ev.dataTransfer.files[0];if(f)send(f);});
zone.addEventListener('click',ev=>{if(ev.target.tagName!=='BUTTON')inp.click();});
document.addEventListener('paste',ev=>{const it=[...(ev.clipboardData||{}).items||[]].find(i=>i.kind==='file');if(it)send(it.getAsFile());});
[inp,cam].forEach(i=>i&&i.addEventListener('change',()=>{const f=i.files&&i.files[0];i.value='';if(f)send(f);}));
function bar(p){prog.hidden=false;prog.firstChild.style.width=p+'%';}
function send(file){
  out.innerHTML='<div class="msg">'+esc(L.js_reading)+'</div>';bar(15);
  let p=15,secs=0;const t=setInterval(()=>{p=Math.min(92,p+3);bar(p);secs++;
    if(secs===12)out.firstChild.textContent=L.js_still;},1000);
  const fd=new FormData();fd.append('poster',file);
  const ac=new AbortController();const kill=setTimeout(()=>ac.abort(),100000);
  fetch('/post/upload',{method:'POST',body:fd,signal:ac.signal}).then(r=>r.json()).then(d=>{clearInterval(t);clearTimeout(kill);bar(100);
    setTimeout(()=>prog.hidden=true,500);show(d);}).catch(e=>{clearInterval(t);clearTimeout(kill);prog.hidden=true;
    out.innerHTML='<div class="msg err">'+esc(e&&e.name==='AbortError'?L.js_toolong:L.js_failed)+'</div>';});
}
const CATS=__CATS__,KINDS=__KINDS__,STATES=__STATES__,L=__L__;
function opt(map,sel){return Object.entries(map).map(([k,v])=>`<option value="${k}"${k===sel?' selected':''}>${esc(v)}</option>`).join('');}
function f(p,name,label,type,full){const miss=(p.missing||[]).includes(name==='start_date'?'date':name==='city'||name==='state'?'city':name);
  return `<div class="${full?'full ':''}${miss?'miss':''}"><label data-need="${esc(L.f_needed)}">${esc(label)}</label><input name="${name}" type="${type||'text'}" value="${esc(p[name])}"></div>`;}
function signin(list){return '<div class="sgn">'+(list||[]).map(s=>`<a class="btn ${s.primary?'btn-primary':'btn-ghost'}" href="${esc(s.url)}">${esc(s.label)}</a>`).join('')+'</div>';}
function shareBox(s){if(!s)return '';
  return `<div class="shr"><b>${esc(L.sh_head)}</b><div class="sgn">
  <a class="btn btn-primary" target="_blank" rel="noopener" href="${esc(s.whatsapp)}">WhatsApp</a>
  <a class="btn btn-ghost" target="_blank" rel="noopener" href="${esc(s.facebook)}">Facebook</a>
  <a class="btn btn-ghost" target="_blank" rel="noopener" href="${esc(s.x)}">X</a>
  <button type="button" class="btn btn-ghost" data-copy="${esc(s.url)}">${esc(L.sh_copy)}</button></div>
  <div class="muted" style="font-size:13px;margin-top:6px">${esc(L.sh_tip)}</div></div>`;}
out.addEventListener('click',ev=>{const b=ev.target.closest('[data-copy]');if(!b)return;
  (navigator.clipboard?navigator.clipboard.writeText(b.dataset.copy):Promise.reject()).then(()=>{b.textContent=L.sh_copied;},()=>{prompt('Copy this link',b.dataset.copy);});});
function bizCard(b){if(!b)return '';
  let h=`<div class="biz" id="biz"><b>${esc(b.text)}</b>`;
  if(b.pct!=null&&b.pct<100)h+=`<div class="bar"><i style="width:${b.pct}%"></i></div>`;
  if(b.sub)h+=`<div class="muted" style="font-size:14px;margin-top:4px">${esc(b.sub)}</div>`;
  h+='<div class="sgn">'+(b.buttons||[]).map(x=>x.href?`<a class="btn ${x.primary?'btn-primary':'btn-ghost'}" href="${esc(x.href)}">${esc(x.label)}</a>`
    :`<button type="button" class="btn ${x.primary?'btn-primary':'btn-ghost'}" data-act="${esc(x.action)}">${esc(x.label)}</button>`).join('')+'</div>';
  if(b.repeat)h+=`<label class="rep"><input type="checkbox" data-rep="${esc(b.repeat.action)}" ${b.repeat.on?'checked':''}> ${esc(b.repeat.label)}</label>`;
  return h+'</div>';}
out.addEventListener('click',ev=>{const a=ev.target.closest('[data-act]');if(!a)return;a.disabled=true;
  fetch(a.dataset.act,{method:'POST',headers:{'Accept':'application/json'}}).then(r=>r.json()).then(d=>{const box=document.getElementById('biz');if(!box)return;
    box.outerHTML=(d.message?`<div class="msg ok">${esc(d.message)}</div>`:'')+bizCard(d.business);});});
out.addEventListener('change',ev=>{const c=ev.target.closest('[data-rep]');if(!c)return;
  fetch(c.dataset.rep,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({on:c.checked})})
    .then(r=>r.json()).then(d=>{if(!d.ok)c.checked=!c.checked;});});
function guest(d){const v=d.preview||{};
  const rows=[[L.g_what,[v.kind,v.category].filter(Boolean).join(' · ')],[L.g_when,v.when],[L.g_where,v.where],[L.g_price,v.price]]
    .filter(r=>r[1]).map(r=>`<div><span class="muted">${esc(r[0])}</span> ${esc(r[1])}</div>`).join('');
  out.innerHTML=`<div class="msg ok">${esc(d.message)}</div><div class="pv"><div>${v.image?`<img src="${esc(v.image)}" alt="Your poster">`:''}</div>
  <div><h2 style="margin:0 0 6px">${esc(v.title||'Your poster')}</h2>${v.description?`<p>${esc(v.description)}</p>`:''}<div class="gfacts">${rows}</div>
  ${v.missing_text?'<p class="muted">'+esc(v.missing_text)+'</p>':''}
  ${signin(d.signin)}</div></div>`;
  out.scrollIntoView({behavior:'smooth',block:'start'});}
if(/[?&]shared=1/.test(location.search)&&window.caches){caches.open('na-share').then(c=>c.match('/shared-poster').then(r=>{
  if(!r)return;c.delete('/shared-poster');history.replaceState(null,'','/post');
  r.blob().then(b=>send(new File([b],decodeURIComponent(r.headers.get('x-name')||'poster'),{type:b.type||'image/jpeg'})));}));}
if(window.__POSTER_CLAIM){out.innerHTML='<div class="msg">'+esc(L.js_publishing)+'</div>';
  fetch('/post/claim',{method:'POST'}).then(r=>r.json()).then(d=>{if(d.ok||d.error!=='draft_expired')show(d);else out.innerHTML='';}).catch(()=>{out.innerHTML='';});}
function show(d){
  if(d.ok&&d.guest)return guest(d);
  if(!d.ok){out.innerHTML=`<div class="msg err">${esc(d.message)}</div>`+(d.signin?signin(d.signin):'');return;}
  const p=d.post,live=d.status==='live';
  let head=`<div class="msg ${live?'ok':''}">${esc(d.message)}${d.question?'<br><b>'+esc(d.question)+'</b>':''}</div>`;
  if(live)head+=`<p><a class="btn btn-primary" href="${esc(p.url)}">${esc(L.b_view)}</a> <a class="btn btn-ghost" href="/account/posts">${esc(L.b_mine)}</a></p>`+shareBox(d.share);
  head+=bizCard(d.business);
  const stMiss=(p.missing||[]).includes('city');
  out.innerHTML=head+`<div class="pv"><div>${p.image?`<img src="${esc(p.image)}" alt="Your poster">`:''}</div>
  <form id="pe"><div class="full"><label>${esc(L.f_what)}</label><select name="kind">${opt(KINDS,p.kind)}</select></div>
  <div class="full"><label>${esc(L.f_category)}</label><select name="category">${opt(CATS,p.category)}</select></div>
  ${f(p,'title',L.f_title,'text',true)}
  <div class="full"><label>${esc(L.f_desc)}</label><textarea name="description" rows="3">${esc(p.description)}</textarea></div>
  ${f(p,'start_date',L.f_date,'date')}${f(p,'start_time',L.f_time,'time')}
  <div><label>${esc(L.f_end)}</label><input name="end_date" type="date" value="${esc(p.end_date)}"></div>
  ${f(p,'recurrence',L.f_repeat,'text')}
  <div class="full"><label><input type="checkbox" name="online" ${p.online?'checked':''}> ${esc(L.f_online)}</label></div>
  ${f(p,'venue',L.f_venue,'text',true)}${f(p,'address',L.f_address,'text',true)}
  ${f(p,'city',L.f_city,'text')}<div class="${stMiss?'miss':''}"><label data-need="${esc(L.f_needed)}">${esc(L.f_state)}</label><select name="state"><option value="">—</option>${STATES.map(s=>`<option${s===p.state?' selected':''}>${s}</option>`).join('')}</select></div>
  ${f(p,'phone',L.f_phone,'tel')}${f(p,'website',L.f_website,'url')}${f(p,'organizer',L.f_organizer,'text',true)}
  <div class="full" style="margin-top:12px"><button type="submit" class="btn btn-primary">${esc(live?L.f_save:L.f_publish)}</button></div></form></div>`;
  document.getElementById('pe').addEventListener('submit',ev=>{ev.preventDefault();
    const fd=new FormData(ev.target),o={};fd.forEach((v,k)=>o[k]=v);o.online=!!fd.get('online');
    fetch('/post/'+p.id+'/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(o)})
      .then(r=>r.json()).then(show);});
  out.scrollIntoView({behavior:'smooth',block:'start'});
}
})();
"""

_STATES = ["AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS",
           "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC",
           "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY"]


def _channels_html() -> str:
    bits = [f"<span>{esc(_t('pp_chan_chat'))}</span>"]
    if settings.poster_inbox_enabled:
        bits.append(f"<span>✉️ Email it to <b>{esc(settings.poster_inbox_address)}</b></span>")
    if settings.whatsapp_enabled and settings.whatsapp_display_number:
        bits.append(f"<span>🟢 WhatsApp it to <b>{esc(settings.whatsapp_display_number)}</b> "
                    "(link your number in <a href='/account/settings'>settings</a>)</span>")
    return "<div class='chans'>" + "".join(bits) + "</div>"


def post_page(request: Request) -> HTMLResponse:
    email = portal_email(request)
    days = settings.posts_max_days
    aname, plat = settings.assistant_name, settings.platform_name
    intro = (f"<h1>{esc(_t('pp_title'))}</h1><p class='muted'>{esc(_t('pp_intro', aname=aname, days=days))}</p>")
    steps = (f"<div class='steps'><div><b>{esc(_t('pp_s1'))}</b>{esc(_t('pp_s1d'))}</div>"
             f"<div><b>{esc(_t('pp_s2'))}</b>{esc(_t('pp_s2d'))}</div>"
             f"<div><b>{esc(_t('pp_s3'))}</b>{esc(_t('pp_s3d', plat=plat, aname=aname))}</div></div>")
    signin = ""
    if not email:
        signin = f"<div class='msg'>{esc(_t('pp_guest', aname=aname))}</div>"
    elif not posters.reading_enabled():
        signin = f"<div class='msg err'>{esc(_t('pp_reading_off'))}</div>"
    accept = posters.ACCEPT_ATTR
    zone = (f"<div class='pz' id='pz' role='button' tabindex='0' aria-label='{esc(_t('pp_choose'))}'>"
            f"<div class='big'>🖼️</div><h2>{esc(_t('pp_drop'))}</h2>"
            f"<div class='muted'>{esc(_t('pp_drop_sub', mb=settings.max_upload_mb))}</div>"
            "<div class='btns'><button type='button' class='btn btn-primary' onclick=\"document.getElementById('pf').click()\">"
            f"{esc(_t('pp_choose'))}</button>"
            "<button type='button' class='btn btn-ghost' onclick=\"document.getElementById('pc').click()\">"
            f"{esc(_t('pp_photo'))}</button></div>"
            f"<input type='file' id='pf' accept='{accept}'><input type='file' id='pc' accept='image/*' capture='environment'>"
            "</div><div class='prog' id='prog' hidden><i></i></div><div id='pout'></div>")
    js_l = {k: _t(k) for k in i18n._T if k.startswith(("js_", "f_", "g_", "sh_", "b_"))}
    cats = {k: cat_label(k) for k in posters.CATEGORIES}
    kinds = {k: kind_label(k, long=True) for k in posters.KINDS}
    js = (_JS.replace("__CATS__", json.dumps(cats, ensure_ascii=False))
          .replace("__KINDS__", json.dumps(kinds, ensure_ascii=False))
          .replace("__STATES__", json.dumps(_STATES)).replace("__L__", json.dumps(js_l, ensure_ascii=False)
                                                               .replace("<", "\\u003c")))
    claim = "<script>window.__POSTER_CLAIM=1</script>" if email and has_draft(request) else ""
    body = intro + signin + zone + _channels_html() + steps + claim + f"<script>{js}</script>"
    return shell.page(_t("pp_title"), body, canonical="/post", css=_CSS, width="read", noindex=False)


# =============================================================================== public page
def _fmt_when(p: dict) -> str:
    tz = posters._tz(p.get("state"))
    s, e = p.get("start_at"), p.get("end_at")
    if not s:
        return esc(p.get("recurrence") or "")
    s_l = s.astimezone(tz)
    out = f"{s_l:%A, %B} {s_l.day}, {s_l.year}"
    if s_l.time() != dt.time(0):
        out += " · " + s_l.strftime("%I:%M %p").lstrip("0")
    if e:
        e_l = e.astimezone(tz)
        if e_l.date() != s_l.date():
            out += f" – {e_l:%a %b} {e_l.day}"
        elif e_l.time() not in (dt.time(23, 59), dt.time(0)):
            out += " – " + e_l.strftime("%I:%M %p").lstrip("0")
    if p.get("recurrence"):
        out = f"{esc(p['recurrence'])} · from {out}"
    return out


def _phone(raw: str) -> str:
    d = "".join(ch for ch in raw if ch.isdigit())
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"({d[:3]}) {d[3:6]}-{d[6:]}" if len(d) == 10 else raw


def _iso(d: dt.datetime | None) -> str | None:
    return d.isoformat() if d else None


def jsonld(p: dict) -> str:
    url = posters.url_for(p)
    img = posters.image_url(p)
    if p["kind"] in ("event", "class"):
        place: dict = ({"@type": "VirtualLocation", "url": p.get("website") or url} if p.get("online") else
                       {"@type": "Place", "name": p.get("venue") or p.get("city") or "",
                        "address": {"@type": "PostalAddress", "streetAddress": p.get("address") or "",
                                    "addressLocality": p.get("city") or "", "addressRegion": p.get("state") or "",
                                    "addressCountry": "US"}})
        if not p.get("online") and p.get("lat") is not None:
            place["geo"] = {"@type": "GeoCoordinates", "latitude": p["lat"], "longitude": p["lng"]}
        data: dict = {
            "@context": "https://schema.org", "@type": "Event", "name": p["title"], "url": url,
            "description": p.get("description") or p["title"],
            "startDate": _iso(p.get("start_at") or p.get("went_live_at")),
            "endDate": _iso(p.get("end_at") or (p.get("expires_at") if p["kind"] == "class" else None)),
            "eventStatus": "https://schema.org/EventScheduled",
            "eventAttendanceMode": ("https://schema.org/OnlineEventAttendanceMode" if p.get("online")
                                    else "https://schema.org/OfflineEventAttendanceMode"),
            "location": place,
        }
        if img:
            data["image"] = [x for x in (img, posters.share_image_url(p)) if x]
        if p.get("organizer"):
            data["organizer"] = {"@type": "Organization", "name": p["organizer"],
                                 **({"url": p["website"]} if p.get("website") else {})}
        x = posters.extras(p)
        val = posters.price_value(x["price"])
        if val is not None or x["ticket_url"]:
            offer = {"@type": "Offer", "url": x["ticket_url"] or url, "priceCurrency": "USD",
                     "availability": "https://schema.org/InStock"}
            if val is not None:
                offer["price"] = f"{val:g}"
            if p.get("went_live_at"):
                offer["validFrom"] = _iso(p["went_live_at"])
            data["offers"] = offer
            data["isAccessibleForFree"] = val == 0
        if x["performers"]:
            data["performer"] = [{"@type": "Person", "name": n} for n in x["performers"]]
        if p.get("recurrence"):
            data["eventSchedule"] = {"@type": "Schedule", "repeatFrequency": "P1W",
                                     "description": p["recurrence"]}
        if not data["endDate"]:
            data.pop("endDate")
    else:
        data = {"@context": "https://schema.org", "@type": "WebPage", "name": p["title"], "url": url,
                "description": p.get("description") or p["title"],
                "text": (p.get("text_orig") or "")[:3000] or None,
                "inLanguage": p.get("lang") or "en",
                "datePublished": _iso(p.get("went_live_at")), "expires": _iso(p.get("expires_at"))}
        if img:
            data["primaryImageOfPage"] = {"@type": "ImageObject", "contentUrl": img}
        data = {k: v for k, v in data.items() if v is not None}
    crumbs = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": "Home", "item": settings.public_web_url.rstrip("/") + "/"},
        {"@type": "ListItem", "position": 2, "name": "Events" if p["kind"] in ("event", "class") else "Community posts",
         "item": settings.public_web_url.rstrip("/") + ("/events" if p["kind"] in ("event", "class") else "/board")},
        {"@type": "ListItem", "position": 3, "name": p["title"], "item": url}]}
    return json.dumps([data, crumbs], ensure_ascii=False, default=str).replace("<", "\\u003c")


_PAGE_CSS = """
 .pp{padding-top:18px;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,380px);gap:26px;align-items:start}
 @media(max-width:860px){.pp{grid-template-columns:1fr}.pp .poster{order:-1;max-width:440px}}
 .pp .poster img{width:100%;height:auto;border-radius:14px;border:1px solid var(--line);background:var(--panel-2)}
 .pp h1{margin:4px 0 6px;font-size:clamp(24px,4vw,34px);line-height:1.15}
 .pp .chip{display:inline-block;background:var(--brand-tint);color:var(--brand-strong);border-radius:99px;
   padding:3px 11px;font-size:13px;font-weight:700;margin-right:6px}
 .pp .facts{display:grid;gap:10px;margin:16px 0}
 .pp .facts div{display:flex;gap:10px;align-items:flex-start}
 .pp .facts .k{flex:0 0 22px;text-align:center}
 .pp .acts{display:flex;gap:8px;flex-wrap:wrap;margin:14px 0}
 .pp .orig{white-space:pre-wrap;background:var(--panel-2);border-radius:12px;padding:12px 14px;font-size:15px}
 .ended{background:var(--warn-tint,#fff4e0);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin-bottom:14px}
 .ctc{border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin-top:14px;background:var(--panel)}
 .ctc summary{cursor:pointer;font-weight:700}
 .rel a{display:block;padding:8px 0;border-bottom:1px solid var(--line)}
"""


def public_page(request: Request) -> Response:
    tail = request.path_params["slug"]
    try:
        pid = int(tail.rsplit("-", 1)[-1])
    except ValueError:
        return shell.page("Not found", "<h1>Poster not found</h1>", status=404, noindex=True)
    p = posters.find(pid)
    if not p:
        return shell.page("Not found", "<h1>This poster isn't available</h1>"
                          "<p><a href='/events'>See upcoming events</a></p>", status=404, noindex=True)
    canon = posters.path_for(p)
    if request.url.path != canon:
        return RedirectResponse(canon, status_code=301)
    from .. import analytics
    if p["status"] == "live" and not analytics.is_bot(request.headers.get("user-agent")):
        analytics.log_post_view(p["id"])
    ended = p["status"] == "expired"
    noindex = ended and p.get("ended_at") is not None and p["ended_at"] < posters._now() - dt.timedelta(days=90)
    kind_lbl = kind_label(p["kind"], long=True)
    cat_lbl = cat_label(p["category"])
    where = ", ".join(x for x in (p.get("venue"), p.get("address"), p.get("city"), p.get("state")) if x)
    facts = []
    when = _fmt_when(p)
    if when:
        facts.append(f"<div><span class='k'>🗓</span><span>{when}</span></div>")
    if p.get("online"):
        facts.append(f"<div><span class='k'>💻</span><span>{esc(_t('v_online'))}</span></div>")
    if where:
        maps = "https://www.google.com/maps/search/?api=1&query=" + quote(where)
        facts.append(f"<div><span class='k'>📍</span><span>{esc(where)} · "
                     f"<a href='{esc(maps)}' target='_blank' rel='noopener'>{esc(_t('v_directions'))}</a></span></div>")
    org = posters.org_for(p.get("owner_email"))
    if org:
        facts.append(f"<div><span class='k'>🏛️</span><span>{esc(_t('v_posted_by'))} <a href='{esc(posters.org_path(org))}'>"
                     f"{esc(org['org_name'])}</a></span></div>")
    if p.get("organizer") and (not org or p["organizer"].strip().lower() != org["org_name"].strip().lower()):
        facts.append(f"<div><span class='k'>👥</span><span>{esc(p['organizer'])}</span></div>")
    x = posters.extras(p)
    if x["price"] or x["ticket_url"]:
        tk = (f" · <a href='{esc(x['ticket_url'])}' target='_blank' rel='noopener nofollow ugc'>{esc(_t('v_tickets'))}</a>"
              if x["ticket_url"] else "")
        facts.append(f"<div><span class='k'>🎟</span><span>{esc(x['price'] or '')}{tk}</span></div>")
    if x["performers"]:
        facts.append(f"<div><span class='k'>🎤</span><span>{esc(', '.join(x['performers']))}</span></div>")
    if p.get("phone"):
        facts.append(f"<div><span class='k'>📞</span><a href='tel:{esc(p['phone'])}'>{esc(_phone(p['phone']))}</a></div>")
    if p.get("website"):
        facts.append(f"<div><span class='k'>🔗</span><a href='{esc(p['website'])}' target='_blank' "
                     f"rel='noopener nofollow ugc'>{esc(p['website'].split('://', 1)[-1][:60])}</a></div>")
    acts = [share_html(canon, p["title"])]
    if p["kind"] in ("event", "class") and p.get("start_at") and not ended:
        acts.append(f"<a class='btn btn-ghost' href='/post/{p['id']}.ics'>{esc(_t('v_calendar'))}</a>")
    contact = ""
    if not ended:
        sent = request.query_params.get("sent")
        contact = (f"<div class='msg ok'>{esc(_t('v_sent'))}</div>" if sent else
                   f"<details class='ctc'><summary>{esc(_t('v_contact'))}</summary>"
                   f"<form method='post' action='/post/{p['id']}/contact'>"
                   f"<label>{esc(_t('v_your_name'))}</label><input name='name' required maxlength='80'>"
                   f"<label>{esc(_t('v_your_email'))}</label><input name='email' type='email' required>"
                   f"<label>{esc(_t('v_message'))}</label><textarea name='body' rows='4' required maxlength='2000'></textarea>"
                   + captcha_field() + f"<button type='submit' class='btn btn-primary'>{esc(_t('v_send'))}</button></form></details>")
    qr_html = ""
    if not ended:
        qr_html = (f"<details class='ctc'><summary>{esc(_t('v_qr'))}</summary>"
                   f"<p class='muted' style='margin:6px 0'>{esc(_t('v_qr_tip'))}</p>"
                   f"<img src='/post/{p['id']}/qr.svg' alt='QR code linking to this page' width='180' height='180' "
                   "loading='lazy' style='background:var(--logo-bg);border-radius:8px;padding:6px'>"
                   f"<p><a class='btn btn-ghost' href='/post/{p['id']}/qr.svg?download=1'>{esc(_t('v_qr_dl'))}</a></p></details>")
    orig = ""
    if p.get("text_orig"):
        # Every word printed on the poster (performers, sponsors, prices, menus) as real page text, so
        # search engines and AI crawlers -- which can't read the image -- can find and quote it.
        lang = p.get("lang") or "en"
        lbl = esc(_t("v_says")) if lang == "en" else esc(_t("v_says_orig", lang=lang))
        orig = (f"<details open style='margin-top:14px'><summary>{lbl}</summary>"
                f"<div class='orig' lang='{esc(lang)}'>{esc(p['text_orig'])}</div></details>")
    ended_html = (f"<div class='ended'><b>{esc(_t('v_ended'))}</b> {esc(_t('v_ended_more'))}</div>"
                  if ended else "")
    related = posters.live(city=p.get("city"), state=p.get("state"), limit=6) if p.get("city") else []
    related = [r for r in related if r["id"] != p["id"]][:5]
    rel_html = ("<div class='rel' style='margin-top:20px'><h3>"
                + esc(_t("v_more_near", city=p.get("city") or _t("v_you"))) + "</h3>"
                + "".join(f"<a href='{esc(posters.path_for(r))}'>{esc(r['title'])}</a>" for r in related)
                + f"<a href='/events'>{esc(_t('v_all_events'))}</a></div>")
    poster_img = (f"<div class='poster'><img src='/uploads/{esc(p['image_path'])}' alt='{esc(p['title'])} poster' "
                  f"width='{p.get('image_w') or ''}' height='{p.get('image_h') or ''}'></div>"
                  if p.get("image_path") else "<div></div>")
    body = (
        "<div class='pp'><div>" + ended_html +
        f"<div><span class='chip'>{esc(kind_lbl)}</span><span class='chip'>{esc(cat_lbl)}</span></div>"
        f"<h1>{esc(p['title'])}</h1>"
        + (f"<div class='muted' lang='{esc(p.get('lang') or 'en')}'>{esc(p['title_orig'])}</div>" if p.get("title_orig") else "")
        + (f"<p style='font-size:17px'>{esc(p.get('description') or '')}</p>" if p.get("description") else "")
        + f"<div class='facts'>{''.join(facts)}</div><div class='acts'>{''.join(acts)}</div>"
        + orig + contact + qr_html + rel_html + "</div>" + poster_img + "</div>")
    desc = (p.get("description") or p["title"])[:200]
    if p.get("city"):
        desc = f"{desc} — {p['city']}, {p.get('state') or ''}".strip()
    return shell.page(p["title"], body, desc=desc, canonical=canon, image=posters.share_image_url(p) or "",
                      jsonld=jsonld(p), noindex=noindex, css=_PAGE_CSS,
                      active="/events" if p["kind"] in ("event", "class") else "")


def qr(request: Request) -> Response:
    p = posters.get(int(request.path_params["id"]))
    if not p or p["status"] not in ("live", "expired"):
        return Response(status_code=404)
    head = {"Cache-Control": "public, max-age=86400"}
    if request.query_params.get("download"):
        head["Content-Disposition"] = f'attachment; filename="{posters.slugify(p.get("title") or "poster")}-qr.svg"'
    return Response(posters.qr_svg(p), media_type="image/svg+xml", headers=head)


def ics(request: Request) -> Response:
    p = posters.find(int(request.path_params["id"]))
    if not p or not p.get("start_at"):
        return Response("not found", status_code=404)
    s = p["start_at"].astimezone(dt.timezone.utc)
    e = (p.get("end_at") or (s + dt.timedelta(hours=3))).astimezone(dt.timezone.utc)

    def x(v: str) -> str:
        return (v or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

    loc = ", ".join(v for v in (p.get("venue"), p.get("address"), p.get("city"), p.get("state")) if v)
    body = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{x(settings.platform_name)}//posters//EN", "BEGIN:VEVENT",
        f"UID:post-{p['id']}@{settings.public_web_url.split('://')[-1].split('/')[0]}",
        f"DTSTAMP:{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}", f"DTSTART:{s:%Y%m%dT%H%M%SZ}",
        f"DTEND:{e:%Y%m%dT%H%M%SZ}", f"SUMMARY:{x(p['title'])}", f"DESCRIPTION:{x((p.get('description') or '') + ' ' + posters.url_for(p))}",
        f"LOCATION:{x(loc)}", f"URL:{posters.url_for(p)}", "END:VEVENT", "END:VCALENDAR", ""])
    return Response(body, media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=\"{posters.slugify(p['title'])}.ics\""})


_CONTACT_HITS: dict[str, list[float]] = {}


async def contact(request: Request) -> Response:
    """'Contact the organizer': the printed email stays private (Q24); we relay the message."""
    p = posters.find(int(request.path_params["id"]))
    if not p:
        return Response("not found", status_code=404)
    form = await request.form()
    ip = (request.client.host if request.client else "?") or "?"
    now = time.time()
    hits = [t for t in _CONTACT_HITS.get(ip, []) if now - t < 3600]
    if len(hits) >= 5 or not verify_captcha(form):
        return shell.page("Try again", "<h1>Couldn't send that</h1><p>Please check the captcha and try again "
                          "in a little while.</p>", status=429, noindex=True)
    _CONTACT_HITS[ip] = hits + [now]
    name = (form.get("name") or "").strip()[:80]
    sender = (form.get("email") or "").strip()[:200]
    text = (form.get("body") or "").strip()[:2000]
    if "@" not in sender or not text:
        return RedirectResponse(posters.path_for(p), status_code=303)
    to = p.get("email") or p["owner_email"]
    db.execute("INSERT INTO listing_messages (vertical, listing_id, sender_name, sender_email, body) "
               "VALUES ('posts', %s, %s, %s, %s)", (p["id"], name, sender, text))
    await run_in_threadpool(posters._send, to, f"Message about “{p['title']}” from {settings.platform_name}",
                  f"{name} ({sender}) wrote about your poster {posters.url_for(p)}:\n\n{text}\n\n"
                  f"Reply directly to {sender}.")
    return RedirectResponse(posters.path_for(p) + "?sent=1", status_code=303)


# =============================================================================== owner
_MINE_CSS = """
 .mine{display:grid;gap:12px}
 .mine .it{display:grid;grid-template-columns:84px minmax(0,1fr) auto;gap:14px;align-items:center;
   border:1px solid var(--line);border-radius:14px;padding:10px;background:var(--panel)}
 @media(max-width:620px){.mine .it{grid-template-columns:64px minmax(0,1fr)}.mine .ops{grid-column:1/-1}}
 .mine img{width:84px;height:84px;object-fit:cover;border-radius:10px;background:var(--panel-2)}
 .mine .st{font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:.04em;border-radius:99px;padding:2px 9px}
 .st.live{background:var(--ok-tint,#e8f6ee);color:var(--ok,#1e7f4f)}
 .st.pending,.st.needs_info{background:var(--warn-tint,#fff4e0);color:var(--warn,#8a5a00)}
 .st.expired,.st.rejected{background:var(--panel-2);color:var(--muted)}
 .mine .ops{display:flex;gap:6px;flex-wrap:wrap}
 .mine .ops form{display:inline}
 .mine .ops button,.mine .ops a{font-size:13px;padding:6px 11px}
 .mine .bizl{grid-column:1/-1;display:flex;gap:8px;flex-wrap:wrap;align-items:center;font-size:14px;
   border-top:1px dashed var(--line);padding-top:8px}
 .mine .bizl .btn{font-size:13px;padding:6px 11px}
 .mine .lk{display:inline;margin:0}
 .ctc{border:1px solid var(--line);border-radius:12px;padding:12px 14px;background:var(--panel)}
 .ctc summary{cursor:pointer;font-weight:700}
 .orgf{display:grid;gap:4px;max-width:560px}
 .orgf label{font-size:13px;color:var(--muted);margin-top:6px}
 .orgf input,.orgf textarea{width:100%;box-sizing:border-box;padding:10px 12px;border:1px solid var(--line);
   border-radius:10px;background:var(--bg);color:var(--ink);font:inherit;font-size:15px}
 .orgf button{margin-top:10px;justify-self:start}
"""

_STATUS_LBL = {"live": "Live", "pending": "Being checked", "needs_info": "Needs details", "expired": "Ended",
               "rejected": "Not published"}


def _status_lbl(st: str) -> str:
    return _t("mp_" + st) if st in _STATUS_LBL else st


def account_posts(request: Request) -> Response:
    email = portal_email(request)
    if not email:
        return RedirectResponse("/login?next=/account/posts", status_code=303)
    rows = posters.list_for_owner(email)
    note = ""
    q = request.query_params
    if q.get("extended"):
        note = f"<div class='msg ok'>{esc(_t('mp_extended', days=settings.posts_max_days))}</div>"
    elif q.get("saved"):
        note = f"<div class='msg ok'>{esc(_t('mp_saved'))}</div>"
    elif q.get("err"):
        note = f"<div class='msg err'>{esc(err_text(q.get('err')) if q.get('err') in _ERR else 'That poster can’t be extended — the event may already be over.')}</div>"
    items = []
    for p in rows:
        tz = posters._tz(p.get("state"))
        sub = []
        if p["status"] == "live" and p.get("expires_at"):
            left = p["expires_at"] - posters._now()
            days = max(0, left.days)
            left = _t("mp_day" if days <= 1 else "mp_days", n=days or "<1")
            sub.append(_t("mp_until", date=f"{p['expires_at'].astimezone(tz):%a %b %d}", left=left))
        if p["status"] == "pending":
            sub.append(", ".join(_t("rr_" + r) for r in (p.get("review_reason") or "").split(",") if r))
        if p["status"] == "needs_info":
            sub.append(_t("mp_needs", what=", ".join(_t("f_" + m) for m in (p.get("missing") or []))))
        ops = []
        if p["status"] in ("live", "expired"):
            ops.append(f"<a class='btn btn-ghost' href='{esc(posters.path_for(p))}'>{esc(_t('mp_view'))}</a>")
            ops.append(f"<form method='post' action='/posts/{p['id']}/extend'><button class='btn btn-primary'>"
                       f"{esc(_t('mp_extend', days=settings.posts_max_days))}</button></form>")
        ops.append(f"<a class='btn btn-ghost' href='/account/posts/{p['id']}/edit'>{esc(_t('mp_edit'))}</a>")
        if p["status"] == "live":
            ops.append(f"<form method='post' action='/posts/{p['id']}/end'><button class='btn btn-ghost'>{esc(_t('mp_end'))}</button></form>")
        ops.append(f"<form method='post' action='/posts/{p['id']}/delete' data-again='{esc(_t('mp_delete2'))}' "
                   "onsubmit=\"if(!this.dataset.ok){this.dataset.ok=1;"
                   "this.querySelector('button').textContent=this.dataset.again;return false}\">"
                   f"<button class='btn btn-ghost'>{esc(_t('mp_delete'))}</button></form>")
        img = (f"<img src='{esc(posters.thumb_src(p))}' alt='' loading='lazy'>" if p.get("image_path")
               else "<img alt=''>")
        card = business_card(p, email) if p["status"] in ("live", "pending", "needs_info") else None
        extra = ""
        if card:
            btns = "".join(
                (f"<a class='btn btn-ghost' href='{esc(b['href'])}'>{esc(b['label'])}</a>" if b.get("href") else
                 f"<form method='post' action='{esc(b['action'])}' class='lk'><button class='btn btn-ghost'>{esc(b['label'])}</button></form>")
                for b in card["buttons"])
            rep = ""
            if card.get("repeat"):
                on = card["repeat"]["on"]
                rep = (f"<form method='post' action='{esc(card['repeat']['action'])}' class='lk'>"
                       f"<input type='hidden' name='on' value='{'0' if on else '1'}'>"
                       f"<button class='btn btn-ghost'>{'☑' if on else '☐'} {esc(card['repeat']['label'])}</button></form>")
            extra = (f"<div class='bizl'><span>{esc(card['text'])}</span> {btns}{rep}</div>")
        items.append(f"<div class='it'>{img}<div><b>{esc(p.get('title') or 'Untitled poster')}</b> "
                     f"<span class='st {esc(p['status'])}'>{esc(_status_lbl(p['status']))}</span>"
                     f"<div class='muted' style='font-size:14px'>{esc(' · '.join(x for x in sub if x))}</div></div>"
                     f"<div class='ops'>{''.join(ops)}</div>{extra}</div>")
    org = posters.org_for(email) or {}
    org_link = (f" Your public page: <a href='{esc(posters.org_path(org))}'>{esc(settings.public_web_url.rstrip('/'))}"
                f"{esc(posters.org_path(org))}</a>" if org.get("org_slug") else "")
    org_form = (
        "<details class='ctc' style='margin:18px 0'" + (" open" if q.get("org") else "") + ">"
        "<summary>🏛️ Posting for a temple, association, school or business?</summary>"
        "<p class='muted' style='margin:6px 0'>Name it and your posters show “Posted by …”, and it gets its own page "
        "listing everything it has posted — easy to share, and found by Google." + org_link + "</p>"
        "<form method='post' action='/account/org' class='orgf'>"
        f"<label>Organization name</label><input name='org_name' maxlength='120' value='{esc(org.get('org_name') or '')}' "
        "placeholder='e.g. Hindu Temple of Edison'>"
        f"<label>About (optional)</label><textarea name='org_about' rows='3' maxlength='1000'>{esc(org.get('org_about') or '')}</textarea>"
        f"<label>Website (optional)</label><input name='org_website' maxlength='300' value='{esc(org.get('org_website') or '')}'>"
        "<div style='display:grid;grid-template-columns:2fr 1fr;gap:10px'>"
        f"<div><label>City</label><input name='org_city' maxlength='80' value='{esc(org.get('org_city') or '')}'></div>"
        f"<div><label>State</label><input name='org_state' maxlength='2' value='{esc(org.get('org_state') or '')}'></div></div>"
        "<p class='muted' style='font-size:13px;margin:4px 0'>Leave the name empty and save to remove the page.</p>"
        "<button class='btn btn-primary' type='submit'>Save</button></form></details>")
    if q.get("org"):
        note = "<div class='msg ok'>✓ Organization saved.</div>" + note
    body = (f"<h1>{esc(_t('b_mine'))}</h1>" + note +
            f"<p><a class='btn btn-primary' href='/post'>{esc(_t('mp_new'))}</a></p>" + org_form
            + (f"<div class='mine'>{''.join(items)}</div>" if items else
               f"<p class='muted'>{esc(_t('mp_none'))}</p>"))
    return shell.page(_t("b_mine"), body, noindex=True, css=_MINE_CSS, width="read", active="/account")


async def save_org(request: Request) -> Response:
    email = portal_email(request)
    if not email:
        return RedirectResponse("/login?next=/account/posts", status_code=303)
    f = await request.form()
    posters.set_org(email, f.get("org_name") or "", f.get("org_about") or "", f.get("org_website") or "",
                    f.get("org_city") or "", f.get("org_state") or "")
    for p in posters.org_posts(email, include_ended=False):     # refresh their pages' search text
        try:
            posters._sync_kb(p, True)
        except Exception:
            pass
    return RedirectResponse("/account/posts?org=1", status_code=303)


_ORG_CSS = """
 .orgh{padding:18px 0 6px}
 .orgh h1{margin:0 0 6px;font-size:clamp(26px,4vw,36px)}
 .orgh .meta{color:var(--muted);display:flex;gap:14px;flex-wrap:wrap;font-size:15px}
 .orgh p{max-width:760px;font-size:16px}
"""


def org_page(request: Request) -> Response:
    org = posters.org_by_slug(request.path_params["slug"])
    if not org:
        return shell.page("Not found", "<h1>Organization not found</h1><p><a href='/board'>See the Community board</a></p>",
                          status=404, noindex=True)
    rows = posters.org_posts(org["email"])
    live_rows = [p for p in rows if p["status"] == "live"]
    ended = [p for p in rows if p["status"] != "live"]
    where = ", ".join(x for x in (org.get("org_city"), org.get("org_state")) if x)
    meta = []
    if where:
        meta.append(f"📍 {esc(where)}")
    if org.get("org_website"):
        meta.append(f"<a href='{esc(org['org_website'])}' target='_blank' rel='noopener nofollow ugc'>🔗 "
                    f"{esc(org['org_website'].split('://', 1)[-1][:60])}</a>")
    meta.append(f"{len(live_rows)} live poster{'s' if len(live_rows) != 1 else ''}")
    body = (f"<div class='orgh'><h1>{esc(org['org_name'])}</h1><div class='meta'>{' · '.join(meta)}</div>"
            + (f"<p>{esc(org['org_about'])}</p>" if org.get("org_about") else "") + "</div>"
            + "<h2>Coming up</h2>" + (poster_tiles(live_rows) if live_rows else
                                    "<p class='muted'>Nothing live right now — check back soon.</p>")
            + (("<h2 style='margin-top:26px'>Past posters</h2><div class='rel'>"
                + "".join(f"<a href='{esc(posters.path_for(p))}'>{esc(p['title'])}</a>" for p in ended[:30])
                + "</div>") if ended else ""))
    url = settings.public_web_url.rstrip("/") + posters.org_path(org)
    data: dict = {"@context": "https://schema.org", "@type": "Organization", "name": org["org_name"], "url": url}
    if org.get("org_about"):
        data["description"] = org["org_about"]
    if org.get("org_website"):
        data["sameAs"] = [org["org_website"]]
    if where:
        data["address"] = {"@type": "PostalAddress", "addressLocality": org.get("org_city") or "",
                           "addressRegion": org.get("org_state") or "", "addressCountry": "US"}
    if live_rows:
        data["event"] = [{"@type": "Event", "name": p["title"], "url": posters.url_for(p),
                          "startDate": _iso(p.get("start_at") or p.get("went_live_at"))}
                         for p in live_rows if p["kind"] in ("event", "class")][:20]
    desc = (org.get("org_about") or f"Events, classes and notices posted by {org['org_name']}")[:200]
    img = posters.share_image_url(live_rows[0]) if live_rows else ""
    return shell.page(org["org_name"], body, desc=desc, canonical=posters.org_path(org), image=img or "",
                      jsonld=json.dumps(data, ensure_ascii=False, default=str).replace("<", "\\u003c"),
                      noindex=not rows, css=TILE_CSS + _ORG_CSS + _PAGE_CSS)


def edit_page(request: Request) -> Response:
    email = portal_email(request)
    if not email:
        return RedirectResponse(f"/login?next={quote(str(request.url.path), safe='/')}", status_code=303)
    p = posters.get_owned(int(request.path_params["id"]), email)
    if not p:
        return shell.page("Not found", "<h1>Poster not found</h1>", status=404, noindex=True)
    j = _json_post(p)
    miss = set(j["missing"])

    def fld(name, label, typ="text", full=False):
        m = ("date" if name == "start_date" else name) in miss
        return (f"<div class='{'full ' if full else ''}{'miss' if m else ''}'><label>{label}</label>"
                f"<input name='{name}' type='{typ}' value='{esc(j[name])}'></div>")

    def sel(name, opts, cur):
        return f"<select name='{name}'>" + "".join(
            f"<option value='{k}'{' selected' if k == cur else ''}>{esc(v)}</option>" for k, v in opts.items()) + "</select>"

    body = (f"<h1>Edit poster</h1><p class='muted'>Changes are checked again before they go live.</p>"
            f"<div class='pv'><div>{'<img src=' + chr(39) + esc(j['image']) + chr(39) + ' alt=' + chr(39) + chr(39) + '>' if j['image'] else ''}</div>"
            f"<form method='post' action='/post/{p['id']}/save'>"
            f"<div class='full'><label>What is it?</label>{sel('kind', posters.KINDS, j['kind'])}</div>"
            f"<div class='full'><label>Category</label>{sel('category', posters.CATEGORIES, j['category'])}</div>"
            + fld("title", "Title", full=True)
            + f"<div class='full'><label>Description</label><textarea name='description' rows='3'>{esc(j['description'])}</textarea></div>"
            + fld("start_date", "Date", "date") + fld("start_time", "Time", "time")
            + fld("end_date", "End date", "date") + fld("recurrence", "Repeats (classes)")
            + f"<div class='full'><label><input type='checkbox' name='online' {'checked' if j['online'] else ''}> Online / virtual</label></div>"
            + fld("venue", "Venue", full=True) + fld("address", "Address", full=True) + fld("city", "City")
            + f"<div class='{'miss' if 'city' in miss else ''}'><label>State</label>{state_select('state', j['state'])}</div>"
            + fld("phone", "Phone", "tel") + fld("website", "Website", "url") + fld("organizer", "Organizer", full=True)
            + "<div class='full' style='margin-top:12px'><button type='submit' class='btn btn-primary'>Save</button> "
            "<a class='btn btn-ghost' href='/account/posts'>Cancel</a></div></form></div>")
    return shell.page("Edit poster", body, noindex=True, css=_CSS, width="read", active="/account")


async def extend_post(request: Request) -> Response:
    email = portal_email(request)
    if not email:
        return RedirectResponse("/login?next=/account/posts", status_code=303)
    res = await run_in_threadpool(posters.extend, int(request.path_params["id"]), email)
    return RedirectResponse("/account/posts?" + ("extended=1" if res.get("ok") else f"err={res.get('error')}"),
                            status_code=303)


async def end_post(request: Request) -> Response:
    email = portal_email(request)
    if email:
        await run_in_threadpool(posters.end_now, int(request.path_params["id"]), email)
    return RedirectResponse("/account/posts", status_code=303)


async def delete_post(request: Request) -> Response:
    email = portal_email(request)
    if email:
        await run_in_threadpool(posters.delete, int(request.path_params["id"]), email)
    return RedirectResponse("/account/posts", status_code=303)


def extend_link_get(request: Request) -> Response:
    """The reminder email's link. GET only shows a button (mail scanners prefetch links)."""
    t = request.query_params.get("t") or ""
    got = posters.read_extend_token(t)
    p = posters.get(got[0]) if got else None
    if not p or p["owner_email"].lower() != got[1].lower():
        return shell.page("Link expired", "<h1>That link has expired</h1>"
                          "<p>Extend it from <a href='/account/posts'>My posters</a> instead.</p>",
                          noindex=True, status=400)
    body = (f"<div class='card' style='padding:22px'><h1>Keep “{esc(p['title'])}” up?</h1>"
            f"<p>One tap adds another {settings.posts_max_days} days.</p>"
            f"<form method='post' action='/posts/extend'><input type='hidden' name='t' value='{esc(t)}'>"
            f"<button type='submit' class='btn btn-primary'>Extend {settings.posts_max_days} days</button></form></div>")
    return shell.page("Extend your poster", body, noindex=True, width="card")


async def extend_link_post(request: Request) -> Response:
    form = await request.form()
    got = posters.read_extend_token(form.get("t") or "")
    if not got:
        return RedirectResponse("/account/posts?err=not_found", status_code=303)
    res = await run_in_threadpool(posters.extend, got[0], got[1])
    if res.get("ok"):
        p = res["post"]
        e = res["expires_at"].astimezone(posters._tz(p.get("state")))
        return shell.page("Extended", f"<div class='card' style='padding:22px'><h1>✓ Extended</h1>"
                          f"<p>“{esc(p['title'])}” now stays up until {e:%A, %B} {e.day}.</p>"
                          f"<p><a class='btn btn-primary' href='{esc(posters.path_for(p))}'>View it</a></p></div>",
                          noindex=True, width="card")
    return shell.page("Can't extend", "<div class='card' style='padding:22px'><h1>That poster can't be extended</h1>"
                      "<p>The event may already be over.</p></div>", noindex=True, width="card")


# =============================================================================== admin
_TEST_RESULT: dict = {}


def _admin_health() -> str:
    from .. import assistant
    eps = assistant._vision_endpoints()
    if eps:
        models = ", ".join(f"{e['name']} ({e['provider']} {e['model']})" for e in eps)
        state = f"<b style='color:var(--ok,#1e7f4f)'>Poster reading is ON</b> · models in order: {esc(models)}"
    else:
        state = ("<b style='color:var(--danger,#c0392b)'>Poster reading is OFF</b> — no image-capable AI key is set. "
                 "Add <code>LLM_FALLBACK_API_KEY</code> (free Gemini key) to .env and run <code>up -d</code>.")
    state += ("<br><b style='color:var(--ok,#1e7f4f)'>Google sign-in is ON</b>" if settings.google_oauth_enabled else
              "<br><b style='color:var(--danger,#c0392b)'>Google sign-in is OFF</b> — the “Continue with Google” "
              "button is hidden until <code>GOOGLE_OAUTH_CLIENT_ID</code> and <code>GOOGLE_OAUTH_CLIENT_SECRET</code> "
              "are in .env (see DEPLOY.md → Sign-in buttons).")
    test = ""
    if _TEST_RESULT:
        t = _TEST_RESULT
        if t.get("status") == "ok":
            p = t.get("parsed") or {}
            test = (f"<div style='margin-top:8px;color:var(--ok,#1e7f4f)'>✓ Test read OK in {t.get('seconds')}s — "
                    f"read “{esc(p.get('title') or '')}”, {esc(p.get('city') or '')} {esc(p.get('state') or '')}, "
                    f"{esc(p.get('start_date') or '')}</div>")
        else:
            le = t.get("last_error") or {}
            test = (f"<div style='margin-top:8px;color:var(--danger,#c0392b)'>✗ Test read FAILED after {t.get('seconds')}s — "
                    f"{esc(le.get('endpoint', ''))} {esc(le.get('model', ''))}: HTTP {esc(le.get('status') or '-')} "
                    f"{esc((le.get('error') or t.get('reply_start') or 'no reply')[:300])}</div>")
    return (f"<div class='lc' style='padding:12px 14px;border:1px solid var(--line);border-radius:10px;margin-bottom:16px'>"
            f"{state}<form method='post' action='/admin/posts/test' class='inline' style='margin-left:10px'>"
            "<button>Test poster reading</button></form>"
            f"<span class='muted'> (sends a small test poster to the AI, takes up to a minute)</span>{test}</div>")


def _admin_attempts() -> str:
    rows = posters.recent_attempts(30)
    if not rows:
        return "<p class='muted'>No upload attempts yet.</p>"
    trs = "".join(
        f"<tr><td>{esc(r['created_at'].strftime('%b %d %H:%M'))}</td><td>{esc(r.get('email') or '')}</td>"
        f"<td>{esc(r.get('channel') or '')}</td><td><b>{esc(r['outcome'])}</b></td>"
        f"<td>{esc(str(r.get('seconds') or ''))}s</td><td style='max-width:520px'>{esc(r.get('detail') or '')}</td>"
        f"<td>{'#' + str(r['post_id']) if r.get('post_id') else ''}</td></tr>"
        for r in rows)
    return ("<div style='overflow-x:auto'><table><tr><th>When (UTC)</th><th>Account</th><th>Via</th><th>Result</th>"
            f"<th>Time</th><th>Why</th><th>Post</th></tr>{trs}</table></div>")


_INVITE_RESULT: dict = {}


def _admin_invites() -> str:
    try:
        st = posters.invite_status()
        cands = posters.invite_candidates(50)
    except Exception as exc:                       # e.g. table missing before init-db
        return f"<p class='muted'>Organizer invitations unavailable: {esc(str(exc)[:120])}</p>"
    res = ""
    if _INVITE_RESULT:
        r = _INVITE_RESULT
        res = (f"<div class='muted' style='margin:6px 0'>Last send: {r.get('sent', 0)} sent"
               + (" — " + esc(r["error"]) if r.get("error") else "") + "</div>")
    more = "+" if len(cands) >= 50 else ""
    head = ("<h3 style='margin-top:26px'>Invite event organizers</h3><p class='muted'>Organizers of events we list "
            "from other sites, with a public email, who haven't been invited, aren't members and haven't "
            f"unsubscribed: <b>{len(cands)}{more}</b>. Already invited: {st['sent_total']}. "
            f"Each address gets ONE email, ever.</p>{res}")
    if not cands:
        return head
    subject, body = posters.invite_message(cands[0])
    preview = (f"<details class='ctc'><summary>Preview the email (to {esc(cands[0]['email'])})</summary>"
               f"<p><b>Subject:</b> {esc(subject)}</p><pre style='white-space:pre-wrap;font:inherit'>{esc(body)}</pre></details>")
    if not st["can_send"]:
        btn = "<p class='msg err'>Sending is blocked: " + esc("; ".join(st["blockers"])) + "</p>"
    elif st["remaining_today"] <= 0:
        btn = "<p class='muted'>Today's outreach send limit is used up — try again tomorrow.</p>"
    else:
        n = min(20, st["remaining_today"], len(cands))
        btn = (f"<form method='post' action='/admin/posts/invites' style='margin-top:10px'>"
               f"<button class='btn btn-primary'>Send {n} invitation{'s' if n != 1 else ''}</button> "
               f"<span class='muted'>(up to 20 at a time; today's limit left: {st['remaining_today']})</span></form>")
    return head + preview + btn


async def admin_invites(request: Request) -> Response:
    if (r := require_admin(request)):
        return r
    _INVITE_RESULT.clear()
    _INVITE_RESULT.update(await run_in_threadpool(posters.send_invites, 20))
    return RedirectResponse("/admin/posts", status_code=303)


async def admin_test(request: Request) -> Response:
    if (r := require_admin(request)):
        return r
    _TEST_RESULT.clear()
    _TEST_RESULT.update(await run_in_threadpool(posters.self_test))
    return RedirectResponse("/admin/posts", status_code=303)


async def admin_list(request: Request) -> Response:
    if (r := require_admin(request)):
        return r
    rows = posters.pending_queue()
    recent = db.query("SELECT * FROM posts WHERE status IN ('live','rejected') ORDER BY updated_at DESC LIMIT 25")
    def card(p, actions=True):
        img = (f"<a href='/uploads/{esc(p['image_path'])}' target='_blank'><img src='{esc(posters.thumb_src(p))}' loading='lazy' "
               "style='width:120px;height:120px;object-fit:cover;border-radius:8px'></a>") if p.get("image_path") else ""
        why = ", ".join(posters.REASON_TEXT.get(x, x) for x in (p.get("review_reason") or "").split(",") if x)
        btns = (f"<form method='post' action='/admin/posts/{p['id']}/approve' class='inline'><button>Approve</button></form> "
                f"<form method='post' action='/admin/posts/{p['id']}/reject' class='inline'>"
                "<input name='note' placeholder='Reason (emailed)' style='width:200px'> "
                "<button class='btn gray'>Reject</button></form>") if actions else ""
        when = p["start_at"].strftime("%Y-%m-%d %H:%M") if p.get("start_at") else (p.get("recurrence") or "")
        return (f"<div class='lc' style='display:flex;gap:14px;align-items:flex-start;padding:10px 0;border-bottom:1px solid var(--line)'>"
                f"{img}<div><b>{esc(p['title'])}</b> <span class='muted'>· {esc(posters.KINDS.get(p['kind']))} · "
                f"{esc(posters.CATEGORIES.get(p['category']))} · {esc(p['status'])}</span><br>"
                f"<span class='muted'>{esc(when)} · {esc(', '.join(x for x in (p.get('venue'), p.get('city'), p.get('state')) if x))}"
                f" · by {esc(p['owner_email'])} via {esc(p['channel'])}</span><br>"
                + (f"<b style='color:var(--danger,#c0392b)'>{esc(why)}</b><br>" if why else "")
                + f"{esc((p.get('description') or '')[:300])}<div style='margin-top:6px'>{btns}</div></div></div>")
    lim = ("<h3 style='margin-top:26px'>Raise an account's limits</h3>"
           "<form method='post' action='/admin/posts/limits' class='inline'>"
           "<input name='email' type='email' placeholder='email' required> "
           f"<input name='daily' type='number' min='1' placeholder='per day ({settings.posts_daily_limit})' style='width:120px'> "
           f"<input name='live' type='number' min='1' placeholder='live ({settings.posts_live_limit})' style='width:110px'> "
           "<button>Save</button></form>")
    body = (_admin_health() + f"<h2>Posters waiting for review ({len(rows)})</h2>"
            + ("".join(card(p) for p in rows) or "<p class='muted'>Nothing waiting.</p>")
            + "<h3 style='margin-top:26px'>Recently live / rejected</h3>"
            + "".join(card(p, actions=p["status"] == "rejected") for p in recent)
            + "<h3 style='margin-top:26px'>Recent upload attempts</h3>" + _admin_attempts() + _admin_invites() + lim)
    return admin_page("Posters", body, active="Posters")


async def admin_approve(request: Request) -> Response:
    if (r := require_admin(request)):
        return r
    await run_in_threadpool(posters.admin_approve, int(request.path_params["id"]))
    return RedirectResponse("/admin/posts", status_code=303)


async def admin_reject(request: Request) -> Response:
    if (r := require_admin(request)):
        return r
    form = await request.form()
    await run_in_threadpool(posters.admin_reject, int(request.path_params["id"]), (form.get("note") or "").strip())
    return RedirectResponse("/admin/posts", status_code=303)


async def admin_limits(request: Request) -> Response:
    if (r := require_admin(request)):
        return r
    form = await request.form()

    def num(v):
        try:
            return max(1, int(v)) if str(v).strip() else None
        except ValueError:
            return None

    if "@" in (form.get("email") or ""):
        posters.admin_set_limits(form.get("email").strip(), num(form.get("daily")), num(form.get("live")))
    return RedirectResponse("/admin/posts", status_code=303)



# =============================================================================== tiles + board
TILE_CSS = """
 .ptiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,190px),1fr));gap:14px}
 .ptile{display:flex;flex-direction:column;background:var(--panel);border:1px solid var(--line);border-radius:14px;
   overflow:hidden;color:var(--ink);text-decoration:none;transition:box-shadow .15s,transform .15s}
 .ptile:hover{box-shadow:var(--shadow-3);transform:translateY(-2px);text-decoration:none}
 .ptile .pt-img{aspect-ratio:3/4;background:var(--panel-2);overflow:hidden}
 .ptile .pt-img img{width:100%;height:100%;object-fit:cover;display:block}
 .ptile .pt-b{padding:10px 12px 12px;display:flex;flex-direction:column;gap:4px}
 .ptile .pt-k{font-size:11.5px;font-weight:800;text-transform:uppercase;letter-spacing:.04em;color:var(--brand-strong)}
 .ptile b{font-size:15px;line-height:1.3}
 .ptile .pt-m{font-size:13px;color:var(--muted)}
 .ptiles.row{grid-auto-flow:column;grid-template-columns:none;grid-auto-columns:minmax(160px,190px);overflow-x:auto;
   scroll-snap-type:x mandatory;padding-bottom:6px}
 .ptiles.row .ptile{scroll-snap-align:start}
"""

_KIND_SHORT = {"event": "Event", "class": "Class", "promo": "Promotion", "notice": "Notice"}


def _tile_when(p: dict) -> str:
    if p.get("start_at"):
        s = p["start_at"].astimezone(posters._tz(p.get("state")))
        out = f"{s:%a %b} {s.day}"
        if s.time() != dt.time(0):
            out += " · " + s.strftime("%I:%M %p").lstrip("0")
        return out
    return p.get("recurrence") or ""


def _tile_label(p: dict) -> str:
    """'Event · Garba / Dandiya', 'Class · Dance & Cultural', or just 'Promotion' / 'Notice'."""
    if p["kind"] in ("promo", "notice"):
        return kind_label(p["kind"])
    return f"{kind_label(p['kind'])} · {cat_label(p['category'])}"


def poster_tiles(rows: list[dict], *, row: bool = False) -> str:
    """Poster image tiles linking to each poster's page. Needs TILE_CSS on the page."""
    if not rows:
        return ""
    out = []
    for p in rows:
        img = (f"<img src='{esc(posters.thumb_src(p))}' alt='' loading='lazy' decoding='async'>"
               if p.get("image_path") else "")
        where = ", ".join(x for x in (p.get("city"), p.get("state")) if x) or (_t("v_online") if p.get("online") else "")
        meta = " · ".join(x for x in (_tile_when(p), where) if x)
        out.append(f"<a class='ptile' href='{esc(posters.path_for(p))}'><span class='pt-img'>{img}</span>"
                   f"<span class='pt-b'><span class='pt-k'>{esc(_tile_label(p))}</span><b>{esc(p['title'])}</b>"
                   f"<span class='pt-m'>{esc(meta)}</span></span></a>")
    return f"<div class='ptiles{' row' if row else ''}'>{''.join(out)}</div>"


def nearby_posters(city: str = "", state: str = "", limit: int = 8) -> list[dict]:
    """Live posters for a strip: the visitor's city first, then their state, then anywhere."""
    try:
        rows = posters.live(city=city or None, state=state or None, limit=limit) if city else []
        if len(rows) < limit and state:
            have = {r["id"] for r in rows}
            rows += [r for r in posters.live(state=state, limit=limit) if r["id"] not in have]
        if len(rows) < limit:
            have = {r["id"] for r in rows}
            rows += [r for r in posters.live(limit=limit, newest=True) if r["id"] not in have]
        return rows[:limit]
    except Exception:
        return []


_BOARD_CSS = TILE_CSS + """
 .bh{display:flex;justify-content:space-between;align-items:flex-end;gap:14px;flex-wrap:wrap;margin:6px 0 14px}
 .bh h1{margin:0}
 .bchips{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 12px}
 .bchips a{border:1px solid var(--line-2);background:var(--panel);border-radius:99px;padding:7px 14px;font-weight:700;
   font-size:14px;color:var(--ink-2);text-decoration:none}
 .bchips a.on{background:var(--brand-fill);border-color:var(--brand-fill);color:var(--on-brand)}
 .bfil{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0 0 18px}
 .bfil select,.bfil input{margin:0;width:auto;min-width:160px;padding:9px 12px;border-radius:10px;font-size:14px}
 .bempty{padding:34px 18px;text-align:center;border:1px dashed var(--line-2);border-radius:14px;color:var(--muted)}
 .bmore{text-align:center;margin:22px 0 0}
"""
_BOARD_PAGE = 24


def board(request: Request) -> Response:
    """All live community posters: events, classes, business promotions and notices."""
    from urllib.parse import urlencode
    q = request.query_params
    kind = q.get("kind") if q.get("kind") in posters.KINDS else ""
    cat = q.get("category") if q.get("category") in posters.CATEGORIES else ""
    city = (q.get("city") or "").strip()[:60]
    state = (q.get("state") or "").strip().upper()[:2]
    try:
        page = max(1, int(q.get("page") or 1))
    except ValueError:
        page = 1
    newest = kind in ("promo", "notice")
    rows = posters.live(city=city or None, state=state or None, kind=kind or None, category=cat or None,
                        limit=_BOARD_PAGE, offset=(page - 1) * _BOARD_PAGE, newest=newest)
    total = posters.count_live(city=city or None, state=state or None, kind=kind or None, category=cat or None)

    def link(**over) -> str:
        cur = {"kind": kind, "category": cat, "city": city, "state": state}
        cur.update(over)
        qs = urlencode({k: v for k, v in cur.items() if v})
        return "/board" + (f"?{qs}" if qs else "")

    chips = "".join(
        f"<a href='{esc(link(kind=k, category=''))}' class='{'on' if kind == k else ''}'>{esc(lbl)}</a>"
        for k, lbl in (("", _t("bd_all")), ("event", _t("bd_events")), ("class", _t("bd_classes")),
                       ("promo", _t("bd_promos")), ("notice", _t("bd_notices"))))
    v = shell.viewer()
    near = ""
    if v.get("city") and not city:
        near = (f"<a href='{esc(link(city=v['city'], state=v.get('state') or ''))}'>{esc(_t('bd_near', city=v['city']))}</a>")
    cat_opts = f"<option value=''>{esc(_t('bd_allcats'))}</option>" + "".join(
        f"<option value='{k}'{' selected' if k == cat else ''}>{esc(cat_label(k))}</option>" for k in posters.CATEGORIES)
    filters = (f"<form class='bfil' method='get' action='/board'>"
               + (f"<input type='hidden' name='kind' value='{esc(kind)}'>" if kind else "")
               + f"<select name='category' onchange='this.form.submit()'>{cat_opts}</select>"
               f"<input name='city' placeholder='{esc(_t('f_city'))}' value='{esc(city)}'>{state_select('state', state)}"
               f"<button type='submit' class='btn btn-ghost'>{esc(_t('bd_filter'))}</button>"
               + (f"<a href='/board'>{esc(_t('bd_clear'))}</a>" if (city or state or cat) else "") + "</form>")
    where = ", ".join(x for x in (city, state) if x)
    title = _t("bd_title") + (f" · {where}" if where else "")
    head = (f"<div class='bh'><div><h1>{esc(title)}</h1><p class='muted' style='margin:4px 0 0'>"
            f"{esc(_t('bd_sub', days=settings.posts_max_days))}</p></div>"
            f"<a class='btn btn-primary' href='/post'>{esc(_t('bd_post'))}</a></div>")
    if rows:
        grid = poster_tiles(rows)
        more = (f"<p class='bmore'><a class='btn btn-ghost' href='{esc(link())}{'&' if '?' in link() else '?'}page={page + 1}'>"
                f"{esc(_t('bd_more'))}</a></p>" if page * _BOARD_PAGE < total else "")
    else:
        grid = (f"<div class='bempty'><p><b>{esc(_t('bd_empty'))}</b></p><p>{esc(_t('bd_empty2'))}</p>"
                f"<p><a class='btn btn-primary' href='/post'>{esc(_t('pp_title'))}</a></p></div>")
        more = ""
    body = head + f"<div class='bchips'>{chips}{near}</div>" + filters + grid + more
    base = settings.public_web_url.rstrip("/")
    jsonld = json.dumps({"@context": "https://schema.org", "@type": "CollectionPage", "name": "Community board",
                         "url": base + "/board",
                         "mainEntity": {"@type": "ItemList", "itemListElement": [
                             {"@type": "ListItem", "position": i + 1, "url": posters.url_for(p), "name": p["title"]}
                             for i, p in enumerate(rows)]}}, ensure_ascii=False, default=str).replace("<", "\\u003c")
    filtered = bool(kind or cat or city or state or page > 1)
    return shell.page(title, body, desc="Indian community events, classes, business promotions and notices "
                      "posted this week across the USA.", canonical="/board", jsonld=jsonld, css=_BOARD_CSS,
                      noindex=filtered and not rows, active="/board")


routes = [
    Route("/board", board, methods=["GET"]),
    Route("/post", post_page, methods=["GET"]),
    Route("/post/upload", upload_api, methods=["POST"]),
    Route("/post/claim", claim_api, methods=["POST"]),
    Route("/post/share", share_fallback, methods=["POST"]),
    Route("/post/{id:int}/answer", answer_api, methods=["POST"]),
    Route("/post/{id:int}/save", save_api, methods=["POST"]),
    Route("/post/{id:int}/link/confirm", link_confirm, methods=["POST"]),
    Route("/post/{id:int}/link/dismiss", link_dismiss, methods=["POST"]),
    Route("/post/{id:int}/repeat", repeat_toggle, methods=["POST"]),
    Route("/post/{id:int}/contact", contact, methods=["POST"]),
    Route("/post/{id:int}.ics", ics, methods=["GET"]),
    Route("/post/{id:int}/qr.svg", qr, methods=["GET"]),
    Route("/posts/extend", extend_link_get, methods=["GET"]),
    Route("/posts/extend", extend_link_post, methods=["POST"]),
    Route("/posts/{id:int}/extend", extend_post, methods=["POST"]),
    Route("/posts/{id:int}/end", end_post, methods=["POST"]),
    Route("/posts/{id:int}/delete", delete_post, methods=["POST"]),
    Route("/events/{city}/{slug}", public_page, methods=["GET"]),
    Route("/posts/{city}/{slug}", public_page, methods=["GET"]),
    Route("/account/posts", account_posts, methods=["GET"]),
    Route("/account/org", save_org, methods=["POST"]),
    Route("/org/{slug}", org_page, methods=["GET"]),
    Route("/account/posts/{id:int}/edit", edit_page, methods=["GET"]),
    Route("/admin/posts", admin_list, methods=["GET"]),
    Route("/admin/posts/{id:int}/approve", admin_approve, methods=["POST"]),
    Route("/admin/posts/{id:int}/reject", admin_reject, methods=["POST"]),
    Route("/admin/posts/limits", admin_limits, methods=["POST"]),
    Route("/admin/posts/test", admin_test, methods=["POST"]),
    Route("/admin/posts/invites", admin_invites, methods=["POST"]),
]
