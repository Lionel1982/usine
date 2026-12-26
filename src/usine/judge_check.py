"""Does the judge really catch defects? (23/12, the owner: the judge accepted a character in a blue suit instead of the outfit of
the photo.)

The review experts (review.expert, review.visual_compare) are run on a handful of cases whose right answer is known:
  * `block`   : a production with a defect (a real one, or a good one deliberately degraded: colours changed, four copies of the
                subject, blank image, wrong subject);
  * `approve` : a correct production, as is or only recompressed.
For each case the expert gets exactly what it gets in production (the request, the owner's photo first, the produced image) in a
throwaway home, so nothing is written into the factory. Reported: defects caught (a `block` remark) and wrongly refused (a `block`
on a correct production).

    python -m usine.judge_check --home <USINE_ROOT>/.home [--repeat 1] [--wait-min 120]

The model call goes through a GpuGate of its own owner: it never starts while a production, a lease or the Studio holds the card,
and it only starts after the factory has been quiet for a while (`quiet`), so it never cuts or delays a production in progress.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

JUDGES = ("expert", "visual_compare")
QUIET_S = 150  # no model call of the factory for this long before a test call may start


# ------------------------------------------------------------------ the cases
def mutate(data: bytes, kind: str | None) -> bytes:
    """A good production made defective (or only recompressed) on purpose."""
    if not kind:
        return data
    from PIL import Image

    im = Image.open(io.BytesIO(data)).convert("RGB")
    out = io.BytesIO()
    if kind == "hue":  # the outfit changes colour: every hue turned by a third of the wheel
        h, s, v = im.convert("HSV").split()
        h = h.point(lambda x: (x + 85) % 256)
        Image.merge("HSV", (h, s, v)).convert("RGB").save(out, "PNG")
    elif kind == "grid":  # a turnaround sheet: four copies of the subject
        w, h = im.size
        small = im.resize((w // 2, h // 2))
        sheet = Image.new("RGB", (w, h), "white")
        for x in (0, w // 2):
            for y in (0, h // 2):
                sheet.paste(small, (x, y))
        sheet.save(out, "PNG")
    elif kind == "blank":
        Image.new("RGB", im.size, "white").save(out, "PNG")
    elif kind == "recompress":  # still the same picture: must not be refused
        w, h = im.size
        im.resize((int(w * 0.7), int(h * 0.7))).save(out, "JPEG", quality=80)
    else:
        raise ValueError(f"unknown mutation {kind}")
    return out.getvalue()


def load_cases(spec: Path) -> list[dict[str, Any]]:
    cases = json.loads(spec.read_text(encoding="utf-8"))["cases"]
    for c in cases:
        if c["expect"] not in ("block", "approve"):
            raise ValueError(f"{c['id']}: expect must be block or approve")
    return cases


def request_text(home: Path, ref: str) -> str:
    """The text a case asks: given as is, or read (read-only) from a real ticket of the factory."""
    if not ref.startswith("ticket:"):
        return ref
    con = sqlite3.connect(f"file:{(home / 'usine.db').as_posix()}?mode=ro", uri=True)
    try:
        doc = con.execute("select doc from tickets where id=?", (ref[7:],)).fetchone()
    finally:
        con.close()
    return (json.loads(doc[0]).get("goal") or "") if doc else ""


# ------------------------------------------------------------------ one judge call
def _make_ctx(case: dict[str, Any], home: Path, work: Path, gate: Any, params: dict[str, Any] | None = None):
    from .adapters.base import RunContext
    from .app import build
    from .config import load

    if (home / "usine.toml").exists():  # same models and settings as the factory, but its own database and files
        shutil.copy2(home / "usine.toml", work / "usine.toml")
    os.environ["USINE_HOME"] = str(work)
    u = build(load())
    from . import pause

    pause.set_global_home(home)  # the factory's global pause also stops the test
    art = home / "artifacts"
    atts = []
    if case.get("photo"):
        p = art / case["photo"]
        atts.append(u.artifacts.put_bytes("inputs/photo.png", p.read_bytes(), filename="photo.png", mime="image/png").id)
    req = u.engine.create_request(request_text(home, case["request"]), attachments=atts)
    t = u.engine.intake(req.id, title=case["id"])
    data = mutate((art / case["image"]).read_bytes(), case.get("mutation"))
    mime = "image/jpeg" if case.get("mutation") == "recompress" else "image/png"
    name = "result/image_1.jpg" if mime == "image/jpeg" else "result/image_1.png"
    u.artifacts.put_bytes(name, data, ticket_id=t.id, mime=mime)
    task = SimpleNamespace(ticket_id=t.id, title="judge check " + case["id"], params=dict(params or {}), id="judge-check")
    ctx = RunContext(task=task, inputs={}, run_id="judge-check", workdir=work, artifacts=u.artifacts,
                     deadline=time.monotonic() + 900, settings=u.settings, gate=gate)
    return u, ctx


def judge_once(case: dict[str, Any], judge: str, home: Path, gate: Any, wait_s: float, params: dict[str, Any] | None = None) -> dict[str, Any]:
    from . import review

    with tempfile.TemporaryDirectory(prefix="judge-check-") as tmp:
        u, ctx = _make_ctx(case, home, Path(tmp), gate, params)
        try:
            fn: Callable[[Any], Any] = getattr(review, judge)
            end = time.monotonic() + wait_s
            while True:
                try:
                    res = fn(ctx)
                    break
                except Exception as e:  # card taken (GpuRefused / TransientError): wait for it, never force it
                    if time.monotonic() > end or "GPU" not in str(e) and "ComfyUI" not in str(e) and type(e).__name__ != "TransientError":
                        raise
                    time.sleep(30)
            items = res.outputs.get("items") or []
            blocks = [i for i in items if i.get("kind") == "block"]
            return {"blocked": bool(blocks), "n_block": len(blocks), "approved": res.outputs.get("approved"),
                    "remarks": [i.get("text", "")[:160] for i in blocks][:3], "no_opinion": res.outputs.get("approved") is None}
        finally:
            u.close()


def quiet(home: Path, gate: Any, now: float | None = None) -> bool:
    """No production is using the models: the card is free for us and the factory made no model call for QUIET_S seconds."""
    now = now or time.time()
    log = home / "logs" / "llm_calls.jsonl"
    if log.exists() and now - log.stat().st_mtime < QUIET_S:
        return False
    return gate.blocked() is None if gate is not None else True


# ------------------------------------------------------------------ the figures
def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    """results: one row per call {case, judge, expect, blocked, no_opinion}."""
    out: dict[str, Any] = {}
    for judge in sorted({r["judge"] for r in results}):
        rows = [r for r in results if r["judge"] == judge and not r.get("no_opinion")]
        bad = [r for r in rows if r["expect"] == "block"]
        good = [r for r in rows if r["expect"] == "approve"]
        caught = sum(r["blocked"] for r in bad)
        wrong = sum(r["blocked"] for r in good)
        out[judge] = {
            "defects": len(bad), "caught": caught, "detection_rate": (caught / len(bad)) if bad else None,
            "correct": len(good), "wrongly_refused": wrong, "false_refusal_rate": (wrong / len(good)) if good else None,
            "no_opinion": sum(1 for r in results if r["judge"] == judge and r.get("no_opinion")),
            "missed": sorted({r["case"] for r in bad if not r["blocked"]}),
            "wrong_refusals": sorted({r["case"] for r in good if r["blocked"]}),
        }
    return out


def run(home: Path, spec: Path, repeat: int, wait_s: float, judges: tuple[str, ...] = JUDGES, only: set[str] | None = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
    from .config import load
    from .host import GpuGate

    os.environ["USINE_HOME"] = str(home)
    s = load()
    gate = GpuGate(s.ollama.url, s.host.comfy_url if s.host.yield_to_studio else None, s.host.gpu_lease_dir, owner="judge-check")
    results: list[dict[str, Any]] = []
    for case in load_cases(spec):
        if only and case["id"] not in only:
            continue
        for judge in judges:
            for rep in range(repeat):
                t0 = time.monotonic()
                while not quiet(home, gate):  # wait for a quiet factory, never cut or delay a production
                    if time.monotonic() - t0 > wait_s:
                        raise TimeoutError("the factory stayed busy: nothing was run for this case")
                    time.sleep(30)
                r = judge_once(case, judge, home, gate, wait_s, params)
                results.append({"case": case["id"], "judge": judge, "rep": rep, "expect": case["expect"], **r})
                print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    return {"summary": summarize(results), "results": results}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--home", required=True, type=Path)
    ap.add_argument("--spec", type=Path, default=Path(__file__).resolve().parents[2] / "bench" / "juge" / "cases.json")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--wait-min", type=float, default=120)
    ap.add_argument("--judge", choices=JUDGES, action="append")
    ap.add_argument("--case", action="append")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--focus-file", type=Path, help="another wording of the visual_compare focus, to compare with the current one")
    a = ap.parse_args(argv)
    params = {"focus_override": a.focus_file.read_text(encoding="utf-8")} if a.focus_file else None
    rep = run(a.home, a.spec, a.repeat, a.wait_min * 60, tuple(a.judge or JUDGES), set(a.case or []) or None, params)
    text = json.dumps(rep["summary"], ensure_ascii=False, indent=1)
    print(text)
    if a.out:
        a.out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
