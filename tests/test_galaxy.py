"""Galaxie des compétences : alimentée par le registre, elle suit l'ajout réel d'un serveur MCP.

Le serveur MCP de test est un vrai processus JSON-RPC sur stdio : on vérifie la découverte des outils,
l'ajout automatique des compétences au registre (donc au Planner), l'exécution réelle d'une de ces
compétences, l'actualisation quand les outils changent, et la disparition d'un connecteur.
"""

from __future__ import annotations

import json
import sys

import pytest

from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus
from usine.web import Api

SERVER = r'''
import json, sys
from pathlib import Path

HERE = Path(__file__).parent
TOOLS_FILE = HERE / "tools.json"

def tools():
    return json.loads(TOOLS_FILE.read_text(encoding="utf-8"))

for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    method = m.get("method")
    if method == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {"listChanged": True}},
             "serverInfo": {"name": "Music Forge", "version": "1.0"}}
    elif method == "tools/list":
        r = {"tools": tools()}
    elif method == "tools/call":
        name = (m.get("params") or {}).get("name")
        args = (m.get("params") or {}).get("arguments") or {}
        if name == "generate_music":
            text = json.dumps({"ok": True, "genre": args.get("genre", "inconnu"), "prompt": args.get("prompt", "")})
        elif name == "list_instruments":
            text = json.dumps({"instruments": ["piano", "batterie"]})
        elif name == "compose_album":
            text = json.dumps({"album": args.get("title", ""), "tracks": 3})
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "error": {"message": "unknown tool " + str(name)}}), flush=True)
            continue
        r = {"content": [{"type": "text", "text": text}]}
    else:
        r = {}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''

TOOLS = [
    {"name": "generate_music", "description": "Compose une musique originale à partir d'une description.",
     "inputSchema": {"type": "object", "properties": {"prompt": {"type": "string"}, "genre": {"type": "string"}}}},
    {"name": "list_instruments", "description": "Liste les instruments disponibles.",
     "inputSchema": {"type": "object", "properties": {}}},
]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    srv = tmp_path / "music_server.py"
    srv.write_text(SERVER, encoding="utf-8")
    (tmp_path / "tools.json").write_text(json.dumps(TOOLS), encoding="utf-8")
    return tmp_path, srv


@pytest.fixture
def u(home):
    app = build(load())
    yield app
    app.close()


def add_music(u, srv, **extra):
    return Api(u).mcp_add_server(
        {
            "id": "mcp.musique",
            "name": "Studio Musique",
            "description": "Un serveur MCP de génération musicale",
            "command": [sys.executable, str(srv)],
            **extra,
        }
    )


def test_galaxy_lists_all_constellations_and_only_real_relations(u):
    g = Api(u).galaxy()
    assert {p["id"] for p in g["providers"]} == {"local-ai", "ollama", "comfyui", "blender", "web", "mcp"}
    by_env = {p["id"]: p for p in g["providers"]}
    assert "media.image" in by_env["comfyui"]["skills"]
    assert "render.multiview" in by_env["blender"]["skills"]
    assert "plan.request" in by_env["ollama"]["skills"]
    assert "deliver.package" in by_env["local-ai"]["skills"]
    assert by_env["web"]["state"] == "empty" and by_env["mcp"]["state"] == "empty"
    nodes = {n["id"] for n in g["graph"]["nodes"]}
    assert all(e["source"] in nodes and e["target"] in nodes for e in g["graph"]["edges"])
    # une relation « provides » n'existe que si un composant de cet environnement déclare la compétence
    conns = {c["id"]: c for c in g["connectors"]}
    for e in g["graph"]["edges"]:
        if e["kind"] == "provides":
            env = e["source"].split(":", 1)[1]
            skill = e["target"].split(":", 1)[1]
            assert any(skill in c["skills"] for c in conns.values() if c["env"] == env)


def test_connecting_an_mcp_server_adds_its_tools_as_real_skills(u, home):
    tmp, srv = home
    res = add_music(u, srv)
    assert res["ok"] and res["id"] == "mcp.musique"
    assert [t["name"] for t in res["introspection"]["tools"]] == ["generate_music", "list_instruments"]

    manifest = u.registry.components["mcp.musique"]
    names = {c.name for c in manifest.capabilities}
    assert {"mcp.musique.generate_music", "mcp.musique.list_instruments"} <= names
    # le Planner voit ces compétences dans le catalogue du registre, sans catalogue parallèle
    cat = u.registry.catalogue()
    assert "mcp.musique.generate_music" in cat and "musique" in cat["mcp.musique.generate_music"]["description"].lower()
    assert (tmp / "components" / "mcp.musique.json").is_file()

    g = Api(u).galaxy()
    assert [s["id"] for s in g["servers"]] == ["mcp.musique"]
    assert g["counts"]["tools"] == 2 and g["counts"]["tools_available"] == 2
    tools = {t["name"]: t for t in g["tools"]}
    assert tools["generate_music"]["skills"] == ["mcp.musique.generate_music"]
    assert tools["generate_music"]["state"] == "available"
    skill = next(s for s in g["skills"] if s["name"] == "mcp.musique.generate_music")
    assert skill["state"] == "ready" and skill["envs"] == ["mcp"] and skill["tested"]
    assert {"server": "mcp.musique", "tool": "generate_music"} in skill["tools"]
    assert any(e["kind"] == "implements" and e["target"] == "skill:mcp.musique.generate_music" for e in g["graph"]["edges"])


def test_a_discovered_mcp_skill_really_runs(u, home):
    tmp, srv = home
    add_music(u, srv)
    before = Api(u).galaxy()
    tool_before = next(t for t in before["tools"] if t["name"] == "generate_music")
    skill_before = next(s for s in before["skills"] if s["name"] == "mcp.musique.generate_music")
    # discovery + availability check make it configured/tested/available, never operational before a real success
    assert tool_before["state"] == "available" and tool_before["tested"] is True and tool_before["available"] is True
    assert tool_before["operational"] is False
    assert tool_before["lifecycle"] == {"discovered": True, "installed": True, "tested": True, "operational": False}
    assert skill_before["tested"] is True and skill_before["operational"] is False
    t = u.engine.create_ticket("Une musique jazz")
    u.engine.activate(t.id)
    step = Task(ticket_id=t.id, title="Compose une musique", capability="mcp.musique.generate_music", inputs={"prompt": "thème jazz", "genre": "jazz"})
    u.engine.add_tasks(t.id, [step])
    u.orchestrator.run_until_idle(20)
    done = u.store.require(Task, step.id)
    assert done.status == TaskStatus.SUCCEEDED, done.status_reason
    assert json.loads(done.outputs["text"]) == {"ok": True, "genre": "jazz", "prompt": "thème jazz"}
    # la qualification vient de l'exécution réelle et les statistiques sont dans la galaxie
    g = Api(u).galaxy()
    skill = next(s for s in g["skills"] if s["name"] == "mcp.musique.generate_music")
    assert skill["providers"][0]["runs"] == 1 and skill["providers"][0]["successes"] == 1
    assert skill["operational"] is True
    tool = next(x for x in g["tools"] if x["name"] == "generate_music")
    assert tool["operational"] is True and tool["lifecycle"]["operational"] is True


def test_manual_mapping_names_a_tool_as_a_normalised_skill(u, home):
    tmp, srv = home
    Api(u).mcp_add_server({"id": "mcp.musique", "name": "Studio Musique", "command": [sys.executable, str(srv)],
                           "tools": {"media.music": "generate_music"}})
    g = Api(u).galaxy()
    music = next(s for s in g["skills"] if s["name"] == "media.music")
    assert music["state"] == "ready" and music["tools"] == [{"server": "mcp.musique", "tool": "generate_music"}]
    tool = next(t for t in g["tools"] if t["name"] == "generate_music")
    assert tool["skills"] == ["media.music"]
    # l'outil non mappé devient quand même une compétence normalisée
    assert "mcp.musique.list_instruments" in {s["name"] for s in g["skills"]}


def test_refresh_follows_a_tool_appearing_and_disappearing(u, home):
    tmp, srv = home
    add_music(u, srv)
    changed = [TOOLS[0], {"name": "compose_album", "description": "Compose un album complet.",
                           "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}}}]
    (tmp / "tools.json").write_text(json.dumps(changed), encoding="utf-8")
    g = Api(u).galaxy_refresh()
    names = {s["name"] for s in g["skills"]}
    assert "mcp.musique.compose_album" in names and "mcp.musique.list_instruments" not in names
    assert "mcp.musique.compose_album" in u.registry.catalogue()
    assert "mcp.musique.list_instruments" not in u.registry.catalogue()
    assert {t["name"] for t in g["tools"]} == {"generate_music", "compose_album"}
    # un outil qui disparaît est signalé, pas inventé
    assert all(t["detected"] for t in g["tools"])


def test_skill_test_runs_the_real_check_and_reports_failure(u, home):
    tmp, srv = home
    add_music(u, srv)
    ok = Api(u).skill_test("mcp.musique.generate_music")
    assert ok["ok"] and ok["state"] == "ready" and ok["tested"][0]["component"] == "mcp.musique"
    srv.unlink()  # le serveur ne peut plus démarrer
    bad = Api(u).skill_test("mcp.musique.generate_music")
    assert not bad["ok"] and bad["state"] != "ready"
    g = Api(u).galaxy()
    assert g["servers"][0]["state"] == "unavailable"


def test_connectors_and_auto_skills_survive_a_restart_and_can_be_removed(home):
    tmp, srv = home
    u = build(load())
    add_music(u, srv)
    u.close()
    again = build(load())
    assert "mcp.musique" in again.registry.components
    assert "mcp.musique.generate_music" in again.registry.catalogue()
    removed = Api(again).mcp_remove_server("mcp.musique")
    assert removed["removed"] == "mcp.musique"
    assert "mcp.musique" not in again.registry.components
    assert not (tmp / "components" / "mcp.musique.json").exists()
    again.close()


def test_bad_connector_is_refused_with_a_clear_message(u, home):
    tmp, srv = home
    with pytest.raises(ValueError, match="connexion MCP impossible"):
        Api(u).mcp_add_server({"id": "mcp.absent", "name": "Absent", "command": [sys.executable, str(tmp / "nope.py")]})
    (tmp / "broken_server.py").write_text("raise SystemExit(2)\n", encoding="utf-8")
    with pytest.raises(ValueError, match="connexion MCP impossible"):
        Api(u).mcp_add_server({"id": "mcp.casse", "name": "Casse", "command": [sys.executable, str(tmp / "broken_server.py")]})
    assert "mcp.casse" not in u.registry.components
    assert not (tmp / "components" / "mcp.casse.json").exists()
