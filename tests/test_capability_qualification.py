from usine.app import build
from usine.config import load
from usine.contracts import ComponentStats, Task


def test_qualification_states_and_unknown_exploration(monkeypatch, tmp_path):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    assert app.registry.qualification(ComponentStats(component_id="x", capability="a")) == "installed"
    assert app.registry.qualification(ComponentStats(component_id="x", capability="a", runs=1)) == "tested"
    assert app.registry.qualification(ComponentStats(component_id="x", capability="a", runs=2, successes=1)) == "operational"
    assert app.registry.qualification(ComponentStats(component_id="x", capability="a", runs=3, successes=2)) == "mastered"
    app.close()


def test_observed_success_rate_beats_declared_prior_and_resources_filter(monkeypatch, tmp_path):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "8000")
    app = build(load())
    from usine.adapters import register
    from usine.contracts import ComponentManifest
    register("fast", lambda ctx: {})
    register("expensive", lambda ctx: {})
    app.registry.register(ComponentManifest(id="fast", kind="script", capabilities=[{"name": "asset.inspect", "quality": .5}], execution={"adapter": "python", "config": {"callable": "fast"}}))
    app.registry.register(ComponentManifest(id="expensive", kind="script", capabilities=[{"name": "asset.inspect", "quality": .99}], requirements={"gpu_vram_mb": 16000}, execution={"adapter": "python", "config": {"callable": "expensive"}}))
    s = app.store.get_stats("fast", "asset.inspect")
    s.runs = 5
    s.successes = 4
    app.store.put_stats(s)
    candidates, reasons = app.registry.candidates(Task(ticket_id="t", title="inspect", capability="asset.inspect"))
    assert [x.manifest.id for x in candidates] == ["fast"]
    assert any("VRAM" in x for x in reasons)
    app.close()


def test_execution_updates_observed_results_and_parameters(monkeypatch, tmp_path):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    from usine.adapters import register
    from usine.contracts import ComponentManifest, Task
    register("measured", lambda ctx: {"ok": True})
    app.registry.register(ComponentManifest(id="measured", kind="script", capabilities=[{"name": "asset.inspect"}], execution={"adapter": "python", "config": {"callable": "measured"}}))
    ticket = app.engine.create_ticket("measure")
    app.engine.activate(ticket.id)
    task = Task(ticket_id=ticket.id, title="measure", capability="asset.inspect", params={"seed": 42})
    app.engine.add_tasks(ticket.id, [task])
    app.orchestrator.run_until_idle(10)
    stats = app.store.get_stats("measured", "asset.inspect")
    assert stats.runs == 1 and stats.successes == 1 and stats.last_parameters["seed"] == 42
    app.close()
