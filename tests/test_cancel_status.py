"""AVENTURIERE PIXAL3D production reelle 2 (25/12): a person cancelled the redo step, the review that waited on it stayed blocked,
the ticket ended FAILED "no task can progress" and the model finished afterwards was never judged. A person's cancel is not a
failure: the review judges what exists, and when nothing else can move the ticket is INTERRUPTED (its own status), resumable."""
from __future__ import annotations

from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus
from usine.outcome import classify


def _ticket(u):
    t = u.engine.create_ticket("Figurine")
    u.engine.activate(t.id)
    return t


def _task(u, tid, title, cap, status, deps=(), reason=""):
    x = Task(ticket_id=tid, title=title, capability=cap, status=status, depends_on=list(deps), status_reason=reason)
    u.store.put(x)
    return x


def test_review_waiting_on_a_step_cancelled_by_a_person_judges_what_exists(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket(u)
        made = _task(u, t.id, "Modele", "media.workflow", TaskStatus.SUCCEEDED)
        redo = _task(u, t.id, "Refaire", "media.workflow", TaskStatus.CANCELLED, [made.id], "cancelled by web")
        panel = _task(u, t.id, "Controle", "review.panel", TaskStatus.PENDING, [redo.id])
        u.engine.refresh(t.id)
        assert u.store.require(Task, panel.id).status == TaskStatus.READY
        assert u.store.require(type(t), t.id).status == TicketStatus.ACTIVE
    finally:
        pass


def test_already_blocked_review_is_revived_and_the_failed_ticket_resumes(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket(u)
        made = _task(u, t.id, "Modele", "media.workflow", TaskStatus.SUCCEEDED)
        redo = _task(u, t.id, "Refaire", "media.workflow", TaskStatus.CANCELLED, [made.id], "cancelled by web")
        panel = _task(u, t.id, "Controle", "review.panel", TaskStatus.BLOCKED, [redo.id], "dependency 'Refaire' is cancelled")
        later = _task(u, t.id, "Rassembler", "deliver.package", TaskStatus.BLOCKED, [panel.id], "dependency 'Controle' is blocked")
        u.engine._set_ticket_status(t.id, TicketStatus.FAILED, "no task can progress")
        u.engine.refresh(t.id)
        assert u.store.require(Task, panel.id).status == TaskStatus.READY
        assert u.store.require(Task, later.id).status == TaskStatus.PENDING
        assert u.store.require(type(t), t.id).status == TicketStatus.ACTIVE
    finally:
        pass


def test_nothing_failed_but_a_person_stopped_a_step_gives_interrupted_not_failed(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket(u)
        made = _task(u, t.id, "Image", "media.image", TaskStatus.SUCCEEDED)
        stopped = _task(u, t.id, "Modele 3D", "media.workflow", TaskStatus.CANCELLED, [made.id], "cancelled by web")
        _task(u, t.id, "Preparer", "3d.print.prepare", TaskStatus.PENDING, [stopped.id])
        got = u.engine.refresh(t.id)
        assert got.status == TicketStatus.INTERRUPTED
        out = classify("interrupted", deliverables={})
        assert out["outcome"] == "in_progress" and not out["success"] and "interrompu" in out["reason"]
        # resuming the stopped step puts the ticket back at work
        u.engine.retry_task(stopped.id)
        assert u.store.require(type(t), t.id).status == TicketStatus.ACTIVE
    finally:
        pass


def test_a_real_failure_stays_failed_even_if_a_step_was_cancelled(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket(u)
        _task(u, t.id, "Image", "media.image", TaskStatus.FAILED, reason="ComfyUI: boom")
        stopped = _task(u, t.id, "Modele 3D", "media.workflow", TaskStatus.CANCELLED, [], "cancelled by web")
        _task(u, t.id, "Preparer", "3d.print.prepare", TaskStatus.BLOCKED, [stopped.id], "dependency 'Modele 3D' is cancelled")
        assert u.engine.refresh(t.id).status == TicketStatus.FAILED
    finally:
        pass


def test_a_step_replaced_by_a_new_plan_is_not_a_person_cancel(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket(u)
        old = _task(u, t.id, "Ancien", "media.workflow", TaskStatus.CANCELLED, [], "replaced by a new plan (failed: x)")
        panel = _task(u, t.id, "Controle", "review.panel", TaskStatus.PENDING, [old.id])
        u.engine.refresh(t.id)
        assert u.store.require(Task, panel.id).status == TaskStatus.BLOCKED  # unchanged behaviour
    finally:
        pass
