"""ORCH-009/ORCH-002: retry a failed task with an edited prompt, without touching earlier runs."""

from __future__ import annotations

import pytest

from usine import attempts
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus
from usine.engine import GraphError


def test_retry_task_applies_only_explicitly_edited_existing_params(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Essai à corriger")
        task = Task(ticket_id=ticket.id, title="Rédiger", capability="text.generate", status=TaskStatus.FAILED,
                    attempts=2, params={"prompt": "ancienne consigne", "temperature": 0.4})
        app.store.put(task)
        out = app.engine.retry_task(task.id, by="test", params={"prompt": "nouvelle consigne"})
        assert out.status == TaskStatus.READY
        assert out.attempts == 0
        assert out.params["prompt"] == "nouvelle consigne"
        assert out.params["temperature"] == 0.4
        with pytest.raises(GraphError, match="unknown task params"):
            app.engine.retry_task(task.id, params={"injected": "x"})
    finally:
        app.close()


def test_failed_attempt_edit_retry_success_keeps_both_attempts_in_transcript(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Corriger une sortie")
        task = Task(ticket_id=ticket.id, title="Rédiger", capability="text.generate",
                    params={"prompt": "ancienne consigne"}, max_attempts=2)
        app.engine.add_tasks(ticket.id, [task])
        first = app.engine.start_run(task.id, "writer")
        app.engine.fail_run(first.id, "sortie invalide")
        app.engine.retry_task(task.id, by="test", params={"prompt": "nouvelle consigne"})
        second = app.engine.start_run(task.id, "writer")
        app.engine.complete_run(second.id)
        out = attempts.transcript(app.store, ticket.id, str(app.settings.home))
        assert [a["status"] for a in out["attempts"]] == ["failed", "succeeded"]
        assert [a["component_id"] for a in out["attempts"]] == ["writer", "writer"]
        assert out["attempts"][0]["error"] == "sortie invalide"
        assert app.store.require(Task, task.id).params["prompt"] == "nouvelle consigne"
    finally:
        app.close()
