"""Organizer invitations: previewed, admin-sent only, one per address, unsubscribes respected."""
import pytest

from indo_usa_mcp import db, posters
from indo_usa_mcp.config import settings
from indo_usa_mcp.pipeline import compliance, outreach

ADDR = "zztest-organizer@example.com"


@pytest.fixture
def ev():
    db.execute("DELETE FROM post_invites WHERE email = %s", (ADDR,))
    db.execute("DELETE FROM outreach_suppression WHERE contact = %s", (ADDR,))
    row = db.query_one(
        "INSERT INTO events (natural_key, name, organizer, email, city, state, start_at, status, source_name) "
        "VALUES ('zztest-invite', 'ZZTEST Diwali Mela', 'ZZ Sangam', %s, 'Edison', 'NJ', now() + interval '9 days', "
        "'approved', 'scraper') RETURNING id", (ADDR,))
    yield row
    db.execute("DELETE FROM events WHERE id = %s", (row["id"],))
    db.execute("DELETE FROM post_invites WHERE email = %s", (ADDR,))
    db.execute("DELETE FROM outreach_suppression WHERE contact = %s", (ADDR,))


def test_invite_preview_send_once_and_unsubscribe(ev, monkeypatch):
    c = [x for x in posters.invite_candidates(500) if x["email"] == ADDR]
    assert c
    subject, body = posters.invite_message(c[0])
    assert "free" in subject.lower() and "/post" in body and "Unsubscribe: " in body and "ZZ Sangam" in body
    # blocked until SMTP + postal address exist
    monkeypatch.setattr(type(settings), "outreach_compliant", property(lambda s: False))
    assert posters.send_invites(5)["sent"] == 0
    sent = []
    monkeypatch.setattr(type(settings), "outreach_compliant", property(lambda s: True))
    monkeypatch.setattr(outreach, "send_email", lambda to, s, b, list_unsubscribe=None: sent.append(to) or True)
    monkeypatch.setattr(posters, "invite_candidates", lambda n: c[:n])
    assert posters.send_invites(5)["sent"] == 1 and sent == [ADDR]
    monkeypatch.undo()
    assert not [x for x in posters.invite_candidates(500) if x["email"] == ADDR]      # never twice


def test_unsubscribed_organizer_is_skipped(ev):
    compliance.suppress(ADDR, reason="optout")
    assert not [x for x in posters.invite_candidates(500) if x["email"] == ADDR]
