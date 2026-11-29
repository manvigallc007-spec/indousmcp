"""Assembles the Starlette web app: public + admin + portal routes, signed sessions."""

from __future__ import annotations

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware

from ..channels import whatsapp
from ..config import settings
from . import (account, addbiz, admin, admin_content, api, business_wizard, chat, community_web, errors, home, images,
               landing, me, pages, portal, posts, i18n, mapview, public, qa_web, reviews, shell, theme, today_web)
from .pageviews import PageviewMiddleware
from .security import SecurityHeadersMiddleware

routes = [*home.routes, *images.routes, *business_wizard.routes, *account.routes, *posts.routes, *whatsapp.routes, *addbiz.routes, *public.routes, *chat.routes, *landing.routes, *admin.routes, *admin_content.routes,
          *portal.routes, *me.routes, *today_web.routes, *qa_web.routes, *api.routes, *pages.routes,
          *reviews.routes, *community_web.routes, *theme.routes, *mapview.routes, *i18n.routes,
          *shell.routes, *errors.routes]

middleware = [
    Middleware(SecurityHeadersMiddleware),
    # Resolves the UI language once per request; every nav and shell reads it.
    Middleware(i18n.LanguageMiddleware),
    Middleware(PageviewMiddleware),
    # SameSite=lax blocks the session cookie on cross-site POSTs (CSRF mitigation for authed
    # admin/portal actions); set SESSION_HTTPS_ONLY=true once served over HTTPS.
    Middleware(SessionMiddleware, secret_key=settings.secret_key,
               https_only=settings.session_https_only, same_site="lax"),
    # Who is looking + their city, for the header. Inside the session middleware so it can read it.
    Middleware(shell.ViewerMiddleware),
]

app = Starlette(routes=routes, middleware=middleware,
                exception_handlers={404: errors.not_found, 500: errors.server_error})


def main() -> None:
    import uvicorn

    uvicorn.run(app, host=settings.web_host, port=settings.web_port)
