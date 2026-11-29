"""Dost answers every content category from its own (fresh) data — even when the LLM is down.

Found by scripts/check_chat.py against production (2026-11-28): news, today/tithi, community Q&A and
events questions fell through to the place search and came back as threading salons; "latest H-1B
news" was read as a sponsor lookup; an "immigration lawyer" was declined as off-topic; a Hindi
"दिवाली कब है" and any "When is Diwali?" with a question mark missed the festival. Each test pins one
of those, with canned data so it never depends on what's in the database."""

import datetime as dt

import pytest

from indo_usa_mcp import assistant as a


@pytest.fixture(autouse=True)
def no_llm(monkeypatch):
    """Production's LLM was failing; every path here must work on its own."""
    monkeypatch.setattr(a, "llm_active", lambda: False)


def ask(q, lang="en", geo=None):
    return a.reply([{"role": "user", "content": q}], geo=geo, filters={"lang": lang})


# ------------------------------------------------------------------------------- news
def test_news_is_answered_from_the_news_feed_newest_first(monkeypatch):
    import indo_usa_mcp.articles as articles
    import indo_usa_mcp.news as news
    monkeypatch.setattr(articles, "enabled", lambda: True)
    monkeypatch.setattr(news, "enabled", lambda: True)
    monkeypatch.setattr(articles, "latest", lambda limit=6, category=None: [
        {"slug": "zz-h1b-week", "title": "H-1B: what changed this week", "dek": "Fee rule", "category": "immigration"}])
    monkeypatch.setattr(news, "latest", lambda limit=30, category=None: [
        {"title": "IBM ends H-1B sponsorship", "url": "https://example.com/a", "source": "ET",
         "published_at": dt.datetime(2026, 11, 27)},
        {"title": "Diwali at the White House", "url": "https://example.com/b", "source": "PTI",
         "published_at": dt.datetime(2026, 11, 20)}])
    out = ask("latest H-1B news")
    assert out["provider"] == "news"                              # not the H-1B sponsor lookup
    names = [c["name"] for c in out["cards"]]
    assert names[0] == "H-1B: what changed this week" and "IBM ends H-1B sponsorship" in names
    assert "Diwali at the White House" not in names               # topic filter
    assert out["cards"][1]["website"] == "https://example.com/a"  # headlines link to the source
    general = ask("what is the news for indians in the USA today")
    assert general["provider"] == "news" and len(general["cards"]) == 3


# ------------------------------------------------------------------------------- today
def test_tithi_and_today_get_the_daily_briefing(monkeypatch):
    import indo_usa_mcp.today as today
    monkeypatch.setattr(today, "assemble", lambda **k: {
        "tithi": "Krishna Panchami (approx.)",
        "festival": {"name": "Christmas", "emoji": "🎄", "when": "in 27 days", "days_until": 27, "greeting": "Merry"},
        "events": [{"name": "ZZ Diwali Mela", "start_at": dt.datetime(2026, 12, 5, 18), "venue_name": "Hall", "city": "Edison"}]})
    out = ask("what is today's tithi")
    assert out["provider"] == "today"
    assert "Krishna Panchami" in out["reply"] and out["reply"].count("approx") == 1
    assert out["cards"][0]["name"] == "ZZ Diwali Mela"
    assert ask("what's happening in indian america today")["provider"] == "today"


# ------------------------------------------------------------------------------- community Q&A
def test_community_questions_come_from_qa(monkeypatch):
    import indo_usa_mcp.qa as qa
    monkeypatch.setattr(qa, "enabled", lambda: True)
    monkeypatch.setattr(qa, "search_questions", lambda q, limit=8: [
        {"slug": "zz-opt", "title": "STEM OPT extension timeline?", "answer_count": 3, "city": None, "state": None}]
        if "opt" in q else [])
    monkeypatch.setattr(qa, "trending", lambda limit=4: [{"slug": "zz-t", "title": "Best Telugu school?", "answer_count": 2}])
    out = ask("questions about OPT")
    assert out["provider"] == "qa" and out["cards"][0]["website"].endswith("/q/zz-opt")
    none = ask("what does the community say about H-4 EAD")
    assert none["provider"] == "qa" and "/ask" in none["reply"]          # invite to ask it
    assert none["cards"][0]["name"] == "Best Telugu school?"             # + what's trending


# ------------------------------------------------------------------------------- events
def _ev(name, day, city="Dallas", category="cultural"):
    return {"id": 1, "name": name, "start_at": dt.datetime(2031, 1, day, 18), "city": city, "state": "TX",
            "venue_name": "Hall", "category": category, "description": "", "tags": [], "website": None}


def test_events_come_from_the_calendar_not_the_place_search(monkeypatch):
    from indo_usa_mcp.events import queries as eq
    calls = []

    def fake(**k):
        calls.append(k)
        if k.get("city") == "Dallas":
            return {"results": [_ev("ZZ Garba Night", 10, category="garba"), _ev("ZZ Kirtan", 11)]}
        return {"results": [_ev("ZZ Mela Elsewhere", 12, city="Edison")]}
    monkeypatch.setattr(eq, "get_indian_events", fake)
    out = ask("any garba events in Dallas")
    assert out["provider"] == "events"
    assert [c["name"] for c in out["cards"]] == ["ZZ Garba Night"]      # topic word narrows
    assert calls[0]["city"] == "Dallas"
    near = ask("indian events near me", geo={"lat": 32.8, "lng": -96.9})
    assert near["provider"] == "events" and "radius_miles" in calls[-1]
    assert not a._is_event_query("any biryani deals this weekend")        # deals win


def test_events_with_no_local_match_say_so_and_show_elsewhere(monkeypatch):
    from indo_usa_mcp.events import queries as eq
    monkeypatch.setattr(eq, "get_indian_events",
                        lambda **k: {"results": [] if (k.get("city") or k.get("state") or k.get("lat") is not None) else [_ev("ZZ Far Mela", 9, "Edison")]})
    out = ask("indian events in Dallas")
    assert "don't see upcoming Indian events in Dallas" in out["reply"] and out["cards"][0]["name"] == "ZZ Far Mela"


# ------------------------------------------------------------------------------- H-1B routing
def test_h1b_sponsor_lookup_vs_news_vs_explainer(monkeypatch):
    import indo_usa_mcp.h1b as h1b
    seen = []
    monkeypatch.setattr(h1b, "search_sponsors", lambda q=None, state=None, limit=12: seen.append((q, state)) or [
        {"employer": "ZZ CORP", "display_name": "ZZ Corp", "certified": 900, "median_wage": 120000,
         "top_titles": ["Engineer"], "top_states": ["TX"]}])
    assert a._is_h1b_query("which companies sponsor H-1B visas")
    assert ask("which companies sponsor H-1B visas")["cards"][0]["name"] == "ZZ Corp"
    assert seen[-1] == (None, None)                     # "visas" is not an employer name
    ask("top H-1B employers in Texas")
    assert seen[-1] == (None, "TX")                     # "texas" is the state, not a company
    assert not a._is_h1b_query("latest H-1B news")
    assert not a._is_h1b_query("what is the difference between H-1B and L-1")


# ------------------------------------------------------------------------------- topic + festivals
def test_professional_services_are_on_topic():
    for q in ("immigration lawyer in Dallas", "indian CPA in Irving TX", "indian realtor in Frisco TX"):
        assert a.is_indian_american_topic(q), q


def test_festival_in_hindi_telugu_and_with_a_question_mark():
    from indo_usa_mcp import festivals
    assert festivals.find("When is Diwali?")["name"].startswith("Diwali")
    assert festivals.find("how many days until holi")["name"] == "Holi"
    assert a._festival_english("दिवाली कब है").split()[:2] == ["diwali", "when"]
    assert a._is_festival_query("దీపావళి ఎప్పుడు")
    assert "Diwali" in ask("When is Diwali?")["reply"]


def test_knowledge_without_llm_never_reads_out_an_unrelated_passage(monkeypatch):
    import indo_usa_mcp.knowledge as knowledge
    monkeypatch.setattr(knowledge, "search", lambda q, vertical=None, limit=6: [
        {"title": "H-1B wages by occupation", "text": "Typical offered wages for software engineers..."}])
    monkeypatch.setattr(a, "_web_fallback", lambda q, g, f: {"reply": "WEB", "cards": [], "provider": "web"})
    out = a._knowledge_reply("how do I renew my indian passport in the US", [], None, {})
    assert out["provider"] == "web"                                        # not the wage table
    monkeypatch.setattr(knowledge, "search", lambda q, vertical=None, limit=6: [
        {"title": "Passport renewal", "text": "Renew an Indian passport in the US through VFS Global..."}])
    assert "VFS" in a._knowledge_reply("how do I renew my indian passport in the US", [], None, {})["reply"]
