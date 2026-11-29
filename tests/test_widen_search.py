"""'immigration lawyer in Plainsboro NJ' with none in Plainsboro -> nearest in NJ, clearly labelled."""
from indo_usa_mcp import assistant, verticals


def test_empty_town_widens_to_nearest_in_state(monkeypatch):
    calls = []

    def fake_search(query, city=None, state=None, limit=8, lat=None, lng=None):
        calls.append((city, state, lat))
        if city:
            return {"results": [], "count": 0}
        return {"results": [{"name": "ZZ Law", "city": "Edison", "state": "NJ", "distance_miles": 9.4}], "count": 1}

    monkeypatch.setattr(assistant, "_guess_vertical", lambda q: None)
    monkeypatch.setattr(verticals, "search_all", fake_search)
    monkeypatch.setattr(assistant, "_city_point", lambda c, s: (40.33, -74.59))
    # the LLM's tool call passes the city explicitly (that path never widened before)
    res = assistant._run_search({"query": "immigration lawyer", "city": "Plainsboro", "state": "NJ"})
    assert res["results"][0]["name"] == "ZZ Law" and res["widened_from"] == "Plainsboro"
    assert calls[1] == (None, "NJ", 40.33)                    # ranked by distance from Plainsboro
    assert "No exact match in Plainsboro" in res["note"] and "in NJ" in res["note"]
    txt = assistant._results_for_llm(res)
    assert txt.startswith("NOTE: No exact match in Plainsboro") and "9 mi away" in txt


def test_exact_town_match_is_untouched(monkeypatch):
    monkeypatch.setattr(assistant, "_guess_vertical", lambda q: None)
    monkeypatch.setattr(verticals, "search_all", lambda q, city=None, state=None, limit=8, lat=None, lng=None:
                        {"results": [{"name": "ZZ CPA", "city": city, "state": state}], "count": 1})
    res = assistant._run_search({"query": "cpa", "city": "Frisco", "state": "TX"})
    assert "note" not in res and res["results"][0]["city"] == "Frisco"
