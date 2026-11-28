"""Every file the web app serves from web/static must be covered by pyproject's package-data, or
`pip install .` (what the Docker image does) silently leaves it out and production 404s it. That is
exactly how the stock photos went missing on the first deploy of web/static/img."""

import fnmatch
import pathlib
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = ROOT / "src" / "indo_usa_mcp"


def test_every_static_file_is_packaged():
    globs = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["package-data"]["indo_usa_mcp"]
    missing = []
    for f in (PKG / "web" / "static").rglob("*"):
        if f.is_file() and f.name != ".gitkeep":
            rel = f.relative_to(PKG).as_posix()
            if not any(fnmatch.fnmatch(rel, g) and rel.count("/") == g.count("/") for g in globs):
                missing.append(rel)
    assert not missing, f"not in package-data (would 404 in Docker): {missing[:5]}"
