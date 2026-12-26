"""Auto-extension: a missing capability makes the factory adopt a local MCP server it already knows about."""

from __future__ import annotations

import json
import sys

import pytest

from usine import capability_notices, mcp_discovery
from usine.app import build
from usine.config import load

SERVER = r'''
import json, sys
TOOLS = [{"name": "generate_music", "description": "Compose une musique originale a partir d'une description.",
          "inputSchema": {"type": "object", "properties": {"prompt": {"type": "string"}}}}]
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "Music Forge", "version": "1"}}
    elif m["method"] == "tools/list":
        r = {"tools": TOOLS}
    else:
        r = {"content": [{"type": "text", "text": "{}"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))  # no real Claude Desktop config is read
    monkeypatch.setattr(mcp_discovery.Path, "home", classmethod(lambda cls: tmp_path / "nohome"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "forge.py").write_text(SERVER, encoding="utf-8")
    src = tmp_path / "mcp_sources"
    src.mkdir()
    (src / "autres.json").write_text(json.dumps({"mcpServers": {
        "music-forge": {"command": sys.executable, "args": [str(tmp_path / "forge.py")]},
        "photo-lab": {"command": sys.executable, "args": [str(tmp_path / "forge.py")], "cwd": str(tmp_path)},
        "web-fetch": {"command": "npx", "args": ["-y", "some-server"]},
        "secret-music": {"command": sys.executable, "args": ["x.py"], "env": {"API_KEY": "abc"}},
        "remote-music": {"url": "https://example.org/mcp"},
    }}), encoding="utf-8")
    app = build(load())
    yield app
    app.close()


def test_candidates_are_read_not_started_and_secrets_are_never_copied(u):
    by_name = {c["name"]: c for c in mcp_discovery.candidates(u.settings.home, u.registry)}
    assert by_name["music-forge"]["adoptable"] is True
    assert by_name["web-fetch"]["adoptable"] is False and "télécharge" in by_name["web-fetch"]["why"]
    assert by_name["secret-music"]["adoptable"] is False and by_name["secret-music"]["env"] == ["API_KEY"]
    assert "abc" not in json.dumps(by_name)
    assert by_name["remote-music"]["adoptable"] is False


def test_adopt_keeps_the_server_that_fits_and_undo_removes_it(u):
    host = u.orchestrator
    assert mcp_discovery.has_candidates(host.home, host.registry, u.store, "media.music", "compose une musique")
    notice = mcp_discovery.adopt(host, "media.music", request="compose une musique pour le jeu")
    assert notice and notice["component"] == "mcp.music-forge" and notice["package"] == "music-forge"
    assert "mcp.music_forge.generate_music" in {c.name for c in u.registry.components["mcp.music-forge"].capabilities}
    assert not mcp_discovery.has_candidates(host.home, host.registry, u.store, "media.music", "compose une musique")  # connected now
    done = capability_notices.undo(u.store, u.registry, u.settings.home, notice["id"])
    assert done["undone_at"] and "mcp.music-forge" not in u.registry.components
    assert not (u.settings.home / "components" / "mcp.music-forge.json").exists()
    # taken back by the owner: not adopted again for that need
    assert mcp_discovery.adopt(host, "media.music", request="compose une musique") is None


def test_a_server_without_a_fitting_tool_is_taken_out_again(u):
    host = u.orchestrator
    assert mcp_discovery.adopt(host, "photo.retouche", request="retouche une photo") is None  # photo-lab only has a music tool
    assert "mcp.photo-lab" not in u.registry.components
    assert not mcp_discovery.has_candidates(host.home, host.registry, u.store, "photo.retouche", "retouche une photo")  # not tried twice
