"""Scheduled and recurring missions: ordinary tickets fired by the orchestrator clock."""

from __future__ import annotations

from datetime import timedelta

import pytest

from usine import missions
from usine.app import build
from usine.config import load
from usine.contracts import Ticket, TicketStatus
from usine.web import Api


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    yield app
    app.close()


def _set(u, tid, status):
    t = u.store.require(Ticket, tid)
    t.status = status
    u.store.put(t)


def test_one_shot_mission_fires_once_at_its_time(u):
    t0 = missions._now()
    m = missions.add(u.store, text="Fais un rapport du jour", at=(t0 + timedelta(hours=1)).isoformat())
    assert missions.tick(u.orchestrator, at=t0) == []
    made = missions.tick(u.orchestrator, at=t0 + timedelta(hours=1, seconds=1))
    assert len(made) == 1
    u.store.require(Ticket, made[0])
    after = missions.lst(u.store)[0]
    assert after["runs"] == 1 and after["last_ticket"] == made[0] and after["next_at"] == ""
    assert missions.tick(u.orchestrator, at=t0 + timedelta(hours=3)) == []  # never again
    assert m["id"] == after["id"]


def test_recurring_mission_does_not_overlap_and_catches_up_once(u):
    t0 = missions._now()
    missions.add(u.store, text="Surveille les prix", every_s=3600)
    first = missions.tick(u.orchestrator, at=t0 + timedelta(hours=1, seconds=1))
    assert len(first) == 1
    # still active a day later (the factory was off): no second ticket while the first one lives
    assert missions.tick(u.orchestrator, at=t0 + timedelta(days=1)) == []
    _set(u, first[0], TicketStatus.DONE)
    second = missions.tick(u.orchestrator, at=t0 + timedelta(days=1, minutes=5))
    assert len(second) == 1  # one catch-up run, not 23
    nxt = missions._parse(missions.lst(u.store)[0]["next_at"])
    assert nxt > t0 + timedelta(days=1, minutes=5)


def test_dependency_and_retry_after_failure(u):
    t0 = missions._now()
    a = missions.add(u.store, text="Génère le décor", at=t0.isoformat(), retries=1, retry_delay_s=60)
    b = missions.add(u.store, text="Assemble la scène", at=t0.isoformat(), after=a["id"])
    made = missions.tick(u.orchestrator, at=t0 + timedelta(seconds=1))
    assert len(made) == 1  # b waits for a
    _set(u, made[0], TicketStatus.FAILED)
    assert missions.tick(u.orchestrator, at=t0 + timedelta(seconds=10)) == []  # retry planned 60 s later
    retry = missions.tick(u.orchestrator, at=t0 + timedelta(seconds=90))
    assert len(retry) == 1 and retry[0] != made[0]
    _set(u, retry[0], TicketStatus.DONE)
    last = missions.tick(u.orchestrator, at=t0 + timedelta(seconds=200))
    assert len(last) == 1 and u.store.require(Ticket, last[0]).title  # b can start now
    assert missions.lst(u.store)[0]["failures_in_row"] == 0 and b["id"]


def test_validation_and_api(u):
    api = Api(u)
    with pytest.raises(ValueError):
        missions.add(u.store, text="x", every_s=10)
    with pytest.raises(ValueError):
        missions.add(u.store, text="x", daily="25:99")
    with pytest.raises(ValueError):
        missions.add(u.store, text="x", every_s=120, daily="08:00")
    m = api.missions_add({"text": "Résumé du matin", "daily": "08:30"})
    assert missions._parse(m["next_at"]).astimezone().strftime("%H:%M") == "08:30"
    assert api.missions_list()[0]["id"] == m["id"]
    assert api.mission_action(m["id"], {"action": "pause"})["enabled"] is False
    assert api.mission_action(m["id"], {"action": "run_now"})["enabled"] is True
    api.mission_action(m["id"], {"action": "remove"})
    assert api.missions_list() == []
