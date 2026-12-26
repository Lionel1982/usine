"""Unified ticket proof dossier for PLAN-001/004/005, ORCH-001/002/003/007/009 and ART-001."""

from __future__ import annotations

from datetime import UTC, datetime

from usine import proof
from usine.app import build
from usine.config import load
from usine.contracts import Run, RunStatus, Task, TaskStatus


def test_ticket_proof_combines_verification_artifacts_attempts_and_costs(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        t = app.engine.create_ticket("Demande de preuve", unknowns=["point à clarifier"], acceptance=["Le livrable s'ouvre"])
        task = Task(ticket_id=t.id, title="Écrire", capability="software.generate", status=TaskStatus.FAILED, attempts=2)
        app.engine.store.put(task)
        for i in range(2):
            app.engine.store.put(Run(ticket_id=t.id, task_id=task.id, component_id="builtin.software-generator", status=RunStatus.FAILED,
                                       started_at=datetime(2026, 12, 22, 9, i, tzinfo=UTC),
                                       ended_at=datetime(2026, 12, 22, 9, i, 5, tzinfo=UTC),
                                       metrics={"prompt_tokens": 10, "output_tokens": 5, "duration_s": 5}))
        out = proof.ticket_proof(app.store, t.id, str(app.settings.home))
        assert out["schema"] == "usine.ticket_proof@1"
        assert out["verification"]["verified_done"] is False
        assert out["verification"]["criteria_required_total"] == 0
        assert out["unknowns"] == ["point à clarifier"]
        assert out["steps"][0]["cost"]["attempts"] == 2
        assert "task_artifact_reference_missing" not in out["warnings"]
    finally:
        app.close()
