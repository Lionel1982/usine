"""24/12: the factory knows what it has really proved, and does not stick to a complex ticket before it has done simple ones."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from usine import reliability as R
from usine.app import build
from usine.config import load
from usine.contracts import Run, RunStatus, Task, TaskStatus, TicketStatus


def rec(kind, band, ok, i=0):
    return {"id": f"t{i}", "kinds": [kind], "band": band, "ok": ok, "verified": ok, "at": datetime(2026, 12, 24, tzinfo=UTC) + timedelta(minutes=i)}


def test_difficulty_and_kinds_come_from_the_tasks_not_from_a_list():
    assert R.band_of(["plan.request", "media.image", "review.expert"]) == R.SIMPLE
    assert R.band_of(["plan.request", "media.image", "media.image", "render.multiview"]) == R.MEDIUM
    assert R.band_of(["software.generate"] * 9) == R.COMPLEX
    assert R.kinds_of(["media.image", "render.multiview", "software.test"]) == ["3d", "code", "image"]
    assert R.kinds_of(["plan.request"]) == ["other"]


def test_a_complex_ticket_waits_when_simple_ones_of_its_kind_are_not_reliable():
    recs = [rec("3d", R.SIMPLE, ok, i) for i, ok in enumerate([True, False, False, True])]
    found = R.unproven(recs, ["3d"], R.COMPLEX)
    assert found and found[0] == "3d" and found[1] == 0.5 and found[2] == 4
    assert R.unproven(recs, ["3d"], R.SIMPLE) is None  # only complex tickets wait
    assert R.unproven(recs, ["audio"], R.COMPLEX) is None  # another kind of work: nothing is known against it


def test_too_few_samples_or_a_good_rate_never_hold_a_ticket_back():
    assert R.unproven([rec("3d", R.SIMPLE, False, i) for i in range(2)], ["3d"], R.COMPLEX) is None
    assert R.unproven([rec("3d", R.SIMPLE, True, i) for i in range(5)], ["3d"], R.COMPLEX) is None


def test_the_rate_is_that_of_the_last_tickets_so_it_can_recover():
    recs = [rec("code", R.MEDIUM, False, i) for i in range(6)] + [rec("code", R.SIMPLE, True, 10 + i) for i in range(10)]
    assert R.unproven(recs, ["code"], R.COMPLEX) is None  # the last ten all succeeded


def test_failures_with_the_same_reason_give_the_card_back_then_rest_longer():
    t0 = datetime(2026, 12, 24, 8, tzinfo=UTC)
    same = [(t0 + timedelta(minutes=i), f"packaging failed for tkt_01abc{i}: 12 files missing") for i in range(3)]
    until, why, streak = R.cooldown_until(same)
    assert streak == 3 and until == same[-1][0] + timedelta(seconds=R.COOLDOWN_BASE_S)
    assert R.cooldown_until(same[:2]) is None
    mixed = [same[0], (t0, "ollama did not answer"), same[2]]
    assert R.cooldown_until(mixed) is None  # not the same reason in a row
    six = [(t0 + timedelta(minutes=i), "delivery blocked: artifacts uninspected") for i in range(6)]
    assert R.cooldown_until(six)[0] == six[-1][0] + timedelta(seconds=2 * R.COOLDOWN_BASE_S)


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def _ticket(u, title, caps, status, deliverable=True):
    t = u.engine.create_ticket(title)
    t.status = status
    u.store.put(t)
    for cap in caps:
        u.store.put(Task(ticket_id=t.id, title=cap, capability=cap, status=TaskStatus.SUCCEEDED))
    if deliverable:
        u.artifacts.put_bytes("app/index.html", b"<html><body>ok</body></html>", ticket_id=t.id)
    return t


def test_records_count_a_production_without_deliverable_as_a_failure(u):
    good = _ticket(u, "good", ["media.image"], TicketStatus.DONE)
    empty = _ticket(u, "empty", ["media.image"], TicketStatus.DONE, deliverable=False)
    by_id = {r["id"]: r for r in R.records(u.store)}
    assert by_id[good.id]["ok"] is True and by_id[empty.id]["ok"] is False
    assert by_id[good.id]["kinds"] == ["image"] and by_id[good.id]["band"] == R.SIMPLE
    assert R.records(u.store)  # the second read comes from the cache


def test_a_complex_ticket_is_held_then_forced_through_by_a_person(u):
    for i in range(4):
        _ticket(u, f"s{i}", ["media.image"], TicketStatus.DONE, deliverable=(i == 0))
    big = _ticket(u, "big", ["media.image"] * 9, TicketStatus.ACTIVE)
    why = R.verdict_for(u.store, big.id)
    assert why and "preuves" in why and "image" in why
    R.force(u.store, big.id)
    assert R.verdict_for(u.store, big.id) is None


def test_a_ticket_that_is_not_planned_yet_is_never_held(u):
    t = u.engine.create_ticket("unplanned")
    t.status = TicketStatus.ACTIVE
    u.store.put(t)
    assert R.verdict_for(u.store, t.id) is None


def test_the_cooldown_reads_the_failed_runs_of_the_ticket(u):
    t = _ticket(u, "stubborn", ["media.image"], TicketStatus.ACTIVE, deliverable=False)
    task = u.store.find(Task, ticket_id=t.id)[0]
    now = datetime.now(UTC)
    for i in range(3):
        u.store.put(Run(task_id=task.id, ticket_id=t.id, component_id="c", status=RunStatus.FAILED, error="comfy refused workflow 12",
                        started_at=now - timedelta(minutes=10 - i), ended_at=now - timedelta(minutes=9 - i)))
    why = R.cooldown_for(u.store, t.id)
    assert why and "même raison" in why
    u.store.put(Run(task_id=task.id, ticket_id=t.id, component_id="c", status=RunStatus.SUCCEEDED, started_at=now, ended_at=now))
    assert R.cooldown_for(u.store, t.id) is None  # a success cuts the series


def test_practice_replays_an_old_simple_request_once_at_a_time(u):
    done = _ticket(u, "an icon", ["media.image"], TicketStatus.DONE)
    req = u.engine.create_request("draw an icon of a key", author="owner")
    done.request_id = req.id
    u.store.put(done)
    first = R.practice(u.engine, "image")
    assert first and first[0] == "created"
    again = R.practice(u.engine, "image")
    assert again and again[0] == "open"  # one at a time
    assert R.practice(u.engine, "audio") is None  # nothing to replay for a kind never done

def _cands(*tickets):
    return [((0, t.priority, False, t.created_at, t.created_at, t.id), t) for t in tickets]


def test_the_orchestrator_puts_the_complex_ticket_aside_and_takes_the_simple_one_first(u):
    for i in range(4):
        _ticket(u, f"old{i}", ["media.image"], TicketStatus.DONE, deliverable=(i == 0))
    big = _ticket(u, "big", ["media.image"] * 9, TicketStatus.ACTIVE)
    small = _ticket(u, "small", ["media.image"], TicketStatus.ACTIVE)
    orch = u.orchestrator
    kept = orch._apply_reliability(_cands(big, small))
    assert [t.id for _, t in kept] == [small.id]
    assert "preuves" in orch._deferred[big.id]
    events = [e for e in u.store.events(ticket_id=big.id, limit=100) if e.type == "ticket.deferred"]
    assert events, "the reason must be visible in the dashboard"


def test_a_complex_ticket_alone_on_the_card_goes_on_rather_than_idling(u):
    for i in range(4):
        _ticket(u, f"old{i}", ["media.image"], TicketStatus.DONE, deliverable=False)
    big = _ticket(u, "big", ["media.image"] * 9, TicketStatus.ACTIVE)
    orch = u.orchestrator
    cands = _cands(big)
    assert orch._apply_reliability(cands) == cands
    assert big.id not in orch._deferred  # time never decides, but an idle card helps nobody


def test_a_forced_ticket_is_not_put_aside(u):
    for i in range(4):
        _ticket(u, f"old{i}", ["media.image"], TicketStatus.DONE, deliverable=False)
    big = _ticket(u, "big", ["media.image"] * 9, TicketStatus.ACTIVE)
    small = _ticket(u, "small", ["media.image"], TicketStatus.ACTIVE)
    R.force(u.store, big.id)
    kept = u.orchestrator._apply_reliability(_cands(big, small))
    assert {t.id for _, t in kept} == {big.id, small.id}


def test_practice_never_passes_a_ticket_of_higher_priority(u):
    for i in range(4):
        _ticket(u, f"old{i}", ["media.image"], TicketStatus.DONE, deliverable=False)
    big = _ticket(u, "big", ["media.image"] * 9, TicketStatus.ACTIVE)
    urgent = _ticket(u, "figurine", ["render.multiview"], TicketStatus.ACTIVE)
    urgent.priority = 0
    u.store.put(urgent)
    simple = _ticket(u, "simple image", ["media.image"], TicketStatus.ACTIVE)
    simple.priority = 6
    u.store.put(simple)
    kept = u.orchestrator._apply_reliability(_cands(big, simple, urgent))
    assert [t.id for _, t in kept][0] == urgent.id  # priority 0 first, practice only breaks ties

def test_the_dashboard_says_the_reliability_reason_as_it_is():
    from usine import web

    reason = R.reason_unproven("3d", 0.5, 4)
    assert web._fr_wait(reason) == reason
    assert web._fr_wait("rend la carte aux autres jusqu'à 12:00 : 3 échecs").startswith("rend la carte")


def test_an_unplanned_ticket_is_judged_by_the_finished_requests_that_look_like_it(u):
    for i in range(3):  # simple images that did not come out: the kind has not shown it can do simple work
        _ticket(u, f"icone isolee numero {i}", ["media.image"], TicketStatus.FAILED, deliverable=False)
    for i in range(3):  # requests about portraits turned out complex
        _ticket(u, f"portraits expressions personnages norbert saint gratin {i}", ["media.image"] * 9, TicketStatus.DONE)
    similar = u.engine.create_ticket("portraits expressions personnages norbert saint gratin")
    similar.status = TicketStatus.ACTIVE
    u.store.put(similar)
    other = u.engine.create_ticket("calculer une somme de nombres")
    other.status = TicketStatus.ACTIVE
    u.store.put(other)
    assert R.verdict_for(u.store, similar.id) is not None  # looks like complex image work, the images are not reliable yet
    assert R.verdict_for(u.store, other.id) is None  # nothing in the history looks like it: it goes on
    R.force(u.store, similar.id)
    assert R.verdict_for(u.store, similar.id) is None  # a person can still let it through
