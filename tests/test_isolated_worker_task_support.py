"""20/12 (ticket): review.visual_compare runs isolate_worker = true (builtin.visual-inspector.toml).
Its code path (review.py's _current/_model_defects) queries store.find(Task, ...) and store.get(Task, ...), but the
isolated worker's stub store (python_worker.WorkerArtifacts) only ever knew Artifact rows and ignored the `model`
argument -- any Task query silently returned Artifact rows instead, and the first `.capability` access crashed with
AttributeError: 'Artifact' object has no attribute 'capability'. Live ticket proof (ticket,
run_01maa6nyafpmpegmnm): "isolated worker failed (1): ... File \"review.py\", line 143 ... AttributeError: 'Artifact'
object has no attribute 'capability'". review.visual_compare could never succeed while isolated. This test drives
the real worker-side classes directly (no subprocess needed) to prove Task queries now return Task rows."""

from pathlib import Path

from usine.contracts import Artifact, Task, TaskStatus
from usine.python_worker import WorkerArtifacts


def _artifact_row(ticket_id="tkt_1", task_id="tsk_a", name="result/x.png"):
    return Artifact(ticket_id=ticket_id, task_id=task_id, name=name, kind="image", path="x/x.png", mime="image/png").model_dump(mode="json")


def _task_row(ticket_id="tkt_1", task_id="tsk_a", capability="media.workflow", status=TaskStatus.SUCCEEDED, outputs=None):
    return Task(
        id=task_id, ticket_id=ticket_id, title="t", capability=capability, status=status, outputs=outputs or {},
    ).model_dump(mode="json")


def test_find_task_returns_task_rows_not_artifact_rows(tmp_path):
    wa = WorkerArtifacts(tmp_path, [_artifact_row()], tmp_path, [_task_row()])
    found = wa.store.find(Task, ticket_id="tkt_1")
    assert len(found) == 1 and isinstance(found[0], Task) and found[0].capability == "media.workflow"


def test_find_artifact_is_unaffected_by_the_new_task_rows(tmp_path):
    wa = WorkerArtifacts(tmp_path, [_artifact_row()], tmp_path, [_task_row()])
    found = wa.store.find(Artifact, ticket_id="tkt_1")
    assert len(found) == 1 and isinstance(found[0], Artifact)


def test_find_with_no_task_rows_given_returns_an_empty_list_not_artifacts(tmp_path):
    """Before this fix, find(Task, ...) silently fell back to Artifact rows: an empty/absent `tasks` payload must
    now return nothing, never masquerade as tasks."""
    wa = WorkerArtifacts(tmp_path, [_artifact_row()], tmp_path, None)
    assert wa.store.find(Task, ticket_id="tkt_1") == []


def test_get_dispatches_on_model_like_the_real_store():
    wa = WorkerArtifacts(Path("."), [_artifact_row()], Path("."), [_task_row()])
    assert isinstance(wa.store.get(Task, "tsk_a"), Task)
    assert wa.store.get(Artifact, "does-not-exist") is None


def test_get_keeps_the_legacy_single_argument_form_for_artifacts():
    row = _artifact_row()
    wa = WorkerArtifacts(Path("."), [row], Path("."))
    found = wa.store.get(row["id"])
    assert isinstance(found, Artifact) and found.id == row["id"]


def test_find_task_by_status_like_review_py_uses_it(tmp_path):
    rows = [_task_row(task_id="tsk_a", status=TaskStatus.SUCCEEDED), _task_row(task_id="tsk_b", status=TaskStatus.FAILED)]
    wa = WorkerArtifacts(tmp_path, [], tmp_path, rows)
    found = wa.store.find(Task, ticket_id="tkt_1", status=TaskStatus.SUCCEEDED)
    assert [t.id for t in found] == ["tsk_a"]


def test_isolated_payload_now_carries_task_rows():
    """python_call.py's _run_isolated must hand the worker the ticket's Task rows (not just Artifacts), the half of
    the fix that lives on the orchestrator side."""
    import inspect

    from usine.adapters import python_call

    src = inspect.getsource(python_call.PythonAdapter._run_isolated)
    assert '"tasks": task_rows' in src
    assert "store.find(Task, ticket_id=ctx.task.ticket_id)" in src


def test_worker_context_has_no_gate_so_vision_capabilities_must_not_isolate(tmp_path):
    """20/12: a second, independent reason review.visual_compare cannot run isolated -- ask_json() (builtins/llm.py)
    always passes gate=ctx.gate, and WorkerContext (the isolated worker's lightweight context) never defines
    .gate. Confirmed live on ticket: the task "succeeded" with an empty opinion and
    "Pas d'avis : 'WorkerContext' object has no attribute 'gate'". This documents the gap so a future isolated
    capability that also calls ask_json does not rediscover it the same way."""
    from usine.python_worker import WorkerContext

    ctx = WorkerContext({
        "task": _task_row(), "inputs": {}, "run_id": "run_x", "workdir": str(tmp_path / "wd"),
        "artifact_root": str(tmp_path), "artifacts": [], "tasks": [],
    })
    assert not hasattr(ctx, "gate")



def test_visual_inspector_is_not_isolated():
    """builtin.visual-inspector.toml must not set isolate_worker: true (see the comment in that file) -- a
    regression there would silently bring back the empty "Pas d'avis" opinions."""
    import tomllib
    from pathlib import Path

    import usine

    manifest_path = Path(usine.__file__).parent / "components" / "builtin.visual-inspector.toml"
    manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8-sig"))
    assert manifest["execution"]["config"].get("isolate_worker") is not True

