"""Figurines FIG09/FIG17/FIG18: the request names README.md, no step writes it, review then delivery refuse the ticket. The factory
now states a README from facts before the judge looks, without ever judging anything itself."""
from __future__ import annotations

from usine import readme as RM
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus
from usine.outcome import is_deliverable
from usine.review import _named_deliverables_defects


def _ticket(u, goal):
    t = u.engine.create_ticket("Figurine character")
    t.goal = goal
    u.store.put(t)
    return t


def test_readme_is_written_from_facts_and_clears_the_named_deliverable_defect(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket(u, "Figurine 3D. Livrables : figurine.glb, figurine.stl et README.md")
        u.artifacts.put_bytes("result/figurine.glb", b"glb", ticket_id=t.id)
        u.store.put(Task(ticket_id=t.id, title="Modeliser", capability="model3d.generate", status=TaskStatus.SUCCEEDED))
        art = RM.ensure(u.artifacts, t.id)
        assert art is not None and art.name == RM.README_NAME and is_deliverable(art.name)
        text = u.artifacts.read_text(art)
        assert "Figurine 3D. Livrables" in text and "Modeliser" in text and "result/figurine.glb" in text
        assert "Ce n'est pas un verdict" in text
        assert art.metadata["control_state"] == "uninspected"  # never validated by itself
        class Ctx:  # the review reads the latest files of the ticket
            pass
        ctx = Ctx()
        ctx.task = Task(ticket_id=t.id, title="x", capability="review.panel")
        ctx.artifacts = u.artifacts
        defects = [d["text"] for d in _named_deliverables_defects(ctx)]
        assert not any("README.md" in d for d in defects)
        assert any("figurine.stl" in d for d in defects)  # the other missing file stays a defect
    finally:
        u.close() if hasattr(u, "close") else None


def test_readme_is_idempotent_and_follows_the_facts(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket(u, "Figurine avec README.md")
        a = RM.ensure(u.artifacts, t.id)
        assert RM.ensure(u.artifacts, t.id).id == a.id  # same facts, no new version
        u.artifacts.put_bytes("result/figurine.glb", b"glb", ticket_id=t.id)
        b = RM.ensure(u.artifacts, t.id)
        assert b.version == a.version + 1 and "result/figurine.glb" in u.artifacts.read_text(b)
    finally:
        u.close() if hasattr(u, "close") else None


def test_no_readme_when_not_asked_or_when_a_step_wrote_one(tmp_path):
    u = build(load(tmp_path))
    try:
        t = _ticket(u, "Figurine simple")
        assert RM.ensure(u.artifacts, t.id) is None
        t2 = _ticket(u, "Appli avec README.md")
        u.artifacts.put_bytes("app/README.md", b"# mon readme", ticket_id=t2.id)
        assert RM.ensure(u.artifacts, t2.id) is None
        assert u.artifacts.latest(t2.id, RM.README_NAME) is None
    finally:
        u.close() if hasattr(u, "close") else None
