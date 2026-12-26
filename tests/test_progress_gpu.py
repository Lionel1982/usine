"""Avancement et charge GPU affichés sur les cartes d'étape de la fiche d'un ticket."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from usine import tracking
from usine.app import build
from usine.config import load
from usine.contracts import Run, RunStatus, Task, TaskStatus
from usine.web import Api


def _running_task(status=TaskStatus.RUNNING):
    return Task(ticket_id="tkt_demo", title="Comprendre la demande", capability="plan.request", status=status)


def _run(task, seconds_ago: float = 60.0):
    return Run(
        task_id=task.id,
        ticket_id=task.ticket_id,
        component_id="builtin.planner",
        status=RunStatus.RUNNING,
        started_at=datetime.now(UTC) - timedelta(seconds=seconds_ago),
    )


def test_le_compteur_du_composant_prime_sur_la_moyenne():
    t = _running_task()
    r = _run(t, 60)
    e = tracking.estimate_progress(t, r, {"done": 2, "total": 10, "eta_s": 90}, average_s=999)
    assert e == {"eta_s": 90.0, "percent": 20}


def test_sans_compteur_la_moyenne_observee_donne_l_avancement_et_le_temps_restant():
    t = _running_task()
    r = _run(t, 60)
    e = tracking.estimate_progress(t, r, None, average_s=240, at=datetime.now(UTC))
    assert e["percent"] == 25
    assert e["eta_s"] == pytest.approx(180, abs=0.2)


def test_une_etape_qui_depasse_son_temps_moyen_reste_en_cours_sans_etre_figee():
    t = _running_task()
    r = _run(t, 60)
    e = tracking.estimate_progress(t, r, {"done": 0, "total": 4}, average_s=20, at=datetime.now(UTC))
    assert e["eta_s"] == 0.0
    assert e["percent"] == 0  # le compteur du composant reste la référence


def test_sans_aucune_information_l_interface_reste_indeterminee():
    t = _running_task()
    r = _run(t, 60)
    assert tracking.estimate_progress(t, r, None, average_s=None) == {"eta_s": None, "percent": None}
    # une étape finie n'a ni compte à rebours ni barre de progression
    done = _running_task(TaskStatus.SUCCEEDED)
    assert tracking.estimate_progress(done, r, {"done": 1, "total": 1, "eta_s": 0}, average_s=20) == {"eta_s": None, "percent": None}


def test_la_fiche_ticket_porte_le_besoin_gpu_de_chaque_etape_et_les_reservations(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        t = u.engine.create_ticket("Estimation")
        u.engine.activate(t.id)
        task = Task(ticket_id=t.id, title="Comprendre la demande", capability="plan.request", status=TaskStatus.RUNNING)
        u.store.put(task)
        u.store.put(_run(task, 60))

        rows = tracking.executions(u.store, u.registry, u.settings.home, t.id)
        row = next(x for x in rows if x["task_id"] == task.id)
        assert row["gpu_vram_mb"] == 12000  # empreinte du builtin.planner dans le registre
        assert {"eta_s", "percent", "progress"} <= set(row)

        data = Api(u).ticket(t.id)
        assert data["resources"]["gpu_vram_mb"]["total"] >= 0
        assert "leases" in data["resources"]
        assert next(x for x in data["executions"] if x["task_id"] == task.id)["gpu_vram_mb"] == 12000
    finally:
        u.close()
