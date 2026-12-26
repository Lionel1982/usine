"""Integration proof: the planner graph can execute an unseen production chain."""

from usine.adapters import register
from usine.app import build
from usine.config import load
from usine.contracts import ComponentManifest, Task, Ticket, TicketStatus


def test_generate_inspect_local_fix_reinspect(monkeypatch, tmp_path):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    app = build(load())
    calls = []

    def generate(ctx):
        calls.append("generate")
        return {"model": "asset.glb", "revision": 1}

    def inspect(ctx):
        calls.append("inspect" if ctx.task.title == "Inspect asset" else "reinspect")
        return {"accepted": ctx.inputs["model"]["revision"] >= 2, "defects": [] if ctx.inputs["model"]["revision"] >= 2 else ["texture"]}

    def repair(ctx):
        calls.append("repair")
        source = ctx.inputs["model"]
        return {"model": "asset.glb", "revision": source["revision"] + 1, "corrected": ["texture"]}

    for cid, cap, fn, inputs, outputs in (
        ("tool.generate", "asset.generate", generate, [], ["model", "revision"]),
        ("tool.inspect", "asset.inspect", inspect, ["model"], ["accepted", "defects"]),
        ("tool.repair", "asset.repair", repair, ["model", "defects"], ["model", "revision", "corrected"]),
    ):
        register(cid, fn)
        app.registry.register(ComponentManifest(
            id=cid, kind="script", capabilities=[{"name": cap, "inputs": {"required": inputs}, "outputs": {"required": outputs}}],
            execution={"adapter": "python", "config": {"callable": cid}},
        ))

    ticket = app.engine.create_ticket("Novel 3D asset chain")
    app.engine.activate(ticket.id)
    generate_task = Task(ticket_id=ticket.id, title="Generate asset", capability="asset.generate",
                         contract={"outputs": {"required": ["model", "revision"]}})
    inspect_task = Task(ticket_id=ticket.id, title="Inspect asset", capability="asset.inspect",
                        inputs={"model": {"from_task": generate_task.id}},
                        contract={"inputs": {"required": ["model"]}, "outputs": {"required": ["accepted", "defects"]}})
    repair_task = Task(ticket_id=ticket.id, title="Repair texture locally", capability="asset.repair",
                       inputs={"model": {"from_task": generate_task.id}, "defects": {"from_task": inspect_task.id, "key": "defects"}},
                       contract={"inputs": {"required": ["model", "defects"]}, "outputs": {"required": ["model", "revision"]}})
    reinspect_task = Task(ticket_id=ticket.id, title="Reinspect asset", capability="asset.inspect",
                          inputs={"model": {"from_task": repair_task.id}},
                          contract={"inputs": {"required": ["model"]}, "outputs": {"required": ["accepted", "defects"]}})
    app.engine.add_tasks(ticket.id, [generate_task, inspect_task, repair_task, reinspect_task])
    app.orchestrator.run_until_idle(20)

    assert app.store.require(Ticket, ticket.id).status == TicketStatus.DONE
    assert calls == ["generate", "inspect", "repair", "reinspect"]
    assert app.store.require(Task, reinspect_task.id).outputs["accepted"] is True
    app.close()
