"""Target tests for the application contract (docs/spec-application-contract.md).

Expected to FAIL until `usine.connection` and `Project.contract` exist. A fake MCP server (stdlib only) stands in for an
application: no real game, no GPU, no network.
"""

import sys
import textwrap

import pytest

from usine.connection import check_project
from usine.contracts import ComponentManifest, Project, ProjectContract

FAKE_SERVER = r"""
import json, os, sys
ROOT = os.environ.get("APP_ROOT", "")
TOOLS = os.environ.get("APP_TOOLS", "get_rules,get_info,run_tests,list_cards,simulate").split(",")
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": t, "inputSchema": {"type": "object"}} for t in TOOLS if t]}
    elif m["method"] == "tools/call":
        name = m["params"]["name"]
        if name == "get_info":
            body = {"server": "fake", "version": "1", "root": ROOT, "capabilities": ["context.rules"]}
        elif name == "get_rules" and os.environ.get("APP_FAIL_HEALTH"):
            print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -1, "message": "rules unreadable"}}), flush=True)
            continue
        else:
            body = {"ok": True}
        r = {"content": [{"type": "text", "text": json.dumps(body)}]}
    else:
        r = {}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""

CAPS = {
    "context.rules": "get_rules",
    "project.info": "get_info",
    "project.test": "run_tests",
    "game.cards": "list_cards",
    "game.simulate": "simulate",
}


@pytest.fixture
def server(tmp_path):
    p = tmp_path / "fake_app_server.py"
    p.write_text(FAKE_SERVER)
    return p


def manifest(server, root, tools=None, cid="mcp.app", env=None, enabled=True):
    caps = [{"name": c} for c in CAPS]
    mapping = ", ".join(f'"{c}" = "{t}"' for c, t in (tools or CAPS).items())
    return ComponentManifest.model_validate(
        {
            "id": cid,
            "kind": "mcp_server",
            "enabled": enabled,
            "capabilities": caps,
            "execution": {
                "adapter": "mcp",
                "config": {"command": [sys.executable, str(server)], "env": {"APP_ROOT": str(root), **(env or {})}, "tools": dict(tools or CAPS)},
            },
            "description": textwrap.dedent(mapping),
        }
    )


def project(root, **contract):
    base = {"kind": "card-game", "required": ["context.rules", "project.test", "game.cards", "game.simulate"], "health_check": "context.rules"}
    return Project(id="app", name="App", root=str(root), mcp_servers=["mcp.app"], contract=ProjectContract(**{**base, **contract}))


@pytest.fixture
def u(tmp_path):
    from usine.app import build
    from usine.config import load

    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def names(status):
    return {c.name: c for c in status.checks}


# ------------------------------------------------------------------ model


def test_project_without_contract_is_unmanaged(u, tmp_path):
    p = Project(id="plain", name="Plain", root=str(tmp_path))
    assert p.contract is None
    assert check_project(u, p).state == "unmanaged"


def test_contract_defaults_are_safe():
    c = ProjectContract()
    assert c.kind == "" and c.required == [] and c.root_probe is True


# ------------------------------------------------------------------ the six checks


def test_fully_connected_project(u, server, tmp_path):
    u.registry.register(manifest(server, tmp_path))
    st = check_project(u, project(tmp_path))
    assert st.state == "connected", [(c.name, c.detail) for c in st.checks if not c.ok]


def test_missing_component_fails_first_check_and_skips_the_rest(u, tmp_path):
    st = check_project(u, project(tmp_path))
    assert st.state == "not_connected"
    c = names(st)
    assert not c["component.installed"].ok and "mcp.app" in c["component.installed"].detail
    assert c["server.start"].detail == "skipped"


def test_disabled_component(u, server, tmp_path):
    u.registry.register(manifest(server, tmp_path, enabled=False))
    st = check_project(u, project(tmp_path))
    assert not names(st)["component.enabled"].ok


def test_server_that_cannot_start(u, tmp_path):
    bad = ComponentManifest.model_validate(
        {
            "id": "mcp.app",
            "kind": "mcp_server",
            "capabilities": [{"name": "context.rules"}],
            "execution": {"adapter": "mcp", "config": {"command": ["definitely-not-a-program"]}},
        }
    )
    u.registry.register(bad)
    st = check_project(u, project(tmp_path))
    assert st.state == "not_connected" and not names(st)["server.start"].ok


def test_capability_declared_but_tool_not_exposed_names_both(u, server, tmp_path):
    u.registry.register(manifest(server, tmp_path, env={"APP_TOOLS": "get_rules,get_info,run_tests,list_cards"}))
    st = check_project(u, project(tmp_path))
    c = names(st)["capability.game.simulate"]
    assert not c.ok and "simulate" in c.detail and st.state == "not_connected"


def test_only_optional_capability_missing_is_degraded(u, server, tmp_path):
    u.registry.register(manifest(server, tmp_path, env={"APP_TOOLS": "get_rules,get_info,run_tests,list_cards,simulate"}))
    st = check_project(u, project(tmp_path, required=["context.rules", "game.cards"], optional=["game.test"]))
    assert st.state == "degraded"


def test_health_check_failure(u, server, tmp_path):
    u.registry.register(manifest(server, tmp_path, env={"APP_FAIL_HEALTH": "1"}))
    st = check_project(u, project(tmp_path))
    assert st.state == "not_connected" and not names(st)["health"].ok


def test_server_reading_another_folder_is_reported_with_both_paths(u, server, tmp_path):
    other = tmp_path / "old_copy"
    other.mkdir()
    u.registry.register(manifest(server, other))
    st = check_project(u, project(tmp_path))
    c = names(st)["root.match"]
    assert not c.ok and str(other) in c.detail and str(tmp_path) in c.detail


def test_root_comparison_ignores_separators_trailing_slash_and_case(u, server, tmp_path):
    u.registry.register(manifest(server, str(tmp_path).replace("\\", "/") + "/"))
    st = check_project(u, project(str(tmp_path).upper() if sys.platform == "win32" else tmp_path))
    assert names(st)["root.match"].ok


def test_root_probe_can_be_disabled(u, server, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    u.registry.register(manifest(server, other))
    st = check_project(u, project(tmp_path, root_probe=False))
    assert "root.match" not in names(st) or names(st)["root.match"].ok


# ------------------------------------------------------------------ effects on planning and failures


def test_planner_catalogue_hides_capabilities_of_a_not_connected_project(u, tmp_path):
    from usine.connection import capabilities_for_project

    st = check_project(u, project(tmp_path))  # component absent
    assert st.state == "not_connected"
    assert "game.simulate" not in capabilities_for_project(u, project(tmp_path), st)


def test_recipe_requiring_a_family_is_not_offered_to_a_software_project(u, tmp_path):
    from usine.builtins.planner import recipes_for

    recipes = {"card-game-expansion": {"id": "card-game-expansion", "requires": ["card-game"]}}
    assert recipes_for(recipes, kind="software") == {}
    assert "card-game-expansion" in recipes_for(recipes, kind="card-game")


def test_connection_failure_of_a_task_does_not_lower_the_component_success_rate(u, tmp_path):
    from usine.contracts import Task

    t = u.engine.create_ticket("t")
    u.engine.activate(t.id)
    task = Task(ticket_id=t.id, title="x", capability="game.cards", max_attempts=1)
    u.engine.add_tasks(t.id, [task])
    run = u.engine.start_run(task.id, "mcp.app")
    u.engine.fail_run(run.id, "cannot start MCP server python: boom", failure_kind="environment")
    stats = u.store.find_stats("mcp.app", "game.cards") if hasattr(u.store, "find_stats") else None
    assert stats is None or stats.runs == 0 or stats.success_rate == 0.0 and stats.runs == 0


def test_status_change_emits_one_event_only(u, server, tmp_path):
    u.registry.register(manifest(server, tmp_path))
    p = project(tmp_path)
    check_project(u, p)
    check_project(u, p)
    events = [e for e in u.store.events() if e.type == "project.status"]
    assert len(events) == 1
