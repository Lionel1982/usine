"""Reference bench: the same trials as the model bench, judged twice and reported without a forced ranking (13/12).

The model bench (bench.py) says a trial succeeded when the ticket's own checks pass. Those checks were written when the ticket
was delivered, by a model or a supervisor, and a weak one lets wrong code through. This module adds a second, independent
verdict: after the model's work, the tests of the main branch TODAY that import one of the ticket's files must all pass, and
no test that passed on the base may turn red. The two verdicts are never merged: `ok_ticket` is the old one, `ok_regression`
the new one, `ok_both` their conjunction. Nothing of bench.py is changed; this module only calls it.

Cases come from a file written by a drawing with a fixed seed (see the file's `regle`), never picked by hand."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

CASES_FILE = "bench_reference_cas.json"
RESULT_NAME = "resultats_reference.jsonl"  # next to the model bench's file, never mixed with it
MAX_TESTS_PER_CASE = 25  # a case touching more tests than this is narrowed by name (see narrow_tests)
TEST_TIMEOUT_S = 300


def load_cases(path: str | Path) -> dict[str, str]:
    """{ticket: delivery commit} from a drawing file. Refuses a file without cases or with a case lacking its commit."""
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    cases = data.get("cas") or []
    if not cases:
        raise ValueError(f"{path}: no case")
    out: dict[str, str] = {}
    for c in cases:
        if not c.get("ticket") or not c.get("commit_livraison"):
            raise ValueError(f"{path}: a case has no ticket or no delivery commit: {c}")
        out[str(c["ticket"])] = str(c["commit_livraison"])
    return out


def import_stems(files: list[str]) -> list[str]:
    """File names (without extension) a test must mention to count as touching the ticket's files."""
    return sorted({os.path.splitext(os.path.basename(f))[0] for f in files if "*" not in f})


def tests_touching(sources: dict[str, str], files: list[str]) -> list[str]:
    """Tests (path -> text) that import or name one of the ticket's files. Pure: no git, no disk."""
    stems = import_stems(files)
    hit = []
    for path, text in sorted(sources.items()):
        if any(re.search(r"[/'\"]" + re.escape(s) + r"(\.m?js|\.jsx|\.py)?['\"]", text) for s in stems):
            hit.append(path)
    return hit


def narrow_tests(tests: list[str], hint: str, limit: int = MAX_TESTS_PER_CASE) -> list[str]:
    """When a case touches too many tests (U94: server.js, 88 tests), keep those whose path contains a word of the ticket's
    title, a rule written in advance; never silently drop tests otherwise. Returns the list unchanged below the limit."""
    if len(tests) <= limit:
        return tests
    words = {w.lower() for w in re.findall(r"[A-Za-z]{4,}", hint)}
    kept = [t for t in tests if any(w in t.lower() for w in words)]
    return kept[:limit] if kept else tests[:limit]


def regression_verdict(before: dict[str, bool], after: dict[str, bool]) -> dict[str, Any]:
    """Second verdict. `before`/`after` = {test: passed} on the base and after the model's work. Pure.
    ok = every test that passed before still passes (nothing turned red). `broken` names the ones that did."""
    broken = sorted(t for t, was in before.items() if was and not after.get(t, False))
    return {"ok": not broken, "broken": broken, "tests": len(after), "green_after": sum(1 for v in after.values() if v)}


def summarize(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per model: trials, successes under each verdict, and the cases where the two verdicts disagree. Pure."""
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        m = out.setdefault(r["modele"], {"trials": 0, "ok_ticket": 0, "ok_regression": 0, "ok_both": 0, "disagree": [], "seconds": 0.0})
        m["trials"] += 1
        m["seconds"] += float(r.get("duree_s") or 0)
        a, b = bool(r.get("ok_ticket")), bool(r.get("ok_regression"))
        m["ok_ticket"] += a
        m["ok_regression"] += b
        m["ok_both"] += a and b
        if a != b:
            m["disagree"].append({"ticket": r["ticket"], "essai": r.get("essai"), "ok_ticket": a, "ok_regression": b, "broken": r.get("casses", [])})
    return out


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% interval of a rate. 0 trials -> (0, 1): nothing is known."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return max(0.0, c - h), min(1.0, c + h)


def report(rows: list[dict[str, Any]], cases_meta: dict[str, Any] | None = None) -> str:
    """Readable report. No ranking: two models whose intervals overlap are said to be indistinguishable."""
    s = summarize(rows)
    if not s:
        return "# Reference bench\n\nNo trial recorded.\n"
    L = ["# Reference bench", ""]
    if cases_meta:
        L += [f"Cases: {cases_meta.get('n_cases', '?')} drawn with seed {cases_meta.get('graine', '?')} (strata fingerprint {cases_meta.get('empreinte_des_strates', '?')}).", ""]
    L += ["| Model | Trials | Ticket's checks | Nothing broken | Both | Time |", "|---|---|---|---|---|---|"]
    for model, m in sorted(s.items()):
        cells = []
        for k in ("ok_ticket", "ok_regression", "ok_both"):
            lo, hi = wilson(m[k], m["trials"])
            cells.append(f"{m[k]}/{m['trials']} ({lo * 100:.0f}-{hi * 100:.0f} %)")
        L.append(f"| {model} | {m['trials']} | " + " | ".join(cells) + f" | {m['seconds'] / 60:.0f} min |")
    L += ["", "Intervals that overlap do not separate two models.", ""]
    for model, m in sorted(s.items()):
        if m["disagree"]:
            L += [f"## Where the two verdicts disagree: {model}", ""]
            for d in m["disagree"]:
                what = "passes the ticket's checks but breaks " + ", ".join(d["broken"][:4]) if d["ok_ticket"] else "breaks nothing but fails the ticket's checks"
                L.append(f"- {d['ticket']} (attempt {d['essai']}): {what}")
            L.append("")
    return "\n".join(L)
