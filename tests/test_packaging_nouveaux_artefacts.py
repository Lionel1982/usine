"""24/12 (ticket): artifacts produced AFTER a first quality control get their own control.

The recovery counters were per ticket, so an improvement round that produced new uninspected artifacts made the
ticket fail instead of being inspected. The fingerprint of the artifacts a control covered is kept in the meta.
"""
from __future__ import annotations

from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus

REFUSAL = "delivery blocked: relevant artifacts lack an accepted quality control: result/image_1.png=uninspected"


def _ticket_after_first_control(u):
    """A package was refused (A uninspected), the recovery review ran; the control covered result/a.png@1."""
    t = u.engine.create_ticket("Méduse bioluminescente")
    u.engine.activate(t.id)
    u.artifacts.put_bytes("result/a.png", b"a", ticket_id=t.id)
    video = Task(ticket_id=t.id, title="Produire", capability="media.video", status=TaskStatus.SUCCEEDED)
    package = Task(ticket_id=t.id, title="Livrer", capability="deliver.package", depends_on=[video.id],
                   status=TaskStatus.FAILED, status_reason=REFUSAL)
    u.store.put(video)
    u.store.put(package)
    u.engine.refresh(t.id)
    review = next(x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "review.panel")
    review.status = TaskStatus.SUCCEEDED
    u.store.put(review)
    return t


def _new_failed_package(u, t):
    p = Task(ticket_id=t.id, title="Livrer (après contrôle)", capability="deliver.package",
             status=TaskStatus.FAILED, status_reason=REFUSAL)
    u.store.put(p)
    u.engine.refresh(t.id)
    return p


def _reviews(u, t):
    return [x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "review.panel"]


def test_new_uninspected_artifacts_after_a_control_get_a_new_control(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket_after_first_control(u)
        assert u.store.meta_get(f"packaging.recovery.reviews.{t.id}") == 1
        assert u.store.meta_get(f"packaging.recovery.covered.{t.id}") == ["result/a.png@1"]
        # the improvement round produced new, never inspected artifacts (new file, new version of a covered one)
        u.artifacts.put_bytes("result/image_1.png", b"v1", ticket_id=t.id)
        u.artifacts.put_bytes("result/a.png", b"a2", ticket_id=t.id)
        _new_failed_package(u, t)
        assert len(_reviews(u, t)) == 2
        assert u.store.require(type(t), t.id).status == TicketStatus.ACTIVE
        assert not any(e.type == "packaging.recovery_exhausted" for e in u.store.events(ticket_id=t.id))
        assert u.store.meta_get(f"packaging.recovery.reviews.{t.id}") == 2
    finally:
        u.close()


def test_the_same_artifacts_as_the_last_control_still_fail_clearly(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket_after_first_control(u)
        _new_failed_package(u, t)
        assert len(_reviews(u, t)) == 1
        assert u.store.require(type(t), t.id).status == TicketStatus.FAILED
        assert any(e.type == "packaging.recovery_exhausted" for e in u.store.events(ticket_id=t.id))
    finally:
        u.close()


def test_the_number_of_controls_per_ticket_is_capped_at_three(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket_after_first_control(u)
        for i in range(2):  # controls 2 and 3
            u.artifacts.put_bytes(f"result/new_{i}.png", b"x", ticket_id=t.id)
            _new_failed_package(u, t)
            for r in _reviews(u, t):
                if r.status != TaskStatus.SUCCEEDED:
                    r.status = TaskStatus.SUCCEEDED
                    u.store.put(r)
        assert len(_reviews(u, t)) == 3
        u.artifacts.put_bytes("result/new_9.png", b"x", ticket_id=t.id)
        _new_failed_package(u, t)
        assert len(_reviews(u, t)) == 3
        assert u.store.require(type(t), t.id).status == TicketStatus.FAILED
    finally:
        u.close()


def test_the_preventive_gate_reviews_new_artifacts_after_a_control(tmp_path):
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Méduse")
        u.engine.activate(t.id)
        u.artifacts.put_bytes("result/a.mp4", b"a", ticket_id=t.id)
        producer = Task(ticket_id=t.id, title="Produire", capability="media.video", status=TaskStatus.SUCCEEDED)
        package = Task(ticket_id=t.id, title="Livrer", capability="deliver.package", depends_on=[producer.id],
                       params={"include": ["result"]})
        u.store.put(producer)
        u.engine.add_tasks(t.id, [package])
        u.engine.refresh(t.id)
        assert len(_reviews(u, t)) == 1  # first preventive review, covers a.mp4@1
        review = _reviews(u, t)[0]
        review.status = TaskStatus.SUCCEEDED
        u.store.put(review)
        # the same artifacts: no second review (existing behaviour)
        u.engine.refresh(t.id)
        assert len(_reviews(u, t)) == 1
        # an improvement round then produced a new artifact; a fresh package waits for inspection
        u.artifacts.put_bytes("result/b.glb", b"b", ticket_id=t.id)
        late = Task(ticket_id=t.id, title="Livrer 2", capability="deliver.package", depends_on=[producer.id],
                    params={"include": ["result"]})
        u.engine.add_tasks(t.id, [late])
        u.engine.refresh(t.id)
        assert len(_reviews(u, t)) == 2
        assert u.store.require(Task, late.id).status == TaskStatus.PENDING
    finally:
        u.close()
