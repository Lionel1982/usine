"""The Overview API exposes `triage` and `gpu_state` next to the existing keys (16 Dec 2026).

No existing key is removed or renamed: the page keeps working while it moves to the new blocks.
"""

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from usine.app import build
from usine.config import load
from usine.web import Api, make_handler


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield u, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    u.close()


def get(base, path):
    with urllib.request.urlopen(base + path) as r:
        return json.loads(r.read())


def post(base, path, body):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def test_the_overview_of_an_idle_factory_says_there_is_nothing_to_do(srv):
    u, base = srv
    o = get(base, "/api/overview")
    assert o["triage"]["level"] == "ok" and o["triage"]["items"] == []
    assert o["gpu_state"]["state"] in ("free", "busy", "unknown", "media", "reserved", "bench")


def test_existing_keys_are_all_still_there(srv):
    u, base = srv
    o = get(base, "/api/overview")
    for key in ("tickets_by_status", "running", "decisions", "problems", "artifacts", "resources", "active_tickets", "code", "gpu", "deliveries", "special", "bench", "role_bench", "queue"):
        assert key in o, key


def test_overview_and_ticket_list_count_more_than_200_tickets(srv):
    from usine.contracts import Ticket, TicketStatus

    u, base = srv
    for i in range(205):
        u.store.put(Ticket(id=f"tkt_mass_{i:04d}", title=f"ticket {i}", status=TicketStatus.DONE))
    o = Api(u).overview()
    rows = get(base, "/api/tickets?resume=1")
    assert sum(o["tickets_by_status"].values()) >= 205
    assert sum(1 for row in rows if row["id"].startswith("tkt_mass_")) == 205


def test_a_failed_task_and_what_it_blocks_become_one_triage_item(srv):
    from usine.contracts import Task

    u, base = srv
    t = post(base, "/api/requests", {"text": "Make a dashboard from my CSV"})["ticket"]
    a = Task(ticket_id=t["id"], title="Repair after failed test", capability="software.repair", max_attempts=1)
    b = Task(ticket_id=t["id"], title="Run the tests again", capability="software.test", depends_on=[a.id])
    u.engine.add_tasks(t["id"], [a, b])
    u.engine.fail_run(u.engine.start_run(a.id, "builtin.software-repairer").id, "boom", failure_kind="component")
    o = get(base, "/api/overview")
    items = [i for i in o["triage"]["items"] if i["kind"] == "task_failed"]
    assert len(items) == 1 and items[0]["title"] == "Repair after failed test" and items[0]["blocked_count"] == 1
    assert o["triage"]["level"] == "problem"


def test_an_abandoned_version_does_not_stay_a_broken_subject(srv):
    """« Annuler tout et recommencer » laisse v1 en pause avec sa tâche en échec pour l'historique.
    Cette ancienne version ne doit plus compter dans les sujets en panne de la vue d'ensemble,
    ni dans les sujets vivants : la v2 l'a remplacée."""
    from usine import followup
    from usine.contracts import Task, Ticket, TicketStatus

    u, _ = srv
    old = u.engine.create_ticket("v1 ancienne branche")
    u.store.put(u.store.require(Ticket, old.id).model_copy(update={"status": TicketStatus.PAUSED}))
    u.store.put(
        Task(ticket_id=old.id, title="étape en panne", capability="text.generate", status="failed", status_reason="boom")
    )
    current = u.engine.create_ticket("v2 branche courante")
    u.store.put(u.store.require(Ticket, current.id).model_copy(update={"status": TicketStatus.DONE}))
    u.store.meta_set(followup.ABANDONED, {old.id: {"at": "2026-12-22T00:00:00Z", "by": current.id, "note": "restart"}})

    o = Api(u).overview()

    assert old.id not in {p["ticket_id"] for p in o["problems"]}
    assert old.id not in {s["ticket_id"] for s in o["special"]}
    assert old.id not in {a["id"] for a in o["active_tickets"]}
    assert all(i.get("ticket_id") != old.id for i in o["triage"]["items"])
    assert o["triage"]["level"] == "ok"


def test_a_comfy_job_unknown_to_the_factory_is_flagged_external(srv):
    import os
    import time

    from usine import web
    from usine.builtins import comfy

    u, _base = srv
    raw = {"ticket_id": "tkt_essai_controle", "titre": "Essai du contrôle visuel", "sorte": "video",
           "maj": time.time(), "pid": os.getpid(), "etape": "plan 1 : image (Qwen)"}
    comfy.busy_file().write_text(json.dumps(raw), encoding="utf-8")
    out = web._annotate_media(raw, u.store)
    assert out["externe"] is True and "programme extérieur" in out["raison"] and "Essai du contrôle visuel" in out["raison"]
    t = u.engine.create_ticket("Vrai ticket de l'usine")
    raw["ticket_id"] = t.id
    assert web._annotate_media(raw, u.store)["externe"] is False
    # laisser le fichier marqueur nettoyé pour les autres tests de ce module
    comfy.busy_file().unlink(missing_ok=True)


def test_waiting_tickets_name_the_outside_holder(srv):
    from usine import web
    from usine.contracts import Task, TaskStatus, Ticket

    u, _ = srv
    t = Ticket(title="B02A06", status="active")
    task = Task(ticket_id=t.id, title="Comprendre", capability="plan.request", status=TaskStatus.READY)
    why = "yielding the GPU: l'usine fabrique une vidéo dans ComfyUI (Essai du contrôle visuel : plan 1 sur 1, plan 1 : image (Qwen))"
    st = web._special_state(t, [task], set(), {task.id: why}, {}, external_holder="Essai du contrôle visuel")
    assert st["state"] == "waiting_gpu"
    assert "Essai du contrôle visuel" in st["state_reason"] and "programme extérieur" in st["state_reason"]
    st2 = web._special_state(t, [task], set(), {task.id: "« B02A06 » (priorité 1) garde la carte jusqu'à sa fin"}, {},
                             external_holder="Essai du contrôle visuel")
    assert "Essai du contrôle visuel" in st2["state_reason"] and "programme extérieur" in st2["state_reason"]
