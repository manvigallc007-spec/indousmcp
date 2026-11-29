"""The site's stock imagery: free-licence photos stored on our own server (web/static/img/*.webp).

Fetched once by scripts/fetch_images.py (Openverse -> Flickr Creative Commons), reviewed by eye, and
credited on /about from static/img/credits.json (CC BY / BY-SA require it). Every lookup returns None
when a file is absent, so a missing image degrades to the icon fallback instead of a broken <img>.

    category_image("restaurants")   -> "/static/img/cat-restaurants.webp"
    hero_images()                   -> the homepage banner collage
    event_image(event_row)          -> by the event's name/category (garba, puja, concert, mela)
    festival_image("Diwali")        -> by festival name
    photo_or_stock(row, vertical)   -> the listing's own photo, else its category image
"""

from __future__ import annotations

import functools
import json
import pathlib
import re

from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route

DIR = pathlib.Path(__file__).resolve().parent / "static" / "img"
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}\.webp$")


def url(name: str) -> str | None:
    return f"/static/img/{name}.webp" if (DIR / f"{name}.webp").is_file() else None


def category_image(vertical: str | None) -> str | None:
    return url(f"cat-{vertical}") if vertical else None


def hero_images() -> list[str]:
    return [f"/static/img/{p.name}" for p in sorted(DIR.glob("hero-*.webp"))]


_EVENT_KEYS = (("ev-garba", ("garba", "dandiya", "navratri", "raas")),
               ("ev-puja", ("puja", "pooja", "aarti", "kirtan", "satsang", "bhajan", "temple", "chanting",
                            "sahasranam", "rudram", "ekadashi", "abhishek", "chowki", "jayanti")),
               ("ev-concert", ("concert", "music", "sitar", "carnatic", "ghazal", "live", "show", "comedy")),
               ("ev-mela", ("mela", "fair", "festival", "diwali", "holi", "celebration", "fest", "parade")))


def event_image(e: dict | None) -> str | None:
    text = f"{(e or {}).get('name') or ''} {(e or {}).get('category') or ''}".lower()
    for name, words in _EVENT_KEYS:
        if any(w in text for w in words):
            return url(name) or category_image("events")
    return category_image("events")


_FEST_KEYS = (("fest-diwali", ("diwali", "deepavali", "dhanteras", "bhai dooj", "kali")),
              ("fest-holi", ("holi",)),
              ("fest-navratri", ("navratri", "durga", "dussehra", "dasara", "vijayadashami")),
              ("fest-sankranti", ("sankranti", "pongal", "lohri", "kite")),
              ("fest-ganesh", ("ganesh", "ganapati", "vinayak")),
              ("fest-christmas", ("christmas",)),
              ("fest-republic", ("republic", "independence")))


def festival_image(name: str | None) -> str | None:
    t = (name or "").lower()
    for img, words in _FEST_KEYS:
        if any(w in t for w in words):
            return url(img)
    return url("hero-rangoli") or url("fest-diwali")


def news_image() -> str | None:
    return url("news")


def photo_or_stock(row: dict, vertical: str | None) -> tuple[str | None, bool]:
    """(image url, is_stock). The listing's own photo wins. Events fall back to a themed photo (a
    garba photo on a garba night is honest); a BUSINESS without its own photo gets None -> the caller
    shows a branded monogram tile, never a stock photo that could pass for the business itself."""
    if row.get("photo_url"):
        return row["photo_url"], False
    if vertical == "events":
        return event_image(row), True
    return None, False


_SKIP_WORDS = {"the", "and", "of", "&", "-", "llc", "inc", "co", "pvt", "ltd", "a", "an"}


def initials(name: str | None) -> str:
    """'Patel Sarees & Jewels' -> 'PS'; 'Mejwaani' -> 'ME'."""
    words = [w for w in "".join(ch if ch.isalnum() or ch == " " else " " for ch in (name or "")).split()
             if w.lower() not in _SKIP_WORDS]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


def monogram(name: str | None, vertical: str | None, *, size: str = "md") -> str:
    """A clean, branded placeholder for a business with no photo: its initials on a soft tint of the
    category colour, with the category icon in the corner. Consistent and never misleading."""
    from .icons import cat_icon
    import html as _h
    v = vertical or "services"
    return (f"<span class='mono mono-{size}' style='--c:var(--cat-{_h.escape(v)})' aria-hidden='true'>"
            f"<b>{_h.escape(initials(name))}</b><i>{cat_icon(v, 16 if size == 'sm' else 20)}</i></span>")


MONO_CSS = """
 .mono{position:relative;display:grid;place-items:center;width:100%;height:100%;
   background:linear-gradient(135deg,color-mix(in srgb,var(--c) 7%,var(--panel)),color-mix(in srgb,var(--c) 17%,var(--panel)));
   color:var(--c);font-weight:800;letter-spacing:.02em}
 .mono b{font-size:clamp(20px,3.4vw,30px);line-height:1}
 .mono-lg b{font-size:clamp(34px,6vw,56px)}
 .mono i{position:absolute;right:8px;bottom:6px;opacity:.75;font-style:normal}
 .mono-sm b{font-size:16px} .mono-sm i{display:none}
"""


def media_html(src: str | None, name: str | None, vertical: str | None, *, size: str = "md") -> str:
    """Photo or logo shown WHOLE (contain) over a soft blurred copy of itself, so a square logo, a wide
    storefront and a tall flyer all look intentional -- or the monogram when there's no image."""
    import html as _h
    if not src:
        return monogram(name, vertical, size=size)
    s = _h.escape(src, quote=True)
    return (f"<span class='ph' style=\"--img:url('{s}')\"><img src='{s}' alt='' loading='lazy' "
            f"onerror=\"this.closest('.ph').outerHTML=this.closest('.ph').dataset.mono||''\" ></span>"
            ).replace("<span class='ph'", f"<span class='ph' data-mono=\"{_h.escape(monogram(name, vertical, size=size), quote=True)}\"", 1)


PH_CSS = """
 .ph{position:relative;display:block;width:100%;height:100%;overflow:hidden;background:var(--panel-2)}
 .ph::before{content:'';position:absolute;inset:-12px;background:var(--img,none) center/cover;filter:blur(14px) saturate(1.1);opacity:.55}
 .ph img{position:relative;width:100%;height:100%;object-fit:contain;display:block}
"""


@functools.lru_cache(maxsize=1)
def credits() -> list[dict]:
    try:
        return json.loads((DIR / "credits.json").read_text(encoding="utf-8"))
    except Exception:
        return []


def static_img(request: Request) -> Response:
    """Serve one stock image. Only a bare '<name>.webp' from our own folder is ever resolved."""
    name = request.path_params.get("name") or ""
    if not _NAME.match(name):
        return Response(status_code=404)
    f = DIR / name
    if not f.is_file():
        return Response(status_code=404)
    return FileResponse(f, media_type="image/webp", headers={"Cache-Control": "public, max-age=604800"})


routes = [Route("/static/img/{name}", static_img, methods=["GET"])]
