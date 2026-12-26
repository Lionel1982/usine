"""Quality loop (23/12, mission « fiabilisation et évolution », phase 4): produce, measure the real result, name the defects,
try a correction, compare comparable productions, keep what really improves, reuse it.

Nothing here believes a report. A production is measured from facts the factory already stores (outcome.py: deliverable,
verification, required criteria, review verdict). A correction method is a small change (a hint added to the prompt) with an id;
it is `adopted` only when productions of the SAME scenario made with it score clearly better than the baseline productions of that
scenario, with no loss in success. A later regression retires it. Files, under `<home>/quality/`:

    measures.jsonl   one row per measured production: scenario, kind, method, score, outcome, defect classes
    methods.json     the catalogue of tried methods with their status: candidate -> adopted | rejected | retired, and the evidence

Score of a production, in [0, 1]: base by outcome (failed 0, executed .1, produced .3, verified .6, succeeded .9) plus .1 times
the share of required criteria satisfied when the outcome is verified or succeeded. It is deliberately coarse: it orders
productions, it does not pretend to measure beauty.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("usine.quality_loop")

BASE = {"failed": 0.0, "executed": 0.1, "produced": 0.3, "verified": 0.6, "succeeded": 0.9}
MIN_DELTA = 0.1  # mean score gain that counts as an improvement
MIN_RUNS = 2  # comparable productions needed on each side before a verdict
_lock = threading.RLock()

# Defect classes, read in the wording of review remarks (French or English). A class groups remarks; it never judges.
DEFECT_CLASSES: dict[str, tuple[str, ...]] = {
    "off_brief": ("ne correspond pas", "hors sujet", "off brief", "does not match", "not match the brief", "ne respecte pas la demande", "design original"),
    "style": ("style", "anime", "cartoon", "realiste", "palette"),
    "anatomy": ("anatomie", "anatomy", "membre", "jambes", "bras", "visage", "face", "mains", "doigts"),
    "identity": ("meme personnage", "identite", "different person", "incoherent", "coherence", "same character"),
    "geometry": ("anguleux", "angular", "polygon", "mesh", "texture", "uv", "geometr"),
    "empty": ("vide", "empty", "absent", "manquant", "missing", "aucun"),
    "legibility": ("texte", "text", "lisible", "legib", "bulle", "dialogue"),
    "motion": ("mouvement", "motion", "anim", "saccad", "flicker", "fige"),
}
# Candidate corrections per defect class: hints added to the prompt of a redo. Tried one at a time, kept only on evidence.
CANDIDATES: dict[str, list[tuple[str, str]]] = {
    "off_brief": [("brief_first", "Stay strictly faithful to the request: show every element it names, add nothing it does not mention.")],
    "style": [("style_lock", "Keep one single art style across the whole result; do not mix rendering styles.")],
    "anatomy": [("anatomy_check", "Respect the exact anatomy and counts of each subject; no extra or missing parts.")],
    "identity": [("identity_words", "Describe each recurring character with the same fixed words in every shot and keep their outfit unchanged.")],
    "geometry": [("smooth_geometry", "Smooth organic forms, clean silhouette, no sharp angular facets, evenly detailed surfaces.")],
    "empty": [("deliver_all", "Produce every requested part completely; an empty or missing part is a failure.")],
    "legibility": [("clear_text", "Any text or speech must be short, large and fully legible.")],
    "motion": [("steady_motion", "Smooth continuous motion, no flicker, no frozen frames, same framing within a shot.")],
}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _dir(home: str | Path) -> Path:
    d = Path(home) / "quality"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _plain(text: str) -> str:
    import unicodedata

    return unicodedata.normalize("NFKD", str(text or "").lower()).encode("ascii", "ignore").decode("ascii")


def classify_defects(remarks: list[str]) -> list[str]:
    """Defect classes met in review remarks, most frequent first."""
    counts: dict[str, int] = {}
    for r in remarks:
        t = _plain(r)
        for cls, words in DEFECT_CLASSES.items():
            if any(w in t for w in words):
                counts[cls] = counts.get(cls, 0) + 1
    return sorted(counts, key=lambda c: -counts[c])


def score_of(outcome: str, required_total: int = 0, required_satisfied: int = 0) -> float:
    s = BASE.get(outcome, 0.0)
    if outcome in ("verified", "succeeded") and required_total:
        s += 0.1 * required_satisfied / required_total
    return round(min(s, 1.0), 3)


def scenario_key(title: str, goal: str = "") -> str:
    """Productions are comparable when they answer the same scenario: a bench case id (B02A01) when the title names one, else the
    first words of the title, normalised."""
    m = re.search(r"\b([A-Z]\d{2}[A-Z]\d{2})\b", f"{title} {goal}")
    if m:
        return m.group(1)
    return "-".join(re.findall(r"[a-z0-9]+", _plain(title))[:6]) or "sans-titre"


def kind_of(capability: str) -> str:
    c = str(capability or "")
    return "video" if "video" in c else "3d" if "3d" in c else "image" if "image" in c else "other"


# ---------------------------------------------------------------------------- measuring


def measure(store: Any, ticket_id: str) -> dict[str, Any] | None:
    """The measurement of a finished ticket from what the store holds (no model call). None for an unfinished or unknown ticket."""
    from . import meta, outcome, review
    from .contracts import Ticket

    t = store.get(Ticket, ticket_id)
    if t is None:
        return None
    res = outcome.for_ticket(store, ticket_id)
    if res["outcome"] in (outcome.IN_PROGRESS, outcome.CANCELLED):
        return None
    progress = meta.load_progress(store, ticket_id)
    rows = [c for c in ((progress or {}).get("criteria") or []) if isinstance(c, dict) and c.get("required", True)]
    ok = sum(1 for c in rows if c.get("status") == "satisfied")
    try:
        verdicts = [v for v in (review.view(store, ticket_id) or {}).get("verdicts", []) if v.get("status") == "succeeded"]
    except Exception:  # noqa: BLE001
        verdicts = []
    last = max(verdicts, key=lambda v: int(v.get("round") or 0)) if verdicts else {}
    remarks = [str(x.get("text") if isinstance(x, dict) else x) for x in (last.get("upheld") or [])] + [res.get("reason") or ""]
    from .contracts import Task

    caps = " ".join(x.capability for x in store.find(Task, ticket_id=ticket_id))
    return {"ticket": ticket_id, "scenario": scenario_key(t.title or "", t.goal or ""), "kind": kind_of(caps),
            "outcome": res["outcome"], "score": score_of(res["outcome"], len(rows), ok), "defects": classify_defects(remarks), "at": _now()}


def record(home: str | Path, row: dict[str, Any]) -> dict[str, Any]:
    """Append a measurement (one per ticket: a re-measure replaces the earlier row). The method it was made with comes from `enroll`."""
    with _lock:
        f = _dir(home) / "measures.jsonl"
        rows = [r for r in read(home) if r["ticket"] != row["ticket"]]
        row = {**row, "method": row.get("method") or applied(home).get(row["ticket"], "baseline")}
        rows.append(row)
        f.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        return row


def read(home: str | Path) -> list[dict[str, Any]]:
    f = _dir(home) / "measures.jsonl"
    out = []
    for line in f.read_text(encoding="utf-8").splitlines() if f.is_file() else []:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


# ---------------------------------------------------------------------------- methods


def _methods_file(home: str | Path) -> Path:
    return _dir(home) / "methods.json"


def methods(home: str | Path) -> dict[str, dict[str, Any]]:
    try:
        return json.loads(_methods_file(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_methods(home: str | Path, m: dict[str, dict[str, Any]]) -> None:
    f = _methods_file(home)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def _applied_file(home: str | Path) -> Path:
    return _dir(home) / "applied.json"


def applied(home: str | Path) -> dict[str, str]:
    try:
        return json.loads(_applied_file(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def propose(home: str | Path, scenario: str, defects: list[str]) -> dict[str, Any] | None:
    """The next correction worth testing on this scenario: the first candidate for the most frequent defect that was not yet tried
    there. None when the scenario has nothing left to try (the loop never invents a method outside the catalogue)."""
    with _lock:
        m = methods(home)
        for cls in defects:
            for mid, hint in CANDIDATES.get(cls, []):
                tried = m.get(mid, {}).get("scenarios", {})
                if scenario not in tried:
                    m.setdefault(mid, {"hint": hint, "defect": cls, "status": "candidate", "scenarios": {}, "evidence": []})
                    m[mid]["scenarios"][scenario] = "proposed"
                    _save_methods(home, m)
                    return {"method": mid, "hint": hint, "defect": cls}
    return None


def enroll(home: str | Path, ticket_id: str, method_id: str) -> None:
    """The redo `ticket_id` is made with `method_id` (its hint is added to the prompt by `hints_for`)."""
    with _lock:
        a = applied(home)
        a[ticket_id] = method_id
        f = _applied_file(home)
        f.write_text(json.dumps(a, indent=1), encoding="utf-8")


def hints_for(home: str | Path, ticket_id: str = "", kind: str = "") -> list[str]:
    """Hints to add to the prompt of a production: the method it was enrolled in, plus every adopted method (kept because it
    measurably helped). Adopted methods only apply to the kind of production they were proven on."""
    m = methods(home)
    out: list[str] = []
    mine = applied(home).get(ticket_id, "")
    if mine in m and m[mine]["status"] in ("candidate", "adopted"):
        out.append(m[mine]["hint"])
    for mid, d in m.items():
        if d["status"] == "adopted" and mid != mine and (not kind or kind in d.get("kinds", [kind])):
            out.append(d["hint"])
    return out


def compare(home: str | Path, scenario: str, method_id: str) -> dict[str, Any]:
    """Method vs baseline on the SAME scenario. `improved` needs MIN_RUNS productions each side, a mean score gain of MIN_DELTA and no
    drop in the success rate; `regressed` is the mirror; anything else is `inconclusive` (with why)."""
    rows = [r for r in read(home) if r["scenario"] == scenario]
    base = [r for r in rows if r["method"] == "baseline"]
    cand = [r for r in rows if r["method"] == method_id]
    out: dict[str, Any] = {"scenario": scenario, "method": method_id, "baseline_runs": len(base), "method_runs": len(cand)}
    if len(base) < MIN_RUNS or len(cand) < MIN_RUNS:
        return {**out, "verdict": "inconclusive", "why": f"needs {MIN_RUNS} comparable productions on each side"}
    mean = lambda xs: sum(x["score"] for x in xs) / len(xs)  # noqa: E731
    rate = lambda xs: sum(1 for x in xs if x["outcome"] == "succeeded") / len(xs)  # noqa: E731
    d = round(mean(cand) - mean(base), 3)
    out.update(baseline_score=round(mean(base), 3), method_score=round(mean(cand), 3), delta=d,
               baseline_success=round(rate(base), 2), method_success=round(rate(cand), 2))
    if d >= MIN_DELTA and rate(cand) >= rate(base):
        verdict = "improved"
    elif d <= -MIN_DELTA or rate(cand) < rate(base) - 0.2:
        verdict = "regressed"
    else:
        verdict = "inconclusive"
    return {**out, "verdict": verdict, "evidence": [r["ticket"] for r in cand]}


def review_methods(home: str | Path) -> list[dict[str, Any]]:
    """Run the comparison for every method on every scenario it was tried on, and update statuses: adopted when it improved at least
    one scenario and regressed none; rejected when it regressed; a previously adopted method that now regresses is retired."""
    with _lock:
        m = methods(home)
        report = []
        for mid, d in m.items():
            res = [compare(home, s, mid) for s in d["scenarios"]]
            res = [r for r in res if r["method_runs"]]
            better = [r for r in res if r["verdict"] == "improved"]
            worse = [r for r in res if r["verdict"] == "regressed"]
            if worse:
                d["status"] = "retired" if d["status"] == "adopted" else "rejected"
            elif better:
                d["status"] = "adopted"
                d["kinds"] = sorted({r["kind"] for r in read(home) if r["method"] == mid})
            d["evidence"] = [{k: r[k] for k in ("scenario", "verdict", "delta", "baseline_runs", "method_runs") if k in r} for r in res]
            report.append({"method": mid, "status": d["status"], "evidence": d["evidence"]})
        _save_methods(home, m)
        return report


def subscribe(u: Any) -> Any:
    """Event bus subscriber: each finished ticket is measured, then methods are reviewed. Local, no model."""

    def on_event(ev: Any) -> None:
        if ev.type == "ticket.status" and str(ev.data.get("to")) in ("done", "failed") and ev.ticket_id:
            try:
                row = measure(u.store, ev.ticket_id)
                if row:
                    record(u.settings.home, row)
                    review_methods(u.settings.home)
            except Exception:
                log.exception("quality measure %s", ev.ticket_id)

    return u.bus.subscribe(on_event, "ticket.status")
