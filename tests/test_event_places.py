"""Temple iCal feeds often leave city/state blank and put the address in the venue line."""
from indo_usa_mcp.events import pipeline as ep


def test_place_from_venue_text():
    assert ep.place_from_text(None, "Hindu Temple Society of New Mexico, 8418 Zuni Rd SE, Albuquerque, NM, 87108, "
                              "United States") == ("Albuquerque", "NM")
    assert ep.place_from_text("Sri Venkateswara Temple, 1230 S McCarty Rd, Bridgewater, NJ 08807") == ("Bridgewater", "NJ")
    assert ep.place_from_text("Ramakrishna Vedanta Society, Boston") == (None, None)
    assert ep.place_from_text("Hall, Springfield, ZZ") == (None, None)            # not a US state


def test_clean_event_fills_state_but_keeps_dedupe_key():
    rec = ep.clean_event({"name": "Pradosham", "start_at": "2026-12-05T20:00:00+00:00",
                          "venue_name": "HTSNM, 8418 Zuni Rd SE, Albuquerque, NM, 87108, United States"})
    assert rec["state"] == "NM" and rec["city"] == "Albuquerque"
    assert rec["natural_key"].endswith("@")          # same key as before the fix -> no duplicate rows
