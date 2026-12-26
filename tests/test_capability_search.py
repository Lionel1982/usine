"""Normalised capability contracts and tool search over the real registry (MCP server on stdio)."""

from __future__ import annotations

import json
import sys

import pytest

from usine import capability_search as cs
from usine.app import build
from usine.config import load
from usine.web import Api

SERVER = r'''
import json, sys
from pathlib import Path
TOOLS = json.loads((Path(__file__).parent / "tools.json").read_text(encoding="utf-8"))
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "Studio", "version": "1"}}
    elif m["method"] == "tools/list":
        r = {"tools": TOOLS}
    else:
        r = {"content": [{"type": "text", "text": "{}"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''

NAMES = {
    "generate_music": "Compose une musique originale à partir d'une description. Long texte détaillé ensuite.",
    "transcribe_audio": "Transcrit un fichier audio en texte (speech to text).",
    "upscale_image": "Agrandit une image en gardant les détails.",
    "inpaint_image": "Retouche une zone d'une image (inpainting) avec un masque.",
    "generate_video": "Génère une courte vidéo à partir d'une image ou d'un texte.",
    "text_to_speech": "Synthèse vocale : lit un texte avec une voix.",
    "convert_media": "Convertit un fichier multimédia d'un format à un autre.",
    "list_models": "Liste les modèles installés.",
    "get_status": "État du serveur.",
    "queue_workflow": "Met un workflow ComfyUI en file d'attente.",
    "search_workflows": "Cherche un workflow par mots-clés.",
    "get_history": "Historique des générations.",
    "cancel_job": "Annule une génération.",
    "free_memory": "Libère la mémoire du GPU.",
}
TOOLS = [
    {"name": n, "description": d, "inputSchema": {"type": "object", "properties": {"prompt": {"type": "string"}}, "required": ["prompt"]}}
    for n, d in NAMES.items()
]


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    (tmp_path / "studio.py").write_text(SERVER, encoding="utf-8")
    (tmp_path / "tools.json").write_text(json.dumps(TOOLS), encoding="utf-8")
    app = build(load())
    Api(app).mcp_add_server({"id": "mcp.studio", "name": "Studio", "command": [sys.executable, str(tmp_path / "studio.py")]})
    yield app
    app.close()


def test_every_capability_has_one_normalised_contract(u):
    allc = cs.contracts(u.registry, u.store, {}, u.settings.home)
    c = allc["mcp.studio.generate_music"]
    assert c["schema"] == cs.SCHEMA and c["engine"] == "mcp" and c["provider"] == "mcp.studio"
    assert c["status"] == "ready" and c["availability"]["usable"] is True
    assert c["required"] == ["prompt"] and c["inputs"]["properties"]["prompt"]["type"] == "string"
    assert c["category"] == "audio" and c["transport"] == "stdio" and c["brief"].startswith("Compose une musique")
    assert {"id", "name", "description", "category", "provider", "engine", "inputs", "outputs", "dependencies", "status", "availability", "execution"} <= set(c)
    # native capabilities have the same shape
    native = next(v for k, v in allc.items() if not k.startswith("mcp."))
    assert set(c) == set(native)


@pytest.mark.parametrize(
    "query, expected",
    [
        ("je veux composer une musique", "mcp.studio.generate_music"),
        ("transcribe a recording to text", "mcp.studio.transcribe_audio"),
        ("agrandir une image", "mcp.studio.upscale_image"),
        ("faire une vidéo", "mcp.studio.generate_video"),
        ("synthèse vocale d'un texte", "mcp.studio.text_to_speech"),
        ("libérer la mémoire du GPU", "mcp.studio.free_memory"),
    ],
)
def test_search_finds_the_right_capability_first(u, query, expected):
    found = cs.search(query, cs.contracts(u.registry, u.store, {}, u.settings.home))
    assert found and found[0]["id"] == expected, [f["id"] for f in found]
    assert len(found) <= cs.DEFAULT_LIMIT


def test_search_unlocks_for_the_ticket_and_survives_a_restart(u):
    res = cs.tool_search(u.store, u.registry, "upscale an image", ticket_id="tkt_x", home=u.settings.home)
    assert res["unlocked"] and res["unlocked"][0] == "mcp.studio.upscale_image"
    assert "mcp.studio.upscale_image" in cs.unlocked(u.store, "tkt_x")
    assert cs.unlocked(u.store, "tkt_other") == set()
    assert cs.search("zzz qqq", cs.contracts(u.registry, u.store, {}, u.settings.home)) == []


def test_unavailable_capabilities_are_hidden_unless_asked(u):
    u.registry.mark_unavailable("mcp.studio", "MCP: server down")
    allc = cs.contracts(u.registry, u.store, {}, u.settings.home)
    assert allc["mcp.studio.generate_music"]["status"] == "unavailable"
    assert allc["mcp.studio.generate_music"]["availability"]["why_not"]
    assert "mcp.studio.generate_music" not in [c["id"] for c in cs.search("musique", allc, ready_only=True)]
    assert "mcp.studio.generate_music" in [c["id"] for c in cs.search("musique", allc, ready_only=False)]


def test_planner_prompt_narrows_mcp_tools_but_keeps_every_exact_name(u):
    cat = u.registry.catalogue()
    keep, others = cs.narrow_catalogue(cat, "compose une musique pour mon jeu", top_k=5)
    assert "mcp.studio.generate_music" in keep and len(keep) < len([k for k in cat if k.startswith("mcp.")])
    index = "\n".join(others)
    assert "mcp.studio" in index and "transcribe_audio" in index and "generate_music" not in index
    # few MCP tools: nothing is hidden
    small = {k: v for k, v in cat.items() if k in ("mcp.studio.generate_music", "mcp.studio.get_status")}
    assert cs.narrow_catalogue(small, "x") == ({"mcp.studio.generate_music", "mcp.studio.get_status"}, [])
    # an unlocked capability is always described
    keep2, _ = cs.narrow_catalogue(cat, "compose une musique", {"mcp.studio.cancel_job"}, top_k=5)
    assert "mcp.studio.cancel_job" in keep2


def test_api_search_and_contract(u):
    api = Api(u)
    res = api.capability_search(q="agrandir une image", ticket="tkt_y")
    assert res["capabilities"][0]["id"] == "mcp.studio.upscale_image" and res["unlocked"]
    assert api.capability_contract("mcp.studio.get_status")["engine"] == "mcp"
    with pytest.raises(KeyError):
        api.capability_contract("nope.nope")


def test_galaxy_carries_categories_transport_candidates_and_missions(u):
    from usine import missions

    missions.add(u.store, text="Rapport du soir", daily="20:00")
    g = Api(u).galaxy()
    skill = next(s for s in g["skills"] if s["name"] == "mcp.studio.generate_music")
    assert skill["category"] == "audio" and skill["engines"] == ["mcp"]
    server = next(c for c in g["connectors"] if c["id"] == "mcp.studio")
    assert server["mcp"]["transport"] == "stdio" and server["mcp"]["url"] == ""
    assert [m["name"] for m in g["missions"]] == ["Rapport du soir"]
    assert isinstance(g["candidates"], list)


def test_cost_is_decided_by_how_a_tool_runs_not_by_its_description():
    # words alone never block a tool, even "costs the user money"
    assert not cs.paid_risk("mcp.x.anything", "Each call can cost the user money or Premium credits.")
    assert not cs.paid_risk("mcp.x.list_packs", "they run on the user's own GPU and never spend paid API credits")
    assert cs.paid_risk("mcp.x.partner_generate", "", {"properties": {"confirm_spend": {}}})  # structural signal
    # always-paid tools stay in the registry but are flagged (hidden from planner and search)
    for n in ("blender.generate_3d", "blender.generate_image", "blender.render_cloud", "blender.generate_gaussian_world"):
        assert cs.cost_mode("mcp." + n) == "paid" and cs.paid_risk("mcp." + n)
    # a tool with a local mode is mixed, not paid: it stays offered, and only its paid calls are refused
    for n in ("comfyui.train_start", "comfyui.runpod", "comfyui.list_api_nodes", "blender.rig_model"):
        assert cs.cost_mode("mcp." + n) == "mixed" and not cs.paid_risk("mcp." + n)
    # the local ComfyUI image generator is local
    assert cs.cost_mode("mcp.comfyui.generate_image") == "local"
    # per call
    assert cs.call_cost("mcp.comfyui.train_start", {"action": "start", "target": "local"}) == "local"
    assert cs.call_cost("mcp.comfyui.train_start", {"action": "start"}) == "local"  # default = docker on this PC
    assert cs.call_cost("mcp.comfyui.train_start", {"action": "start", "target": "pod"}) == "paid"
    assert cs.call_cost("mcp.comfyui.runpod", {"action": "status"}) == "local"
    assert cs.call_cost("mcp.comfyui.runpod", {"action": "start"}) == "paid"
    assert cs.call_cost("mcp.comfyui.list_api_nodes", {"action": "list"}) == "local"
    assert cs.call_cost("mcp.comfyui.list_api_nodes", {"action": "generate"}) == "paid"
    assert cs.call_cost("mcp.blender.rig_model", {"provider": "blender"}) == "local"
    assert cs.call_cost("mcp.blender.rig_model", {}) == "paid"
    assert cs.call_cost("mcp.blender.generate_3d", {"prompt": "chest"}) == "paid"
    assert cs.call_cost("mcp.blender.execute_blender_code", {"code": "pass"}) == "local"


def test_the_mcp_adapter_refuses_a_paid_tool_unless_the_connector_allows_it(tmp_path, monkeypatch):
    from usine.adapters.base import AdapterError
    from usine.adapters.mcp import McpAdapter
    from usine.contracts import ComponentManifest

    manifest = ComponentManifest.model_validate({
        "id": "mcp.comfyui", "kind": "mcp_server", "capabilities": [{"name": "mcp.comfyui.train_start", "description": "LoRA training."}],
        "execution": {"adapter": "mcp", "config": {"command": ["definitely-not-a-program"], "tools": {"mcp.comfyui.train_start": "train_start"}}},
    })

    class Task:
        capability = "mcp.comfyui.train_start"
        ticket_id = "t"
        id = "k"

    class Ctx:
        task = Task()
        inputs: dict = {}
        params: dict = {}
        remaining_s = 30.0
        deadline = 0.0
        artifacts = type("A", (), {"store": None})()

    from usine import consent

    monkeypatch.setattr(consent, "may_run", lambda *a, **k: {"allowed": True, "level": "green", "reasons": []})
    Ctx.inputs = {"action": "start", "target": "local"}  # local training on this PC: never refused by the rule
    with pytest.raises(AdapterError) as local:
        McpAdapter().run(manifest, Ctx())
    assert "payante" not in str(local.value)
    Ctx.inputs = {"action": "start", "target": "pod"}  # a rented pod: refused
    with pytest.raises(AdapterError, match="API payante"):
        McpAdapter().run(manifest, Ctx())
    manifest.execution.config["allow_paid"] = True
    with pytest.raises(AdapterError) as e:  # allowed to try: it now fails on the missing program, not on the rule
        McpAdapter().run(manifest, Ctx())
    assert "payante" not in str(e.value)
