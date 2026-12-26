"""Analytics des temps de génération : classement des étapes, statistiques, version d'usine, route /api/timing."""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer

import pytest

from usine import timing_stats as ts
from usine.app import build
from usine.config import load
from usine.contracts import Run, RunStatus, Task
from usine.web import Api, make_handler

T0 = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize("title,cap,stage", [
    ("Understand the request and plan the work", "plan.request", "plan"),
    ("Générer les esquisses : trois poses du sujet", "media.image", "esquisses"),
    ("Générer l'image de l'objet seul, de face, sur fond uni (base du modèle 3D)", "media.image", "image_depart"),
    ("Générer le turnaround 4 vues (reference pour le modele 3D multi-vues)", "media.image", "planche_4_vues"),
    ("Générer le modèle 3D à partir de cette image", "media.workflow", "3d"),
    ("Gros plans texture", "media.image", "gros_plans"),
    ("Revue experte", "review.expert", "revue"),
    ("Packager le résultat final", "deliver.package", "livraison"),
    ("Mystère", "game.rules", "autre"),
])
def test_classement_des_etapes(title, cap, stage):
    assert ts.classify_stage(title, cap) == stage


def test_summarize_mediane_p90_max():
    s = ts.summarize([10, 20, 30, 40, 100])
    assert (s["n"], s["median"], s["mean"], s["max"]) == (5, 30.0, 40.0, 100.0)
    assert s["p90"] == 100.0
    assert ts.summarize([])["n"] == 0


def _run(task, start_min, dur_s, status=RunStatus.SUCCEEDED, comp="builtin.x"):
    s = T0 + timedelta(minutes=start_min)
    return Run(task_id=task.id, ticket_id=task.ticket_id, component_id=comp, status=status, started_at=s, ended_at=s + timedelta(seconds=dur_s))


def test_compute_par_etape_ticket_et_version():
    plan = Task(ticket_id="tkt_a", title="Understand the request", capability="plan.request")
    vues = Task(ticket_id="tkt_a", title="Turnaround 4 vues", capability="media.image")
    d3 = Task(ticket_id="tkt_a", title="Générer le modèle 3D", capability="media.workflow")
    tasks = {t.id: t for t in (plan, vues, d3)}
    runs = [_run(plan, 0, 30), _run(vues, 10, 120), _run(d3, 20, 300), _run(d3, 40, 50, status=RunStatus.FAILED)]
    versions = [(datetime(2026, 12, 26, 9, 0), "v26.12.26-0900"), (datetime(2026, 12, 26, 12, 0), "v26.12.26-1200")]
    out = ts.compute(runs, tasks, {}, versions=versions)
    assert out["n_runs"] == 3  # le run échoué est ignoré
    st = {r["stage"]: r for r in out["by_stage"]}
    assert st["planche_4_vues"]["median"] == 120.0 and st["3d"]["median"] == 300.0
    t = out["by_ticket"][0]
    assert t["compute_s"] == 450.0
    assert t["versions"] == ["v26.12.26-0900"]  # 10:00 UTC = 11:00 Paris, avant 12:00
    assert t["wall_s"] == 20 * 60 + 300  # du départ du plan à la fin de la 3D
    assert t["wait_s"] == t["wall_s"] - 450.0
    assert t["four_views_s"] == 10 * 60 + 120  # sans ticket connu : origine = premier départ
    assert t["to_3d_s"] == 20 * 60 + 300
    assert out["by_component"][0]["component"] == "builtin.x"


def test_filtre_since_et_ticket():
    a = Task(ticket_id="tkt_a", title="Revue", capability="review.expert")
    b = Task(ticket_id="tkt_b", title="Revue", capability="review.expert")
    tasks = {a.id: a, b.id: b}
    runs = [_run(a, 0, 5), _run(b, 100, 5)]
    assert ts.compute(runs, tasks, {}, ticket="tkt_b", versions=[])["n_runs"] == 1
    assert ts.compute(runs, tasks, {}, since=T0 + timedelta(minutes=50), versions=[])["n_runs"] == 1


def test_route_api_timing(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        tk = u.engine.create_ticket("Figurine test")
        t = Task(ticket_id=tk.id, title="Générer le modèle 3D", capability="media.workflow")
        u.store.put(t)
        u.store.put(_run(t, 0, 90))
        d = Api(u).timing(ticket=tk.id)
        assert d["n_runs"] == 1 and d["by_ticket"][0]["ticket"] == tk.id
        with pytest.raises(ValueError):
            Api(u).timing(since="pas-une-date")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            raw = urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/api/timing?ticket={tk.id}", timeout=10).read()
            assert json.loads(raw)["n_tickets"] == 1
        finally:
            srv.shutdown()
    finally:
        u.close() if hasattr(u, "close") else None
