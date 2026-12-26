"""25/12 : une préparation d'impression en échec ne bloque ni l'assemblage ni la revue du modèle, et ne fait pas jeter le plan."""
from __future__ import annotations

from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus


def _figure_ticket(u, prepare_status=TaskStatus.FAILED):
    t = u.engine.create_ticket("Figurine d'une aventurière")
    u.engine.activate(t.id)
    plan = Task(ticket_id=t.id, title="Planifier", capability="plan.request", status=TaskStatus.SUCCEEDED)
    model = Task(ticket_id=t.id, title="Générer le modèle 3D", capability="media.workflow", status=TaskStatus.SUCCEEDED)
    check = Task(ticket_id=t.id, title="Vérifier le maillage", capability="3d.print.check", depends_on=[model.id], status=TaskStatus.SUCCEEDED)
    prep = Task(ticket_id=t.id, title="Préparer les fichiers", capability="3d.print.prepare", depends_on=[check.id], status=prepare_status,
                status_reason="timed out after 1500 seconds")
    pack = Task(ticket_id=t.id, title="Assembler le livrable", capability="deliver.package", depends_on=[prep.id])
    cmp_ = Task(ticket_id=t.id, title="Comparaison", capability="review.visual_compare", depends_on=[pack.id])
    for x in (plan, model, check, prep, pack, cmp_):
        u.store.put(x)
    u.engine.refresh(t.id)
    return t, prep, pack, cmp_


def test_a_failed_print_preparation_does_not_hold_back_the_packaging_or_the_review(tmp_path):
    u = build(load(tmp_path))
    try:
        t, prep, pack, cmp_ = _figure_ticket(u)
        assert u.store.require(Task, pack.id).status == TaskStatus.READY      # was BLOCKED : the model was never reviewed
        assert u.store.require(Task, cmp_.id).status == TaskStatus.PENDING     # waits for the packaging, not blocked
        assert u.store.require(type(t), t.id).status == TicketStatus.ACTIVE
    finally:
        u.close()


def test_the_model_is_kept_not_replanned_and_the_figure_does_not_count_as_done(tmp_path):
    u = build(load(tmp_path))
    try:
        t, prep, pack, cmp_ = _figure_ticket(u)
        for tid in (pack.id, cmp_.id):
            x = u.store.require(Task, tid)
            x.status = TaskStatus.SUCCEEDED
            u.store.put(x)
        u.engine.refresh(t.id)
        tasks = u.store.find(Task, ticket_id=t.id)
        assert not [x for x in tasks if x.capability == "plan.request" and x.params.get("replan")]      # no full replan
        assert u.store.require(Task, prep.id).status == TaskStatus.FAILED                              # kept as it failed
        assert u.store.require(type(t), t.id).status == TicketStatus.FAILED                            # never DONE without the preparation
        assert any(e.type == "print.failed_kept" for e in u.store.events(ticket_id=t.id))
    finally:
        u.close()


def test_other_failures_still_block_and_replan_as_before(tmp_path):
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Autre chose")
        u.engine.activate(t.id)
        model = Task(ticket_id=t.id, title="Modèle", capability="media.workflow", status=TaskStatus.FAILED)
        pack = Task(ticket_id=t.id, title="Assembler", capability="deliver.package", depends_on=[model.id])
        u.store.put(model)
        u.store.put(pack)
        u.engine.refresh(t.id)
        assert u.store.require(Task, pack.id).status == TaskStatus.BLOCKED
    finally:
        u.close()
