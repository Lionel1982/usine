"""24/12 (ticket): a verdict "evolution" must leave tasks that can run, never "scheduled" improvements with no task."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from test_improvements import _verdict_ctx, propose, ticket  # noqa: E402

from usine import improvements, review  # noqa: E402
from usine.app import build  # noqa: E402
from usine.config import load  # noqa: E402
from usine.contracts import Task, TaskStatus, TicketStatus  # noqa: E402


def _delivery_proposal(u, t, gap="criterion:crit_01"):
    """The proposal the meta-planner makes for an unproven criterion: its task is a package."""
    return propose(u, t, gap=gap, title="Apporter la preuve du critère " + gap, criticality="bloquante",
                   task=Task(ticket_id=t.id, title="Livrer le résultat vérifié", capability="deliver.package",
                             params={"include": ["app", "result"]}))


def _live_ids(u, t):
    return {x.id for x in u.store.find(Task, ticket_id=t.id) if x.status not in (TaskStatus.CANCELLED, TaskStatus.FAILED, TaskStatus.BLOCKED)}


def test_blocking_improvements_whose_task_is_a_package_leave_no_orphan(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        ps = [_delivery_proposal(u, t, f"criterion:crit_0{i}") for i in range(1, 4)]
        v, ctx = _verdict_ctx(u, tmp_path, t, monkeypatch, [{"id": p["id"], "accepted": True, "reason": "x"} for p in ps])
        result = review.verdict(ctx)
        assert result.outputs["decision"] == "evolution"
        caps = [x["capability"] for x in result.new_tasks]
        assert caps == ["deliver.package", "review.panel"]  # one package for the version, no duplicate of it per proposal
        new_ids = {x["id"] for x in result.new_tasks}
        for p in improvements.load(u.store, t.id):
            assert p["status"] == "scheduled" and p["task_ids"] and set(p["task_ids"]) <= new_ids
        assert result.new_tasks[0]["depends_on"] == [v.id]
    finally:
        u.close()


def test_a_scheduled_improvement_whose_tasks_died_becomes_impossible_and_the_ticket_says_so(tmp_path):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        p = _delivery_proposal(u, t)
        improvements.arbitrate(u.store, t.id, [{"id": p["id"], "accepted": True, "reason": "x"}])
        dead = Task(ticket_id=t.id, title="Livrer", capability="deliver.package", status=TaskStatus.CANCELLED)
        u.store.put(dead)
        improvements.mark(u.store, t.id, [p["id"]], "scheduled", task_ids=[dead.id], target_version=2)
        u.engine.refresh(t.id)
        got = improvements.find(u.store, t.id, p["id"])
        assert got["status"] == "impossible" and got["impossible_reason"]
        assert any(e.type == "improvement.orphaned" for e in u.store.events(ticket_id=t.id))
        assert "améliorations non exécutées" in improvements.unexecuted_note(u.store, t.id)
    finally:
        u.close()


def test_the_improvement_rounds_are_capped_with_an_explicit_reason(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        improvements.ensure_current(u.store, t.id)
        for _ in range(improvements.MAX_IMPROVEMENT_ROUNDS):
            improvements.record_version(u.store, t.id, status="revision_required", proposals=[])
        assert improvements.rounds_exhausted(u.store, t.id)
        p = _delivery_proposal(u, t)
        v, ctx = _verdict_ctx(u, tmp_path, t, monkeypatch, [{"id": p["id"], "accepted": True, "reason": "x"}])
        result = review.verdict(ctx)
        assert result.new_tasks == []  # no endless loop
        assert result.outputs["decision"] == "reservations"
        assert "améliorations non exécutées" in result.outputs["loop_reason"]
        assert improvements.find(u.store, t.id, p["id"])["status"] == "impossible"
    finally:
        u.close()


def test_an_accepted_verdict_with_non_blocking_improvements_creates_no_task(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        p = propose(u, t, criticality="normale", required=False)
        v, ctx = _verdict_ctx(u, tmp_path, t, monkeypatch, [{"id": p["id"], "accepted": True, "reason": "utile"}])
        result = review.verdict(ctx)
        assert result.outputs["decision"] == "accepted" and result.new_tasks == []
        assert improvements.find(u.store, t.id, p["id"])["status"] == "deferred"
    finally:
        u.close()


def test_medusa_case_evolution_during_a_packaging_recovery_leaves_a_runnable_package(tmp_path, monkeypatch):
    """Package refused (uninspected) -> recovery review -> verdict evolution with package-only improvements -> the package runs after."""
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        u.artifacts.put_bytes("app/index.html", b"<html></html>", ticket_id=t.id)
        gen = Task(ticket_id=t.id, title="Générer", capability="software.generate", status=TaskStatus.SUCCEEDED)
        pkg = Task(ticket_id=t.id, title="Livrer le résultat vérifié", capability="deliver.package", depends_on=[gen.id],
                   status=TaskStatus.FAILED, status_reason="delivery blocked: relevant artifacts lack an accepted quality control: app/index.html=uninspected")
        u.store.put(gen)
        u.store.put(pkg)
        u.engine.refresh(t.id)  # recovery review created
        rev = next(x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "review.panel")
        ps = [_delivery_proposal(u, t, f"criterion:crit_0{i}") for i in (1, 2)]
        v, ctx = _verdict_ctx(u, tmp_path, t, monkeypatch, [{"id": p["id"], "accepted": True, "reason": "x"} for p in ps])
        result = review.verdict(ctx)
        assert result.outputs["decision"] == "evolution"
        specs = result.new_tasks
        tasks = [Task(**{k: val for k, val in s.items() if k in Task.model_fields}) for s in specs]
        u.store.put(v.model_copy(update={"status": TaskStatus.SUCCEEDED}))
        rev.status = TaskStatus.SUCCEEDED
        u.store.put(rev)
        u.engine.add_tasks(t.id, tasks)
        u.engine.refresh(t.id)
        assert not any(e.type == "improvement.orphaned" for e in u.store.events(ticket_id=t.id))
        for p in improvements.load(u.store, t.id):
            assert p["status"] == "scheduled" and set(p["task_ids"]) & {x.id for x in tasks}
        live = _live_ids(u, t)
        assert any(x.id in live for x in tasks if x.capability == "deliver.package")
        assert u.store.require(type(t), t.id).status != TicketStatus.FAILED
    finally:
        u.close()
