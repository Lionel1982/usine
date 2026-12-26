"""ORCH-009: every run remains readable with its component, outcome, cost and log tail."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from usine import attempts
from usine.app import build
from usine.config import load
from usine.contracts import Run, RunStatus, Task, TaskStatus


def test_attempts_transcript_keeps_order_cost_and_error(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Essai transcriptible")
        task = Task(ticket_id=ticket.id, title="Générer", capability="text.generate", status=TaskStatus.FAILED, attempts=2)
        app.store.put(task)
        start = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
        for i, (status, error) in enumerate(((RunStatus.FAILED, "premiere erreur"), (RunStatus.FAILED, "seconde erreur"))):
            app.store.put(Run(ticket_id=ticket.id, task_id=task.id, component_id="writer", status=status,
                               started_at=start + timedelta(minutes=i), ended_at=start + timedelta(minutes=i, seconds=5),
                               error=error, log_tail=f"journal {i}", metrics={"prompt_tokens": 10, "output_tokens": 3}))
        out = attempts.transcript(app.store, ticket.id, str(app.settings.home))
        assert out["schema"] == "usine.attempts_transcript@1"
        assert out["attempt_count"] == 2
        assert [a["attempt"] for a in out["attempts"]] == [1, 2]
        assert out["attempts"][1]["error"] == "seconde erreur"
        assert out["attempts"][1]["log_tail"] == "journal 1"
        assert out["attempts"][1]["prompt_tokens"] == 10
        assert out["attempts"][1]["task_title"] == "Générer"
    finally:
        app.close()
