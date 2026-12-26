"""What the factory learns from its productions: which method works for which kind of request, which correction cures which defect.

A technical success is not a quality success: the ledger (store.WorkflowStore.record) holds, for every attempt, the MARK of the result
(inspect3d.quality) and its defects, not whether the graph ran. Everything below is computed from that ledger:

  expected(method, kind)   mean mark of the method on this kind of request, pulled toward a PRIOR by 3 pseudo-observations, so a
                           method with no history is tried on its prior and a method with history is judged on its results
  abandoned(method, kind)  >= 3 attempts on the CURRENT version of the method, none passed, mean far under the pass mark: dropped for
                           this kind, until its version changes (a new workflow version is a new chance)
  fix_rate(fix, defect)    share of the times a correction was applied for a defect and the defect was gone on the next attempt
  improve(store, name)     bakes into a new VERSION of a workflow the corrections that proved effective (>= 2 cures, none worse)

No method is forbidden or imposed in code: the priors only say where to start, and the ledger overrides them.
"""

from __future__ import annotations

from typing import Any

from . import inspect3d as I
from .store import WorkflowStore

# Where to start before any experience: the owner's order of 26/12 (Pixal3D multi-view first, Hunyuan multi-view an alternative), then
# single-view methods; the native inflation is a fallback fit for simple objects, weak for characters.
PRIORS = {"comfy.pixal3d_mv": 7.5, "comfy.pixal3d_trellis": 7.0, "comfy.hunyuan_mv": 5.5, "comfy.hunyuan_shape": 5.0, "mesh.inflate": 4.0}
PRIOR_BY_KIND = {("mesh.inflate", "object"): 6.0, ("mesh.inflate", "emblem"): 6.5, ("mesh.inflate", "character"): 2.5}
PSEUDO = 3.0


def _kinds(tags: list[str] | tuple[str, ...]) -> set[str]:
    return {t for t in tags if t in ("character", "object", "emblem", "animal", "vehicle", "building", "creature", "prop")}


def _rows_for(rows: list[dict[str, Any]], method: str, tags: list[str], version: int | None = None) -> list[dict[str, Any]]:
    kinds = _kinds(tags)
    out = []
    for r in rows:
        if r.get("method") != method or r.get("blamed") is False or r.get("quality") is None:
            continue
        if version is not None and r.get("method_version") not in (None, version):
            continue
        if kinds and _kinds(r.get("tags") or []) and not (kinds & _kinds(r.get("tags") or [])):
            continue
        out.append(r)
    return out


def prior(method: str, tags: list[str]) -> float:
    for k in _kinds(tags):
        if (method, k) in PRIOR_BY_KIND:
            return PRIOR_BY_KIND[(method, k)]
    return PRIORS.get(method, 5.0)


def expected(method: str, rows: list[dict[str, Any]], tags: list[str], version: int | None = None) -> tuple[float, int]:
    mine = _rows_for(rows, method, tags, version)
    n = len(mine)
    return (prior(method, tags) * PSEUDO + sum(r["quality"] for r in mine)) / (PSEUDO + n), n


def abandoned(method: str, rows: list[dict[str, Any]], tags: list[str], version: int | None = None) -> tuple[bool, str]:
    mine = _rows_for(rows, method, tags, version)
    if len(mine) >= 3 and not any(r.get("passed") for r in mine):
        mean = sum(r["quality"] for r in mine) / len(mine)
        if mean < I.PASS_MARK - 1.5:
            return True, f"{len(mine)} attempts on this kind of request, none passed, mean mark {mean:.1f}"
    return False, ""


def rank(methods: list[str], rows: list[dict[str, Any]], tags: list[str], versions: dict[str, int] | None = None) -> list[dict[str, Any]]:
    out = []
    for m in methods:
        v = (versions or {}).get(m)
        ab, why = abandoned(m, rows, tags, v)
        e, n = expected(m, rows, tags, v)
        out.append({"method": m, "expected": round(e, 2), "n": n, "abandoned": ab, "why": why})
    return sorted(out, key=lambda x: (x["abandoned"], -x["expected"]))


def fix_rate(rows: list[dict[str, Any]], fix: str, defect: str) -> tuple[float, int]:
    """(share of cures, tries) of `fix` for `defect`, with a mild prior (2 pseudo-tries at 50 %)."""
    tries = [r for r in rows if r.get("fix") == fix and defect in (r.get("fix_for") or [])]
    cures = sum(1 for r in tries if defect in (r.get("fixed") or []))
    return (cures + 1) / (len(tries) + 2), len(tries)


def improve(store: WorkflowStore, name: str) -> dict[str, Any] | None:
    """A new version of workflow `name` with the corrections that proved effective baked in as its defaults, or None.

    Effective = applied at least twice on runs of this workflow's method, and cured their defect at least twice, without a worse mark
    afterwards in a majority of the tries. The corrections that change arguments (guidance, steps, margin of the preparation) are
    written into the nodes; a correction that adds a node (picture preparation, refinement) is added to the graph."""
    from . import fixes

    wf = store.load(name)
    method = wf.get("method")
    rows = [r for r in store.ledger() if r.get("method") == method and r.get("fix")]
    by_fix: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_fix.setdefault(r["fix"], []).append(r)
    new, notes = wf, []
    for fix, rs in by_fix.items():
        cures = [r for r in rs if r.get("fixed")]
        worse = [r for r in rs if (r.get("delta") or 0) < 0]
        if len(cures) >= 2 and len(worse) * 2 < len(rs):
            baked = fixes.bake(new, fix, [r.get("fix_args") or {} for r in cures])
            if baked is not None:
                new = baked
                notes.append(f"{fix}: cured {sorted({d for r in cures for d in r['fixed']})} in {len(cures)} of {len(rs)} tries")
    if not notes:
        return None
    new = {**new, "origin": "improved"}
    v = store.save(new, origin="improved", parent=wf.get("version"), note="; ".join(notes))
    return {"name": name, "version": v, "parent": wf.get("version"), "baked": notes}
