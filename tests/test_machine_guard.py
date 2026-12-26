"""The machine-integrity guard: low RAM/commit headroom stops new work; critical pressure cuts the model on the card."""
from __future__ import annotations

from types import SimpleNamespace

from usine import health
from usine import orchestrator as orch_module
from usine.app import build
from usine.config import MachineConfig, load
from usine.contracts import Task, TaskStatus

CFG = SimpleNamespace(warn_available_mb=4096, critical_available_mb=1536, warn_commit_mb=8192, critical_commit_mb=3072)


def test_memory_assessment_levels():
    assert health.assess({"available_mb": 12000, "commit_available_mb": 20000}, CFG)["state"] == "ok"
    assert health.assess({"available_mb": 3000, "commit_available_mb": 20000}, CFG)["state"] == "warn"
    assert health.assess({"available_mb": 12000, "commit_available_mb": 5000}, CFG)["state"] == "warn"
    assert health.assess({"available_mb": 1000, "commit_available_mb": 20000}, CFG)["state"] == "critical"
    assert health.assess({"available_mb": 12000, "commit_available_mb": 1500}, CFG)["state"] == "critical"


def test_default_thresholds_leave_normal_headroom_alone_and_hysteresis_prevents_flapping():
    cfg = MachineConfig()
    assert health.assess({"available_mb": 8000, "commit_available_mb": 8100}, cfg)["state"] == "ok"
    assert health.assess({"available_mb": 8000, "commit_available_mb": 3500}, cfg)["state"] == "warn"
    assert health.assess({"available_mb": 800, "commit_available_mb": 8200}, cfg)["state"] == "critical"
    # Leaving WARN needs the warning threshold plus the hysteresis margin.
    tight = health.assess({"available_mb": 8000, "commit_available_mb": 4500}, cfg)
    assert tight["state"] == "ok"
    assert health.with_hysteresis("warn", tight, {"available_mb": 8000, "commit_available_mb": 4500}, cfg)["state"] == "warn"
    relaxed = health.assess({"available_mb": 8000, "commit_available_mb": 6000}, cfg)
    assert health.with_hysteresis("warn", relaxed, {"available_mb": 8000, "commit_available_mb": 6000}, cfg)["state"] == "ok"


def _ready_task(u):
    t = u.engine.create_ticket("Tâche de test mémoire")
    u.engine.activate(t.id)
    task = Task(ticket_id=t.id, title="Test", capability="text.generate")
    u.engine.add_tasks(t.id, [task])
    u.engine.refresh(t.id)
    return t, task


def test_warning_memory_blocks_new_dispatches(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        t, task = _ready_task(u)
        monkeypatch.setattr(health, "snapshot", lambda: {"available_mb": 3000, "commit_available_mb": 20000})
        assert u.orchestrator.tick() == 0
        assert u.store.require(Task, task.id).status == TaskStatus.READY
        assert u.orchestrator.last_machine["state"] == "warn"
        assert any(e.type == "machine.pressure" for e in u.store.events())
    finally:
        u.close()


def test_critical_memory_cuts_the_model_on_the_card_without_pausing_the_ticket(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        t, task = _ready_task(u)
        cut = []
        monkeypatch.setattr(health, "snapshot", lambda: {"available_mb": 1000, "commit_available_mb": 1500})
        monkeypatch.setattr(orch_module, "card_info", lambda: {"ticket_id": t.id, "stopping": False, "owner": "special"})
        monkeypatch.setattr(orch_module, "stop_card", lambda reason: cut.append(reason))
        assert u.orchestrator.tick() == 0
        assert len(cut) == 1 and "mémoire" in cut[0]
        assert u.store.require(Task, task.id).status == TaskStatus.READY
        assert u.orchestrator.last_machine["state"] == "critical"
        assert any(e.type == "machine.guard_cut" for e in u.store.events(ticket_id=t.id))
    finally:
        u.close()


def test_guard_can_be_disabled_by_configuration(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        u.settings.machine.enabled = False
        monkeypatch.setattr(health, "snapshot", lambda: {"available_mb": 100, "commit_available_mb": 100})
        assert u.orchestrator._machine_guard() is False
    finally:
        u.close()
