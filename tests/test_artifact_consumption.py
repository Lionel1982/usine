"""ART-001: runs record the typed artifacts their inputs actually consumed."""

from __future__ import annotations

from usine import attempts
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus


def test_start_run_snapshots_referenced_input_artifact_with_version_and_hash(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Une chaîne typée")
        art = app.artifacts.put_json("model.json", {"kind": "model"}, ticket_id=ticket.id)
        source = Task(ticket_id=ticket.id, title="Construire", capability="model.generate",
                      status=TaskStatus.SUCCEEDED, outputs={"files": [art.id]}, artifact_ids=[art.id])
        target = Task(ticket_id=ticket.id, title="Consommer", capability="render.multiview",
                      status=TaskStatus.READY, depends_on=[source.id],
                      inputs={"glb": {"from_task": source.id, "key": "files"}})
        app.store.put(source)
        app.store.put(target)
        run = app.engine.start_run(target.id, "renderer")
        assert run.input_artifacts == [{
            "id": art.id, "name": "model.json", "version": art.version, "kind": "json", "sha256": art.sha256,
        }]
        out = attempts.transcript(app.store, ticket.id, str(app.settings.home))
        assert out["attempts"][0]["input_artifacts"] == run.input_artifacts
    finally:
        app.close()
