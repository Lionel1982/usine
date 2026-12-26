from types import SimpleNamespace

from usine import review
from usine.adapters import register
from usine.app import build
from usine.config import load
from usine.contracts import ComponentManifest, Task, Ticket, TicketStatus


def _app(monkeypatch, tmp_path):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    return build(load())


def test_registry_selected_correction_is_executable(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path)
    calls = []

    register("local.inspect", lambda ctx: {"evidence": ["facts"], "defects": []})
    app.registry.register(ComponentManifest(
        id="local.inspect", kind="script",
        capabilities=[{"name": "asset.inspect", "outputs": {"required": ["evidence", "defects"]}}],
        execution={"adapter": "python", "config": {"callable": "local.inspect"}},
    ))

    def fix(ctx):
        calls.append(ctx.task.params["defects"][0]["text"])
        return {"corrected": True, "revision": 2}

    register("local.texture", fix)
    app.registry.register(ComponentManifest(
        id="local.texture", kind="script",
        capabilities=[{"name": "asset.texture_fix", "handles": ["texture"], "outputs": {"required": ["corrected"]}}],
        execution={"adapter": "python", "config": {"callable": "local.texture"}},
    ))
    t = app.engine.create_ticket("dynamic correction")
    app.engine.activate(t.id)
    inspect = Task(ticket_id=t.id, title="inspect", capability="asset.inspect")
    app.engine.add_tasks(t.id, [inspect])
    ctx = SimpleNamespace(task=inspect, params={"correction_capabilities": {"asset.texture_fix": ["texture"]}})
    correction = review._dynamic_corrections(ctx, [{"text": "texture broken", "argument": "visible texture defect", "kind": "block"}])
    app.engine.add_tasks(t.id, [Task.model_validate({**correction[0], "ticket_id": t.id})])
    app.orchestrator.run_until_idle(10)
    assert calls == ["texture broken"]
    assert app.store.require(Ticket, t.id).status == TicketStatus.DONE
    app.close()


def test_same_defect_is_marked_no_progress_and_unknown_defect_has_no_strategy():
    first = review.quality_decision({"evidence": ["facts"], "defects": ["geometry"]})
    second = review.quality_decision({"evidence": ["facts"], "defects": ["geometry"]}, first)
    assert second["no_progress"] is True
    ctx = SimpleNamespace(task=SimpleNamespace(id="tsk_x"), params={"correction_capabilities": {"asset.texture_fix": ["texture"]}})
    assert review._dynamic_corrections(ctx, [{"text": "geometry broken", "argument": "bad proportions", "kind": "block"}]) == []


def test_regression_is_a_new_correction_reason():
    result = review.quality_decision({"evidence": ["facts"], "regressions": ["UV lost"]})
    assert result["decision"] == "correct" and result["defects"][0]["kind"] == "regression"


def test_failed_strategy_is_excluded_only_for_this_defect_and_next_strategy_is_selected():
    defect = {"text": "texture broken", "argument": "visible", "kind": "block"}
    ctx = SimpleNamespace(task=SimpleNamespace(id="tsk_x", ticket_id="tic_x"), params={
        "correction_capabilities": {"fix.a": ["texture"], "fix.b": ["texture"]},
        "correction_history": [{"defect": "texture broken", "capability": "fix.a", "parameters": {}}],
    })
    tasks = review._dynamic_corrections(ctx, [defect])
    assert len(tasks) == 1 and tasks[0]["capability"] == "fix.b"
    # A remains available for a different defect in another context.
    other = SimpleNamespace(task=SimpleNamespace(id="tsk_y", ticket_id="tic_y"), params={
        "correction_capabilities": {"fix.a": ["geometry"], "fix.b": ["geometry"]}, "correction_history": []})
    assert review._dynamic_corrections(other, [{"text": "geometry broken", "kind": "block"}])[0]["capability"] == "fix.a"


def test_all_strategies_exhausted_stops_without_loop():
    ctx = SimpleNamespace(task=SimpleNamespace(id="tsk_x", ticket_id="tic_x"), params={
        "correction_capabilities": {"fix.a": ["texture"], "fix.b": ["texture"]},
        "correction_history": [
            {"defect": "texture broken", "capability": "fix.a"},
            {"defect": "texture broken", "capability": "fix.b"},
        ],
    })
    assert review._dynamic_corrections(ctx, [{"text": "texture broken", "kind": "block"}]) == []
