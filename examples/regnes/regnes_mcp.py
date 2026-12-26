"""MCP server giving context and test benches on the Regnes card game (stdio, JSON-RPC, stdlib only).

It never writes into the game folder: every test run or simulation happens in a temporary copy,
optionally with some files replaced (`overrides`), so a candidate card series can be evaluated
before anyone decides to integrate it.

    REGNES_ROOT=<WORKDIR>/regnes python regnes_mcp.py

Tools
  get_rules                      the formal rules (REGLES_REGNES.md)
  list_cards                     every special card as JSON (id, school, rank, type, cost, text...)
  read_file {path}               a source file of the game (src/, tests/, tools/)
  run_tests {overrides?}         node --test on a copy; overrides = {"src/cards.js": "...", ...}
  simulate {games?, players?, options?, overrides?}
                                 bot-vs-bot games on a copy; win rates by school and strategy
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("REGNES_ROOT", ".")).resolve()
NODE = os.environ.get("NODE", "node")
ALLOWED_DIRS = ("src", "tests", "tools")
COPY_DIRS = ("src", "tests", "tools")
COPY_FILES = ("package.json", "REGLES_REGNES.md")


# ------------------------------------------------------------------------------ helpers


def _safe_rel(path: str) -> Path:
    p = Path(path.replace("\\", "/"))
    if p.as_posix() in COPY_FILES:
        return p
    if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0] not in ALLOWED_DIRS:
        raise ValueError(f"path must be inside {ALLOWED_DIRS}: {path}")
    return p


def _copy(overrides: dict[str, str] | None) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="regnes-"))
    for d in COPY_DIRS:
        if (ROOT / d).exists():
            shutil.copytree(ROOT / d, tmp / d, ignore=shutil.ignore_patterns("node_modules", "results_*"))
    for f in COPY_FILES:
        if (ROOT / f).exists():
            shutil.copy2(ROOT / f, tmp / f)
    for rel, content in (overrides or {}).items():
        dest = tmp / _safe_rel(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    return tmp


def _node(args: list[str], cwd: Path, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


# ------------------------------------------------------------------------------ tools


def get_rules(_: dict) -> str:
    return (ROOT / "REGLES_REGNES.md").read_text(encoding="utf-8")


def list_cards(args: dict) -> Any:
    root = _copy(args.get("overrides")) if args.get("overrides") else ROOT
    try:
        r = _node(
            ["--input-type=module", "-e", "import('./src/cards.js').then(m => console.log(JSON.stringify(m.SPECIALS)))"],
            cwd=root,
            timeout=60,
        )
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-1500:])
        return json.loads(r.stdout)
    finally:
        if root is not ROOT:
            shutil.rmtree(root, ignore_errors=True)


def read_file(args: dict) -> str:
    return (ROOT / _safe_rel(args["path"])).read_text(encoding="utf-8")


def run_tests(args: dict) -> dict:
    tmp = _copy(args.get("overrides"))
    try:
        tests = sorted(str(p.relative_to(tmp)) for p in (tmp / "tests").glob("*.test.js"))
        r = _node(["--test", *tests], cwd=tmp, timeout=int(args.get("timeout", 600)))
        out = r.stdout + r.stderr
        summary = {
            k: int(v)
            for k, v in (
                line.split()[1:3]
                for line in out.splitlines()
                if line.startswith("# ") and len(line.split()) == 3 and line.split()[2].isdigit()
            )
        }
        return {"passed": r.returncode == 0, "summary": summary, "output_tail": out[-4000:]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def simulate(args: dict) -> dict:
    games = int(args.get("games", 200))
    players = [int(n) for n in args.get("players", [2, 3, 4])]
    tmp = _copy(args.get("overrides"))
    try:
        r = _node(
            ["tools/sim.mjs", str(games), "mcp", json.dumps(args.get("options", {})), json.dumps(players)],
            cwd=tmp,
            timeout=int(args.get("timeout", 1200)),
        )
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or r.stdout)[-3000:]}
        report: dict[str, Any] = {"ok": True, "games_per_player_count": games, "by_players": {}}
        for n in players:
            f = tmp / "results_mcp" / f"raw_{n}j.jsonl"
            rows = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
            win_school: Counter[str] = Counter()
            seats_school: Counter[str] = Counter()
            win_strat: Counter[str] = Counter()
            seats_strat: Counter[str] = Counter()
            bought: Counter[str] = Counter()
            bought_by_winner: Counter[str] = Counter()
            for g in rows:
                for i, pl in enumerate(g["players"]):
                    seats_strat[pl["strategy"]] += 1
                    for s in pl.get("schools") or []:
                        seats_school[s] += 1
                    for b in pl.get("st", {}).get("bought", []):
                        bought[b["id"]] += 1
                        if i == g["winner"]:
                            bought_by_winner[b["id"]] += 1
                w = g["players"][g["winner"]]
                win_strat[w["strategy"]] += 1
                for s in w.get("schools") or []:
                    win_school[s] += 1
            report["by_players"][str(n)] = {
                "games": len(rows),
                "avg_rounds": round(sum(g["rounds"] for g in rows) / len(rows), 2),
                "end_reasons": dict(Counter(g["endReason"] for g in rows)),
                # share of games won by a seat of this school, normalised by how often the school was played
                "win_rate_by_school": {s: round(win_school[s] / seats_school[s] * n, 3) for s in sorted(seats_school)},
                "win_rate_by_strategy": {s: round(win_strat[s] / seats_strat[s] * n, 3) for s in sorted(seats_strat)},
                "cards_bought": dict(bought.most_common()),
                "winner_purchase_share": {c: round(bought_by_winner[c] / bought[c], 3) for c in bought},
            }
        report["note"] = "win rates are normalised: 1.0 = wins exactly its fair share"
        return report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


TOOLS = {
    "get_rules": (get_rules, "The formal rules of Regnes (markdown).", {}),
    "list_cards": (
        list_cards,
        "All special cards as JSON. Optional overrides to read a candidate cards.js.",
        {"overrides": {"type": "object"}},
    ),
    "read_file": (read_file, "Read a game source file under src/, tests/ or tools/.", {"path": {"type": "string"}}),
    "run_tests": (
        run_tests,
        "Run the game's automated tests on a copy, optionally with replaced files.",
        {"overrides": {"type": "object"}},
    ),
    "simulate": (
        simulate,
        "Bot-vs-bot simulation on a copy (optionally with replaced files): win rates by school and strategy, cards bought.",
        {
            "games": {"type": "integer"},
            "players": {"type": "array", "items": {"type": "integer"}},
            "options": {"type": "object"},
            "overrides": {"type": "object"},
        },
    ),
}


# ------------------------------------------------------------------------------ JSON-RPC over stdio


def _result(fn, args: dict) -> dict:
    try:
        value = fn(args)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        out = {"content": [{"type": "text", "text": text}]}
        if not isinstance(value, str):
            out["structuredContent"] = value if isinstance(value, dict) else {"items": value}
        return out
    except Exception as e:
        return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        if "id" not in msg:
            continue
        method, params = msg.get("method"), msg.get("params") or {}
        if method == "initialize":
            res: Any = {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "regnes", "version": "0.1"},
            }
        elif method == "tools/list":
            res = {
                "tools": [
                    {"name": n, "description": d, "inputSchema": {"type": "object", "properties": p}} for n, (_, d, p) in TOOLS.items()
                ]
            }
        elif method == "tools/call":
            name = params.get("name")
            if name not in TOOLS:
                sys.stdout.write(
                    json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32602, "message": f"unknown tool {name}"}}) + "\n"
                )
                sys.stdout.flush()
                continue
            res = _result(TOOLS[name][0], params.get("arguments") or {})
        elif method == "ping":
            res = {}
        else:
            sys.stdout.write(
                json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"unknown method {method}"}}) + "\n"
            )
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    main()
