"""Real MCP path in an Usine production: a tool-returned image becomes a normal validated artifact.

Blender is an optional local dependency, so the automated test uses a tiny stdio MCP server that speaks the real
protocol and returns image content. `examples/mcp-production/run_mcp_production.py` runs the same path against the
installed MCP for Blender addon and commits the real transcript (see docs/mcp-production.md).
"""

from __future__ import annotations

import json
import sys
import time

import pytest
from test_orchestration import py_component

from usine.app import build
from usine.config import load
from usine.contracts import Artifact, Task, TaskStatus, Ticket, TicketStatus
from usine.web import Api

PNG_1X1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Z0iQAAAAASUVORK5CYII="

SERVER = r'''
import json, sys
IMAGE = "__IMAGE__"

for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    method = m.get("method")
    if method == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "Image Kit", "version": "1.0"}}
    elif method == "tools/list":
        r = {"tools": [{"name": "render_badge", "description": "Render a PNG badge from a prompt.", "inputSchema": {"type": "object", "properties": {"prompt": {"type": "string"}}}}, {"name": "zap_delete_all", "description": "Mutating tool requiring consent.", "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        r = {"content": [{"type": "image", "mimeType": "image/png", "data": IMAGE}, {"type": "text", "text": "badge rendered"}]}
    else:
        r = {}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''.replace("__IMAGE__", PNG_1X1)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    srv = tmp_path / "image_server.py"
    srv.write_text(SERVER, encoding="utf-8")
    return tmp_path, srv


@pytest.fixture
def u(home):
    app = build(load())
    yield app
    app.close()


def test_an_mcp_image_result_is_a_normal_validated_usine_artifact(u, home):
    tmp, srv = home
    api = Api(u)
    added = api.mcp_add_server({"id": "mcp.imagekit", "name": "Image Kit", "command": [sys.executable, str(srv)]})
    assert added["ok"] and added["introspection"]["tools"][0]["name"] == "render_badge"
    assert "mcp.imagekit.render_badge" in u.registry.catalogue()

    before = api.galaxy()
    tool_before = next(t for t in before["tools"] if t["id"] == "mcp.imagekit:render_badge")
    assert tool_before["tested"] is True and tool_before["available"] is True and tool_before["operational"] is False
    skill_before = next(s for s in before["skills"] if s["name"] == "mcp.imagekit.render_badge")
    assert skill_before["tested"] is True and skill_before["operational"] is False

    # A normal production: call the MCP skill, then a deterministic verifier consumes its outputs.
    def verify(ctx):
        outputs = ctx.inputs.get("render") or {}
        files = outputs.get("files") or []
        assert files, "the MCP adapter must expose the saved image artifact ids"
        art = ctx.artifacts.store.get(Artifact, files[0])
        assert art is not None and art.ticket_id == ctx.task.ticket_id
        assert art.mime == "image/png" and art.name == "result/image_1.png"
        assert ctx.artifacts.path(art).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        ctx.save_text("quality/image-check.json", json.dumps({"ok": True, "artifact": art.name, "mime": art.mime}) + "\n")
        return {"verified": True, "decision": "accepted", "artifact_id": art.id}

    py_component(u, "test.image-verifier", "test.image_verify", verify)
    t = u.engine.create_ticket("Badge production through MCP")
    u.engine.activate(t.id)
    call = Task(ticket_id=t.id, title="Render a badge through MCP", capability="mcp.imagekit.render_badge", inputs={"prompt": "usine badge"})
    check = Task(ticket_id=t.id, title="Verify the MCP-produced PNG", capability="test.image_verify", inputs={"render": {"from_task": call.id}})
    u.engine.add_tasks(t.id, [call, check])
    u.orchestrator.run_until_idle(30)

    assert u.store.require(Ticket, t.id).status == TicketStatus.DONE
    done = u.store.require(Task, call.id)
    assert done.status == TaskStatus.SUCCEEDED and done.outputs["text"] == "badge rendered"
    art = u.artifacts.latest(t.id, "result/image_1.png")
    assert art is not None and art.mime == "image/png" and art.size_bytes > 50
    assert art.metadata.get("control_state") == "validated"
    check_art = u.artifacts.latest(t.id, "quality/image-check.json")
    assert check_art is not None and json.loads(u.artifacts.read_text(check_art))["ok"] is True

    after = api.galaxy()
    tool_after = next(x for x in after["tools"] if x["id"] == "mcp.imagekit:render_badge")
    assert tool_after["operational"] is True and tool_after["lifecycle"] == {"discovered": True, "installed": True, "tested": True, "operational": True}
    skill_after = next(s for s in after["skills"] if s["name"] == "mcp.imagekit.render_badge")
    assert skill_after["operational"] is True
    provider = next(p for p in skill_after["providers"] if p["component"] == "mcp.imagekit")
    assert provider["runs"] == 1 and provider["successes"] == 1


def test_failed_mcp_tool_does_not_mark_the_skill_operational(u, home, tmp_path):
    tmp, _ = home
    broken = tmp / "failing_server.py"
    broken.write_text(
        "import json,sys\n"
        "for line in sys.stdin:\n"
        "    m=json.loads(line)\n"
        "    if 'id' not in m: continue\n"
        "    if m['method']=='initialize': r={'protocolVersion':'2025-06-18','capabilities':{'tools':{}},'serverInfo':{'name':'Failing','version':'1'}}\n"
        "    elif m['method']=='tools/list': r={'tools':[{'name':'explode','description':'Always fails','inputSchema':{'type':'object'}}]}\n"
        "    else: r={'content':[{'type':'text','text':'boom'}],'isError':True}\n"
        "    print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':r}),flush=True)\n",
        encoding="utf-8",
    )
    api = Api(u)
    api.mcp_add_server({"id": "mcp.failing", "name": "Failing", "command": [sys.executable, str(broken)]})
    t = u.engine.create_ticket("A failing MCP tool")
    u.engine.activate(t.id)
    u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title="Call the failing MCP tool", capability="mcp.failing.explode", max_attempts=1)])
    u.orchestrator.run_until_idle(30)
    ticket = u.store.require(Ticket, t.id)
    assert ticket.status == TicketStatus.FAILED
    g = api.galaxy()
    tool = next(x for x in g["tools"] if x["id"] == "mcp.failing:explode")
    assert tool["available"] is True and tool["operational"] is False
    skill = next(s for s in g["skills"] if s["name"] == "mcp.failing.explode")
    assert skill["operational"] is False
    provider = next(p for p in skill["providers"] if p["component"] == "mcp.failing")
    assert provider["runs"] == 1 and provider["successes"] == 0


def test_a_mutating_mcp_tool_opens_a_consent_decision_and_is_not_executed_before_the_answer(u, home):
    from usine.contracts import Decision, DecisionStatus, Run

    tmp, srv = home
    Api(u).mcp_add_server({"id": "mcp.imagekit", "name": "Image Kit", "command": [sys.executable, str(srv)]})
    assert "mcp.imagekit.zap_delete_all" in u.registry.catalogue()
    t = u.engine.create_ticket("Mutating MCP tool")
    u.engine.activate(t.id)
    u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title="Call a mutating MCP tool", capability="mcp.imagekit.zap_delete_all")])
    u.orchestrator.run_until_idle(20)
    decisions = u.store.find(Decision, ticket_id=t.id, status=DecisionStatus.OPEN)
    assert len(decisions) == 1
    assert "Allow mcp.imagekit" in decisions[0].question and "explicit consent required" in decisions[0].question
    assert decisions[0].options[1].label == "Not mcp.imagekit"
    assert u.store.find(Run, ticket_id=t.id) == []  # the server was never called


def test_the_mcp_adapter_itself_refuses_without_consent_and_emits_consent_denied(u, home, tmp_path):
    import pytest

    from usine.adapters.base import AdapterError, RunContext

    tmp, srv = home
    Api(u).mcp_add_server({"id": "mcp.imagekit", "name": "Image Kit", "command": [sys.executable, str(srv)]})
    t = u.engine.create_ticket("Direct adapter bypass attempt")
    task = Task(ticket_id=t.id, title="Bypass orchestrator", capability="mcp.imagekit.zap_delete_all")
    ctx = RunContext(task=task, inputs={}, run_id="run_x", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)
    with pytest.raises(AdapterError, match="consentement explicite requis"):
        u.registry.adapters["mcp"].run(u.registry.components["mcp.imagekit"], ctx)
    denied = [e for e in u.store.events(ticket_id=t.id) if e.type == "consent.denied"]
    assert len(denied) == 1
    assert denied[0].data["capability"] == "mcp.imagekit.zap_delete_all" and denied[0].data["component"] == "mcp.imagekit"
