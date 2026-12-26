"""Case ticket: correction budget spent, verdict "reservations", latest files only "inspected", package refused,
every retry fails at once. Expected: the ticket ends non-conforming, the best files and the defects stay recoverable, it is never a
delivery, and a retry is refused while nothing changed."""
from __future__ import annotations

import io
import zipfile

import pytest

from usine import lifecycle as LC
from usine import nonconforming as NC
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus
from usine.engine import GraphError
from usine.outcome import is_deliverable


def _put(u, tid, name, version, state, data=b"x"):
    md = {"control_state": state}
    if state in ("validated", "inspected"):
        md = LC.transition({}, state, sha256="h")
    return u.artifacts.put_bytes(name, data * version, ticket_id=tid, metadata=md)


def _case(u):
    t = u.engine.create_ticket("Modele 3D d'apres photo")
    u.engine.activate(t.id)
    for v in (1, 2, 3):
        _put(u, t.id, "result/image_1.png", v, "validated")
    _put(u, t.id, "result/image_1.png", 4, "inspected")
    _put(u, t.id, "result/ComfyUI_00064.glb", 1, "validated")
    _put(u, t.id, "result/ComfyUI_00071.glb", 1, "inspected")
    verdict = Task(ticket_id=t.id, title="Verdict", capability="review.verdict", status=TaskStatus.SUCCEEDED,
                   outputs={"decision": "reservations", "round": 6, "upheld": [{"text": "le modele ne correspond pas a la photo"}]})
    package = Task(ticket_id=t.id, title="Rassembler", capability="deliver.package", status=TaskStatus.FAILED,
                   status_reason="delivery blocked: relevant artifacts lack an accepted quality control: result/image_1.png=inspected")
    review_done = Task(ticket_id=t.id, title="Controle", capability="review.panel", status=TaskStatus.SUCCEEDED,
                       params={"recovery_package": True})
    for x in (verdict, package, review_done):
        u.store.put(x)
    u.store.meta_set(f"packaging.recovery.attempts.{t.id}", 1)
    u.store.meta_set(f"packaging.recovery.reviews.{t.id}", 3)
    u.engine.refresh(t.id)
    return u.store.require(type(t), t.id), package


def test_budget_spent_ticket_ends_non_conforming_with_best_result(tmp_path):
    u = build(load(tmp_path))
    try:
        t, package = _case(u)
        assert t.status == TicketStatus.FAILED
        events = u.store.events(ticket_id=t.id)
        assert any(e.type == "ticket.nonconforming" for e in events)
        u.orchestrator._nonconforming_tick()
        bundle = u.artifacts.latest(t.id, NC.BUNDLE)
        assert bundle is not None and LC.state_of(bundle.metadata) == LC.PRODUCED
        assert not is_deliverable(bundle.name)  # never counted as a deliverable
        with zipfile.ZipFile(io.BytesIO(u.artifacts.path(bundle).read_bytes())) as z:
            names = set(z.namelist())
            assert {"DEFECTS.md", "MANIFEST.json", "result/image_1.png", "result/ComfyUI_00064.glb", "result/ComfyUI_00071.glb"} <= names
            text = z.read("DEFECTS.md").decode()
            assert "NON CONFORME" in text and "ne correspond pas a la photo" in text
            # the best version of image_1 is the latest VALIDATED one (v3), not the inspected v4
            assert z.read("result/image_1.png") == b"x" * 3
        assert u.artifacts.latest(t.id, "delivery.zip") is None
        assert u.store.meta_get(NC.QUEUE_KEY) == []
        u.orchestrator._nonconforming_tick()  # idempotent
        assert len(u.artifacts.versions(t.id, NC.BUNDLE)) == 1
    finally:
        u.close()


def test_retry_refused_while_nothing_changed_then_allowed_after_a_change(tmp_path):
    u = build(load(tmp_path))
    try:
        t, package = _case(u)
        with pytest.raises(GraphError, match="rien n'a chang"):
            u.engine.retry_task(package.id, by="usine (auto)")
        _put(u, t.id, "result/ComfyUI_00071.glb", 2, "produced")
        u.engine.retry_task(package.id, by="human")
        assert u.store.require(Task, package.id).status != TaskStatus.FAILED
    finally:
        u.close()


def test_reason_names_the_defects():
    task = Task(ticket_id="t", title="v", capability="review.verdict", status=TaskStatus.SUCCEEDED,
                outputs={"decision": "reservations", "round": 2, "upheld": [{"text": "trois pieds"}]})
    assert "trois pieds" in NC.reason_text([task])
