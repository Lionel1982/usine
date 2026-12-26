"""A package refused for uninspected artifacts gets a quality review and one new package, never a full replan."""
from __future__ import annotations

import time

from usine import review
from usine.adapters.base import RunContext
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus


def ticket_with_failed_package(u):
    t = u.engine.create_ticket("Petite animation en boucle")
    u.engine.activate(t.id)
    plan = Task(ticket_id=t.id, title="Planifier", capability="plan.request", status=TaskStatus.SUCCEEDED)
    video = Task(ticket_id=t.id, title="Produire la vidéo", capability="media.video", status=TaskStatus.SUCCEEDED,
                 artifact_ids=[])
    package = Task(ticket_id=t.id, title="Rassembler le résultat", capability="deliver.package", depends_on=[video.id],
                   status=TaskStatus.FAILED,
                   status_reason="delivery blocked: relevant artifacts lack an accepted quality control: result/video.mp4=uninspected")
    u.store.put(plan)
    u.store.put(video)
    u.store.put(package)
    u.engine.refresh(t.id)
    return u.store.require(type(t), t.id), plan, video, package


def test_packaging_refusal_starts_a_review_instead_of_a_new_plan(tmp_path):
    u = build(load(tmp_path))
    try:
        t, plan, video, package = ticket_with_failed_package(u)
        tasks = u.store.find(Task, ticket_id=t.id)
        assert not [x for x in tasks if x.capability == "plan.request" and x.params.get("replan")]
        review_task = next(x for x in tasks if x.capability == "review.panel")
        assert review_task.params.get("recovery_package") is True
        # Producers and their outputs are kept; only the failed package and its dead downstream are cancelled.
        assert u.store.require(Task, video.id).status == TaskStatus.SUCCEEDED
        assert u.store.require(Task, package.id).status == TaskStatus.CANCELLED
        assert "contrôle qualité requis" in u.store.require(Task, package.id).status_reason
        assert u.store.meta_get(f"packaging.recovery.attempts.{t.id}") == 1
        assert u.store.meta_get(f"packaging.recovery.spec.{t.id}")["include"] == ["app", "result"]
        assert any(e.type == "packaging.recovery" for e in u.store.events(ticket_id=t.id))
        assert t.status == TicketStatus.ACTIVE
    finally:
        u.close()


def test_accepted_review_schedules_the_refused_package_again_from_existing_artifacts(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        t, _, _, old_package = ticket_with_failed_package(u)
        verdict = Task(ticket_id=t.id, title="Juge", capability="review.verdict", params={"round": 1})
        u.store.put(verdict)
        ctx = RunContext(task=verdict, inputs={}, run_id="run-test", workdir=tmp_path, artifacts=u.artifacts,
                         deadline=time.monotonic() + 120, settings=u.settings)
        result = review.verdict(ctx)
        assert result.outputs["decision"] == "accepted"
        assert [x["capability"] for x in result.new_tasks] == ["deliver.package"]
        again = result.new_tasks[0]
        assert again["depends_on"] == [verdict.id] and again["params"]["include"] == ["app", "result"]
        assert "après contrôle" in again["title"]
        assert u.store.meta_get(f"packaging.recovery.spec.{t.id}") is None
        assert all(x["id"] != old_package.id for x in result.new_tasks)
    finally:
        u.close()


def test_a_second_package_failure_stops_without_replanning_again(tmp_path):
    u = build(load(tmp_path))
    try:
        t, _, _, _ = ticket_with_failed_package(u)
        # The review accepted a recovery, then the fresh package failed the same way.
        tasks = u.store.find(Task, ticket_id=t.id)
        review_task = next(x for x in tasks if x.capability == "review.panel")
        review_task.status = TaskStatus.SUCCEEDED
        u.store.put(review_task)
        new_package = Task(ticket_id=t.id, title="Rassembler le résultat (après contrôle)",
                           capability="deliver.package", status=TaskStatus.FAILED,
                           status_reason="delivery blocked: relevant artifacts lack an accepted quality control: result/video.mp4=uninspected")
        u.store.put(new_package)
        u.engine.refresh(t.id)
        tasks = u.store.find(Task, ticket_id=t.id)
        assert not [x for x in tasks if x.capability == "plan.request" and x.params.get("replan")]
        assert any(e.type == "packaging.recovery_exhausted" for e in u.store.events(ticket_id=t.id))
        assert u.store.require(type(t), t.id).status == TicketStatus.FAILED
    finally:
        u.close()


def test_a_ticket_already_stuck_on_a_replan_is_rescued_into_quality_review(tmp_path):
    """Existing incident state: producers succeeded, old package was cancelled and a replan is ready."""
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Animation déjà produite")
        u.engine.activate(t.id)
        u.artifacts.put_bytes("result/video.mp4", b"existing mp4", ticket_id=t.id)
        plan = Task(ticket_id=t.id, title="Plan", capability="plan.request", status=TaskStatus.SUCCEEDED)
        video = Task(ticket_id=t.id, title="Vidéo", capability="media.video", status=TaskStatus.SUCCEEDED)
        old_package = Task(ticket_id=t.id, title="Package", capability="deliver.package", status=TaskStatus.CANCELLED,
                           status_reason="replaced by a new plan (failed: delivery blocked: relevant artifacts lack an accepted quality control: result/video.mp4=uninspected)")
        replan = Task(ticket_id=t.id, title="Plan the work again (the first plan failed)", capability="plan.request",
                      status=TaskStatus.READY, params={"replan": "delivery blocked: uninspected"})
        for task in (plan, video, old_package, replan):
            u.store.put(task)
        u.engine.refresh(t.id)
        tasks = u.store.find(Task, ticket_id=t.id)
        assert not [x for x in tasks if x.id == replan.id and x.status in (TaskStatus.READY, TaskStatus.PENDING, TaskStatus.RUNNING)]
        assert any(x.capability == "review.panel" and x.params.get("recovery_package") for x in tasks)
        assert any(x.capability == "media.video" and x.status == TaskStatus.SUCCEEDED for x in tasks)
        assert not any(e.type == "packaging.recovery_exhausted" for e in u.store.events(ticket_id=t.id))
    finally:
        u.close()


def test_packaging_refusal_after_a_previous_replan_still_starts_the_quality_review(tmp_path):
    """A transient first-plan failure must not consume the quality recovery of a later packaging refusal."""
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Animation déjà replanifiée")
        u.engine.activate(t.id)
        plan = Task(ticket_id=t.id, title="Plan", capability="plan.request", status=TaskStatus.SUCCEEDED)
        replan = Task(ticket_id=t.id, title="Plan the work again (the first plan failed)", capability="plan.request",
                      status=TaskStatus.SUCCEEDED, params={"replan": "ollama HTTP 404"})
        video = Task(ticket_id=t.id, title="Vidéo", capability="media.video", status=TaskStatus.SUCCEEDED)
        package = Task(ticket_id=t.id, title="Package", capability="deliver.package", depends_on=[video.id],
                       status=TaskStatus.FAILED,
                       status_reason="delivery blocked: relevant artifacts lack an accepted quality control: result/video.mp4=uninspected")
        for task in (plan, replan, video, package):
            u.store.put(task)
        u.engine.refresh(t.id)
        tasks = u.store.find(Task, ticket_id=t.id)
        assert u.store.require(type(t), t.id).status == TicketStatus.ACTIVE
        assert any(x.capability == "review.panel" and x.params.get("recovery_package") for x in tasks)
        assert u.store.require(Task, video.id).status == TaskStatus.SUCCEEDED
        assert not any(x.capability == "plan.request" and x.params.get("replan") and x.id != replan.id for x in tasks)
    finally:
        u.close()


def test_a_review_that_ends_without_asking_for_the_package_does_not_close_the_ticket_as_done(tmp_path):
    """Combat Épique (22/12): the judge upheld defects, no new package was scheduled, and the ticket became "done"."""
    u = build(load(tmp_path))
    try:
        t, _, _, _ = ticket_with_failed_package(u)
        review_task = next(x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "review.panel")
        review_task.status = TaskStatus.SUCCEEDED
        u.store.put(review_task)
        u.engine.refresh(t.id)
        ticket = u.store.require(type(t), t.id)
        assert ticket.status == TicketStatus.FAILED
    finally:
        u.close()


def _second_failure(u, state, rearms=0, decision="accepted", upheld=None, excluded=None):
    """The recovery review ran and judged; the fresh package then failed with the old refusal (ticket, 23/12)."""
    t, _, _, _ = ticket_with_failed_package(u)
    tasks = u.store.find(Task, ticket_id=t.id)
    review_task = next(x for x in tasks if x.capability == "review.panel")
    review_task.status = TaskStatus.SUCCEEDED
    u.store.put(review_task)
    verdict = Task(ticket_id=t.id, title="Juge", capability="review.verdict", status=TaskStatus.SUCCEEDED,
                   outputs={"round": 4, "decision": decision, "upheld": upheld or []})
    u.store.put(verdict)
    u.artifacts.put_bytes("result/video.mp4", b"video", ticket_id=t.id, metadata={"control_state": state})
    if rearms:
        u.store.meta_set(f"packaging.rearm.attempts.{t.id}", rearms)
    new_package = Task(ticket_id=t.id, title="Rassembler le résultat (après contrôle)", capability="deliver.package",
                       status=TaskStatus.FAILED, excluded_components=list(excluded or []),
                       status_reason="delivery blocked: relevant artifacts lack an accepted quality control: result/video.mp4=inspected")
    u.store.put(new_package)
    u.engine.refresh(t.id)
    return t, new_package


def test_an_accepted_review_with_validated_artifacts_rearms_the_package_instead_of_failing(tmp_path):
    u = build(load(tmp_path))
    try:
        t, package = _second_failure(u, "validated")
        assert u.store.require(Task, package.id).status in (TaskStatus.PENDING, TaskStatus.READY)
        assert u.store.require(type(t), t.id).status == TicketStatus.ACTIVE
        kinds = [e.type for e in u.store.events(ticket_id=t.id)]
        assert "packaging.rearmed" in kinds and "packaging.recovery_exhausted" not in kinds
        assert u.store.meta_get(f"packaging.rearm.attempts.{t.id}") == 1
    finally:
        u.close()


def test_artifacts_still_only_inspected_keep_the_failure(tmp_path):
    u = build(load(tmp_path))
    try:
        t, _ = _second_failure(u, "inspected")
        assert u.store.require(type(t), t.id).status == TicketStatus.FAILED
        assert any(e.type == "packaging.recovery_exhausted" for e in u.store.events(ticket_id=t.id))
        assert not any(e.type == "packaging.rearmed" for e in u.store.events(ticket_id=t.id))
    finally:
        u.close()


def test_a_verdict_that_upheld_a_block_does_not_rearm(tmp_path):
    u = build(load(tmp_path))
    try:
        t, _ = _second_failure(u, "validated", decision="redo", upheld=[{"text": "x"}])
        assert u.store.require(type(t), t.id).status == TicketStatus.FAILED
    finally:
        u.close()


def test_the_package_is_rearmed_at_most_twice(tmp_path):
    u = build(load(tmp_path))
    try:
        t, _ = _second_failure(u, "validated", rearms=2)
        assert u.store.require(type(t), t.id).status == TicketStatus.FAILED
        assert not any(e.type == "packaging.rearmed" for e in u.store.events(ticket_id=t.id))
    finally:
        u.close()


def test_a_failed_ticket_says_why_instead_of_a_generic_reason(tmp_path):
    from usine import outcome

    u = build(load(tmp_path))
    try:
        t, _ = _second_failure(u, "inspected")
        why = outcome.for_ticket(u.store, t.id)["reason"]
        assert "packaging toujours refusé après contrôle qualité" in why
    finally:
        u.close()


def test_the_rearmed_package_forgets_its_excluded_packager(tmp_path):
    """ticket: rearmed twice, failed 2 s later with the old error because the packager stayed excluded."""
    u = build(load(tmp_path))
    try:
        t, package = _second_failure(u, "validated", excluded=["builtin.packager"])
        again = u.store.require(Task, package.id)
        assert again.status in (TaskStatus.PENDING, TaskStatus.READY)
        assert again.excluded_components == []
    finally:
        u.close()


def _verdict_ctx(u, t, tmp_path, wide=False):
    verdict = Task(ticket_id=t.id, title="Juge", capability="review.verdict", params={"round": 1, **({"wide": True} if wide else {})})
    u.store.put(verdict)
    return verdict, RunContext(task=verdict, inputs={}, run_id="run-test", workdir=tmp_path, artifacts=u.artifacts,
                               deadline=time.monotonic() + 120, settings=u.settings)


def test_an_accepted_verdict_that_examined_nothing_is_not_valid(tmp_path):
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Donnees binaires")
        u.artifacts.put_bytes("result/data.bin", b"\xff\xfe\x00\x01", ticket_id=t.id)
        verdict, ctx = _verdict_ctx(u, t, tmp_path)
        out = review.verdict(ctx)
        assert out.outputs["decision"] == "insufficient_evidence"
        assert [x["capability"] for x in out.new_tasks] == ["review.panel"] and out.new_tasks[0]["params"]["wide"] is True
        # made again on every file and still nothing examined: no endless loop, still no acceptance
        verdict, ctx = _verdict_ctx(u, t, tmp_path, wide=True)
        out = review.verdict(ctx)
        assert out.outputs["decision"] == "insufficient_evidence" and not out.new_tasks
    finally:
        u.close()


def test_a_picture_counts_as_examined(tmp_path):
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Une image")
        u.artifacts.put_bytes("result/image_1.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, ticket_id=t.id)
        verdict, ctx = _verdict_ctx(u, t, tmp_path)
        out = review.verdict(ctx)
        assert out.outputs["decision"] != "insufficient_evidence"
        assert "result/image_1.png" in out.outputs["inspection"]["examined"]
    finally:
        u.close()
