"""Un ticket en attente, non démarré, est re-planifié si l'usine a appris depuis son plan ; jamais un ticket commencé."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from usine import hot, stale_plans
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus


def _ticket(u, others, plan_age_s=3600):
    t = u.engine.create_ticket("Figurine")
    u.engine.activate(t.id)
    plan = Task(ticket_id=t.id, title="Plan", capability="plan.request", status=TaskStatus.SUCCEEDED)
    plan.updated_at = datetime.now(UTC) - timedelta(seconds=plan_age_s)
    u.store.put(plan)
    made = []
    for cap, status in others:
        x = Task(ticket_id=t.id, title=cap, capability=cap, status=status)
        u.store.put(x)
        made.append(x)
    return t, made


class _Orch:
    def __init__(self, u):
        self.settings, self.engine = u.settings, u.engine


def test_unstarted_ticket_planned_before_learning_is_planned_again(tmp_path):
    u = build(load(tmp_path / "home"))
    try:
        t, made = _ticket(u, [("media.image", TaskStatus.READY), ("media.workflow", TaskStatus.PENDING)])
        hot.state(u.settings.home).last_change = datetime.now(UTC).timestamp()  # un réglage vient d'être rechargé
        assert stale_plans.tick(_Orch(u)) == 1
        tasks = u.store.find(Task, ticket_id=t.id)
        assert all(x.status == TaskStatus.CANCELLED for x in tasks if x.id in {m.id for m in made})
        fresh = [x for x in tasks if x.capability == "plan.request" and x.params.get("refresh_plan")]
        assert len(fresh) == 1 and fresh[0].params["no_plan_memory"] is True
        assert stale_plans.tick(_Orch(u)) == 0  # une seule fois : le nouveau plan n'est pas encore fini, rien d'autre à annuler
    finally:
        u.close()


def test_started_or_decided_or_disabled_tickets_keep_their_plan(tmp_path):
    u = build(load(tmp_path / "home"))
    try:
        hot.state(u.settings.home).last_change = datetime.now(UTC).timestamp()
        t1, _ = _ticket(u, [("media.image", TaskStatus.SUCCEEDED), ("media.workflow", TaskStatus.READY)])  # un média déjà réussi
        t2, _ = _ticket(u, [("media.image", TaskStatus.RUNNING)])
        t3, _ = _ticket(u, [("media.image", TaskStatus.READY)], plan_age_s=-3600)  # plan plus récent que l'apprentissage
        assert stale_plans.tick(_Orch(u)) == 0
        for t in (t1, t2, t3):
            assert not [x for x in u.store.find(Task, ticket_id=t.id) if x.params.get("refresh_plan")]
        t4, _ = _ticket(u, [("media.image", TaskStatus.READY)])
        u.settings.plan.refresh_stale = False
        assert stale_plans.tick(_Orch(u)) == 0
    finally:
        u.close()
