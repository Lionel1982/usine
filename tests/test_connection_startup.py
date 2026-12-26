"""Wiring of the application contract: start-up check, connection.ttl_s, early planner failure and
re-check after a connection failure (docs/spec-application-contract.md, sections 6.x). No subprocess:
the managed project points at a component that is not installed."""

from types import SimpleNamespace

import pytest

from usine import connection
from usine.adapters.base import AdapterError
from usine.app import build
from usine.builtins import planner
from usine.config import load
from usine.contracts import Project, ProjectContract


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def ctx_for(u, ticket_id, request, project_id=None, catalogue=None, params=None):
    return SimpleNamespace(
        inputs={"request": request, "project_id": project_id, "attachments": []},
        params=dict(params or {}),
        catalogue=dict(catalogue or {}),
        settings=u.settings,
        artifacts=SimpleNamespace(store=u.store),
        task=SimpleNamespace(id="tsk_test", ticket_id=ticket_id),
    )


def managed(pid="app"):
    return Project(id=pid, name="App", mcp_servers=["mcp.absent"], contract=ProjectContract(kind="software"))


def plan_answer(*_a, **_k):
    return {"title": "T", "spec": "S", "acceptance": [], "unknowns": [], "recipe": "", "tasks": [{"key": "a", "title": "A", "capability": "text.generate"}]}


def test_connection_settings_have_safe_defaults(u):
    assert u.settings.connection.ttl_s == 300
    assert u.settings.connection.check_at_startup is True


def test_startup_checks_only_projects_with_a_contract_and_emits_on_change_only(u):
    u.store.put(managed())
    u.store.put(Project(id="free", name="Free"))
    out = connection.check_managed_projects(u)
    assert set(out) == {"app"} and out["app"].state == "not_connected"
    connection.check_managed_projects(u)
    events = [e for e in u.store.events() if e.type == "project.status"]
    assert len(events) == 1 and events[0].project_id == "app"
    assert u.store.meta_get("project.status.free") is None


def test_cli_startup_check_prints_the_state(u, capsys):
    from usine.cli import _startup_connection_check

    u.store.put(managed())
    _startup_connection_check(u)
    assert "project app: not_connected (component.installed" in capsys.readouterr().err


def test_cli_startup_check_can_be_switched_off(u, capsys):
    from usine.cli import _startup_connection_check

    u.settings.connection.check_at_startup = False
    u.store.put(managed())
    _startup_connection_check(u)
    assert capsys.readouterr().err == "" and u.store.meta_get("project.status.app") is None


def test_plan_fails_early_for_a_not_connected_project(u, monkeypatch):
    calls = []
    monkeypatch.setattr(planner, "ask_json", lambda *a, **k: calls.append(1) or plan_answer())
    u.store.put(managed())
    connection.check_managed_projects(u)
    t = u.engine.create_ticket("t")
    with pytest.raises(AdapterError, match=r"^project app is not connected: component.installed"):
        planner.plan(ctx_for(u, t.id, "Do something", project_id="app", catalogue={"text.generate": {}}))
    assert calls == []


def test_plan_of_an_unmanaged_project_is_unchanged(u, monkeypatch):
    monkeypatch.setattr(planner, "ask_json", plan_answer)
    u.store.put(Project(id="free", name="Free"))
    t = u.engine.create_ticket("t")
    res = planner.plan(ctx_for(u, t.id, "Do something", project_id="free", catalogue={"text.generate": {}}))
    assert len(res.new_tasks) == 1


def test_plan_of_a_managed_project_with_unknown_status_is_unchanged(u, monkeypatch):
    monkeypatch.setattr(planner, "ask_json", plan_answer)
    u.store.put(managed("never"))  # never checked, no platform registered for this store
    t = u.engine.create_ticket("t")
    res = planner.plan(ctx_for(u, t.id, "Do something", project_id="never", catalogue={"text.generate": {}}))
    assert len(res.new_tasks) == 1


def test_persisted_state_is_used_when_nothing_is_cached(u):
    u.store.put(managed("old"))
    u.store.meta_set("project.status.old", "not_connected")
    st = connection.status_for_planning(u.store, u.settings, managed("old"))
    assert st.state == "not_connected"
    assert connection.not_connected_message(st) == "project old is not connected: last check failed"


def test_fresh_status_is_reused_and_a_stale_one_is_rechecked(u):
    u.store.put(managed())
    first = connection.check_managed_projects(u)["app"]
    assert connection.status_for_planning(u.store, u.settings, managed()) is first
    u.settings.connection.ttl_s = -1  # everything is stale
    again = connection.status_for_planning(u.store, u.settings, managed())
    assert again is not first and again.state == "not_connected"


def test_recheck_after_a_connection_failure(u):
    u.store.put(managed())
    u.store.put(Project(id="free", name="Free", mcp_servers=["mcp.absent"]))
    out = connection.recheck_after_failure(u, "mcp.absent", "cannot start MCP server python: boom")
    assert [s.project_id for s in out] == ["app"]
    assert connection.recheck_after_failure(u, "mcp.absent", "assertion failed in the component") == []
    assert connection.recheck_after_failure(u, "mcp.other", "cannot start MCP server python: boom") == []


def test_orchestrator_rechecks_once_for_an_mcp_component(u):
    from usine.adapters import McpAdapter

    u.store.put(managed())
    before = connection.check_managed_projects(u)["app"]
    t = u.engine.create_ticket("t")
    task = SimpleNamespace(ticket_id=t.id)
    cand = SimpleNamespace(adapter=McpAdapter(), manifest=SimpleNamespace(id="mcp.absent"))
    u.orchestrator._recheck_projects(cand, task, "cannot start MCP server python: boom")
    after = connection.last_status(u, "app")
    assert after is not before and after.state == "not_connected"
    other = SimpleNamespace(adapter=object(), manifest=SimpleNamespace(id="mcp.absent"))
    u.orchestrator._recheck_projects(other, task, "cannot start MCP server python: boom")
    assert connection.last_status(u, "app") is after  # not an MCP component: no re-check
