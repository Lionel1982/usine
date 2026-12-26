"""24/12 (the owner): a bounded batch of plans/reviews of other tickets passes BETWEEN two image steps of the ticket holding the card."""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, now
from usine.plan_batch import BATCH_MAX, PlanBatch


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def w(tmp_path):
    u = build(load(tmp_path / "home"))
    o = u.orchestrator
    clock = Clock()
    freed = []
    o.gate = SimpleNamespace(free_comfy=lambda: freed.append(1))
    o.batch = PlanBatch(o, clock)
    o._needs_gpu = lambda t: True  # type: ignore[method-assign]
    o._uses_comfy = lambda t: str(t.capability).startswith("media.")  # type: ignore[method-assign]
    head = u.engine.create_ticket("tête")
    o._head = head
    o._direct = lambda h: False  # type: ignore[method-assign]
    o._card_class = lambda h: 0  # type: ignore[method-assign]
    yield u, o, clock, freed, head
    u.close()


def _plan(u, title="p", cap="plan.request", prio=5):
    t = u.engine.create_ticket(title)
    t.priority = prio
    u.store.put(t)
    task = Task(ticket_id=t.id, title=title, capability=cap, status=TaskStatus.READY)
    u.store.put(task)
    return task


def _run_one(o, task):
    """what _try_start does for a plan of another ticket"""
    assert o.batch.admits(task)
    o.inflight[task.id] = SimpleNamespace(done=lambda: False)
    o.batch.started(task)  # the run really started: only now does it count


def _done(o, task):
    o.inflight.pop(task.id, None)


def test_a_batch_opens_at_the_boundary_frees_comfy_once_and_caps_at_eight(w):
    u, o, clock, freed, head = w
    plans = [_plan(u, f"p{i}") for i in range(10)]
    o.batch.tick(plans)
    assert len(freed) == 1 and o.batch.state is not None
    started = []
    for _ in range(12):
        o.batch.tick([p for p in plans if p not in started])
        pick = next((p for p in plans if p.id == o.batch.pick), None)
        if pick is None:
            break
        _run_one(o, pick)
        started.append(pick)
        _done(o, pick)
    assert len(started) == BATCH_MAX == 8 and len(freed) == 1
    o.batch.tick([p for p in plans if p not in started])
    assert o.batch.state is None  # the card goes back to the head
    o.batch.tick([p for p in plans if p not in started])
    assert o.batch.state is None  # ... and no second batch opens before the head has run an image step again
    img = Task(ticket_id=head.id, title="image", capability="media.image", status=TaskStatus.RUNNING)
    u.store.put(img)
    o.inflight[img.id] = SimpleNamespace(done=lambda: False)
    o.batch.tick([p for p in plans if p not in started])
    o.inflight.pop(img.id)
    o.batch.tick([p for p in plans if p not in started])
    assert o.batch.state is not None and len(freed) == 2
    kinds = [e.type for e in u.store.events(limit=100000)]
    assert "plan.batch_started" in kinds and "plan.batch_finished" in kinds
    assert u.store.meta_get("planning.batch_count") == 1 and u.store.meta_get("planning.batch_plans") == 8  # the second batch is still open, empty


def test_the_time_cap_ends_the_batch_after_the_running_plan(w):
    u, o, clock, freed, head = w
    plans = [_plan(u, f"p{i}") for i in range(3)]
    o.batch.tick(plans)
    o.batch.tick(plans)
    first = next(p for p in plans if p.id == o.batch.pick)
    _run_one(o, first)
    clock.t += 481
    o.batch.tick(plans)
    assert o.batch.state is not None and o.batch.state["stop"] == "plafond de temps"  # the plan in progress is not cut
    assert o.batch.pick is None
    _done(o, first)
    o.batch.tick(plans)
    assert o.batch.state is None


def test_no_batch_while_a_comfy_run_is_going(w):
    u, o, clock, freed, head = w
    img = Task(ticket_id=head.id, title="image", capability="media.image", status=TaskStatus.RUNNING)
    u.store.put(img)
    o.inflight[img.id] = SimpleNamespace(done=lambda: False)
    o.batch.tick([_plan(u)])
    assert o.batch.state is None and freed == [] and o.batch.pick is None


def test_a_direct_request_ends_the_batch_after_the_running_plan(w):
    u, o, clock, freed, head = w
    plans = [_plan(u, f"p{i}") for i in range(3)]
    o.batch.tick(plans)
    o.batch.tick(plans)
    first = next(p for p in plans if p.id == o.batch.pick)
    _run_one(o, first)
    o._direct = lambda h: True  # type: ignore[method-assign]
    o.batch.tick(plans)
    assert o.batch.state["stop"] == "demande directe" and o.batch.pick is None
    _done(o, first)
    o.batch.tick(plans)
    assert o.batch.state is None


def test_the_setting_off_restores_the_old_behaviour(w):
    u, o, clock, freed, head = w
    u.store.meta_set("planning.batch_lane", False)
    p = _plan(u)
    o.batch.tick([p])
    assert o.batch.state is None and o.batch.pick is None and freed == []
    assert o.batch.admits(p) is False and o.batch.holds_head(p) is None


def test_a_failing_free_comfy_gives_the_card_back_without_blocking(w):
    u, o, clock, freed, head = w

    def boom():
        raise RuntimeError("comfy down")

    o.gate = SimpleNamespace(free_comfy=boom)
    p = _plan(u)
    o.batch.tick([p])
    assert o.batch.state is None and o.batch.pick is None
    assert o.batch.holds_head(p) is None


def _classes(o, mapping):
    """card class by ticket title (the real one needs a request and a flow)"""
    o._card_class = lambda h: mapping.get(getattr(h, "title", ""), 3)  # type: ignore[method-assign]


def test_a_persons_request_p5_goes_before_a_bench_p1(w):
    u, o, clock, freed, head = w
    bench = _plan(u, "bench", prio=1)
    person = _plan(u, "person", prio=5)
    _classes(o, {"person": 0, "bench": 3, "tête": 0})
    o.batch.tick([bench, person])
    o.batch.tick([bench, person])
    assert o.batch.pick == person.id


def test_aging_still_works_inside_a_class(w):
    u, o, clock, freed, head = w
    young = _plan(u, "young", prio=0)
    old = _plan(u, "old", prio=5)
    old.created_at = now() - timedelta(minutes=50)
    u.store.put(old)
    _classes(o, {"young": 3, "old": 3, "tête": 0})
    o.batch.tick([young, old])
    o.batch.tick([young, old])
    assert o.batch.pick == old.id


def test_aging_does_not_beat_the_class_below_three_hours(w):
    u, o, clock, freed, head = w
    person = _plan(u, "person", prio=5)
    bench_old = _plan(u, "bench_old", prio=1)
    bench_old.created_at = now() - timedelta(minutes=100)
    u.store.put(bench_old)
    _classes(o, {"person": 0, "bench_old": 3, "tête": 0})
    o.batch.tick([bench_old, person])
    o.batch.tick([bench_old, person])
    assert o.batch.pick == person.id


def test_after_three_hours_a_plan_goes_before_the_classes(w):
    u, o, clock, freed, head = w
    person = _plan(u, "person", prio=0)
    starved = _plan(u, "starved", prio=6)
    starved.created_at = now() - timedelta(hours=3, minutes=5)
    u.store.put(starved)
    _classes(o, {"person": 0, "starved": 3, "tête": 0})
    o.batch.tick([person, starved])
    o.batch.tick([person, starved])
    assert o.batch.pick == starved.id


def test_an_old_waiting_plan_goes_first(w):
    u, o, clock, freed, head = w
    young = _plan(u, "young", prio=0)
    old = _plan(u, "old", prio=5)
    old.created_at = now() - timedelta(minutes=50)
    u.store.put(old)
    o.batch.tick([young, old])
    o.batch.tick([young, old])
    assert o.batch.pick == old.id


def test_priority_then_age_decides_otherwise(w):
    u, o, clock, freed, head = w
    low = _plan(u, "low", prio=5)
    high = _plan(u, "high", prio=1)
    o.batch.tick([low, high])
    o.batch.tick([low, high])
    assert o.batch.pick == high.id


def test_the_head_comfy_step_waits_during_the_batch_and_fast_lane_plans_are_left_alone(w):
    u, o, clock, freed, head = w
    fast = _plan(u, "fast")
    o._fast_probe[fast.id] = True
    o.batch.tick([fast])
    assert o.batch.state is None  # no model needed: the processor lane handles it
    p = _plan(u, "text")
    o.batch.tick([p])
    assert "lot de plans" in (o.batch.holds_head(p) or "")


def test_an_idle_batch_closes(w):
    u, o, clock, freed, head = w
    p = _plan(u)
    o.batch.tick([p])
    assert o.batch.state is not None
    clock.t += 100
    o.batch.tick([p])
    assert o.batch.state is None


def test_eight_admissions_one_start_seven_resource_refusals_count_one(w):
    """The real case of 09:25Z: 8 plans admitted, a single run started, the 7 others refused (VRAM)."""
    u, o, clock, freed, head = w
    plans = [_plan(u, f"p{i}") for i in range(8)]
    o.batch.tick(plans)
    first = None
    for i in range(8):
        o.batch.tick(plans)
        pick = next((p for p in plans if p.id == o.batch.pick), None)
        assert pick is not None, i
        assert o.batch.admits(pick)
        if first is None:
            first = pick
            o.inflight[pick.id] = SimpleNamespace(done=lambda: False)
            o.batch.started(pick)
            o.inflight.pop(pick.id)
        # the others: _try_start returns False after the admission (resources refuse): started() is never called
    assert o.batch.state["count"] == 1
    assert u.store.meta_get("planning.batch_plans") == 1


def test_a_refused_plan_is_not_admitted_again_and_does_not_use_the_cap(w):
    u, o, clock, freed, head = w
    plans = [_plan(u, f"p{i}") for i in range(3)]
    o.batch.tick(plans)
    o.batch.tick(plans)
    refused = next(p for p in plans if p.id == o.batch.pick)
    assert o.batch.admits(refused)  # then the resource manager says no: started() never comes
    o.batch.tick(plans)
    assert o.batch.state["count"] == 0 and o.batch.state["refusals"] == 1
    assert o.batch.pick is not None and o.batch.pick != refused.id  # another plan, not the same one again


def test_a_batch_that_starts_nothing_is_logged_as_empty_and_not_counted(w):
    u, o, clock, freed, head = w
    plans = [_plan(u, f"p{i}") for i in range(4)]
    o.batch.tick(plans)
    for _ in range(5):
        o.batch.tick(plans)
        pick = next((p for p in plans if p.id == o.batch.pick), None)
        if pick is None:
            break
        assert o.batch.admits(pick)  # always refused afterwards
    o.batch.tick(plans)
    assert o.batch.state is None
    kinds = [e.type for e in u.store.events(limit=100000)]
    assert "plan.batch_empty" in kinds and "plan.batch_finished" not in kinds
    assert not u.store.meta_get("planning.batch_count")


def test_no_batch_and_no_admission_while_a_text_model_runs(w):
    u, o, clock, freed, head = w
    o.resources._used = lambda: (0, 0, {"ollama"})  # type: ignore[method-assign]
    p = _plan(u)
    o.batch.tick([p])
    assert o.batch.state is None and freed == []
    o.resources._used = lambda: (0, 0, set())  # type: ignore[method-assign]
    o.batch.tick([p])
    o.batch.tick([p])
    assert o.batch.pick == p.id
    o.resources._used = lambda: (0, 0, {"ollama"})  # type: ignore[method-assign]
    o.batch.tick([p])
    assert o.batch.pick is None and o.batch.admits(p) is False


def test_admission_checks_the_resource_manager_first(w):
    u, o, clock, freed, head = w
    p = _plan(u)
    o.batch.tick([p])
    o.batch.tick([p])
    o.resources.why_not = lambda req: "needs 12000 MB of VRAM, 4303 MB free"  # type: ignore[method-assign]
    assert o.batch.admits(p, object()) is False
    assert o.batch.state["pending"] is None and o.batch.state["count"] == 0  # nothing consumed, nothing refused for good
