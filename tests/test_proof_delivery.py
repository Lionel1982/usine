"""ART-004: criteria and artifacts are checked against the latest delivery manifest."""

from __future__ import annotations

import io
import json
import zipfile

from usine import meta, proof
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus


def _delivery(app, ticket_id: str, artifacts: list) -> None:
    buffer = io.BytesIO()
    files = [{"path": a.name, "artifact": a.id, "version": a.version, "sha256": a.sha256} for a in artifacts]
    with zipfile.ZipFile(buffer, "w") as archive:
        for art in artifacts:
            archive.writestr(art.name, app.artifacts.read_text(art))
        archive.writestr("DELIVERY.json", json.dumps({"ticket_id": ticket_id, "files": files}))
    app.artifacts.put_bytes("delivery.zip", buffer.getvalue(), filename="delivery.zip",
                            ticket_id=ticket_id, kind="file", mime="application/zip")


def test_proof_marks_artifacts_in_delivery_and_warns_for_missing_ones(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Une page à livrer")
        included = app.artifacts.put_json("result/page.json", {"ok": True}, ticket_id=ticket.id)
        excluded = app.artifacts.put_json("result/brouillon.json", {"ok": False}, ticket_id=ticket.id)
        _delivery(app, ticket.id, [included])
        task = Task(ticket_id=ticket.id, title="Écrire", capability="software.generate", status=TaskStatus.SUCCEEDED,
                    criterion_ids=["crit_in", "crit_out"], artifact_ids=[included.id, excluded.id])
        app.store.put(task)
        app.store.meta_set(meta.GOAL_KEY.format(tid=ticket.id), {
            "schema": meta.SCHEMA_GOAL, "ticket_id": ticket.id,
            "success_criteria": [
                {"id": "crit_in", "text": "Le résultat livré est présent", "required": True, "status": "satisfied", "evidence_ids": [included.id]},
                {"id": "crit_out", "text": "Le brouillon ne devait pas partir", "required": True, "status": "satisfied", "evidence_ids": [excluded.id]},
            ],
        })
        out = proof.ticket_proof(app.store, ticket.id, str(app.settings.home))
        assert out["delivery"]["readable"] is True and out["delivery"]["files"] == 1
        by_id = {a["id"]: a for a in out["artifacts"]}
        assert by_id[included.id]["in_delivery"] is True and by_id[excluded.id]["in_delivery"] is False
        assert out["criteria"][0]["delivered_artifacts"] == ["result/page.json"]
        assert out["criteria"][1]["artifacts_not_delivered"] == ["result/brouillon.json"]
        assert "criterion_artifact_not_delivered" in out["warnings"]
    finally:
        app.close()
