"""Replay past requests through the real planner, with and without the ledger of refused plans (23/12, Opus 5.6 analysis).

Question answered with figures, not with a report: do the refusals told to the first attempt (plan_ledger) make the planner accept
its plan sooner? For each past request whose plan the factory had refused, the real `planner.plan` is run twice in a throwaway home
(same models, same catalogue as the factory):

  * `without` : params no_plan_ledger = True, the planner knows nothing of the past refusals (the behaviour before);
  * `with`    : the ledger is seeded with the refusals of the OTHER tickets (leave-one-out, so a request is never helped by its own
                history) and told to the first attempt.

Reported per variant: plans accepted at the first attempt, at the second, refused for good, and the seconds spent.

    python -m usine.plan_replay --home <USINE_ROOT>/.home [--max 6] [--wait-min 240] [--out file.json]

Like the judge test it waits for a quiet factory and holds the card through its own gate: no production is cut.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import judge_check, plan_ledger


def past_refusals(home: Path, since: str = "2026-12-21") -> dict[str, list[str]]:
    """{ticket id: [refusal texts]} from the planner failures the factory recorded (read-only)."""
    con = sqlite3.connect(f"file:{(home / 'usine.db').as_posix()}?mode=ro", uri=True)
    out: dict[str, list[str]] = {}
    try:
        for tid, doc in con.execute("select ticket_id, doc from events where type='run.failed' and ts >= ?", (since,)):
            d = json.loads(doc)
            err = str((d.get("data") or {}).get("error") or "")
            if (d.get("data") or {}).get("component") == "builtin.planner" and "rejected" in err and tid:
                out.setdefault(tid, []).append(err[err.find("Your plan was rejected"):][:500] if "Your plan was rejected" in err else err[:500])
    finally:
        con.close()
    return out


def request_of(home: Path, ticket_id: str) -> tuple[str, list[Path]]:
    """(request text, attachment files) of a real ticket, read-only."""
    con = sqlite3.connect(f"file:{(home / 'usine.db').as_posix()}?mode=ro", uri=True)
    try:
        t = json.loads(con.execute("select doc from tickets where id=?", (ticket_id,)).fetchone()[0])
        r = con.execute("select doc from requests where id=?", (t.get("request_id"),)).fetchone()
        req = json.loads(r[0]) if r else {}
        files = []
        for aid in req.get("attachments") or []:
            a = con.execute("select doc from artifacts where id=?", (aid,)).fetchone()
            if a:
                files.append(home / "artifacts" / json.loads(a[0])["path"])
        return (req.get("text") or t.get("goal") or t.get("title") or ""), files
    finally:
        con.close()


def _plan_once(home: Path, text: str, files: list[Path], seed: list[str], use_ledger: bool, gate: Any, wait_s: float, extra: dict | None = None) -> dict[str, Any]:
    from . import pause
    from .adapters.base import RunContext
    from .app import build
    from .builtins import planner
    from .config import load

    with tempfile.TemporaryDirectory(prefix="plan-replay-") as tmp:
        work = Path(tmp)
        if (home / "usine.toml").exists():
            shutil.copy2(home / "usine.toml", work / "usine.toml")
        os.environ["USINE_HOME"] = str(work)
        u = build(load())
        pause.set_global_home(home)
        try:
            ids = [u.artifacts.put_bytes(f"inputs/{p.name}", p.read_bytes(), filename=p.name).id for p in files if p.exists()]
            t = u.engine.create_ticket(text[:80])
            if use_ledger:
                for s in seed:
                    plan_ledger.record_rejection(u.store, s, "seed")
            task = SimpleNamespace(id="tsk_replay", ticket_id=t.id, title="plan replay", params=({} if use_ledger else {"no_plan_ledger": True}) | (extra or {}))
            ctx = RunContext(task=task, inputs={"request": text, "project_id": None, "attachments": ids}, run_id="replay", workdir=work,
                             artifacts=u.artifacts, deadline=time.monotonic() + 1800, settings=u.settings, gate=gate,
                             catalogue=dict(u.registry.catalogue()))
            t0 = time.monotonic()
            end = t0 + wait_s
            error = None
            while True:
                try:
                    planner.plan(ctx)
                    break
                except Exception as e:  # noqa: BLE001
                    msg = str(e)
                    if ("GPU" in msg or "ComfyUI" in msg or type(e).__name__ == "TransientError") and time.monotonic() < end:
                        time.sleep(30)
                        continue
                    error = msg[:300]
                    break
            st = plan_ledger.stats(u.store)
            return {"seconds": round(time.monotonic() - t0), "first_try": st["first_try"], "second_try": st["second_try"],
                    "failed": st["failed"], "error": error}
        finally:
            u.close()


def run(home: Path, max_cases: int, wait_s: float) -> dict[str, Any]:
    from .config import load
    from .host import GpuGate

    os.environ["USINE_HOME"] = str(home)
    s = load()
    gate = GpuGate(s.ollama.url, s.host.comfy_url if s.host.yield_to_studio else None, s.host.gpu_lease_dir, owner="plan-replay")
    refusals = past_refusals(home)
    cases = sorted(refusals, key=lambda k: -len(refusals[k]))[:max_cases]
    rows = []
    for tid in cases:
        text, files = request_of(home, tid)
        seed = [r for k, v in refusals.items() if k != tid for r in v]  # leave-one-out
        for variant in ("without", "with"):
            t0 = time.monotonic()
            while not judge_check.quiet(home, gate):
                if time.monotonic() - t0 > wait_s:
                    raise TimeoutError("the factory stayed busy")
                time.sleep(30)
            r = _plan_once(home, text, files, seed, variant == "with", gate, wait_s)
            rows.append({"ticket": tid, "variant": variant, "seed_reasons": len(seed) if variant == "with" else 0, **r})
            print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    return {"summary": summarize(rows), "rows": rows}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out = {}
    for v in ("without", "with"):
        rs = [r for r in rows if r["variant"] == v]
        n = len(rs)
        out[v] = {"requests": n, "first_try": sum(r["first_try"] for r in rs), "second_try": sum(r["second_try"] for r in rs),
                  "refused": sum(r["failed"] for r in rs), "mean_seconds": round(sum(r["seconds"] for r in rs) / n) if n else None}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--home", required=True, type=Path)
    ap.add_argument("--max", type=int, default=6)
    ap.add_argument("--wait-min", type=float, default=240)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    rep = run(a.home, a.max, a.wait_min * 60)
    print(json.dumps(rep["summary"], ensure_ascii=False, indent=1))
    if a.out:
        a.out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
