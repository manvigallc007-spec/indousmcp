"""Consumer account hub (/me): saved places, followed cities/categories, and personalization
preferences. Same login/session as the business portal (session 'owner_email'); see accounts.py.
This is the foundation the personalized "Today" feed + digests build on."""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

import json

from .. import accounts, webpush
from ..config import settings
from .auth import portal_email, verify_action_token
from .common import _page, esc


def _safe_next(raw: str | None, fallback: str = "/account/saved") -> str:
    """Only allow same-site relative redirects (no open-redirect via //host or scheme)."""
    n = (raw or "").strip()
    return n if n.startswith("/") and not n.startswith("//") else fallback


def push_button_html() -> str:
    """The "Enable notifications" button + its subscribe script ("" when web push is off)."""
    if not settings.web_push_enabled:
        return ""
    return (
        "<div style='margin:10px 0'>"
        "<button id='pushbtn' type='button' style='display:inline-block;border:1px solid var(--accent-tint);"
        "background:var(--accent-tint);color:var(--accent-d);border-radius:999px;padding:6px 15px;font-size:13px;"
        "font-weight:600;cursor:pointer'>🔔 Enable notifications</button> "
        "<span id='pushmsg' class='muted' style='font-size:13px'></span></div>"
        "<script>(function(){var KEY=" + json.dumps(settings.vapid_public_key) + ";"
        "var b=document.getElementById('pushbtn'),m=document.getElementById('pushmsg');"
        "if(!('serviceWorker'in navigator)||!('PushManager'in window)){if(b)b.style.display='none';return;}"
        "function u2a(s){var p='='.repeat((4-s.length%4)%4);var x=(s+p).replace(/-/g,'+').replace(/_/g,'/');"
        "var r=atob(x),a=new Uint8Array(r.length);for(var i=0;i<r.length;i++)a[i]=r.charCodeAt(i);return a;}"
        "navigator.serviceWorker.ready.then(function(reg){reg.pushManager.getSubscription().then(function(s){"
        "if(s){b.textContent='🔔 Notifications on';b.disabled=true;}})});"
        "b.addEventListener('click',function(){Notification.requestPermission().then(function(perm){"
        "if(perm!=='granted'){m.textContent='Permission blocked in your browser.';return;}"
        "navigator.serviceWorker.ready.then(function(reg){reg.pushManager.subscribe({userVisibleOnly:true,"
        "applicationServerKey:u2a(KEY)}).then(function(sub){fetch('/push/subscribe',{method:'POST',"
        "headers:{'Content-Type':'application/json'},body:JSON.stringify({subscription:sub})}).then(function(){"
        "b.textContent='🔔 Notifications on';b.disabled=true;})}).catch(function(){"
        "m.textContent='Could not enable — try again.';})})})});})();</script>")




async def push_subscribe(request: Request) -> JSONResponse:
    email = portal_email(request)
    if not email:
        return JSONResponse({"ok": False}, status_code=401)
    try:
        sub = (await request.json()).get("subscription")
    except Exception:
        sub = None
    ok = bool(sub and webpush.subscribe(email, sub))
    if ok:
        accounts.set_notify_web(email, True)   # enabling on a device opts them into push delivery
    return JSONResponse({"ok": ok})


async def push_unsubscribe(request: Request) -> JSONResponse:
    try:
        endpoint = (await request.json()).get("endpoint")
    except Exception:
        endpoint = None
    if endpoint:
        webpush.unsubscribe(endpoint)
    return JSONResponse({"ok": True})




async def prefs_post(request: Request) -> RedirectResponse:
    email = portal_email(request)
    if not email:
        return RedirectResponse("/login?next=/account", status_code=303)
    form = await request.form()
    langs = [s.strip() for s in (form.get("languages") or "").split(",") if s.strip()]
    accounts.upsert_profile(
        email,
        display_name=form.get("display_name"),
        home_city=form.get("home_city"),
        home_state=form.get("home_state"),
        languages=langs,
        followed_verticals=form.getlist("followed_verticals"),
        notify_email=bool(form.get("notify_email")),
        notify_web=bool(form.get("notify_web")),
        digest_freq=(form.get("digest_freq") or "weekly"),
    )
    return RedirectResponse("/account/settings?ok=1", status_code=303)


async def save_post(request: Request) -> RedirectResponse | JSONResponse:
    email = portal_email(request)
    form = await request.form()
    nxt = _safe_next(form.get("next"))
    if not email:
        return RedirectResponse("/login?next=/account", status_code=303)
    try:
        accounts.save_place(email, (form.get("vertical") or "").strip(), int(form.get("id") or 0))
    except (ValueError, TypeError):
        pass
    return RedirectResponse(nxt, status_code=303)


async def unsave_post(request: Request) -> RedirectResponse:
    email = portal_email(request)
    form = await request.form()
    nxt = _safe_next(form.get("next"))
    if email:
        try:
            accounts.unsave_place(email, (form.get("vertical") or "").strip(), int(form.get("id") or 0))
        except (ValueError, TypeError):
            pass
    return RedirectResponse(nxt, status_code=303)


async def follow_post(request: Request) -> RedirectResponse:
    email = portal_email(request)
    form = await request.form()
    if email:
        accounts.follow(email, (form.get("kind") or "").strip(), form.get("value") or "")
    return RedirectResponse("/account/settings", status_code=303)


async def unfollow_post(request: Request) -> RedirectResponse:
    email = portal_email(request)
    form = await request.form()
    if email:
        accounts.unfollow(email, (form.get("kind") or "").strip(), form.get("value") or "")
    return RedirectResponse("/account/settings", status_code=303)


def unsubscribe(request: Request) -> HTMLResponse:
    """One-click email-digest unsubscribe from a signed token (no login needed; RFC 8058 target)."""
    email = verify_action_token(request.query_params.get("t", ""), "digest_unsub")
    if not email:
        return _page("Unsubscribe", "<h2 class='err'>This unsubscribe link is invalid or expired.</h2>"
                     "<p>Manage your preferences from <a href='/account/settings'>your account</a>.</p>", status=400)
    accounts.set_notify_email(email, False)
    return _page("Unsubscribed", "<h2 class='ok'>✓ You're unsubscribed</h2>"
                 f"<p>{esc(email)} will no longer get the daily digest. Changed your mind? "
                 "<a href='/account/settings'>Turn it back on</a> anytime.</p>")


async def unsubscribe_post(request: Request) -> HTMLResponse:
    return unsubscribe(request)   # RFC 8058 one-click POSTs to the same URL


routes = [
    Route("/me/unsubscribe", unsubscribe, methods=["GET"]),
    Route("/me/unsubscribe", unsubscribe_post, methods=["POST"]),
    Route("/push/subscribe", push_subscribe, methods=["POST"]),
    Route("/push/unsubscribe", push_unsubscribe, methods=["POST"]),
    Route("/me/prefs", prefs_post, methods=["POST"]),
    Route("/me/save", save_post, methods=["POST"]),
    Route("/me/unsave", unsave_post, methods=["POST"]),
    Route("/me/follow", follow_post, methods=["POST"]),
    Route("/me/unfollow", unfollow_post, methods=["POST"]),
]
