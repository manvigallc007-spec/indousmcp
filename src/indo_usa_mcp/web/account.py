"""One account for everyone: shoppers and business owners sign in the same way.

  /login            Google · Facebook · email + password · "email me a sign-in link"
  /signup           create an account (email + password, or any social button)
  /login/link       POST: send a magic link · GET ?t=: consume it
  /auth/facebook    Facebook OAuth (callback at /auth/facebook/callback)
  /account          the hub: overview · saved · my businesses · alerts & settings
  /logout

The old /portal/login, /portal/register, /me and /me/login paths redirect here (the Google OAuth
callback keeps its registered URL, /portal/google/callback). Browsing never requires an account: a
visitor is only asked to sign in when they save, review, follow or manage a business.
"""

from __future__ import annotations

import secrets
from urllib.parse import quote, urlencode

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from .. import accounts, analytics, ownership, submissions, verticals
from ..config import settings
from . import i18n, shell
from .auth import (check_login, create_user, get_user, google_auth_url, google_exchange, make_action_token,
                   portal_email, set_verified, verify_action_token, verify_captcha)
from .common import _page, captcha_field, esc, state_select, trend_badge
from .icons import cat_icon, icon
from .me import push_button_html

_EMAIL_OK = lambda e: "@" in (e or "") and "." in (e or "").rsplit("@", 1)[-1]  # noqa: E731


def _next(request: Request, default: str = "/account") -> str:
    """A same-site path to return to after signing in (never an open redirect)."""
    raw = (request.query_params.get("next") or "").strip()
    if not raw:
        try:
            raw = (request.session.get("next") or "").strip()
        except Exception:
            raw = ""
    return raw if raw.startswith("/") and not raw.startswith("//") and "\\" not in raw else default


def _remember_next(request: Request) -> None:
    n = (request.query_params.get("next") or "").strip()
    if n.startswith("/") and not n.startswith("//"):
        request.session["next"] = n[:300]


def _signin(request: Request, email: str, default: str = "/account") -> RedirectResponse:
    request.session["owner_email"] = email.strip().lower()
    nxt = _next(request, default)
    request.session.pop("next", None)
    return RedirectResponse(nxt, status_code=303)


# ------------------------------------------------------------------------------- sign in / up
def _social_buttons(nxt: str) -> str:
    q = f"?next={quote(nxt, safe='/?=&')}" if nxt else ""
    out = ""
    if settings.google_oauth_enabled:
        out += (f"<a class='sbtn' href='/portal/google{q}'><svg width='18' height='18' viewBox='0 0 48 48' aria-hidden='true'>"
                "<path fill='#FFC107' d='M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3l5.7-5.7C34.1 6.1 29.3 4 24 4 13 4 4 13 4 24s9 20 20 20 20-9 20-20c0-1.3-.1-2.3-.4-3.5z'/>"
                "<path fill='#FF3D00' d='M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3l5.7-5.7C34.1 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z'/>"
                "<path fill='#4CAF50' d='M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z'/>"
                "<path fill='#1976D2' d='M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C41 35.4 44 30.1 44 24c0-1.3-.1-2.3-.4-3.5z'/></svg>"
                "Continue with Google</a>")
    if settings.facebook_login_enabled:
        out += (f"<a class='sbtn' href='/auth/facebook{q}'><svg width='18' height='18' viewBox='0 0 24 24' aria-hidden='true'>"
                "<path fill='#1877F2' d='M24 12a12 12 0 1 0-13.9 11.9v-8.4H7.1V12h3V9.4c0-3 1.8-4.7 4.5-4.7 1.3 0 2.7.2 2.7.2v3h-1.5c-1.5 0-2 .9-2 1.9V12h3.3l-.5 3.5h-2.8v8.4A12 12 0 0 0 24 12z'/></svg>"
                "Continue with Facebook</a>")
    if not out:
        return ""
    return f"<div class='social'>{out}</div><p class='or'><span>or</span></p>"


_AUTH_CSS = """
 .social{display:flex;flex-direction:column;gap:9px;margin:4px 0 14px}
 .sbtn{display:flex;align-items:center;justify-content:center;gap:10px;border:1.5px solid var(--line-2);border-radius:var(--r-md);
   padding:11px;font-weight:700;color:var(--ink);text-decoration:none;background:var(--panel)}
 .sbtn:hover{border-color:var(--ink-3);text-decoration:none}
 .or{display:flex;align-items:center;gap:12px;color:var(--faint);font-size:13px;margin:4px 0 10px}
 .or::before,.or::after{content:'';flex:1;border-top:1px solid var(--line)}
 .magic summary{cursor:pointer;color:var(--brand-strong);font-weight:700;font-size:14px;list-style:none;margin:6px 0 4px}
 .magic summary::-webkit-details-marker{display:none}
 .why{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:12px 0 4px}
 .why div{display:flex;gap:8px;align-items:flex-start;font-size:13px;color:var(--ink-2)}
 .why .ic{color:var(--accent);flex:0 0 auto;margin-top:2px}
"""


def login_get(request: Request) -> HTMLResponse:
    if portal_email(request):
        return RedirectResponse(_next(request), status_code=303)
    _remember_next(request)
    nxt = _next(request, "")
    hidden = f"<input type='hidden' name='next' value='{esc(nxt)}'>" if nxt else ""
    sent = request.query_params.get("sent")
    note = (f"<div class='banner ok'>✓ Check your email — we sent a sign-in link to <b>{esc(sent)}</b>.</div>"
            if sent else "")
    err = {"bad": "Email or password is incorrect.", "state": "Couldn't verify the sign-in — please try again.",
           "fb": "Facebook sign-in failed. Try Google or email.", "fbemail": "Facebook didn't share an email address "
           "for your account — please sign in with Google or email instead.", "google": "Google sign-in failed — please try again.",
           "expired": "That link has expired. Request a new one below."}.get(request.query_params.get("err") or "", "")
    err_html = f"<div class='banner err'>{esc(err)}</div>" if err else ""
    body = (
        f"<h2>{esc(i18n.tr('nav_sign_in'))}</h2>"
        "<p class='muted'>Save places, write reviews, follow your city, and add or manage your business.</p>"
        + note + err_html + _social_buttons(nxt) +
        f"<form method='post' action='/login'>{hidden}"
        "<label>Email</label><input name='email' type='email' autocomplete='email' required>"
        "<label>Password</label><input name='password' type='password' autocomplete='current-password' required>"
        "<button type='submit'>Sign in</button></form>"
        "<p class='muted' style='margin-top:10px;font-size:14px'><a href='/portal/forgot'>Forgot password?</a></p>"
        "<details class='magic'><summary>✉ Email me a sign-in link instead (no password)</summary>"
        f"<form method='post' action='/login/link'>{hidden}"
        "<label>Email</label><input name='email' type='email' autocomplete='email' required>"
        + captcha_field() +
        "<button type='submit' class='btn btn-ghost' style='width:100%'>Send sign-in link</button></form></details>"
        f"<p class='muted' style='margin-top:16px'>New here? <a href='/signup{'?next=' + quote(nxt, safe='/?=&') if nxt else ''}'>Create a free account</a></p>")
    return shell.page(i18n.tr("nav_sign_in"), f"<div class='card'>{body}</div>{onetap_html(nxt)}", width="card",
                      noindex=True, css=_AUTH_CSS, active="/login")


async def login_post(request: Request) -> HTMLResponse:
    from .security import record_attempt, too_many_attempts
    if too_many_attempts(f"login:{_ip(request)}", limit=10, window=300.0):
        return _page("Sign in", _SLOW_DOWN, status=429)
    form = await request.form()
    email = (form.get("email") or "").strip().lower()
    nxt = (form.get("next") or "").strip()
    if nxt.startswith("/") and not nxt.startswith("//"):
        request.session["next"] = nxt
    u = check_login(email, form.get("password") or "")
    if not u:
        record_attempt(f"login:{_ip(request)}")             # only failures count toward the lockout
        return RedirectResponse(f"/login?err=bad{'&next=' + quote(nxt, safe='/?=&') if nxt else ''}", status_code=303)
    if not u.get("email_verified"):
        from .portal import _send_or_show
        note = _send_or_show(email, "verify", "Verify your email", "Please verify your email to finish signing in:")
        return _page("Verify your email", "<h2>Please verify your email first</h2>"
                     f"<p>We've sent a verification link to <b>{esc(email)}</b>. Click it and you'll be signed in.</p>" + note)
    return _signin(request, email)


def signup_get(request: Request) -> HTMLResponse:
    if portal_email(request):
        return RedirectResponse(_next(request), status_code=303)
    _remember_next(request)
    nxt = _next(request, "")
    hidden = f"<input type='hidden' name='next' value='{esc(nxt)}'>" if nxt else ""
    biz = nxt.startswith("/add-business") or nxt.startswith("/claim") or nxt.startswith("/account/business")
    head = "Create your free account" if not biz else "Create your free account to add your business"
    why = ("<div class='why'>"
           f"<div>{icon('heart', 15)}Save places and make lists</div><div>{icon('star', 15)}Write reviews and rate</div>"
           f"<div>{icon('bell', 15)}Alerts for your city</div><div>{icon('building', 15)}Add and manage your business</div></div>")
    body = (
        f"<h2>{head}</h2>" + why + _social_buttons(nxt) +
        f"<form method='post' action='/signup'>{hidden}"
        f"<input type='hidden' name='ref' value='{esc(request.query_params.get('ref') or '')}'>"
        "<label>Email</label><input name='email' type='email' autocomplete='email' required>"
        "<label>Password (min 8 characters)</label><input name='password' type='password' minlength='8' autocomplete='new-password' required>"
        + captcha_field() +
        "<label style='font-weight:400;display:flex;gap:8px;align-items:flex-start;margin:6px 0 14px'>"
        "<input type='checkbox' name='accept' value='1' required style='width:auto;margin-top:4px'>"
        "<span>I agree to the <a href='/terms' target='_blank'>Terms</a> &amp; <a href='/privacy' target='_blank'>Privacy Policy</a>.</span></label>"
        "<button type='submit'>Create account</button></form>"
        f"<p class='muted' style='margin-top:14px'>Already have an account? <a href='/login{'?next=' + quote(nxt, safe='/?=&') if nxt else ''}'>Sign in</a></p>")
    return shell.page("Create account", f"<div class='card'>{body}</div>{onetap_html(nxt)}", width="card",
                      noindex=True, css=_AUTH_CSS, active="/signup")


async def signup_post(request: Request) -> HTMLResponse:
    if _throttled(request, "signup"):
        return _page("Create account", _SLOW_DOWN, status=429)
    form = await request.form()
    email = (form.get("email") or "").strip().lower()
    pw = form.get("password") or ""
    nxt = (form.get("next") or "").strip()
    if nxt.startswith("/") and not nxt.startswith("//"):
        request.session["next"] = nxt
    err = None
    if not _EMAIL_OK(email):
        err = "Please enter a valid email address."
    elif len(pw) < 8:
        err = "Password must be at least 8 characters."
    elif not form.get("accept"):
        err = "Please accept the Terms and Privacy Policy to continue."
    elif not verify_captcha(form):
        err = "The captcha answer was incorrect — please try again."
    if err:
        return _page("Create account", "<h2 class='err'>Couldn't create your account</h2>"
                     f"<p>{esc(err)}</p><p><a href='/signup'>&#8592; Back</a></p>", status=400)
    if not create_user(email, pw).get("ok"):
        return _page("Account exists", "<h2>You already have an account</h2>"
                     f"<p>{esc(email)} is already registered. <a href='/login'>Sign in</a> or "
                     "<a href='/portal/forgot'>reset your password</a>.</p>")
    if (form.get("ref") or "").strip():
        try:
            accounts.attribute_referral(email, form.get("ref"))
        except Exception:
            pass
    from .portal import _send_or_show
    note = _send_or_show(email, "verify", "Verify your email",
                         f"Welcome to {settings.platform_name}! Confirm your email to activate your account:")
    return _page("Check your email", "<h2 class='ok'>Almost there — check your email</h2>"
                 f"<p>We sent a verification link to <b>{esc(email)}</b>. Click it and you're in.</p>" + note)


# ------------------------------------------------------------------------------- magic link
async def link_post(request: Request) -> HTMLResponse:
    if _throttled(request, "link", limit=6):
        return _page("Sign-in link", _SLOW_DOWN, status=429)
    form = await request.form()
    email = (form.get("email") or "").strip().lower()
    nxt = (form.get("next") or "").strip()
    if not verify_captcha(form):
        return _page("Sign-in link", "<h2 class='err'>The captcha answer was incorrect</h2><p><a href='/login'>Try again</a></p>", status=400)
    if not _EMAIL_OK(email):
        return _page("Sign-in link", "<h2 class='err'>Please enter a valid email</h2><p><a href='/login'>Try again</a></p>", status=400)
    token = make_action_token(email, "magic", 30)
    link = f"{settings.public_web_url.rstrip('/')}/login/link?t={token}"
    if nxt.startswith("/") and not nxt.startswith("//"):
        link += "&next=" + quote(nxt, safe="/?=&")
    dev = ""
    if settings.email_enabled:
        try:
            from ..pipeline import outreach
            outreach.send_email(email, f"Your {settings.platform_name} sign-in link",
                                f"Click to sign in to {settings.platform_name}:\n\n{link}\n\nThe link works once and expires "
                                "in 30 minutes. If you didn't request it, ignore this email.")
        except Exception:
            pass
    else:
        dev = f"<p class='muted'>Dev mode (no SMTP): <a href='{esc(link)}'>sign-in link</a></p>"
    if dev:
        return _page("Check your email", "<h2 class='ok'>Check your email</h2>"
                     f"<p>We sent a sign-in link to <b>{esc(email)}</b>.</p>" + dev)
    return RedirectResponse(f"/login?sent={quote(email)}", status_code=303)


def link_get(request: Request) -> HTMLResponse:
    email = verify_action_token(request.query_params.get("t", ""), "magic")
    if not email:
        return RedirectResponse("/login?err=expired", status_code=303)
    if not get_user(email):                                     # first sign-in by link creates the account
        from .. import db
        db.execute("INSERT INTO users (email, terms_accepted_at, email_verified, verified_at) "
                   "VALUES (%s, now(), TRUE, now()) ON CONFLICT (email) DO NOTHING", [email])
    set_verified(email)                                         # using the emailed link proves the address
    return _signin(request, email)


# ------------------------------------------------------------------------------- OAuth
def google_login(request: Request) -> RedirectResponse:
    if not settings.google_oauth_enabled:
        return RedirectResponse("/login", status_code=303)
    _remember_next(request)
    state = secrets.token_urlsafe(24)
    request.session["oauth_state"] = state
    return RedirectResponse(google_auth_url(state), status_code=303)


def google_callback(request: Request) -> RedirectResponse:
    qs = request.query_params
    saved = request.session.pop("oauth_state", None)
    if not settings.google_oauth_enabled or qs.get("error"):
        return RedirectResponse("/login?err=google", status_code=303)
    if not qs.get("state") or qs.get("state") != saved:
        return RedirectResponse("/login?err=state", status_code=303)
    email = google_exchange(qs.get("code") or "")
    if not email:
        return RedirectResponse("/login?err=google", status_code=303)
    _ensure_user(email)
    return _signin(request, email)


_FB_AUTH = "https://www.facebook.com/{v}/dialog/oauth"
_FB_TOKEN = "https://graph.facebook.com/{v}/oauth/access_token"
_FB_ME = "https://graph.facebook.com/{v}/me"


def _fb_redirect_uri() -> str:
    return settings.public_web_url.rstrip("/") + "/auth/facebook/callback"


def facebook_login(request: Request) -> RedirectResponse:
    if not settings.facebook_login_enabled:
        return RedirectResponse("/login", status_code=303)
    _remember_next(request)
    state = secrets.token_urlsafe(24)
    request.session["oauth_state"] = state
    url = _FB_AUTH.format(v=settings.facebook_graph_version) + "?" + urlencode({
        "client_id": settings.facebook_app_id, "redirect_uri": _fb_redirect_uri(), "state": state,
        "scope": "email,public_profile", "response_type": "code"})
    return RedirectResponse(url, status_code=303)


def facebook_exchange(code: str) -> str | None:
    """Authorization code -> the user's email (None if Facebook won't share one or anything fails)."""
    if not (settings.facebook_login_enabled and code):
        return None
    import httpx
    v = settings.facebook_graph_version
    try:
        tok = httpx.get(_FB_TOKEN.format(v=v), params={
            "client_id": settings.facebook_app_id, "client_secret": settings.facebook_app_secret,
            "redirect_uri": _fb_redirect_uri(), "code": code}, timeout=10.0).json()
        access = tok.get("access_token")
        if not access:
            return None
        me = httpx.get(_FB_ME.format(v=v), params={"fields": "id,name,email", "access_token": access},
                       timeout=10.0).json()
        email = (me.get("email") or "").strip().lower()
        return email or None
    except Exception:
        return None


def facebook_callback(request: Request) -> RedirectResponse:
    qs = request.query_params
    saved = request.session.pop("oauth_state", None)
    if not settings.facebook_login_enabled or qs.get("error"):
        return RedirectResponse("/login?err=fb", status_code=303)
    if not qs.get("state") or qs.get("state") != saved:
        return RedirectResponse("/login?err=state", status_code=303)
    email = facebook_exchange(qs.get("code") or "")
    if not email:
        return RedirectResponse("/login?err=fbemail", status_code=303)
    _ensure_user(email)
    return _signin(request, email)


def _ensure_user(email: str) -> None:
    """A social sign-in is a verified email: make sure a users row exists so the account shows up in
    admin and can later set a password."""
    try:
        from .. import db
        db.execute("INSERT INTO users (email, terms_accepted_at, email_verified, verified_at) "
                   "VALUES (%s, now(), TRUE, now()) ON CONFLICT (email) DO UPDATE SET email_verified = TRUE, "
                   "last_login_at = now()", [email.strip().lower()])
    except Exception:
        pass


# ------------------------------------------------------------------------------- Google One Tap
def onetap_html(nxt: str = "") -> str:
    """Google's one-tap "Continue as …" prompt (free, Google Identity Services). Empty unless Google
    sign-in is configured. Google posts the signed ID token to /auth/google/onetap."""
    if not settings.google_oauth_enabled:
        return ""
    base = settings.public_web_url.rstrip("/")
    q = f"?next={quote(nxt, safe='/')}" if nxt.startswith("/") and not nxt.startswith("//") else ""
    return ("<script src='https://accounts.google.com/gsi/client' async></script>"
            f"<div id='g_id_onload' data-client_id='{esc(settings.google_oauth_client_id)}' "
            f"data-login_uri='{esc(base)}/auth/google/onetap{esc(q)}' data-auto_prompt='true' "
            "data-itp_support='true' data-context='signin' data-cancel_on_tap_outside='false'></div>")


def _google_id_token_email(token: str) -> str | None:
    """Verify a One Tap ID token with Google's tokeninfo endpoint (no crypto library needed)."""
    import time as _t
    import httpx
    try:
        r = httpx.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": token}, timeout=10.0)
        if r.status_code != 200:
            return None
        info = r.json()
    except Exception:
        return None
    if info.get("aud") != settings.google_oauth_client_id:
        return None
    if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        return None
    if str(info.get("email_verified")).lower() != "true":
        return None
    try:
        if int(info.get("exp") or 0) < int(_t.time()):
            return None
    except ValueError:
        return None
    email = (info.get("email") or "").strip().lower()
    return email if _EMAIL_OK(email) else None


async def google_onetap(request: Request) -> RedirectResponse:
    if not settings.google_oauth_enabled:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    cookie = request.cookies.get("g_csrf_token") or ""
    body_tok = form.get("g_csrf_token") or ""
    if not cookie or cookie != body_tok:                      # Google's double-submit CSRF check
        return RedirectResponse("/login?err=state", status_code=303)
    email = _google_id_token_email(form.get("credential") or "")
    if not email:
        return RedirectResponse("/login?err=google", status_code=303)
    _ensure_user(email)
    return _signin(request, email)


def _ip(request: Request) -> str:
    from .security import throttle_ip
    return throttle_ip(request)


def _throttled(request: Request, bucket: str, limit: int = 10) -> bool:
    from .security import record_attempt, too_many_attempts
    key = f"{bucket}:{_ip(request)}"
    if too_many_attempts(key, limit=limit, window=300.0):
        return True
    record_attempt(key)
    return False


_SLOW_DOWN = ("<h2 class='err'>Too many attempts</h2><p>Please wait a few minutes and try again.</p>"
              "<p><a href='/login'>&#8592; Back</a></p>")


def logout(request: Request) -> RedirectResponse:
    request.session.pop("owner_email", None)
    return RedirectResponse("/", status_code=303)


# ------------------------------------------------------------------------------- the account hub
_ACCT_CSS = """
 .acct-head{display:flex;align-items:center;gap:16px;margin:4px 0 18px;flex-wrap:wrap}
 .acct-head .avatar{width:52px;height:52px;font-size:22px}
 .acct-head h1{font-size:26px;margin:0} .acct-head .muted{font-size:14px}
 .tabs{display:flex;gap:4px;border-bottom:1px solid var(--line);margin:0 0 22px;overflow-x:auto;scrollbar-width:none}
 .tabs a{display:inline-flex;align-items:center;gap:7px;padding:10px 14px;color:var(--ink-2);font-weight:700;font-size:14.5px;
   text-decoration:none;white-space:nowrap;border-bottom:2px solid transparent;margin-bottom:-1px}
 .tabs a.on{color:var(--brand-strong);border-bottom-color:var(--brand)}
 .tabs a:hover{color:var(--brand-strong);text-decoration:none}
 .tabs .n{background:var(--brand-tint);color:var(--brand-ink);border-radius:var(--r-pill);padding:1px 7px;font-size:12px}
 .ov{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px}
 .ov a.card,.ov div.card{padding:18px;color:var(--ink);text-decoration:none;display:flex;flex-direction:column;gap:6px}
 .ov a.card:hover{box-shadow:var(--shadow-3);text-decoration:none}
 .ov .ic{color:var(--brand-strong)} .ov b{font-size:16px} .ov .muted{font-size:13.5px}
 .ob{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:14px}
 .obiz{display:flex;flex-direction:column;gap:10px;padding:16px}
 .obiz-top{display:flex;gap:12px;align-items:center}
 .obiz-top img,.obiz-ph{width:56px;height:56px;border-radius:12px;object-fit:cover;background:var(--panel-2);display:grid;place-items:center;color:var(--muted);flex:0 0 auto}
 .obiz-top b{font-size:16px;display:block} .obiz-top .muted{font-size:13px}
 .obiz-stats{display:flex;gap:16px;font-size:13px;color:var(--muted)} .obiz-stats b{color:var(--ink);font-size:15px;display:block}
 .obiz-actions{display:flex;flex-wrap:wrap;gap:6px}
 .sv{display:flex;flex-direction:column;gap:8px}
 .sv-row{display:flex;align-items:center;gap:12px;padding:12px 14px}
 .sv-row .ic{color:var(--brand-strong)} .sv-row b{display:block} .sv-row .muted{font-size:13px}
 .sv-row form{margin-left:auto}
 .linkbtn{border:0;background:none;color:var(--muted);cursor:pointer;font:inherit;padding:4px 8px}
 .linkbtn:hover{color:var(--err)}
 .prefs{max-width:620px}
 .prefs label{display:block;font-size:13.5px;font-weight:600;color:var(--ink-3);margin-top:10px}
 .prefs input:not([type=checkbox]),.prefs select{width:100%;padding:11px 12px;margin:6px 0 4px;border:1.5px solid var(--line-2);
   border-radius:var(--r-md);font:inherit;font-size:15px;background:var(--panel);color:var(--ink)}
 .prefs .chk{display:inline-flex;gap:6px;align-items:center;font-weight:400;margin:4px 12px 4px 0}
 .pills{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
 .pills .pill{background:var(--panel-2);color:var(--ink-2)}
 .empty{padding:28px;text-align:center;color:var(--muted)}
 .empty .ic{color:var(--faint)}
"""


def _tabs(active: str, saved_n: int, biz_n: int, msgs_n: int = 0) -> str:
    items = [("/account", "layout", "Overview", 0), ("/account/saved", "heart", i18n.tr("nav_saved"), saved_n),
             ("/account/business", "building", i18n.tr("nav_my_businesses"), biz_n if not msgs_n else msgs_n),
             ("/account/posts", "calendar", "My posters", 0),
             ("/account/settings", "bell", "Alerts & settings", 0)]
    return "<nav class='tabs' aria-label='Account'>" + "".join(
        f"<a href='{h}'{' class=on' if h == active else ''}>{icon(ic, 16)}{esc(lbl)}"
        + (f"<span class='n'>{n}</span>" if n else "") + "</a>" for h, ic, lbl, n in items) + "</nav>"


def _head(email: str, prof: dict) -> str:
    name = prof.get("display_name") or email.split("@")[0]
    return (f"<div class='acct-head'><span class='avatar'>{esc(email[:1].upper())}</span><div>"
            f"<h1>Namaste, {esc(name)} 🙏</h1><div class='muted'>{esc(email)} · <a href='/logout'>{esc(i18n.tr('nav_sign_out'))}</a></div></div></div>")


def _require(request: Request):
    email = portal_email(request)
    if not email:
        nxt = quote(str(request.url.path), safe="/")
        return None, RedirectResponse(f"/login?next={nxt}", status_code=303)
    return email, None


def _counts(email: str) -> tuple[int, int, list[dict]]:
    saved = accounts.list_saved(email)
    owned = ownership.owned_by(email)
    return len(saved), len(owned), owned


def account_home(request: Request) -> HTMLResponse:
    email, resp = _require(request)
    if resp:
        return resp
    prof = accounts.get_profile(email) or {}
    saved_n, biz_n, owned = _counts(email)
    st = accounts.contributor_stats(email)
    follows = [f for f in accounts.list_follows(email) if f["kind"] == "city"]
    msgs = sum(ownership.unread_count(o["vertical"], o["id"]) for o in owned)
    ok = request.query_params.get("ok")
    banner = "<div class='banner ok'>✓ Saved.</div>" if ok else ""
    tiles = (
        f"<a class='card' href='/account/saved'>{icon('heart', 22)}<b>{saved_n} saved place{'s' if saved_n != 1 else ''}</b>"
        "<span class='muted'>Your shortlist — tap ♥ on any listing to add to it.</span></a>"
        f"<a class='card' href='/account/business'>{icon('building', 22)}<b>{biz_n} business{'es' if biz_n != 1 else ''}</b>"
        f"<span class='muted'>{('<b style=\"color:var(--brand-strong)\">' + str(msgs) + ' new message' + ('s' if msgs != 1 else '') + '</b> · ') if msgs else ''}"
        "Edit details, photos, hours; see views and reviews.</span></a>"
        f"<a class='card' href='/account/settings'>{icon('bell', 22)}<b>{len(follows)} cit{'ies' if len(follows) != 1 else 'y'} followed</b>"
        f"<span class='muted'>{esc((prof.get('digest_freq') or 'weekly').title())} email with new places, deals and events.</span></a>"
        f"<a class='card' href='/add-business'>{icon('plus', 22)}<b>{esc(i18n.tr('nav_add_business'))}</b>"
        "<span class='muted'>Own a business? Claim or add it free in two minutes.</span></a>")
    contrib = ""
    if st.get("tier"):
        contrib = (f"<div class='card' style='padding:16px 18px;margin-top:18px;background:var(--brand-tint);border-color:var(--brand-tint-2)'>"
                   f"<b>{icon('trophy', 16)} {esc(st['tier'])}</b> · {st['points']} pts <span class='muted'>· {st['added']} added · "
                   f"{st['reviews']} reviews · {st['asked']} asked · {st['answered']} answered</span> · "
                   f"<a href='/u/{esc(accounts.ensure_referral_code(email))}'>Public profile</a> · <a href='/leaderboard'>Leaderboard</a></div>")
    code = accounts.ensure_referral_code(email)
    invite = f"{settings.public_web_url.rstrip('/')}/signup?ref={code}"
    from .common import share_html
    referral = (f"<div class='card' style='padding:16px 18px;margin-top:14px'><b>{icon('users', 16)} Invite friends</b> "
                f"<span class='muted'>— share {esc(settings.platform_name)} with your community"
                + (f"; <b>{accounts.referral_count(email)}</b> joined via you" if accounts.referral_count(email) else "") + ".</span>"
                f"<div style='margin-top:8px'>{share_html(invite, f'Join me on {settings.platform_name}')}</div></div>")
    body = _head(email, prof) + _tabs("/account", saved_n, biz_n) + banner + f"<div class='ov'>{tiles}</div>" + contrib + referral
    return shell.page(i18n.tr("nav_account"), body, noindex=True, css=_ACCT_CSS, active="/account")


def account_saved(request: Request) -> HTMLResponse:
    email, resp = _require(request)
    if resp:
        return resp
    prof = accounts.get_profile(email) or {}
    saved_n, biz_n, _ = _counts(email)
    rows = accounts.list_saved(email)
    if rows:
        inner = "".join(
            f"<div class='card sv-row'>{cat_icon(s['vertical'], 20)}<div><a href='/listing/{s['vertical']}/{s['id']}'><b>{esc(s['name'])}</b></a>"
            f"<span class='muted'>{esc(verticals.VERTICALS[s['vertical']]['label'])}"
            + (f" · {esc(s['city'])}, {esc(s['state'])}" if s.get("city") else "") + "</span></div>"
            f"<form method='post' action='/me/unsave'><input type='hidden' name='vertical' value='{s['vertical']}'>"
            f"<input type='hidden' name='id' value='{s['id']}'><input type='hidden' name='next' value='/account/saved'>"
            f"<button class='linkbtn' title='Remove'>{icon('x', 16)}</button></form></div>" for s in rows)
        content = f"<div class='sv'>{inner}</div>"
    else:
        content = (f"<div class='card empty'>{icon('heart', 36)}<p>Nothing saved yet. Tap <b>♥ Save</b> on any business to build "
                   "your shortlist.</p><a class='btn btn-primary' href='/browse'>Browse businesses</a></div>")
    body = _head(email, prof) + _tabs("/account/saved", saved_n, biz_n) + content
    return shell.page(i18n.tr("nav_saved"), body, noindex=True, css=_ACCT_CSS, active="/account/saved")


def _grow(x: dict, email: str) -> str:
    try:
        from .business_wizard import checklist_html
        return checklist_html(x, email)
    except Exception:
        return ""


def account_business(request: Request) -> HTMLResponse:
    email, resp = _require(request)
    if resp:
        return resp
    prof = accounts.get_profile(email) or {}
    saved_n, biz_n, owned = _counts(email)
    qp = request.query_params
    banner = ""
    if qp.get("live"):
        banner = ("<div class='banner ok'>🎉 <b>Your business is live!</b> It now appears in search, on the map and in "
                  f"{esc(settings.assistant_name)}'s answers. Add photos and hours below to make it stand out.</div>")
    elif qp.get("pending"):
        banner = ("<div class='banner'>✓ <b>Submitted.</b> We review new listings that need a second look — usually within a "
                  "day. It will appear here as soon as it's live.</div>")
    elif qp.get("claimed"):
        banner = "<div class='banner ok'>✓ <b>You now manage this listing.</b> An Owner-verified badge shows on its page.</div>"
    elif qp.get("proof"):
        banner = "<div class='banner'>✓ <b>Proof received.</b> We'll check it and email you — usually within a day.</div>"
    elif qp.get("cal") == "ok":
        banner = f"<div class='banner ok'>✓ {esc(i18n.tr('gl_cal_ok'))}</div>"
    elif qp.get("cal") == "bad":
        banner = f"<div class='banner'>{esc(i18n.tr('gl_cal_bad'))}</div>"
    cards_html = ""
    total_msgs = 0
    for x in owned:
        tr_ = analytics.listing_trend(x["vertical"], x["id"], 30)
        m = ownership.unread_count(x["vertical"], x["id"])
        total_msgs += m
        feat = (x.get("is_featured") and (x.get("featured_until") is None or True))
        status = (f"<span class='pill pill-warn'>{icon('star', 12)}Featured</span>" if feat else "") + \
                 ("" if x.get("is_active") else "<span class='pill pill-warn'>Inactive</span>")
        img = (f"<img src='{esc(x['photo_url'])}' alt='' onerror='this.remove()'>" if x.get("photo_url")
               else f"<span class='obiz-ph'>{cat_icon(x['vertical'], 24)}</span>")
        cards_html += (
            f"<div class='card obiz'><div class='obiz-top'>{img}<div><b>{esc(x['name'])}</b>"
            f"<span class='muted'>{esc(verticals.VERTICALS[x['vertical']]['label'])} · {esc(x['city'])}, {esc(x['state'])}</span></div></div>"
            f"<div class='obiz-stats'><div><b>{tr_['views']}</b>views (30d) {trend_badge(tr_['delta_pct']) if tr_['views'] or tr_['prev_views'] else ''}</div>"
            f"<div><b>{tr_['taps']}</b>calls · site · directions</div><div><b>{m}</b>new message{'s' if m != 1 else ''}</div></div>"
            + (f"<div>{status}</div>" if status else "") +
            "<div class='obiz-actions'>"
            f"<a class='btn btn-primary btn-sm' href='/portal/listing/{x['vertical']}/{x['id']}'>{icon('layout', 14)}Manage</a>"
            f"<a class='btn btn-ghost btn-sm' href='/portal/edit/{x['vertical']}/{x['id']}'>{icon('edit', 14)}Edit details</a>"
            f"<a class='btn btn-ghost btn-sm' href='/portal/listing/{x['vertical']}/{x['id']}#photos'>{icon('camera', 14)}Photos</a>"
            f"<a class='btn btn-ghost btn-sm' href='/listing/{x['vertical']}/{x['id']}' target='_blank'>{icon('eye', 14)}View page</a>"
            "</div>" + _grow(x, email) + "</div>")
    pend_subs = [s for s in submissions.list_for_owner(email) if s.get("status") == "pending"]
    pend_claims = ownership.pending_claims(email)
    pending_html = ""
    if pend_subs or pend_claims:
        rows = "".join(
            f"<div class='card sv-row'>{icon('clock', 18)}<div><b>{esc((s.get('payload') or {}).get('name'))}</b>"
            f"<span class='muted'>New listing · {esc(s['vertical'])} · awaiting review</span></div>"
            f"<form method='post' action='/portal/submission/{s['id']}/delete' onsubmit=\"return confirm('Withdraw this submission?')\">"
            f"<button class='linkbtn' title='Withdraw'>{icon('x', 16)}</button></form></div>" for s in pend_subs)
        rows += "".join(
            f"<div class='card sv-row'>{icon('shield-check', 18)}<div><b>{esc(c['name'])}</b>"
            f"<span class='muted'>Claim · {esc(c['city'])}, {esc(c['state'])} · "
            f"{'proof under review' if c.get('method') == 'proof' else 'waiting for the emailed link to be clicked'}</span></div></div>"
            for c in pend_claims)
        pending_html = f"<h2 style='font-size:18px;margin:26px 0 10px'>Pending</h2><div class='sv'>{rows}</div>"
    if not owned and not pending_html:
        content = (f"<div class='card empty'>{icon('building', 36)}<h2 style='font-size:20px;margin:8px 0'>No businesses yet</h2>"
                   "<p>Own a restaurant, store, clinic, studio or any Indian business? Claim your existing listing or add a new one — "
                   "free, two minutes.</p>"
                   f"<a class='btn btn-primary' href='/add-business'>{icon('plus', 16)}{esc(i18n.tr('nav_add_business'))}</a></div>")
    else:
        promo = ""
        if owned:
            from .. import posters as _posters
            if _posters.enabled():
                promo = ("<div class='card' style='padding:14px 16px;margin-bottom:16px;border-left:4px solid var(--brand)'>"
                         "<b>📣 Running a sale, grand opening, special or new class?</b> "
                         "Post the flyer free — it goes on the Community board, into "
                         f"{esc(settings.assistant_name)}'s answers and onto our Facebook page for "
                         f"{settings.posts_max_days} days. "
                         f"<a class='btn btn-primary' style='margin-left:6px' href='/post'>{icon('upload', 16)}Post a promotion</a></div>")
        content = promo + (f"<div class='ob'>{cards_html}</div>{pending_html}"
                   f"<p style='margin-top:18px'><a class='btn btn-ghost' href='/add-business'>{icon('plus', 16)}Add another business</a> "
                   f"<a class='btn btn-ghost' href='/post'>{icon('upload', 16)}Post a poster</a></p>")
    body = _head(email, prof) + _tabs("/account/business", saved_n, biz_n, total_msgs) + banner + content
    return shell.page(i18n.tr("nav_my_businesses"), body, noindex=True, css=_ACCT_CSS, active="/account/business")


def account_settings(request: Request) -> HTMLResponse:
    email, resp = _require(request)
    if resp:
        return resp
    prof = accounts.get_profile(email) or {}
    saved_n, biz_n, _ = _counts(email)
    follows = accounts.list_follows(email)
    cities = [f for f in follows if f["kind"] == "city"]
    city_html = "".join(
        f"<span class='pill'>{esc(c['value'])} <form method='post' action='/me/unfollow' style='display:inline'>"
        f"<input type='hidden' name='kind' value='city'><input type='hidden' name='value' value=\"{esc(c['value'])}\">"
        f"<button class='linkbtn' style='padding:0 2px'>{icon('x', 12)}</button></form></span>" for c in cities)
    v = shell.viewer()
    suggest = f"{v['city']}, {v['state']}" if v.get("city") else ""
    fvs = set(prof.get("followed_verticals") or [])
    vchecks = "".join(
        f"<label class='chk'><input type='checkbox' name='followed_verticals' value='{k}'{' checked' if k in fvs else ''}> {esc(cfg['label'])}</label>"
        for k, cfg in verticals.VERTICALS.items() if k != "events")
    freq = prof.get("digest_freq") or "weekly"
    freq_opts = "".join(f"<option value='{f}'{' selected' if f == freq else ''}>{f.title()}</option>" for f in ("weekly", "daily", "off"))
    ok = "<div class='banner ok'>✓ Saved.</div>" if request.query_params.get("ok") else ""
    body = (
        _head(email, prof) + _tabs("/account/settings", saved_n, biz_n) + ok +
        "<div class='prefs'>"
        f"<h2 style='font-size:18px;margin:0 0 6px'>{icon('bell', 18)} City alerts</h2>"
        + push_button_html() +
        "<p class='muted' style='margin:0 0 8px'>Get an email with new businesses, deals and events in the cities you follow.</p>"
        f"<div class='pills'>{city_html or '<span class=muted>No cities yet.</span>'}</div>"
        "<form method='post' action='/me/follow' style='display:flex;gap:8px;align-items:center'>"
        "<input type='hidden' name='kind' value='city'>"
        f"<input name='value' placeholder='e.g. Plano, TX' value='{esc(suggest if not cities else '')}' style='flex:1;margin:0'>"
        "<button type='submit' class='btn btn-primary'>Follow</button></form>"
        "<form method='post' action='/me/prefs' style='margin-top:22px'>"
        f"<h2 style='font-size:18px;margin:0 0 6px'>{icon('settings', 18)} Profile &amp; preferences</h2>"
        f"<label>Display name</label><input name='display_name' value='{esc(prof.get('display_name'))}'>"
        f"<label>Home city</label><input name='home_city' value='{esc(prof.get('home_city'))}' placeholder='e.g. Plano'>"
        f"<label>Home state</label>{state_select('home_state', prof.get('home_state') or '')}"
        f"<label>Languages you speak (comma-separated)</label><input name='languages' value='{esc(', '.join(prof.get('languages') or []))}' placeholder='Telugu, Hindi, English'>"
        f"<label>Categories you care about</label><div style='margin:6px 0 10px'>{vchecks}</div>"
        f"<label class='chk'><input type='checkbox' name='notify_email' value='1'{' checked' if prof.get('notify_email', True) else ''}> Email me a digest</label>"
        + (f"<label class='chk'><input type='checkbox' name='notify_web' value='1'{' checked' if prof.get('notify_web') else ''}> Browser notifications</label>"
           if settings.web_push_enabled else "") +
        f"<label>Digest frequency</label><select name='digest_freq'>{freq_opts}</select>"
        "<p><button type='submit' class='btn btn-primary' style='margin-top:12px'>Save preferences</button></p></form>"
        + _whatsapp_html(email) +
        "<p class='muted' style='margin-top:22px;font-size:13.5px'><a href='/portal/forgot'>Change password</a> · "
        f"<a href='/logout'>{esc(i18n.tr('nav_sign_out'))}</a></p></div>")
    return shell.page("Alerts & settings", body, noindex=True, css=_ACCT_CSS, active="/account/settings")


def _whatsapp_html(email: str) -> str:
    """Link a WhatsApp number so posters sent from it land in this account."""
    if not settings.whatsapp_enabled:
        return ""
    from ..channels import whatsapp
    st = whatsapp.link_code_for(email)
    num = esc(settings.whatsapp_display_number or "our WhatsApp number")
    if st.get("linked"):
        inner = (f"<p>Linked: <b>+{esc(st['e164'])}</b>. WhatsApp a poster photo to <b>{num}</b> and it's posted to "
                 "this account.</p><form method='post' action='/account/whatsapp/unlink'>"
                 "<button class='btn btn-ghost'>Unlink</button></form>")
    else:
        inner = (f"<p>Send <b>LINK {esc(st['code'])}</b> to <b>{num}</b> on WhatsApp (code works for 30 minutes). "
                 "After that, just WhatsApp us your posters.</p>")
    return ("<div style='margin-top:22px'><h2 style='font-size:18px;margin:0 0 6px'>"
            f"{icon('phone', 18)} Post posters by WhatsApp</h2>{inner}</div>")


async def whatsapp_unlink(request: Request) -> RedirectResponse:
    email, resp = _require(request)
    if resp:
        return resp
    from ..channels import whatsapp
    whatsapp.unlink(email)
    return RedirectResponse("/account/settings?ok=1", status_code=303)


# ------------------------------------------------------------------------------- legacy redirects
def _redir(to: str, keep_next: bool = True):
    def h(request: Request) -> RedirectResponse:
        n = request.query_params.get("next")
        url = to + (f"?next={quote(n, safe='/?=&')}" if keep_next and n else "")
        return RedirectResponse(url, status_code=301 if not keep_next else 303)
    return h


routes = [
    Route("/login", login_get, methods=["GET"]), Route("/login", login_post, methods=["POST"]),
    Route("/signup", signup_get, methods=["GET"]), Route("/signup", signup_post, methods=["POST"]),
    Route("/login/link", link_get, methods=["GET"]), Route("/login/link", link_post, methods=["POST"]),
    Route("/auth/facebook", facebook_login, methods=["GET"]),
    Route("/auth/facebook/callback", facebook_callback, methods=["GET"]),
    Route("/portal/google", google_login, methods=["GET"]),            # registered Google redirect URI stays
    Route("/portal/google/callback", google_callback, methods=["GET"]),
    Route("/auth/google/onetap", google_onetap, methods=["POST"]),
    Route("/logout", logout, methods=["GET"]),
    Route("/account", account_home, methods=["GET"]),
    Route("/account/saved", account_saved, methods=["GET"]),
    Route("/account/business", account_business, methods=["GET"]),
    Route("/account/settings", account_settings, methods=["GET"]),
    Route("/account/whatsapp/unlink", whatsapp_unlink, methods=["POST"]),
    # the old doors all lead to the one new one
    Route("/portal/login", _redir("/login"), methods=["GET"]),
    Route("/portal/register", _redir("/signup"), methods=["GET"]),
    Route("/portal/logout", logout, methods=["GET"]),
    Route("/portal", _redir("/account/business", keep_next=False), methods=["GET"]),
    Route("/me", _redir("/account", keep_next=False), methods=["GET"]),
    Route("/me/login", _redir("/login"), methods=["GET"]),
]
