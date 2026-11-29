"""Owner listing management (edit, photos, announcements, reviews, messages, flyers) plus the email
verify / password reset / magic-link endpoints. Sign-in, sign-up and the "My businesses" hub live in
web/account.py; adding and claiming a business lives in web/addbiz.py."""

from __future__ import annotations

import re

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from .. import analytics, db, flyer, owner_content, photos as photos_mod, reviews as reviews_mod, \
    submissions, verticals
from ..config import settings
from ..events import pipeline as events
from ..pipeline import outreach
from .auth import (get_user, make_action_token, portal_email, set_password, set_verified,
                   verify_action_token, verify_captcha, verify_magic_token)
from .common import _page, captcha_field, esc, sparkline, state_select, trend_badge

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match((email or "").strip()))


def _alert_email_failure(purpose: str, exc: Exception) -> None:
    """One open admin alert while account emails are failing (shows in Admin + the daily report)."""
    try:
        from .. import db
        msg = (f"Account emails are failing ({purpose} link): {type(exc).__name__}: {str(exc)[:160]} — "
               "check the SMTP settings in .env")
        if db.query_one("SELECT 1 AS x FROM agent_alerts WHERE kind = 'account_email' AND NOT resolved"):
            db.execute("UPDATE agent_alerts SET message = %s WHERE kind = 'account_email' AND NOT resolved", (msg,))
        else:
            db.execute("INSERT INTO agent_alerts (severity, kind, message) VALUES ('critical', 'account_email', %s)",
                       (msg,))
    except Exception:
        pass


_LAST_LINK_SENT: dict[tuple[str, str], float] = {}
_LINK_COOLDOWN_S = 300          # one verify/reset email per address per 5 minutes (no inbox flooding)


def _send_or_show(email: str, purpose: str, subject: str, intro: str) -> str:
    """Email a verify/reset link; in dev (no SMTP) return an inline link to show on the page.

    Rate-limited per address so the signup / sign-in / reset forms can't be used to flood someone's
    inbox; a failed send is logged and raised as an admin alert instead of vanishing silently."""
    import logging
    import time as _time
    ttl = 1440 if purpose == "verify" else 60
    path = "/portal/verify" if purpose == "verify" else "/portal/reset"
    link = f"{settings.public_web_url.rstrip('/')}{path}?t={make_action_token(email, purpose, ttl)}"
    if settings.email_enabled:
        key = ((email or "").strip().lower(), purpose)
        now = _time.time()
        if now - _LAST_LINK_SENT.get(key, 0) < _LINK_COOLDOWN_S:
            return ("<p class='muted'>We sent you a link a moment ago — check your inbox and spam folder. "
                    "You can ask for another one in a few minutes.</p>")
        try:
            outreach.send_email(email, f"{settings.platform_name}: {subject}",
                                f"{intro}\n\n{link}\n\nThis link expires soon. "
                                "If you didn't request it, you can ignore this email.")
            _LAST_LINK_SENT[key] = now
        except Exception as exc:
            logging.getLogger(__name__).warning("%s email to a user failed: %s", purpose, type(exc).__name__)
            _alert_email_failure(purpose, exc)
            return ("<p class='err'>We couldn't send the email just now — please try again in a few "
                    "minutes.</p>")
        return ""
    return f"<p class='muted'>Dev mode (no SMTP): <a href='{esc(link)}'>{esc(subject)} link</a></p>"



def verify_email(request: Request) -> HTMLResponse:
    email = verify_action_token(request.query_params.get("t", ""), "verify")
    if not email:
        return _page("Link expired", "<h2 class='err'>Invalid or expired verification link</h2>"
                     "<p><a href='/login'>Sign in</a> to get a new one, or "
                     "<a href='/signup'>create an account</a>.</p>", status=401)
    set_verified(email)
    request.session["owner_email"] = email                 # using the emailed link proves ownership
    return RedirectResponse("/account/business", status_code=303)


def forgot_get(request: Request) -> HTMLResponse:
    return _page("Reset your password",
                 "<h2>Reset your password</h2>"
                 "<p class='muted'>Enter your account email and we'll send a reset link.</p>"
                 "<form method='post' action='/portal/forgot'>"
                 "<label>Email</label><input name='email' type='email' required autofocus>"
                 + captcha_field() +
                 "<button type='submit'>Send reset link</button></form>"
                 "<p class='muted' style='margin-top:12px'><a href='/portal/login'>Back to sign in</a></p>")


async def forgot_post(request: Request) -> HTMLResponse:
    form = await request.form()
    email = (form.get("email") or "").strip().lower()
    if not verify_captcha(form):
        return _page("Reset", "<h2 class='err'>The captcha answer was incorrect</h2>"
                     "<p><a href='/portal/forgot'>Try again</a></p>", status=400)
    note = ""
    if _valid_email(email) and get_user(email):
        note = _send_or_show(email, "reset", "Reset your password",
                             "We received a request to reset your password. Click to choose a new one:")
    return _page("Check your email", "<h2 class='ok'>Check your email</h2>"
                 f"<p>If an account exists for <b>{esc(email)}</b>, a password-reset link is on its "
                 "way. It expires soon.</p>" + note)


def reset_get(request: Request) -> HTMLResponse:
    token = request.query_params.get("t", "")
    if not verify_action_token(token, "reset"):
        return _page("Link expired", "<h2 class='err'>Invalid or expired reset link</h2>"
                     "<p><a href='/portal/forgot'>Request a new one</a></p>", status=401)
    return _page("Choose a new password",
                 "<h2>Choose a new password</h2>"
                 "<form method='post' action='/portal/reset'>"
                 f"<input type='hidden' name='t' value='{esc(token)}'>"
                 "<label>New password (min 8 characters)</label>"
                 "<input name='password' type='password' minlength='8' required autofocus>"
                 "<label>Confirm password</label>"
                 "<input name='password2' type='password' minlength='8' required>"
                 "<button type='submit'>Set new password</button></form>")


async def reset_post(request: Request) -> HTMLResponse:
    form = await request.form()
    email = verify_action_token(form.get("t") or "", "reset")
    if not email:
        return _page("Link expired", "<h2 class='err'>Invalid or expired reset link</h2>"
                     "<p><a href='/portal/forgot'>Request a new one</a></p>", status=401)
    pw, pw2 = form.get("password") or "", form.get("password2") or ""
    if len(pw) < 8 or pw != pw2:
        return _page("Reset", "<h2 class='err'>Passwords must match and be at least 8 characters</h2>"
                     "<p>Please go back and try again.</p>", status=400)
    set_password(email, pw)
    set_verified(email)
    request.session["owner_email"] = email
    return _page("Password updated", "<h2 class='ok'>&#10003; Password updated</h2>"
                 "<p>You're signed in. <a href='/account/business'>Go to your dashboard &#8594;</a></p>")


def auth(request: Request) -> HTMLResponse:
    email = verify_magic_token(request.query_params.get("t", ""))
    if not email:
        return _page("Link expired", "<h2 class='err'>Invalid or expired link</h2>"
                     "<p><a href='/portal/login'>Request a new one</a></p>", status=401)
    request.session["owner_email"] = email
    return RedirectResponse("/account/business", status_code=303)



def _edit_form(vertical: str, rec: dict) -> str:
    cfg = verticals.VERTICALS[vertical]
    rows = "".join(f"<label>{f}</label><input name='{f}' value='{esc(rec.get(f))}'>"
                   for f in cfg["edit_fields"])
    if cfg["has_hours"]:
        hr = (rec.get("hours_json") or {}).get("raw", "") if isinstance(rec.get("hours_json"), dict) else ""
        rows += f"<label>Opening hours</label><input name='hours' value='{esc(hr)}'>"
    if cfg["has_dietary"]:
        rows += (f"<label>Dietary (comma-separated)</label>"
                 f"<input name='dietary_csv' value='{esc(','.join(rec.get('dietary_tags') or []))}'>")
    rows += (f"<label>Languages spoken (comma-separated)</label>"
             f"<input name='languages_csv' value='{esc(','.join(rec.get('languages') or []))}' "
             f"placeholder='Telugu, Hindi, English'>")
    return (f"<form method='post' action='/portal/edit/{vertical}/{rec['id']}'>{rows}"
            f"<button>Save changes</button></form>")


def _owned(email: str) -> list[dict]:
    """All listings owned by this email (claimed through any method, or self-added). Kept as a name
    for callers/tests; the logic lives in ownership.owned_by."""
    from .. import ownership
    return ownership.owned_by(email)


def _require_owner(request: Request, vertical: str, rec_id: int):
    email = portal_email(request)
    if not email:
        return None, RedirectResponse("/login?next=/account/business", status_code=303)
    from .. import ownership
    if ownership.owns(email, vertical, rec_id):
        return verticals.get_record(vertical, rec_id), None
    return None, _page("Not allowed", "<h2 class='err'>That listing isn't yours</h2>", status=403)


def edit_get(request: Request) -> HTMLResponse:
    vertical, rec_id = request.path_params["vertical"], int(request.path_params["id"])
    rec, resp = _require_owner(request, vertical, rec_id)
    if resp:
        return resp
    body = (f"<h2>Edit {esc(rec['name'])}</h2>"
            "<p class='muted'>Changes go live immediately. "
            f"<a href='/portal/listing/{vertical}/{rec_id}'>Offers &amp; reviews</a> · "
            "<a href='/account/business'>‹ My businesses</a></p>" + _edit_form(vertical, rec))
    return _page(f"Edit {rec['name']}", body)


# ----------------------------------------------------------------- owner engagement (offers + review replies)
def _activity_chart(views: list[int], taps: list[int]) -> str:
    """30-day bar chart: daily page views (light bars) with calls/website/directions taps (dark bars)
    on top -- inline SVG, theme-coloured, no JS, no library."""
    n = len(views)
    if not n or not (sum(views) or sum(taps)):
        return ""
    peak = max(max(views), max(taps), 1)
    w, h, gap = 600, 120, 2
    bw = (w - gap * (n - 1)) / n
    bars = []
    for i, (v, t) in enumerate(zip(views, taps)):
        x = round(i * (bw + gap), 1)
        vh = round(h * v / peak, 1)
        th = round(h * t / peak, 1)
        if vh:
            bars.append(f"<rect x='{x}' y='{h - vh}' width='{round(bw, 1)}' height='{vh}' rx='2' "
                        f"style='fill:var(--brand-tint-2,var(--panel-2))'><title>{v} views</title></rect>")
        if th:
            bars.append(f"<rect x='{x}' y='{h - th}' width='{round(bw, 1)}' height='{th}' rx='2' "
                        f"style='fill:var(--brand-strong)'><title>{t} taps</title></rect>")
    return ("<div style='margin:12px 0 18px'><svg viewBox='0 0 600 120' preserveAspectRatio='none' "
            "role='img' aria-label='Daily views and taps, last 30 days' "
            "style='width:100%;height:130px;display:block;border-bottom:1px solid var(--line)'>"
            + "".join(bars) + "</svg>"
            "<div class='muted' style='font-size:12px;display:flex;justify-content:space-between;margin-top:4px'>"
            "<span>30 days ago</span><span><span style='color:var(--brand-strong)'>■</span> calls/website/directions · "
            "<span style='opacity:.6'>■</span> page views</span><span>today</span></div></div>")


def _posters_perf(vertical: str, rec_id: int, email: str) -> str:
    """'Your posters': every poster linked to this listing (or posted by this owner), with 30-day
    views; the best one is called out."""
    try:
        from .. import posters as _posters
        rows = db.query("SELECT * FROM posts WHERE status IN ('live','expired') AND "
                        "((listing_vertical = %s AND listing_id = %s) OR lower(owner_email) = lower(%s)) "
                        "AND coalesce(went_live_at, created_at) > now() - interval '120 days' "
                        "ORDER BY coalesce(went_live_at, created_at) DESC LIMIT 20", (vertical, rec_id, email))
    except Exception:
        return ""
    if not rows:
        return ("<h3 style='margin-top:22px'>Your posters</h3><p class='muted'>Post a sale, event or class flyer — "
                "it goes on the Community board, into Dost's answers and onto our Facebook page. "
                "<a href='/post'>Post a poster →</a></p>")
    views = analytics.post_views([r["id"] for r in rows], 30)
    best = max(rows, key=lambda r: views.get(r["id"], 0))
    lines = "".join(
        f"<div class='lc' style='display:flex;justify-content:space-between;gap:10px;align-items:center'>"
        f"<span><a href='{esc(_posters.path_for(r))}' target='_blank'>{esc(r['title'])}</a> "
        f"<span class='muted'>· {esc('live' if r['status'] == 'live' else 'ended')}</span></span>"
        f"<b>{views.get(r['id'], 0)} <span class='muted' style='font-weight:400'>views</span></b></div>" for r in rows)
    top = ""
    if views.get(best["id"], 0) > 0:
        top = (f"<div class='banner ok'>🏆 <b>{esc(best['title'])}</b> brought the most visits "
               f"({views[best['id']]} in 30 days). Posters like it work — "
               "<a href='/post'>post another</a> or turn on weekly repeat in <a href='/account/posts'>My posters</a>.</div>")
    return f"<h3 style='margin-top:22px'>Your posters <span class='muted' style='font-size:13px;font-weight:400'>· views, last 30 days</span></h3>{top}{lines}"


def listing_manage(request: Request) -> HTMLResponse:
    vertical, rec_id = request.path_params["vertical"], int(request.path_params["id"])
    rec, resp = _require_owner(request, vertical, rec_id)
    if resp:
        return resp
    email = portal_email(request)
    posts = owner_content.owner_posts(vertical, rec_id, email)
    revs = reviews_mod.list_for_listing(vertical, rec_id, limit=30, status="published")
    draft_for = request.query_params.get("draft_review")

    plist = "".join(
        f"<div class='lc'><b>{esc(p['title'])}</b> <span class='muted'>· {esc(p['kind'])}"
        + (f" · until {esc(str(p['expires_at'])[:10])}" if p.get("expires_at") else "") + "</span>"
        + (f"<p style='margin:4px 0 0'>{esc(p['body'])}</p>" if p.get("body") else "")
        + f"<form method='post' action='/portal/listing/{vertical}/{rec_id}/offer/{p['id']}/delete' "
        "style='display:inline'><button class='linkbtn'>Remove</button></form></div>"
        for p in posts) or "<p class='muted'>No active offers.</p>"
    from .. import deals
    coupons = deals.for_listing(vertical, rec_id)
    clist = "".join(
        f"<div class='lc'>🎟 <b>{esc(c['title'])}</b> <span class='muted'>· {esc(deals.price_label(c))}"
        + (f" · {esc(deals.ends_label(c))}" if c.get("expires_at") else "") + "</span> "
        f"<a href='{esc(c['url'])}' target='_blank' rel='noopener'>View on DealsBanana →</a></div>" for c in coupons)
    offers = (
        "<h3 id='deals'>Deals &amp; coupons</h3>"
        + (clist or "<p class='muted'>No live coupons for this business yet.</p>")
        + "<div style='background:var(--brand-tint);border:1px solid var(--brand-tint-2);border-radius:12px;padding:14px 16px;margin:10px 0'>"
        "<b>Post a deal on DealsBanana</b> <span class='muted'>— coupons for Indian businesses are created and claimed on "
        "DealsBanana and shown here, on the homepage, in search and in chat automatically.</span>"
        f"<div style='margin-top:8px'><a class='btn btn-primary' href='{esc(deals.outbound_url(deals.SOURCE_URL, campaign='owner'))}' "
        "target='_blank' rel='noopener'>Create a coupon on DealsBanana →</a></div></div>"
        f"<h3>Announcements</h3>{plist}"
        f"<form method='post' action='/portal/listing/{vertical}/{rec_id}/offer'>"
        "<input type='hidden' name='kind' value='announcement'>"
        "<label>Title</label><input name='title' required maxlength='120' placeholder='e.g. New weekend brunch menu'>"
        "<label>Details (optional)</label><input name='body' maxlength='600'>"
        "<label>Show until (optional)</label><input name='expires_at' type='date'>"
        "<button type='submit'>Post announcement</button></form>")

    # --- customer messages / leads
    from .. import ownership as _own
    _msgs = _own.messages_for(vertical, rec_id)
    _unread = sum(1 for m in _msgs if m["status"] == "new")
    _own.mark_read(vertical, rec_id)
    _mrows = "".join(
        f"<div class='lc'{' style=border-left-color:var(--accent)' if m['status'] == 'new' else ''}>"
        f"<b>{esc(m.get('sender_name') or 'A visitor')}</b> <span class='muted'>· {esc(str(m['created_at'])[:16])}"
        + (" · <span class='ok'>new</span>" if m["status"] == "new" else "") + "</span>"
        f"<p style='margin:4px 0'>{esc(m['body'])}</p>"
        f"<div class='muted' style='font-size:13px'>Reply to <a href='mailto:{esc(m['sender_email'])}'>{esc(m['sender_email'])}</a>"
        + (f" · <a href='tel:{esc(m['sender_phone'])}'>{esc(m['sender_phone'])}</a>" if m.get("sender_phone") else "") + "</div></div>"
        for m in _msgs) or "<p class='muted'>No messages yet. Visitors can write to you from your public page.</p>"
    messages_html = (f"<h3 id='messages' style='margin-top:22px'>Customer messages"
                     + (f" <span class='pill pill-ok'>{_unread} new</span>" if _unread else "") + f"</h3>{_mrows}")

    # --- photos: the one contribution an owner can make that visibly improves their own listing
    _pmsg = {
        "ok": ("<p class='ok'>Thanks — your photo is queued for review and will appear once "
               "approved.</p>"),
        "live": ("<p class='ok'>Thanks — your photo is live on your listing now. "
                 "You can remove it any time.</p>"),
    }.get(request.query_params.get("photo") or "", "")
    if not _pmsg and request.query_params.get("photo"):
        _pmsg = (f"<p class='err'>"
                 f"{esc(_PHOTO_ERR.get(request.query_params['photo'], 'That upload failed.'))}</p>")
    _mine = photos_mod.for_listing(vertical, rec_id, status="")
    _STATUS_NOTE = {"pending": "⏳ awaiting review", "published": "✓ live",
                    "rejected": "✕ not approved"}
    _shots = "".join(
        "<figure class='pshot'>"
        + photos_mod.img_html(ph, alt=rec["name"], sizes="180px",
                              style="width:180px;height:120px;object-fit:cover;border-radius:10px")
        + f"<figcaption class='muted'>{esc(_STATUS_NOTE.get(ph['status'], ph['status']))}"
        + (f" · {esc(ph['reject_reason'])}" if ph.get("reject_reason") else "")
        + "</figcaption>"
        + (f"<form method='post' action='/portal/listing/{vertical}/{rec_id}/photo/{ph['id']}/delete'>"
           "<button class='linkbtn'>Remove</button></form>" if ph["status"] != "rejected" else "")
        + "</figure>" for ph in _mine)
    _room = photos_mod.MAX_PER_LISTING - photos_mod.count_for_listing(vertical, rec_id)
    _form = (
        f"<form method='post' action='/portal/listing/{vertical}/{rec_id}/photo' "
        "enctype='multipart/form-data'>"
        "<label>Add a photo <span class='muted'>(JPG, PNG or WebP · "
        f"up to {settings.max_upload_mb}MB)</span></label>"
        "<input type='file' name='photo' accept='image/jpeg,image/png,image/webp' required>"
        "<label>Caption (optional)</label><input name='caption' maxlength='200' "
        "placeholder='e.g. Our weekend thali'>"
        "<button type='submit'>Upload photo</button>"
        + ("<p class='muted' style='font-size:12.5px;margin-top:8px'>Your photos go live straight "
           "away. Please upload only pictures you own — location data is removed automatically."
           "</p></form>"
           if photos_mod.owner_trust(portal_email(request))["trusted"] else
           "<p class='muted' style='font-size:12.5px;margin-top:8px'>Your first photo is checked by "
           "our team before it goes live; after that they appear straight away. Please upload only "
           "pictures you own — location data is removed automatically.</p></form>")
        if _room > 0 else
        f"<p class='muted'>You've reached the limit of {photos_mod.MAX_PER_LISTING} photos. "
        "Remove one to add another.</p>")
    photos_html = (f"<h3 id='photos' style='margin-top:22px'>Photos</h3>{_pmsg}"
                   + (f"<div class='pgrid'>{_shots}</div>" if _shots else
                      "<p class='muted'>No photos yet — a real photo makes a listing far more "
                      "convincing.</p>")
                   + _form)

    rblocks = []
    for r in revs:
        n = int(r["rating"])
        stars = "★" * n + "☆" * (5 - n)
        reply = (f"<div class='muted' style='margin:4px 0'>↳ <b>Your reply:</b> {esc(r['owner_reply'])}</div>"
                 if r.get("owner_reply") else "")
        draft = ""
        if draft_for and str(r["id"]) == draft_for:
            d = owner_content.ai_reply_draft(rec["name"], r)
            draft = esc(d or "")
        rblocks.append(
            f"<div class='lc'><div>{stars} <span class='muted'>· {esc(r.get('author_name') or 'Anonymous')}</span></div>"
            + (f"<p style='margin:4px 0'>{esc(r.get('body') or '')}</p>" if r.get("body") else "")
            + reply
            + f"<form method='post' action='/portal/listing/{vertical}/{rec_id}/reply'>"
            f"<input type='hidden' name='review_id' value='{r['id']}'>"
            f"<textarea name='text' rows='2' maxlength='600' style='width:100%' "
            f"placeholder='Write a public reply…'>{draft}</textarea>"
            f"<button type='submit'>{'Update reply' if r.get('owner_reply') else 'Reply'}</button> "
            + (f"<a class='muted' href='/portal/listing/{vertical}/{rec_id}?draft_review={r['id']}#r{r['id']}'>"
               "✨ Draft with AI</a>" if not draft else "")
            + f"</form><span id='r{r['id']}'></span></div>")
    reviews_html = "<h3 style='margin-top:22px'>Reviews</h3>" + ("".join(rblocks) or
                   "<p class='muted'>No reviews yet.</p>")

    m30 = analytics.listing_metrics(vertical, rec_id, 30)
    m7 = analytics.listing_metrics(vertical, rec_id, 7)
    trend = analytics.listing_trend(vertical, rec_id, 30)
    spark = sparkline(analytics.listing_daily_views(vertical, rec_id, 30), width=260, height=44)

    def _stat(label: str, val30: int, val7: int) -> str:
        return ("<div style='display:inline-block;min-width:110px;margin:4px 10px 4px 0;padding:10px 14px;"
                "border:1px solid var(--line);border-radius:12px;text-align:center'>"
                f"<b style='font-size:22px;display:block;line-height:1.1'>{val30}</b>"
                f"<span class='muted' style='font-size:12px'>{label}<br>{val7} last 7d</span></div>")
    # Headline: views with a period-over-period trend, and a click-through rate (taps ÷ views).
    headline = (
        "<div style='display:flex;flex-wrap:wrap;gap:20px;align-items:center;margin:8px 0 6px'>"
        "<div><b style='font-size:30px'>" + str(trend["views"]) + "</b> "
        f"<span class='muted'>views (30d)</span> {trend_badge(trend['delta_pct'])} "
        f"<span class='muted' style='font-size:12px'>vs prior 30d ({trend['prev_views']})</span></div>"
        + (f"<div><b style='font-size:30px'>{trend['ctr']}%</b> "
           "<span class='muted'>click-through</span><br>"
           f"<span class='muted' style='font-size:12px'>{trend['taps']} calls/website/directions taps</span></div>")
        + (f"<div style='margin-left:auto'>{spark}<div class='muted' style='font-size:11px;"
           "text-align:center'>daily views</div></div>" if spark else "")
        + "</div>")
    metrics = (
        "<h3>Performance <span class='muted' style='font-size:13px;font-weight:400'>· last 30 days</span></h3>"
        + headline
        + "<div style='margin:8px 0 4px'>"
        + _stat("shown", analytics.reach_for(vertical, rec_id, 30), analytics.reach_for(vertical, rec_id, 7))
        + _stat("page views", m30["view"], m7["view"])
        + _stat("calls", m30["call"], m7["call"])
        + _stat("website taps", m30["website"], m7["website"])
        + _stat("directions", m30["directions"], m7["directions"])
        + "</div><p class='muted' style='font-size:12px'>“Shown” = surfaced by search/AI. Views &amp; taps "
        "are real visits to your public page. Click-through = how many viewers then called, tapped your "
        "website, or got directions.</p>")

    chart = _activity_chart(analytics.listing_daily(vertical, rec_id, ("view",), 30),
                            analytics.listing_daily(vertical, rec_id, ("call", "website", "directions"), 30))
    body = (f"<h2>{esc(rec['name'])}</h2>"
            f"<p class='muted'><a href='/portal/edit/{vertical}/{rec_id}'>Edit details</a> · "
            f"<a href='/listing/{vertical}/{rec_id}' target='_blank'>View public page</a> · "
            f"<a href='/account/business/{vertical}/{rec_id}/complete'>Complete profile</a> · "
            "<a href='/account/business'>‹ My businesses</a></p>"
            + metrics + chart + _posters_perf(vertical, rec_id, email) + messages_html + photos_html + offers + reviews_html)
    return _page(f"Manage {rec['name']}", body)


async def offer_create(request: Request) -> HTMLResponse:
    vertical, rec_id = request.path_params["vertical"], int(request.path_params["id"])
    rec, resp = _require_owner(request, vertical, rec_id)
    if resp:
        return resp
    form = await request.form()
    owner_content.create_post(vertical, rec_id, portal_email(request), kind="announcement",
                              title=(form.get("title") or ""), body=(form.get("body") or ""),
                              expires_at=(form.get("expires_at") or None))
    return RedirectResponse(f"/portal/listing/{vertical}/{rec_id}", status_code=303)


async def offer_delete(request: Request) -> HTMLResponse:
    vertical, rec_id = request.path_params["vertical"], int(request.path_params["id"])
    rec, resp = _require_owner(request, vertical, rec_id)
    if resp:
        return resp
    owner_content.remove_post(int(request.path_params["post_id"]), portal_email(request))
    return RedirectResponse(f"/portal/listing/{vertical}/{rec_id}", status_code=303)


# ----------------------------------------------------------------------------- listing photos
_PHOTO_ERR = {
    "unsupported_type": "Please upload a JPG, PNG or WebP image.",
    "not_an_image": "That file isn't an image we can read.",
    "file_too_large": "That file is too large.",
    "image_too_large": "That image is too big — please upload a smaller one.",
    "image_too_small": "That image is too small to show well (at least 200×200).",
    "duplicate": "You've already uploaded that photo.",
    "too_many": f"You can have up to {photos_mod.MAX_PER_LISTING} photos per listing.",
    "empty": "No file was attached.",
    "unavailable": "Photo uploads aren't available right now.",
}


async def photo_upload(request: Request) -> HTMLResponse:
    """Owner uploads a photo of their own listing. It is stored pending admin review."""
    vertical, rec_id = request.path_params["vertical"], int(request.path_params["id"])
    rec, resp = _require_owner(request, vertical, rec_id)
    if resp:
        return resp
    form = await request.form()
    upload = form.get("photo")
    back = f"/portal/listing/{vertical}/{rec_id}"
    if upload is None or not getattr(upload, "filename", None):
        return RedirectResponse(back + "?photo=empty", status_code=303)
    data = await upload.read()
    res = photos_mod.ingest(vertical, rec_id, portal_email(request), data,
                            upload.content_type or "", caption=(form.get("caption") or ""))
    # A trusted owner's photo is live immediately; say so rather than claiming it is "queued".
    flag = ("live" if res.get("auto_published") else "ok") if res.get("ok") \
        else (res.get("error") or "failed")
    return RedirectResponse(f"{back}?photo={flag}", status_code=303)


async def photo_delete(request: Request) -> HTMLResponse:
    vertical, rec_id = request.path_params["vertical"], int(request.path_params["id"])
    _rec, resp = _require_owner(request, vertical, rec_id)
    if resp:
        return resp
    photos_mod.remove(int(request.path_params["photo_id"]), portal_email(request))
    return RedirectResponse(f"/portal/listing/{vertical}/{rec_id}", status_code=303)



async def review_reply(request: Request) -> HTMLResponse:
    vertical, rec_id = request.path_params["vertical"], int(request.path_params["id"])
    rec, resp = _require_owner(request, vertical, rec_id)
    if resp:
        return resp
    form = await request.form()
    try:
        owner_content.reply_to_review(int(form.get("review_id") or 0), vertical, rec_id,
                                      (form.get("text") or ""))
    except (ValueError, TypeError):
        pass
    return RedirectResponse(f"/portal/listing/{vertical}/{rec_id}", status_code=303)


async def edit_post(request: Request) -> HTMLResponse:
    vertical, rec_id = request.path_params["vertical"], int(request.path_params["id"])
    rec, resp = _require_owner(request, vertical, rec_id)
    if resp:
        return resp
    cfg = verticals.VERTICALS[vertical]
    form = await request.form()
    edits = {f: (form.get(f) or "").strip() or None for f in cfg["edit_fields"] if f in form}
    if cfg["has_hours"] and "hours" in form:
        hv = (form.get("hours") or "").strip()
        edits["hours_json"] = {"raw": hv} if hv else None
    if cfg["has_dietary"] and "dietary_csv" in form:
        edits["dietary_tags"] = sorted(t.strip() for t in (form.get("dietary_csv") or "").split(",") if t.strip())
    if "languages_csv" in form:
        from .. import tags as tagsmod
        edits["languages"] = tagsmod.parse_languages(form.get("languages_csv"))
    result = verticals.apply_edits(vertical, rec_id, edits)
    n = result.get("updated", 0)
    return _page("Saved", f"<h2 class='ok'>&#10003; Saved {n} change(s)</h2>"
                 f"<p><a href='/portal/edit/{vertical}/{rec_id}'>Keep editing</a> · "
                 f"<a href='/account/business'>My businesses</a></p>")


# ------------------------------------------------------------------ guided "add a business" onboarding

async def submission_delete(request: Request) -> RedirectResponse:
    email = portal_email(request)
    if email:
        try:
            submissions.delete_for_owner(int(request.path_params["id"]), email)
        except (ValueError, TypeError):
            pass
    return RedirectResponse("/account/business", status_code=303)


# ----------------------------------------------------------------- flyer upload
_FLYER_VERTICAL_OPTS = [(k, v["label"]) for k, v in verticals.VERTICALS.items() if k != "events"] \
    + [("events", "Events")]


def flyer_get(request: Request) -> HTMLResponse:
    """Retired: posters go through /post now (read -> live in a minute, 7-day lifetime, its own page).
    Anyone with an older flyer still awaiting their review gets a link to finish it; everyone else is
    sent to /post."""
    email = portal_email(request)
    pending = [u for u in flyer.list_for_uploader(email) if u["status"] == "extracted"] if email else []
    if not pending:
        return RedirectResponse("/post", status_code=301)
    rows = "".join(f"<div class='lc'><b>{esc((u.get('vertical_guess') or 'flyer').title())}</b> "
                   f"<span class='muted'>· {esc(str(u['created_at'])[:16])}</span> · "
                   f"<a href='/portal/flyer/{u['id']}/review'>finish reviewing</a></div>" for u in pending)
    return _page("Your earlier flyers",
                 "<h2>Your earlier flyers</h2><p class='muted'>These were uploaded with our old flyer tool and "
                 "still need your check. New posters go through <a href='/post'>Post a poster</a> — "
                 "they're read and live in about a minute.</p>" + rows +
                 "<p><a class='btn btn-primary' href='/post'>Post a poster</a></p>")


async def flyer_post(request: Request) -> HTMLResponse:
    """Retired upload endpoint -> the poster page."""
    return RedirectResponse("/post", status_code=303)


def _flyer_field(label: str, name: str, value: str, ph: str = "", input_type: str = "text") -> str:
    return (f"<label>{esc(label)}</label>"
            f"<input type='{input_type}' name='{name}' value='{esc(value)}' placeholder='{esc(ph)}'>")


def flyer_review_get(request: Request) -> HTMLResponse:
    email = portal_email(request)
    if not email:
        return RedirectResponse("/login?next=/account/business", status_code=303)
    upload = flyer.get_upload(int(request.path_params["id"]), email)
    if upload is None:
        return _page("Not found", "<h2>Flyer not found</h2>", status=404)
    ex = upload.get("extracted") or {}
    opts = "".join(
        f"<option value='{k}'{' selected' if k == upload.get('vertical_guess') else ''}>{esc(lbl)}</option>"
        for k, lbl in _FLYER_VERTICAL_OPTS)
    img = (f"<img src='/uploads/{esc(upload['image_path'])}' alt='' style='width:100%;max-height:280px;"
          f"object-fit:cover;border-radius:12px;margin:6px 0'>")
    note = ("<p class='muted'>We couldn't automatically read this image — please fill in the details "
            "below.</p>" if upload.get("error") else
            "<p class='muted'>Here's what we read from your flyer — check it, fix anything, then submit.</p>")
    body = (f"<h2>Review your flyer</h2>{note}{img}"
            f"<form method='post' action='/portal/flyer/{upload['id']}/confirm'>"
            f"<label>Category</label><select name='vertical'>{opts}</select>"
            + _flyer_field("Name / event title", "name", ex.get("name") or "")
            + _flyer_field("Description", "description", ex.get("description") or "")
            + "<fieldset style='border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin:14px 0'>"
            "<legend style='font-size:13px;color:var(--muted)'>Events only</legend>"
            + _flyer_field("Start date", "start_date", ex.get("start_date") or "", input_type="date")
            + _flyer_field("Start time", "start_time", ex.get("start_time") or "", input_type="time")
            + _flyer_field("End date", "end_date", ex.get("end_date") or "", input_type="date")
            + _flyer_field("Venue", "venue_name", ex.get("venue_name") or "")
            + _flyer_field("Organizer", "organizer", ex.get("organizer") or "")
            + _flyer_field("Event category", "category", ex.get("category") or "")
            + "</fieldset>"
            + _flyer_field("Address", "address_full", ex.get("address_full") or "")
            + _flyer_field("City", "city", ex.get("city") or "")
            + f"<label>State</label>{state_select('state', ex.get('state') or '')}"
            + _flyer_field("Phone", "phone", ex.get("phone") or "")
            + _flyer_field("Website", "website", ex.get("website") or "")
            + _flyer_field("Contact email (events only)", "email", ex.get("email") or "")
            + "<button type='submit'>Submit for review</button></form>"
            "<p class='muted' style='margin-top:12px'><a href='/portal/flyer'>‹ back</a></p>")
    return _page("Review your flyer", body)


async def flyer_confirm_post(request: Request) -> HTMLResponse:
    email = portal_email(request)
    if not email:
        return RedirectResponse("/login?next=/account/business", status_code=303)
    upload_id = int(request.path_params["id"])
    upload = flyer.get_upload(upload_id, email)
    if upload is None:
        return _page("Not found", "<h2>Flyer not found</h2>", status=404)
    form = await request.form()
    vertical = (form.get("vertical") or "").strip()
    valid = {k for k, _ in _FLYER_VERTICAL_OPTS}
    if vertical not in valid:
        return _page("Review your flyer", "<h2 class='err'>Please pick a category</h2>"
                     f"<p><a href='/portal/flyer/{upload_id}/review'>‹ back</a></p>", status=400)
    name = (form.get("name") or "").strip()
    if not name:
        return _page("Review your flyer", "<h2 class='err'>Please enter a name / event title</h2>"
                     f"<p><a href='/portal/flyer/{upload_id}/review'>‹ back</a></p>", status=400)

    if vertical == "events":
        start_date = (form.get("start_date") or "").strip()
        if not start_date:
            return _page("Review your flyer", "<h2 class='err'>Please enter a start date for the event</h2>"
                         f"<p><a href='/portal/flyer/{upload_id}/review'>‹ back</a></p>", status=400)
        start_time = (form.get("start_time") or "").strip() or "00:00"
        end_date = (form.get("end_date") or "").strip()
        rec = {
            "name": name, "venue_name": (form.get("venue_name") or "").strip() or None,
            "address_full": (form.get("address_full") or "").strip() or None,
            "city": (form.get("city") or "").strip() or None,
            "state": (form.get("state") or "").strip() or None,
            "phone": (form.get("phone") or "").strip() or None,
            "email": (form.get("email") or "").strip() or None,
            "website": (form.get("website") or "").strip() or None,
            "organizer": (form.get("organizer") or "").strip() or None,
            "category": (form.get("category") or "").strip() or None,
            "start_at": f"{start_date}T{start_time}",
            "end_at": f"{end_date}T{start_time}" if end_date else None,
            "festival_specials": (form.get("description") or "").strip()[:500] or None,
        }
        res = events.submit_flyer_event(rec)
        if not res.get("ok"):
            msg = {"missing_required_fields": "Please enter a name and start date.",
                  "duplicate_event": "This event looks like a duplicate of one already listed."}.get(
                res.get("error"), "Couldn't submit this event.")
            return _page("Review your flyer", f"<h2 class='err'>{esc(msg)}</h2>"
                         f"<p><a href='/portal/flyer/{upload_id}/review'>‹ back</a></p>", status=400)
        flyer.mark_submitted(upload_id, event_id=res["id"])
    else:
        payload = {"name": name, "address_full": (form.get("address_full") or "").strip(),
                  "city": (form.get("city") or "").strip(), "state": (form.get("state") or "").strip(),
                  "phone": (form.get("phone") or "").strip(), "website": (form.get("website") or "").strip()}
        desc = (form.get("description") or "").strip()
        if desc:
            payload["description"] = desc
        res = submissions.submit(vertical, payload, contact_email=email, note="flyer upload")
        if not res.get("ok"):
            return _page("Review your flyer", "<h2 class='err'>Couldn't submit — please check the "
                         "category and name</h2>"
                         f"<p><a href='/portal/flyer/{upload_id}/review'>‹ back</a></p>", status=400)
        flyer.mark_submitted(upload_id, submission_id=res["id"])
    return RedirectResponse("/account/business?pending=1", status_code=303)


def _add_redirect(request: Request) -> RedirectResponse:
    return RedirectResponse("/add-business", status_code=301)


def logout(request: Request) -> RedirectResponse:
    request.session.pop("owner_email", None)
    return RedirectResponse("/login?next=/account/business", status_code=303)


routes = [
    Route("/portal/add", _add_redirect, methods=["GET"]),
    Route("/portal/verify", verify_email, methods=["GET"]),
    Route("/portal/forgot", forgot_get, methods=["GET"]),
    Route("/portal/forgot", forgot_post, methods=["POST"]),
    Route("/portal/reset", reset_get, methods=["GET"]),
    Route("/portal/reset", reset_post, methods=["POST"]),
    Route("/portal/auth", auth, methods=["GET"]),
    Route("/portal/submission/{id:int}/delete", submission_delete, methods=["POST"]),
    Route("/portal/flyer", flyer_get, methods=["GET"]),
    Route("/portal/flyer", flyer_post, methods=["POST"]),
    Route("/portal/flyer/{id:int}/review", flyer_review_get, methods=["GET"]),
    Route("/portal/flyer/{id:int}/confirm", flyer_confirm_post, methods=["POST"]),
    Route("/portal/edit/{vertical}/{id:int}", edit_get, methods=["GET"]),
    Route("/portal/edit/{vertical}/{id:int}", edit_post, methods=["POST"]),
    Route("/portal/listing/{vertical}/{id:int}", listing_manage, methods=["GET"]),
    Route("/portal/listing/{vertical}/{id:int}/offer", offer_create, methods=["POST"]),
    Route("/portal/listing/{vertical}/{id:int}/offer/{post_id:int}/delete", offer_delete, methods=["POST"]),
    Route("/portal/listing/{vertical}/{id:int}/reply", review_reply, methods=["POST"]),
    Route("/portal/listing/{vertical}/{id:int}/photo", photo_upload, methods=["POST"]),
    Route("/portal/listing/{vertical}/{id:int}/photo/{photo_id:int}/delete",
          photo_delete, methods=["POST"]),
]
