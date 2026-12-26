"""A run replayed after a crash or a restart changes nothing the second time and never counts as an attempt."""
from __future__ import annotations

from types import SimpleNamespace

from usine import lifecycle as LC
from usine.app import build
from usine.config import load
from usine.contracts import Artifact, Run, RunStatus, Task, TaskStatus
from usine.orchestrator import Orchestrator


def test_same_verdict_on_same_file_is_recorded_once():
    md = LC.transition({}, LC.VALIDATED, sha256="h", by="t1", run="r1")
    again = LC.transition(md, LC.VALIDATED, sha256="h", by="t1", run="r2")
    assert len(again["lifecycle"]) == 1 and again == md


def test_new_file_content_is_a_new_event():
    md = LC.transition({}, LC.VALIDATED, sha256="h1")
    md2 = LC.transition(md, LC.VALIDATED, sha256="h2")
    assert len(md2["lifecycle"]) == 2 and md2["control_sha256"] == "h2"


def test_replayed_verdict_does_not_touch_artifacts_twice(monkeypatch):
    monkeypatch.setattr("usine.filetype.invalid_artifact_reason", lambda *_: None)
    art = Artifact(id="a1", name="x.png", version=1, ticket_id="t", sha256="s1", metadata={})
    puts = []
    store = SimpleNamespace(find=lambda *a, **k: [art], put=lambda a: puts.append(a))
    o = SimpleNamespace(engine=SimpleNamespace(store=store, bus=SimpleNamespace(emit=lambda *a, **k: None)),
                        artifacts=SimpleNamespace(path=lambda a: __import__("pathlib").Path("/nonexistent")))
    task = SimpleNamespace(id="tsk", ticket_id="t")
    Orchestrator._advance_control_state(o, task, "run1", True)
    art = puts[-1]
    store.find = lambda *a, **k: [art]
    Orchestrator._advance_control_state(o, task, "run2", True)  # replay
    assert len(art.metadata["lifecycle"]) == 1
    assert len(puts[-1].metadata["lifecycle"]) == 1


def test_run_left_running_by_a_crash_is_interrupted_not_counted(tmp_path):
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Verdict interrompu")
        u.engine.activate(t.id)
        task = Task(ticket_id=t.id, title="Verdict", capability="review.verdict", status=TaskStatus.RUNNING, attempts=1)
        run = Run(ticket_id=t.id, task_id=task.id, status=RunStatus.RUNNING, component_id="builtin.verdict", component_version="1")
        u.store.put(task)
        u.store.put(run)
        interrupted = u.engine.recover()
        assert [r.id for r in interrupted] == [run.id]
        task = u.store.require(Task, task.id)
        assert task.status in (TaskStatus.READY, TaskStatus.PENDING)
        assert task.attempts == 0 or task.attempts == 1 - 1  # an interrupted run is not an attempt
        assert u.store.require(Run, run.id).status == RunStatus.INTERRUPTED
    finally:
        u.close()
