"""ART-003: the re-packaging after an accepted improvement contains the latest accepted artifact."""

from __future__ import annotations

import json
import time
import zipfile

from usine import improvements
from usine.adapters.base import RunContext
from usine.app import build
from usine.builtins import deliver
from usine.config import load
from usine.contracts import Task


def test_repackaging_after_accepted_improvement_ships_latest_accepted_artifact(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Une page à améliorer")
        app.engine.activate(ticket.id)
        app.artifacts.put_json("result/page.json", {"state": "v1"}, ticket_id=ticket.id,
                               metadata={"control_state": "accepted"})
        initial_ctx = RunContext(
            task=Task(ticket_id=ticket.id, title="Packager v1", capability="deliver.package",
                      params={"include": ["result"]}),
            inputs={}, run_id="run-package-v1", workdir=tmp_path, artifacts=app.artifacts,
            deadline=time.monotonic() + 60, settings=app.settings,
        )
        assert deliver.package(initial_ctx).outputs["version"] == 1
        proposal = improvements.propose(
            app.store, ticket.id, gap_key="page-layout", title="Corriger la mise en page", objective="Un rendu lisible",
            justification="La revue de la v1 a relevé une non-conformité", criticality="bloquante", required=True,
            task={"title": "Refaire la page", "capability": "media.image"},
        )
        improvements.arbitrate(app.store, ticket.id, [{"id": proposal["id"], "accepted": True, "reason": "exigé"}])
        tasks, row = improvements.schedule_accepted(app.store, ticket.id, after_task_id="verdict-1", round_=1)
        assert row["version"] == 2
        package = next(t for t in tasks if t["capability"] == "deliver.package")
        revised = app.artifacts.put_json("result/page.json", {"state": "v2 acceptée par Juge"}, ticket_id=ticket.id,
                                         metadata={"control_state": "accepted"})
        ctx = RunContext(
            task=Task.model_validate(package), inputs={}, run_id="run-package-v2",
            workdir=tmp_path, artifacts=app.artifacts, deadline=time.monotonic() + 60, settings=app.settings,
        )
        result = deliver.package(ctx)
        assert result.outputs["version"] == 2
        archive = app.artifacts.latest(ticket.id, "delivery.zip")
        assert archive is not None and archive.version == 2
        with zipfile.ZipFile(app.artifacts.path(archive)) as z:
            manifest = json.loads(z.read("DELIVERY.json"))
            content = json.loads(z.read("result/page.json").decode("utf-8"))
        [entry] = [f for f in manifest["files"] if f["path"] == "result/page.json"]
        assert entry["version"] == 2 and entry["artifact"] == revised.id
        assert content["state"] == "v2 acceptée par Juge"
    finally:
        app.close()
