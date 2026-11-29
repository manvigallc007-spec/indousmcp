"""'events in Edison NJ' with nothing in Edison widens to nearby before going nationwide."""
from indo_usa_mcp import assistant
from indo_usa_mcp.events import queries as eq


def test_events_widen_to_nearby_before_nationwide(monkeypatch):
    calls = []

    def fake(**kw):
        calls.append(kw)
        if kw.get("radius_miles") == 60:
            return {"results": [{"id": 1, "name": "Garba in Jersey City", "city": "Jersey City", "state": "NJ"}]}
        return {"results": []}

    monkeypatch.setattr(eq, "get_indian_events", fake)
    monkeypatch.setattr(assistant, "_city_point", lambda c, s: (40.52, -74.41))
    res = assistant._events_reply("events in edison nj", None, None)
    assert res["cards"][0]["city"] == "Jersey City"
    assert "within 60 miles of" in res["reply"].lower()
    assert not any(set(k) == {"limit"} for k in calls)          # never fell back to nationwide
