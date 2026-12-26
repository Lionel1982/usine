"""16/12, owner's guideline: the factory knows what it can do, notices what it lacks, proposes how to get it, installs
only after a yes and a successful test, and remembers what failed."""

import base64
import sys

import pytest
from test_orchestration import new_ticket, py_component

from usine import skills
from usine.adapters import AdapterError
from usine.app import build
from usine.cli import main
from usine.config import load
from usine.contracts import Decision, DecisionStatus, Task, TaskStatus
from usine.web import Api

SERVER = """
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    if m["method"] == "initialize": r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "v"}}
    elif m["method"] == "tools/list": r = {"tools": [{"name": "say", "description": "Speaks a text", "inputSchema": {"type": "object"}}]}
    else: r = {"content": [{"type": "text", "text": "spoken"}, {"type": "audio", "mimeType": "audio/wav", "data": "UklGRgAAAABXQVZF"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    return tmp_path


def _source(home):
    srv = home / "voice.py"
    srv.write_text(SERVER, encoding="utf-8")
    main(["--home", str(home), "skill-source", "mcp.voice", "--title", "A local voice", "--give", "media.speech=say", "--run", sys.executable, str(srv)])
    return srv


def _ask(u, skill="media.speech"):
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Say hello", capability=skill, inputs={"text": "hello"})
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(20)
    return t, a


def test_a_missing_skill_is_proposed_installed_after_a_yes_and_used(home):
    _source(home)
    u = build(load())
    before = Api(u).skill_catalogue()
    assert before["skills"]["media.speech"]["state"] == "missing"
    assert before["skills"]["media.speech"]["sources"] == ["mcp.voice"]
    t, a = _ask(u)
    (question,) = u.store.find(Decision, ticket_id=t.id, status=DecisionStatus.OPEN)
    assert "media.speech" in question.question and question.options[0].label == "Install and test mcp.voice"
    assert "mcp.voice" not in u.registry.components  # nothing is installed before the answer
    u.engine.answer_decision(question.id, choice=0)
    u.orchestrator.run_until_idle(20)
    assert u.store.require(Task, a.id).status == TaskStatus.SUCCEEDED
    assert u.artifacts.path(u.artifacts.latest(t.id, "result/audio_1.wav")).read_bytes() == base64.b64decode("UklGRgAAAABXQVZF")
    after = Api(u).skill_catalogue()
    assert after["skills"]["media.speech"]["state"] == "ready" and after["gaps"] == {}
    assert after["skills"]["media.speech"]["providers"][0]["successes"] == 1
    u.close()
    again = build(load())  # the new provider is still there after a restart
    assert "mcp.voice" in again.registry.components
    again.close()


def test_a_test_that_fails_installs_nothing_and_no_means_no(home):
    srv = _source(home)
    u = build(load())
    t, a = _ask(u)
    (question,) = u.store.find(Decision, ticket_id=t.id, status=DecisionStatus.OPEN)
    srv.unlink()  # the server cannot start any more
    u.engine.answer_decision(question.id, choice=0)
    u.orchestrator.run_until_idle(10)
    assert "mcp.voice" not in u.registry.components and not (home / "components" / "mcp.voice.json").exists()
    assert any(e.type == "skill.install_failed" for e in u.store.events(ticket_id=t.id))
    other, b = _ask(u)
    (second,) = u.store.find(Decision, ticket_id=other.id, status=DecisionStatus.OPEN)
    u.engine.answer_decision(second.id, choice=1)
    u.orchestrator.run_until_idle(10)
    assert not u.store.find(Decision, ticket_id=other.id, status=DecisionStatus.OPEN)  # asked once
    assert u.store.require(Task, b.id).status != TaskStatus.SUCCEEDED
    u.close()


def test_a_skill_nobody_knows_how_to_get_is_still_listed_as_a_gap(home):
    u = build(load())
    t, _ = _ask(u, "media.hologram")
    assert not u.store.find(Decision, ticket_id=t.id)
    cat = Api(u).skill_catalogue()
    assert cat["skills"]["media.hologram"]["state"] == "missing" and t.id in cat["gaps"]["media.hologram"]["tickets"]
    u.close()


def test_what_failed_is_remembered_for_the_next_plan(home):
    u = build(load())

    def broken(ctx):
        raise AdapterError("the picture was all black")

    py_component(u, "gen", "text.generate", broken)
    t = new_ticket(u)
    u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title="x", capability="text.generate", max_attempts=1)])
    u.orchestrator.run_until_idle(10)
    assert "the picture was all black" in skills.experience(home, ["text.generate"])
    assert skills.experience(home, ["media.image"]) == ""
    u.close()
