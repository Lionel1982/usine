"""Artifacts are inspected BEFORE the package runs: no failed package, no wasted retry (12 of 31 failures on 23/12)."""
from __future__ import annotations

from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus


def _setup(u, state="uninspected", producer_status=TaskStatus.SUCCEEDED):
    t = u.engine.create_ticket("Méduse animée")
    u.engine.activate(t.id)
    u.artifacts.put_bytes("result/meduse.mp4", b"video bytes", ticket_id=t.id, metadata={"control_state": state})
    producer = Task(ticket_id=t.id, title="Produire", capability="media.video", status=producer_status)
    package = Task(ticket_id=t.id, title="Livrer", capability="deliver.package", depends_on=[producer.id],
                   params={"include": ["result"]})
    u.store.put(producer)
    u.engine.add_tasks(t.id, [package])
    u.engine.refresh(t.id)
    return t, producer, package


def _tasks(u, t, cap):
    return [x for x in u.store.find(Task, ticket_id=t.id) if x.capability == cap]


def test_uninspected_artifacts_get_a_review_before_the_package_runs(tmp_path):
    u = build(load(tmp_path))
    try:
        t, _, package = _setup(u)
        pkg = u.store.require(Task, package.id)
        review = _tasks(u, t, "review.panel")
        assert len(review) == 1 and review[0].params.get("preinspection") is True
        assert review[0].id in pkg.depends_on
        assert pkg.status == TaskStatus.PENDING  # it never ran, so it never failed
        assert review[0].status == TaskStatus.READY
        assert any(e.type == "packaging.preinspection" for e in u.store.events(ticket_id=t.id))
        assert u.store.require(type(t), t.id).status == TicketStatus.ACTIVE
    finally:
        u.close()


def test_validated_artifacts_package_directly(tmp_path):
    u = build(load(tmp_path))
    try:
        t, _, package = _setup(u, state="validated")
        assert u.store.require(Task, package.id).status == TaskStatus.READY
        assert not _tasks(u, t, "review.panel")
    finally:
        u.close()


def test_a_review_that_already_looked_is_not_repeated(tmp_path):
    u = build(load(tmp_path))
    try:
        t, _, package = _setup(u, state="inspected")
        assert u.store.require(Task, package.id).status == TaskStatus.READY  # the package refuses with its own reason
        assert not _tasks(u, t, "review.panel")
    finally:
        u.close()


def test_the_package_waits_while_a_producer_is_still_working(tmp_path):
    u = build(load(tmp_path))
    try:
        t, _, package = _setup(u, producer_status=TaskStatus.RUNNING)
        # (running producer: the package is not even ready) now add a rework still alive next to a finished producer
        done = Task(ticket_id=t.id, title="Fini", capability="media.video", status=TaskStatus.SUCCEEDED)
        rework = Task(ticket_id=t.id, title="Retoucher", capability="media.video", status=TaskStatus.RUNNING)
        late = Task(ticket_id=t.id, title="Livrer 2", capability="deliver.package", depends_on=[done.id],
                    params={"include": ["result"]}, status=TaskStatus.PENDING)
        for x in (done, rework, late):
            u.store.put(x)
        u.engine.refresh(t.id)
        assert u.store.require(Task, late.id).status == TaskStatus.PENDING
        assert not _tasks(u, t, "review.panel")
        assert u.store.require(Task, package.id).status == TaskStatus.PENDING
    finally:
        u.close()


def test_one_preventive_review_only_then_the_package_reports_its_own_refusal(tmp_path):
    u = build(load(tmp_path))
    try:
        t, _, package = _setup(u)
        review = _tasks(u, t, "review.panel")[0]
        review.status = TaskStatus.SUCCEEDED  # reviewed, nothing validated
        u.store.put(review)
        u.engine.refresh(t.id)
        assert u.store.require(Task, package.id).status == TaskStatus.READY
        assert len(_tasks(u, t, "review.panel")) == 1
    finally:
        u.close()


def test_a_recovery_review_that_never_ran_does_not_exhaust_the_recovery(tmp_path):
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Animation")
        u.engine.activate(t.id)
        video = Task(ticket_id=t.id, title="Vidéo", capability="media.video", status=TaskStatus.SUCCEEDED)
        refused = Task(ticket_id=t.id, title="Package", capability="deliver.package", depends_on=[video.id],
                       status=TaskStatus.FAILED,
                       status_reason="delivery blocked: relevant artifacts lack an accepted quality control: result/v.mp4=uninspected")
        dead_review = Task(ticket_id=t.id, title="Contrôle", capability="review.panel",
                           params={"recovery_package": True}, status=TaskStatus.FAILED, status_reason="ollama down")
        for x in (video, refused, dead_review):
            u.store.put(x)
        u.store.meta_set(f"packaging.recovery.attempts.{t.id}", 1)
        u.engine.refresh(t.id)
        assert not any(e.type == "packaging.recovery_exhausted" for e in u.store.events(ticket_id=t.id))
        assert any(x.status in (TaskStatus.READY, TaskStatus.PENDING) for x in _tasks(u, t, "review.panel"))
    finally:
        u.close()
