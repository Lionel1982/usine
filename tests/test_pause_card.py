"""Suspending a ticket must also interrupt the generation it currently holds on the single GPU card."""
from __future__ import annotations

from usine import web
from usine.app import build
from usine.config import load
from usine.web import Api


def test_pause_interrupts_the_card_only_when_this_ticket_holds_it(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Petit projet")
        u.engine.activate(t.id)
        api = Api(u)
        calls = []
        monkeypatch.setattr(web, "card_info", lambda: {"ticket_id": "another-ticket", "stopping": False})
        monkeypatch.setattr(web, "stop_card", lambda reason: calls.append(reason))
        assert api.ticket_action(t.id, {"action": "pause"})["status"] == "paused"
        assert calls == []
        # Resume and pause again while this ticket now owns the card.
        u.engine.resume(t.id)
        monkeypatch.setattr(web, "card_info", lambda: {"ticket_id": t.id, "stopping": False})
        api.ticket_action(t.id, {"action": "pause"})
        assert len(calls) == 1 and "suspendu" in calls[0]
    finally:
        u.close()
