"""USCIS H-1B Employer Data Hub import (from CSV text; never downloads in tests)."""
from indo_usa_mcp import db, h1b, uscis_h1b

HEAD = '"Fiscal Year",Employer,"Initial Approval","Initial Denial","Continuing Approval","Continuing Denial",NAICS,"Tax ID",State,City,ZIP\n'


def _csv(year, rows):
    return HEAD + "".join(f'{year},"{e}",{ia},{idn},{ca},{cd},54,0000,{st},{city},00000\n'
                          for e, ia, idn, ca, cd, st, city in rows)


def test_uscis_import_aggregates_and_ranks():
    names = ("ZZTEST INFOTECH LLC", "ZZTEST SMALL SHOP INC")
    db.execute("DELETE FROM h1b_sponsors WHERE employer = ANY(%s)", (list(names),))
    try:
        t22 = _csv(2022, [("ZZTEST Infotech, LLC", 900, 5, 100, 1, "NJ", "EDISON")])
        t23 = _csv(2023, [("ZZTEST Infotech, LLC", 700, 3, 300, 0, "NJ", "EDISON"),
                          ("ZZTEST INFOTECH LLC", 50, 0, 50, 0, "TX", "IRVING"),
                          ("ZZTEST Small Shop Inc", 1, 0, 0, 0, "CA", "FREMONT")])
        res = uscis_h1b.import_texts([t23, t22])
        assert res["ok"] and res["years"] == [2022, 2023] and res["latest"] == 2023
        r = db.query_one("SELECT * FROM h1b_sponsors WHERE employer = 'ZZTEST INFOTECH LLC'")
        assert r["approvals"] == 1100 and r["new_approvals"] == 750 and r["denials"] == 3
        assert r["approvals_by_year"] == {"2022": 1000, "2023": 1100} and r["top_states"][0] == "NJ"
        assert r["display_name"] == "Zztest Infotech LLC"
        hit = h1b.search_sponsors(q="zztest infotech")[0]
        assert "1,100 H-1B petitions approved (750 new) in FY2023" in h1b.summary(hit)
        assert h1b.trend(hit) == "2022: 1,000 → 2023: 1,100"
        assert uscis_h1b.import_texts(["not,a,uscis\nfile,1,2"])["ok"] is False
    finally:
        db.execute("DELETE FROM h1b_sponsors WHERE employer = ANY(%s)", (list(names),))
