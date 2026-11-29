"""H-1B sponsors from the USCIS H-1B Employer Data Hub (free, public-domain yearly CSVs).

Each row is one employer x city for a fiscal year: initial / continuing approvals and denials. We sum
per employer, keep the top sponsors in `h1b_sponsors` (approvals, new approvals, denials, a
per-year trend, and their main locations) and write a short summary into Dost's knowledge base.

Why this source: the DOL LCA file (wages, job titles) sits behind bot protection that refuses
automated downloads, while USCIS serves these CSVs to any client -- so this loads with no manual step.
Note: USCIS locations are the employer's petition address (often HQ), not every worksite.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from collections import Counter, defaultdict
from typing import Any

import httpx

from . import db
from .config import settings

_log = logging.getLogger(__name__)
URL = "https://www.uscis.gov/sites/default/files/document/data/h1b_datahubexport-{year}.csv"
DEFAULT_YEARS = (2019, 2020, 2021, 2022, 2023)
# We identify ourselves honestly. USCIS's bot protection may refuse automated clients; then an admin
# downloads the CSVs in a browser and loads them with Admin -> Employers -> Upload (or `cli h1b-uscis
# --dir`). We never disguise the client to get around a site's bot checks.
_UA = "NamasteAmerica/1.0 (+https://namasteamerica.us)"


def norm_employer(name: str | None) -> str:
    s = re.sub(r"[.,]", " ", (name or "").upper())
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\b(DBA|D/B/A)\b.*$", "", s).strip()
    return s


def _int(v: Any) -> int:
    try:
        return int(str(v).replace(",", "").strip() or 0)
    except ValueError:
        return 0


def _col(row: dict, *names: str) -> Any:
    for n in names:
        if n in row:
            return row[n]
    return None


def parse(text: str, year: int) -> dict[str, dict]:
    """{EMPLOYER: {"approvals", "new", "denials", "states": Counter, "cities": Counter}} for one year."""
    out: dict[str, dict] = defaultdict(lambda: {"approvals": 0, "new": 0, "denials": 0,
                                                "states": Counter(), "cities": Counter()})
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    for raw in reader:
        row = {k.strip().lower(): v for k, v in raw.items() if k}
        emp = norm_employer(_col(row, "employer", "employer (petitioner) name"))
        if not emp:
            continue
        ia = _int(_col(row, "initial approval", "initial approvals"))
        ca = _int(_col(row, "continuing approval", "continuing approvals"))
        den = _int(_col(row, "initial denial", "initial denials")) + _int(_col(row, "continuing denial", "continuing denials"))
        d = out[emp]
        d["approvals"] += ia + ca
        d["new"] += ia
        d["denials"] += den
        st = (_col(row, "state", "petitioner state") or "").strip().upper()[:2]
        city = (_col(row, "city", "petitioner city") or "").strip().title()
        if st and (ia + ca):
            d["states"][st] += ia + ca
            if city:
                d["cities"][f"{city}, {st}"] += ia + ca
    return out


def _download(year: int) -> str | None:
    try:
        r = httpx.get(URL.format(year=year), headers={"User-Agent": _UA}, timeout=90.0, follow_redirects=True)
        if r.status_code == 200 and "Employer" in r.text[:400]:
            return r.text
        _log.warning("USCIS H-1B %s: HTTP %s", year, r.status_code)
    except httpx.HTTPError as exc:
        _log.warning("USCIS H-1B %s failed: %s", year, type(exc).__name__)
    return None


def year_of(text: str) -> int | None:
    """Fiscal year from the first data row's 'Fiscal Year' column."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    for raw in reader:
        row = {k.strip().lower(): v for k, v in raw.items() if k}
        try:
            return int(str(row.get("fiscal year") or "").strip())
        except ValueError:
            return None
    return None


def import_texts(texts: list[str]) -> dict[str, Any]:
    """Load CSV texts someone downloaded by hand (any years; the year is read from the file)."""
    by_year: dict[int, str] = {}
    for t in texts:
        y = year_of(t)
        if y:
            by_year[y] = t
    if not by_year:
        return {"ok": False, "error": "those don't look like USCIS H-1B Employer Data Hub CSV files"}
    return import_years(sorted(by_year), texts=by_year)


def import_dir(path: str) -> dict[str, Any]:
    from pathlib import Path
    files = sorted(Path(path).glob("*.csv"))
    return import_texts([f.read_text(encoding="utf-8-sig", errors="replace") for f in files])


def import_years(years: tuple[int, ...] | list[int] = DEFAULT_YEARS, top_n: int = 6000,
                 texts: dict[int, str] | None = None) -> dict[str, Any]:
    """Download (or take `texts`), aggregate and upsert. Latest loaded year ranks the sponsors."""
    per_year: dict[int, dict[str, dict]] = {}
    for y in sorted(years):
        t = (texts or {}).get(y) if texts else _download(y)
        if t:
            per_year[y] = parse(t, y)
    if not per_year:
        return {"ok": False, "error": "no USCIS files could be downloaded"}
    latest = max(per_year)
    cur = per_year[latest]
    ranked = sorted(cur.items(), key=lambda kv: kv[1]["approvals"], reverse=True)[:top_n]
    n = 0
    for emp, d in ranked:
        if d["approvals"] <= 0:
            continue
        trend = {str(y): per_year[y][emp]["approvals"] for y in sorted(per_year) if emp in per_year[y]}
        states = [s for s, _ in d["states"].most_common(5)]
        cities = [c for c, _ in d["cities"].most_common(5)]
        db.execute(
            "INSERT INTO h1b_sponsors (employer, display_name, certified, approvals, new_approvals, denials, "
            "approvals_by_year, uscis_year, top_states, top_cities, updated_at) "
            "VALUES (%s,%s,0,%s,%s,%s,%s,%s,%s,%s,now()) "
            "ON CONFLICT (employer) DO UPDATE SET approvals = EXCLUDED.approvals, display_name = EXCLUDED.display_name, "
            "new_approvals = EXCLUDED.new_approvals, denials = EXCLUDED.denials, "
            "approvals_by_year = EXCLUDED.approvals_by_year, uscis_year = EXCLUDED.uscis_year, "
            # keep the richer DOL worksite locations when an LCA import already filled them
            "top_states = CASE WHEN cardinality(coalesce(h1b_sponsors.top_states, '{}')) > 0 "
            "  THEN h1b_sponsors.top_states ELSE EXCLUDED.top_states END, "
            "top_cities = CASE WHEN cardinality(coalesce(h1b_sponsors.top_cities, '{}')) > 0 "
            "  THEN h1b_sponsors.top_cities ELSE EXCLUDED.top_cities END, updated_at = now()",
            (emp, _display(emp), d["approvals"], d["new"], d["denials"],
             json.dumps(trend), str(latest), states, cities))
        n += 1
    kb = _to_knowledge(cur, latest)
    return {"ok": True, "years": sorted(per_year), "latest": latest, "employers_in_file": len(cur),
            "sponsors_saved": n, "kb_docs": kb}


_KEEP_UPPER = {"LLC", "LLP", "INC", "USA", "US", "IT", "IBM", "HCL", "TCS", "LTI", "NTT", "EY", "PWC", "KPMG",
               "AT&T", "SAP", "AWS", "UST", "CGI", "II", "III"}


def _display(emp: str) -> str:
    return " ".join(w if w in _KEEP_UPPER else w.capitalize() for w in emp.split())


def _to_knowledge(cur: dict[str, dict], year: int) -> int:
    from . import knowledge
    top = sorted(cur.items(), key=lambda kv: kv[1]["approvals"], reverse=True)[:25]
    if not top:
        return 0
    lines = "; ".join(f"{_display(e)} ({d['approvals']:,} approved, {d['new']:,} new)" for e, d in top)
    states = Counter()
    for d in cur.values():
        states.update(d["states"])
    st = ", ".join(f"{s} ({n:,})" for s, n in states.most_common(10))
    res = knowledge.upsert_document(
        source_type="uscis_h1b", source_ref="h1b:uscis-employers", vertical=None,
        title=f"Top H-1B employers by approved petitions (FY{year}, USCIS)",
        content=(f"Employers with the most approved H-1B petitions in fiscal year {year}, from the USCIS "
                 f"H-1B Employer Data Hub (public data; 'new' = initial approvals for new employment): {lines}. "
                 f"States with the most approvals (by employer petition address): {st}. "
                 f"Search all sponsors on {settings.public_web_url.rstrip('/')}/employers."))
    return 1 if res.get("ok") else 0
