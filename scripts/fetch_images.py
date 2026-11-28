"""Fetch free-licence stock photos from Wikimedia Commons for the site's imagery.

Two steps, because every image is looked at by a human before it ships:

    python scripts/fetch_images.py candidates OUT_DIR      # N candidates per subject + contact sheets
    python scripts/fetch_images.py finalize OUT_DIR picks.json

`picks.json` maps subject -> candidate index. finalize re-encodes the chosen images to WebP under
src/indo_usa_mcp/web/static/img/ (1600px for heroes, 800px for everything else) and writes
credits.json (title, author, licence, source page) for the /about credits section.

Only CC0 / public domain / CC BY / CC BY-SA files are accepted (all allow commercial reuse; BY and
BY-SA need the credit we publish on /about). No API key needed.
"""

from __future__ import annotations

import io
import json
import pathlib
import re
import sys

import httpx
from PIL import Image

COMMONS = "https://commons.wikimedia.org/w/api.php"
UA = {"User-Agent": "NamasteAmericaImageFetch/1.0 (https://namasteamerica.us; one-off download of CC images)"}
ROOT = pathlib.Path(__file__).resolve().parents[1]
DEST = ROOT / "src" / "indo_usa_mcp" / "web" / "static" / "img"

# subject -> (search query, kind). kind decides the output size.
SUBJECTS: dict[str, tuple[str, str]] = {
    # heroes (food & festival collage)
    "hero-thali": ("Indian thali meal", "hero"),
    "hero-diwali": ("Diwali diya lamps", "hero"),
    "hero-holi": ("Holi festival colours", "hero"),
    "hero-rangoli": ("rangoli diwali", "hero"),
    "hero-biryani": ("Hyderabadi biryani", "hero"),
    # categories
    "cat-restaurants": ("Indian restaurant food curry naan", "tile"),
    "cat-groceries": ("Indian spices market", "tile"),
    "cat-sweets": ("Indian sweets mithai", "tile"),
    "cat-temples": ("Hindu temple United States", "tile"),
    "cat-studios": ("Bharatanatyam dancer", "tile"),
    "cat-salons": ("mehndi henna hands", "tile"),
    "cat-apparel": ("silk saree", "tile"),
    "cat-events": ("Navratri garba dance", "tile"),
    "cat-professionals": ("doctor stethoscope", "tile"),
    "cat-services": ("Indian passport", "tile"),
    "cat-community": ("Indian community festival celebration USA", "tile"),
    "cat-legal": ("gavel law", "tile"),
    "cat-education": ("children classroom learning", "tile"),
    "cat-realestate": ("suburban house United States", "tile"),
    "cat-finance": ("calculator tax documents", "tile"),
    "cat-movies": ("cinema theatre seats", "tile"),
    "cat-employers": ("office technology workers", "tile"),
    "cat-deals": ("Indian street food chaat", "tile"),
    # events / news / festivals
    "ev-garba": ("garba dandiya", "tile"),
    "ev-puja": ("puja aarti temple", "tile"),
    "ev-concert": ("sitar musician concert", "tile"),
    "ev-mela": ("Indian festival fair mela", "tile"),
    "news": ("newspapers stack", "tile"),
    "fest-diwali": ("Diwali lights", "tile"),
    "fest-holi": ("Holi powder", "tile"),
    "fest-navratri": ("Durga Puja pandal", "tile"),
    "fest-sankranti": ("Makar Sankranti kites", "tile"),
    "fest-ganesh": ("Ganesh Chaturthi idol", "tile"),
    "fest-christmas": ("Christmas tree lights", "tile"),
    "fest-republic": ("flag of India", "tile"),
}
SIZES = {"hero": 1400, "tile": 800}


def _strip(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html or "")).strip()


_OK = re.compile(r"^(cc0|cc[- ]zero|public domain|pd|cc by(-sa)?( \d\.\d)?)$", re.I)


def search(query: str, n: int = 6) -> list[dict]:
    """Wikimedia Commons file search. Only CC0 / public domain / CC BY / CC BY-SA (never NC or ND),
    landscape, at least 1000px wide."""
    import time
    r = httpx.get(COMMONS, params={
        "action": "query", "format": "json", "generator": "search", "gsrsearch": f"{query} filetype:bitmap",
        "gsrnamespace": 6, "gsrlimit": 40, "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1600}, headers=UA, timeout=30)
    time.sleep(1)                                     # be polite
    pages = (r.json().get("query") or {}).get("pages") or {}
    out = []
    for pg in sorted(pages.values(), key=lambda x: x.get("index", 0)):
        ii = (pg.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata") or {}
        lic = _strip((meta.get("LicenseShortName") or {}).get("value", ""))
        w, h = ii.get("width") or 0, ii.get("height") or 0
        if ii.get("mime") not in ("image/jpeg", "image/png") or not _OK.match(lic):
            continue
        if w < 1000 or not h or w / h < 1.2:
            continue
        out.append({"title": pg["title"].removeprefix("File:").rsplit(".", 1)[0], "thumb": ii.get("thumburl") or ii["url"],
                    "page": ii.get("descriptionurl"), "licence": lic,
                    "licence_url": _strip((meta.get("LicenseUrl") or {}).get("value", "")),
                    "author": _strip((meta.get("Artist") or {}).get("value", ""))[:120] or "Unknown"})
        if len(out) >= n:
            break
    return out


def candidates(out_dir: pathlib.Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    allc = {}
    for subject, (q, _kind) in SUBJECTS.items():
        try:
            cands = search(q)
        except Exception as e:
            print(subject, "search failed", e)
            continue
        thumbs = []
        for i, c in enumerate(cands):
            try:
                img = Image.open(io.BytesIO(httpx.get(c["thumb"], headers=UA, timeout=60).content)).convert("RGB")
            except Exception:
                continue
            c["file"] = f"{subject}-{i}.jpg"
            img.save(out_dir / c["file"], quality=85)
            import time; time.sleep(0.5)
            thumbs.append((i, img))
        allc[subject] = cands
        if thumbs:                                     # one contact sheet per subject, numbered
            sheet = Image.new("RGB", (3 * 400, ((len(thumbs) + 2) // 3) * 260), "white")
            from PIL import ImageDraw
            d = ImageDraw.Draw(sheet)
            for k, (i, im) in enumerate(thumbs):
                t = im.copy()
                t.thumbnail((400, 240))
                x, y = (k % 3) * 400, (k // 3) * 260
                sheet.paste(t, (x, y))
                d.rectangle([x, y, x + 34, y + 28], fill="black")
                d.text((x + 10, y + 6), str(i), fill="white")
            sheet.save(out_dir / f"sheet-{subject}.jpg", quality=80)
        print(f"{subject:18s} {len(cands)} candidates")
    (out_dir / "candidates.json").write_text(json.dumps(allc, indent=1, ensure_ascii=False), encoding="utf-8")


def finalize(out_dir: pathlib.Path, picks_file: pathlib.Path) -> None:
    allc = json.loads((out_dir / "candidates.json").read_text(encoding="utf-8"))
    picks = json.loads(picks_file.read_text(encoding="utf-8"))
    DEST.mkdir(parents=True, exist_ok=True)
    credits = []
    for subject, idx in picks.items():
        c = next((x for x in allc.get(subject, []) if x.get("file") == f"{subject}-{idx}.jpg"), None)
        if not c:
            print("missing", subject, idx)
            continue
        img = Image.open(out_dir / c["file"]).convert("RGB")
        w = SIZES[SUBJECTS[subject][1]]
        if img.width > w:
            img = img.resize((w, round(img.height * w / img.width)), Image.LANCZOS)
        if SUBJECTS[subject][1] == "tile":             # crop tiles to 16:10 so every card lines up
            tw, th = img.width, round(img.width * 10 / 16)
            if img.height > th:
                top = (img.height - th) // 2
                img = img.crop((0, top, tw, top + th))
        img.save(DEST / f"{subject}.webp", "WEBP", quality=78, method=6)
        credits.append({"file": f"{subject}.webp", "subject": subject, "title": c["title"], "author": c["author"],
                        "licence": c["licence"], "licence_url": c["licence_url"], "source": c["page"]})
        print(f"{subject:18s} -> {subject}.webp ({(DEST / f'{subject}.webp').stat().st_size // 1024} KB)")
    (DEST / "credits.json").write_text(json.dumps(credits, indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "candidates":
        candidates(pathlib.Path(sys.argv[2]))
    elif len(sys.argv) >= 4 and sys.argv[1] == "finalize":
        finalize(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]))
    else:
        print(__doc__)
