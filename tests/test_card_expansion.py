"""The Règnes scenario end to end, on a tiny stand-in card game and a scripted model.

request on a project -> planner picks card-game-expansion -> rules + cards through the real MCP server
-> project files imported -> series designed -> cards implemented -> node tests pass -> simulation shows
one school winning everything -> rebalance round -> new simulation in bounds -> delivery packaged, and the
integration into the real game folder waits for a human yes, then writes with a backup.
Real: the MCP server (examples/regnes/regnes_mcp.py), node tests, the simulator, zip, file writes.
"""

import json
import shutil
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from usine.app import build
from usine.config import load
from usine.contracts import Decision, Project, Task, TaskStatus, Ticket, TicketStatus

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is needed for the stand-in game")

MCP_SERVER = Path(__file__).resolve().parents[1] / "examples" / "regnes" / "regnes_mcp.py"

CARDS = """export const SPECIALS = [
  { id: "lame", name: "Lame", school: "A", cost: 3, power: 2 },
  { id: "bouclier", name: "Bouclier", school: "B", cost: 3, power: 2 },
];
"""

GAME_TEST = """import test from "node:test";
import assert from "node:assert/strict";
import { SPECIALS } from "../src/cards.js";

test("cards are well formed", () => {
  assert.ok(SPECIALS.length >= 2);
  assert.equal(new Set(SPECIALS.map((c) => c.id)).size, SPECIALS.length);
  assert.ok(SPECIALS.every((c) => c.cost >= 1 && c.cost <= 6));
});
"""

# winner rotates over the seats, unless one card is far too strong: then its school always wins
SIM = """import fs from "node:fs";
import { SPECIALS } from "../src/cards.js";
const [games, tag, , playersJson] = process.argv.slice(2);
const strong = SPECIALS.find((c) => c.power >= 5);
fs.mkdirSync(`results_${tag}`, { recursive: true });
for (const n of JSON.parse(playersJson)) {
  const rows = [];
  for (let g = 0; g < Number(games); g++) {
    const players = Array.from({ length: n }, (_, i) => ({ strategy: i % 2 ? "s2" : "s1", schools: [i % 2 ? "B" : "A"], st: { bought: [] } }));
    const winner = strong ? players.findIndex((p) => p.schools[0] === strong.school) : g % n;
    rows.push(JSON.stringify({ players, winner, rounds: 10, endReason: "score" }));
  }
  fs.writeFileSync(`results_${tag}/raw_${n}j.jsonl`, rows.join("\\n"));
}
"""

SERIES = {
    "series_name": "Les Dragons",
    "theme": "dragons",
    "design_notes": "one strong card per school",
    "cards": [
        {
            "id": "dragon",
            "name": "Dragon",
            "school": "A",
            "rank": 1,
            "type": "creature",
            "cost": 4,
            "short": "Gros",
            "text": "Très fort",
            "effect_rules": "power 9",
        }
    ],
}


def cards_with_dragon(power):
    return CARDS.replace("];", f'  {{ id: "dragon", name: "Dragon", school: "A", cost: 4, power: {power} }},\n];')


PLAN = {
    "title": "Série Les Dragons",
    "spec": "Ajouter une série de cartes dragons à Règnes.",
    "acceptance": [],
    "unknowns": [],
    "recipe": "card-game-expansion",
    "subgoals": [],
    "tasks": [],
}


class ScriptedModel(BaseHTTPRequestHandler):
    calls: list[str] = []

    def do_GET(self):
        self._send({"models": [{"name": "qwen3-coder:30b"}]})

    def do_POST(self):
        prompt = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["prompt"]
        if "RECIPES" in prompt:
            role, ans = "planner", PLAN
        elif "CHANGE TO MAKE" in prompt:
            role = "change"
            test2 = GAME_TEST + '\ntest("dragon exists", () => {\n  assert.ok(SPECIALS.some((c) => c.id === "dragon"));\n});\n'
            ans = {
                "files": [{"path": "src/cards.js", "content": cards_with_dragon(9)}, {"path": "tests/game.test.js", "content": test2}],
                "summary": "dragon added",
            }
        elif "FAILURE TO FIX" in prompt:
            role = "rebalance" if "out of bounds" in prompt else "repair"
            ans = {"files": [{"path": "src/cards.js", "content": cards_with_dragon(2)}], "summary": "dragon weakened"}
        elif "CONTEXT (JSON)" in prompt:
            role, ans = "design", SERIES
        else:
            role, ans = "unknown", {}
        type(self).calls.append(role)
        self._send({"response": json.dumps(ans), "done": True, "done_reason": "stop"})

    def _send(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def game(tmp_path):
    root = tmp_path / "game"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "tools").mkdir()
    (root / "src" / "cards.js").write_text(CARDS, encoding="utf-8")
    (root / "tests" / "game.test.js").write_text(GAME_TEST, encoding="utf-8")
    (root / "tools" / "sim.mjs").write_text(SIM, encoding="utf-8")
    (root / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (root / "REGLES_REGNES.md").write_text("# Règles\nChaque carte a un coût et une puissance.\n", encoding="utf-8")
    return root


@pytest.fixture
def u(tmp_path, monkeypatch, game):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    home = tmp_path / "home"
    (home / "components").mkdir(parents=True)
    manifest = (MCP_SERVER.parent / "regnes.mcp.toml").read_text(encoding="utf-8")
    manifest = manifest.replace(
        '["python", "<USINE_ROOT>/examples/regnes/regnes_mcp.py"]', json.dumps([sys.executable, str(MCP_SERVER)])
    )
    manifest = manifest.replace('"<WORKDIR>/regnes"', json.dumps(str(game)))
    (home / "components" / "regnes.mcp.toml").write_text(manifest, encoding="utf-8")
    monkeypatch.setenv("USINE_HOME", str(home))
    monkeypatch.setenv("USINE_OLLAMA__URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    # Node's test runner isolates each file in a child process by default. Restricted environments can deny that
    # spawn (EPERM) even though the test itself is fine; run the fixture's tests in-process when Node supports it.
    if "--test-isolation" in subprocess.run(["node", "--help"], capture_output=True, text=True).stdout:
        monkeypatch.setenv("NODE_OPTIONS", "--test-isolation=none")
    ScriptedModel.calls = []
    app = build(load())
    app.store.put(
        Project(
            id="regnes",
            name="Règnes",
            description="card game",
            root=str(game),
            mcp_servers=["mcp.regnes"],
            settings={"code_files": ["package.json", "src/*.js", "tests/*.js"], "test_command": ["node", "--test", "tests/game.test.js"]},
        )
    )
    yield app
    app.close()
    srv.shutdown()


def _dump(u, ticket_id):
    for e in u.store.events(ticket_id=ticket_id):
        print(e.type, e.summary)


def test_new_card_series_designed_tested_balanced_then_applied_on_yes(u, game):
    req = u.engine.create_request("Crée une nouvelle série de cartes sur le thème des dragons pour Règnes.")
    req.project_id = "regnes"
    u.store.put(req)
    t = u.engine.intake(req.id)

    u.orchestrator.run_until_idle(180)

    ticket = u.store.require(Ticket, t.id)
    tasks = {x.title: x for x in u.store.find(Task, ticket_id=t.id)}
    if ticket.status != TicketStatus.WAITING_DECISION:
        _dump(u, t.id)
    assert ScriptedModel.calls == ["planner", "design", "change", "rebalance"]
    assert ticket.status == TicketStatus.WAITING_DECISION
    # the first simulation found school A dominant, a rebalance round ran, the second one is in bounds
    assert any(k.startswith("Rebalance (round 1)") for k in tasks)
    assert tasks["Check the balance (round 2)"].status == TaskStatus.SUCCEEDED
    assert tasks["Check the balance"].outputs["passed"] is False
    assert tasks["Package the series"].status == TaskStatus.SUCCEEDED
    # nothing touched the real game before the yes
    assert "dragon" not in (game / "src" / "cards.js").read_text(encoding="utf-8")
    apply = tasks["Integrate the series into the game"]
    assert apply.status == TaskStatus.WAITING_DECISION

    delivery = u.artifacts.latest(t.id, "delivery.zip")
    with zipfile.ZipFile(u.artifacts.path(delivery)) as z:
        names = set(z.namelist())
        assert {"game/src/cards.js", "game/tests/game.test.js", "card-series.json"} <= names
        assert "power: 2" in z.read("game/src/cards.js").decode()

    d = next(x for x in u.store.find(Decision, ticket_id=t.id) if x.task_id == apply.id)
    u.engine.answer_decision(d.id, 0, by="the owner")
    u.orchestrator.run_until_idle(60)

    if u.store.require(Ticket, t.id).status != TicketStatus.DONE:
        _dump(u, t.id)
    assert u.store.require(Ticket, t.id).status == TicketStatus.DONE
    cards = (game / "src" / "cards.js").read_text(encoding="utf-8")
    assert "dragon" in cards and "power: 2" in cards
    assert "dragon exists" in (game / "tests" / "game.test.js").read_text(encoding="utf-8")
    assert u.artifacts.latest(t.id, "backup-before-apply.zip")
