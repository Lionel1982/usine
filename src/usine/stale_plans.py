"""Un ticket en attente, pas encore démarré, ne garde pas un plan fait avant que l'usine apprenne (25/12).

Cas des bancs FIG17/18/20/25/26/27 : planifiés le 24/12 à 8h21, ils ont gardé jusqu'à l'exécution un plan et un choix de
workflow 3D périmés, alors que l'usine avait changé entre-temps. Avant de démarrer un ticket, on regarde si son plan est plus
ancien que le dernier apprentissage : redémarrage de l'usine (code neuf) ou réglage rechargé à chaud (`hot.py`).

Conditions, toutes nécessaires, pour refaire le plan :
  - le plan (`plan.request`) a réussi, et AUCUNE autre étape n'a démarré (rien de réussi, rien en cours, rien d'échoué) :
    on ne refait donc jamais un média réussi ;
  - le plan est plus ancien que le dernier apprentissage ;
  - aucune question n'a été posée au propriétaire sur ce ticket (un plan validé par une réponse reste tel quel) ;
  - le réglage `[plan] refresh_stale = true` (par défaut).
Les étapes en attente sont annulées (raison écrite) et une nouvelle étape `plan.request` est ajoutée, sans la mémoire des plans
(sinon l'ancien plan serait resservi). Une seule fois par apprentissage : le nouveau plan est plus récent que lui.
"""

from __future__ import annotations

import logging
from typing import Any

from .contracts import Decision, Task, TaskStatus, Ticket, TicketStatus

log = logging.getLogger("usine.stale_plans")
MAX_PER_TICK = 2
_MARKERS = ("replan", "alternate_pattern", "replan_from_pattern", "compare_attempt", "keep_media", "refresh_plan", "no_plan_memory")
_LIVE = (TaskStatus.PENDING, TaskStatus.READY)


def learned_at(home: Any) -> float:
    """Instant (epoch) du dernier apprentissage : le plus récent du démarrage du processus et du dernier réglage rechargé."""
    from . import hot, restart_pending

    return max(restart_pending.STARTED, hot.state(home).last_change)


def stale_ticket(tasks: list[Task], learned: float) -> Task | None:
    """La tâche `plan.request` périmée du ticket, ou None si le plan doit rester (voir les conditions ci-dessus)."""
    plans = [x for x in tasks if x.capability == "plan.request"]
    if not plans or any(x.status != TaskStatus.SUCCEEDED for x in plans):
        return None
    others = [x for x in tasks if x.capability != "plan.request"]
    if not others or any(x.status not in _LIVE for x in others):
        return None
    last = max(plans, key=lambda x: x.updated_at)
    return last if last.updated_at.timestamp() < learned else None


def tick(orch: Any) -> int:
    """Appelé par l'orchestrateur avant de choisir les tâches à lancer. Renvoie le nombre de tickets re-planifiés. Ne lève jamais."""
    try:
        s = orch.settings
        if s is None or not getattr(s.plan, "refresh_stale", True):
            return 0
        learned = learned_at(s.home)
        engine, store, done = orch.engine, orch.engine.store, 0
        for t in store.find(Ticket, status=TicketStatus.ACTIVE, limit=200):
            if done >= MAX_PER_TICK:
                break
            tasks = store.find(Task, ticket_id=t.id)
            first = stale_ticket(tasks, learned)
            if first is None or store.find(Decision, ticket_id=t.id, limit=1):
                continue
            with store.transaction():
                for x in tasks:
                    if x.status in _LIVE and x.capability != "plan.request":
                        engine._set_task(x, TaskStatus.CANCELLED, "plan remplacé : l'usine a appris depuis la planification (réglages ou code)")
            fresh = Task(
                ticket_id=t.id, title="Plan the work again (the factory learned since the first plan)", capability="plan.request",
                inputs=dict(first.inputs),
                params={**{k: v for k, v in first.params.items() if k not in _MARKERS}, "refresh_plan": True, "no_plan_memory": True},
                priority=0,
            )
            engine.add_tasks(t.id, [fresh], created_by="engine", reason="plan older than the last learning: new plan before starting")
            engine.bus.emit("plan.refreshed", "plan refait avant de démarrer : l'usine a appris depuis la planification", ticket_id=t.id)
            done += 1
        return done
    except Exception:
        log.warning("stale plan tick failed", exc_info=True)
        return 0
