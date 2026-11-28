"""The shared site header menu must appear on EVERY page shell (homepage, landing content pages, the
narrow owner/auth card, the /explore marketing page, the about/legal pages, and error pages) so
navigation is consistent everywhere — and it must be mobile-visible (not display:none)."""

from starlette.testclient import TestClient

from indo_usa_mcp.web.app import app
from indo_usa_mcp.web.common import NAV_ITEMS, nav_html

_client = TestClient(app)

# Items that should be reachable from every page (excludes self-referential Home/Ask-Dost).
_MUST_LINK = [h for h, _ in NAV_ITEMS if h not in ("/", "/chat")]

# One representative URL per distinct full-document shell.
_SHELL_URLS = [
    "/",                       # chat.py _CHAT_HTML (homepage)
    "/browse",                 # landing._page
    "/articles",               # landing._page (news roundups)
    "/portal/login",           # common._page (narrow card)
    "/about",                  # pages._doc
    "/explore",                # public._LANDING_HTML
    "/zzz-definitely-not-real",  # errors._ERR_TMPL (404)
]


def _has_link(html: str, href: str) -> bool:
    return f'href="{href}"' in html or f"href='{href}'" in html


def test_every_shell_shows_full_menu():
    for url in _SHELL_URLS:
        html = _client.get(url).text
        missing = [h for h in _MUST_LINK if not _has_link(html, h)]
        assert not missing, f"{url} is missing nav links: {missing}"


def test_homepage_menu_not_hidden_on_mobile():
    """On phones the row-2 menu hides, but every destination is still in the ☰ sheet + tab bar,
    and the search box stays visible in the header."""
    html = _client.get("/").text
    assert "class='hburger'" in html and "id='na-sheet'" in html
    assert "href='/explore'" in html
    sheet = html.split("id='na-sheet'")[1]
    for href in ("/browse", "/deals", "/events", "/articles", "/questions", "/add-business"):
        assert f"href='{href}'" in sheet, href


def test_nav_html_marks_active_item():
    out = nav_html(active="/deals")
    assert "aria-current='page'" in out and "class='on'" in out
    # "Add your business" is the one filled button in the header
    assert "hbtn cta" in nav_html() and "href='/add-business'" in nav_html()
    # signed-out visitors get a Sign in link
    assert "href='/login'" in nav_html()
