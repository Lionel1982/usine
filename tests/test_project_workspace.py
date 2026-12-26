"""Projet récupérable : copie autonome, ZIP, point d'entrée servi, reprise sans régénération."""

from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from usine import followup, workspace
from usine.adapters.base import RunContext
from usine.app import build
from usine.builtins import planner
from usine.config import load
from usine.contracts import Artifact, Task, Ticket, TicketStatus
from usine.web import Api, make_handler


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    yield app
    app.close()


def delivered(u):
    t = u.engine.create_ticket("La dernière transmission")
    u.store.put(t.model_copy(update={"status": TicketStatus.DONE}))
    files = {
        "app/index.html": b"<!doctype html><link rel=stylesheet href=style.css><script src=logic.js></script>",
        "app/style.css": b"body { background: #07111f; }",
        "app/logic.js": b"function start() { return 'ok'; }\n",
        "app/tests/logic.test.js": b"assert.ok(true);\n",
        "app/verification/parcours_navigateur.cjs": b"console.log('ok');\n",
        "app/README.md": b"# Jeu\n\nOuvrir index.html.\n",
        "test-report.txt": b"8 tests passed\n",
        "result/01_depart.png": b"\x89PNG\r\n\x1a\n",
        "discovered/project/logic.js": b"copie technique de test\n",
        "preuves/reprise.md": b"rapport de reprise\n",
        "delivery.zip": b"PK-demo",
    }
    for name, data in files.items():
        u.artifacts.put_bytes(
            name, data, filename=Path(name).name, ticket_id=t.id,
            kind="image" if name.endswith(".png") else "text",
            mime="image/png" if name.endswith(".png") else None,
        )
    return t


def test_workspace_contains_real_sources_tests_entry_and_archive(u):
    t = delivered(u)
    info = workspace.ensure(u.store, u.artifacts, u.settings.home, t.id)
    assert info["available"] and info["entry_point"] == "index.html" and info["version"] == 1
    assert info["entry_url"] == f"/workspace/{t.id}/index.html"
    ws = Path(info["workspace"]["path"])
    assert (ws / "index.html").read_text(encoding="utf-8").startswith("<!doctype html>")
    assert (ws / "logic.js").read_text(encoding="utf-8").startswith("function start")
    assert (ws / "tests/logic.test.js").is_file()
    assert (ws / "verification/parcours_navigateur.cjs").is_file()
    assert (ws / "preuves/test-report.txt").is_file()
    assert (ws / "preuves/result/01_depart.png").read_bytes().startswith(b"\x89PNG")
    project = json.loads((ws / "PROJECT.json").read_text(encoding="utf-8"))
    assert project["project"]["ticket_id"] == t.id
    assert project["project"]["entry_point"] == "index.html"
    assert project["launch"]["tests"] == "node --test tests/logic.test.js"
    assert any(f["path"] == "logic.js" and f["kind"] == "project" for f in project["source_artifacts"])
    assert not (ws / "discovered").exists(), "les copies découvertes par les tests ne doivent pas polluer le projet"
    assert {"path", "url", "sha256", "artifact_id", "version"} <= set(info["files"][0])
    archive = u.store.require(Artifact, info["archive"]["artifact_id"])
    with zipfile.ZipFile(io.BytesIO(u.artifacts.path(archive).read_bytes())) as z:
        names = set(z.namelist())
    assert {"index.html", "logic.js", "tests/logic.test.js", "PROJECT.json", "LISEZ-MOI.txt", "preuves/test-report.txt", "preuves/result/01_depart.png"} <= names
    assert not any(n.startswith(("discovered/", "preuves/result/../")) for n in names)


def test_workspace_creation_is_idempotent_and_a_new_artifact_version_creates_v2(u):
    t = delivered(u)
    one = workspace.ensure(u.store, u.artifacts, u.settings.home, t.id)
    again = workspace.ensure(u.store, u.artifacts, u.settings.home, t.id)
    assert again["archive"]["artifact_id"] == one["archive"]["artifact_id"]
    archives = [a for a in u.store.find(Artifact, ticket_id=t.id) if a.name == workspace.ARCHIVE_NAME]
    assert len(archives) == 1

    ws1 = Path(one["workspace"]["path"])
    old_index = (ws1 / "index.html").read_bytes()
    u.artifacts.put_text("app/logic.js", "function start() { return 'v2'; }\n", filename="logic.js", ticket_id=t.id)
    two = workspace.ensure(u.store, u.artifacts, u.settings.home, t.id)
    assert two["version"] == 2 and two["archive"]["artifact_id"] != one["archive"]["artifact_id"]
    assert Path(two["workspace"]["path"]).name == "v2"
    assert ws1.is_dir() and (ws1 / "index.html").read_bytes() == old_index
    assert (Path(two["workspace"]["path"]) / "logic.js").read_text(encoding="utf-8").endswith("'v2'; }\n")
    assert len([a for a in u.store.find(Artifact, ticket_id=t.id) if a.name == workspace.ARCHIVE_NAME]) == 2


def test_workspace_route_serves_entry_and_assets_and_refuses_traversal(u):
    t = delivered(u)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + f"/api/tickets/{t.id}/project") as r:
            info = json.loads(r.read())
        assert info["available"] and info["archive"]["filename"].endswith(".zip")
        with urllib.request.urlopen(base + info["entry_url"]) as r:
            html = r.read().decode("utf-8")
            assert r.status == 200 and "logic.js" in html
        with urllib.request.urlopen(base + f"/workspace/{t.id}/style.css") as r:
            assert r.status == 200 and "background" in r.read().decode("utf-8")
        with urllib.request.urlopen(base + info["archive"]["url"]) as r:
            assert r.read().startswith(b"PK")
        with pytest.raises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(base + f"/workspace/{t.id}/%2e%2e/%2e%2e/secret.txt")
        assert caught.value.code == 404
    finally:
        httpd.shutdown()


def test_followup_keeps_project_sources_but_not_exports_or_discovered_copies(u):
    t = delivered(u)
    workspace.ensure(u.store, u.artifacts, u.settings.home, t.id)  # ajoute project.zip au ticket
    v2 = followup.start(u.engine, u.artifacts, t.id, "Reprends le jeu et améliore ses graphismes sans modifier son gameplay.")
    carried = followup.delivered_files(u.artifacts, v2.id)
    assert "app/index.html" in carried and "app/logic.js" in carried and "app/tests/logic.test.js" in carried
    assert "result/01_depart.png" in carried
    assert not [n for n in carried if n.startswith(("discovered/", "preuves/")) or n in ("project.zip", "delivery.zip", "test-report.txt")]
    (plan,) = u.store.find(Task, ticket_id=v2.id)
    assert plan.inputs["followup"] is True
    assert "The program is under app/." in plan.inputs["request"]
    assert "améliore ses graphismes" in plan.inputs["request"]


def test_an_interrupted_ticket_also_restarts_from_its_project_without_regeneration(u):
    t = delivered(u)
    u.store.put(t.model_copy(update={"status": TicketStatus.FAILED}))
    info = workspace.ensure(u.store, u.artifacts, u.settings.home, t.id)
    assert info["resume_action"] == "restart"
    made = Api(u).ticket_action(t.id, {"action": "restart", "text": "Reprends ce projet et améliore ses graphismes."})
    assert made["id"] != t.id and made["title"].startswith("v2")
    assert u.store.require(Ticket, made["id"]).status == TicketStatus.ACTIVE
    assert u.store.require(Ticket, t.id).status == TicketStatus.FAILED
    assert "app/index.html" in followup.delivered_files(u.artifacts, made["id"])


def test_the_followup_planner_does_not_offer_full_generation(u, monkeypatch):
    """Le prompt de reprise d'un programme retire software.generate du catalogue ; le plan reste une modification."""
    t = delivered(u)
    v2 = followup.start(u.engine, u.artifacts, t.id, "Reprends le jeu et améliore ses graphismes sans modifier son gameplay.")
    plan_task = next(x for x in u.store.find(Task, ticket_id=v2.id) if x.capability == "plan.request")
    seen = {}

    def fake_planner(ctx, role, prompt, schema, **kw):
        seen["prompt"] = prompt
        return {
            "title": "Améliorer les graphismes",
            "spec": "Modifier les graphismes sans changer le gameplay.",
            "acceptance": ["Le gameplay reste identique."],
            "unknowns": [],
            "recipe": "",
            "tasks": [{
                "key": "change", "title": "Modifier les graphismes", "capability": "software.change",
                "depends_on": [], "inputs": {}, "params": {"project": "app", "instruction": "Améliore les graphismes sans changer le gameplay."},
            }],
        }

    monkeypatch.setattr(planner, "ask_json", fake_planner)

    # Exécuter le vrai planificateur avec le catalogue réel de l'Usine, sans appeler de modèle.
    workdir = u.settings.home / "plan-test"
    workdir.mkdir(parents=True, exist_ok=True)
    ctx = RunContext(
        task=plan_task,
        inputs=dict(plan_task.inputs),
        run_id="run_plan_test",
        workdir=workdir,
        artifacts=u.artifacts,
        deadline=time.monotonic() + 30,
        settings=u.settings,
        catalogue=u.registry.catalogue(),
    )
    result = planner.plan(ctx)
    tasks = result.new_tasks or []
    assert any(x["capability"] == "software.change" for x in tasks), [x["capability"] for x in tasks]
    assert not any(x["capability"] == "software.generate" for x in tasks), [x["capability"] for x in tasks]
    assert "software.generate" not in seen.get("prompt", "").split("CAPABILITY CATALOGUE")[1].split("FOLLOW-UP RULE")[0]
