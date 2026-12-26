"""The "Models" page: for each role, how well each model does, from the owner's own bench, and the incongruities.

Two honest limits, shown on the page instead of hidden:
- only the developer role ("coder") has measurements today (169 bench trials); every other role says "never measured";
- claims published elsewhere (vendors, papers) are entered by hand in <home>/model_claims.json, never guessed. With no such
  file the "claimed best" column is empty and says so.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..backlog_map import LEGACY_BENCH_DIR, LEGACY_BENCH_RESULT_NAME, LEGACY_BENCH_RESULTS
from . import MIN_SAMPLE, Result, compare, top_two
from .bench_import import load_bench_many

ROLES = ("coder", "planner", "writer", "architect", "reviewer", "decomposer", "ui_tester", "judge")
# 15/12: "doctor" was listed but no model is ever called for it (removed); the test judge (the juge_test key) is called but was
# not listed (added). French names and descriptions of the roles are in the page (static/app.js), not here.
BENCH_FILE = LEGACY_BENCH_RESULTS  # relative to the repository the bench ran in


def load_claims(home: Path) -> list[Result]:
    """Published results typed in by the owner: [{"model": ..., "role": ..., "successes": n, "trials": n, "harness": ...,
    "reported_by": "vendor"|"independent", "source": url}]. Missing or unreadable file = no claims."""
    path = home / "model_claims.json"
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return []
    out: list[Result] = []
    for r in rows if isinstance(rows, list) else []:
        try:
            out.append(
                Result(
                    str(r["model"]), str(r["role"]), "claim", int(r["successes"]), int(r["trials"]),
                    harness=str(r.get("harness", "")), reported_by=str(r.get("reported_by", "")), note=str(r.get("source", "")),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _row(r: Result | None) -> dict[str, Any] | None:
    if r is None:
        return None
    lo, hi = r.interval
    return {
        "model": r.model, "rate": round(r.rate, 3), "successes": r.successes, "trials": r.trials,
        "low": round(lo, 3), "high": round(hi, 3), "low_sample": r.low_sample, "harness": r.harness,
        "source": r.source, "reported_by": r.reported_by, "note": r.note,
        "median_s": r.median_s, "tokens_s": r.tokens_s,
    }


def selected_models(settings_models: dict[str, str] | None) -> dict[str, str]:
    """role -> model chosen in usine.toml [models]. 'coder' is the developer of the ticket loop."""
    return dict(settings_models or {})


def bench_files(home: Path, project_roots: list[Path | None], project_ids: list[str]) -> list[Path]:
    """Every file of bench results that exists: the platform's own (under <home>/repos/<project>/, where a bench started
    from the Models page writes) first, then the legacy one in the repository the old factory ran in (history before 13/12).
    Results of several projects add up: they measure the same models."""
    found: list[Path] = []
    for pid in project_ids:
        f = Path(home, "repos", pid, *LEGACY_BENCH_DIR, LEGACY_BENCH_RESULT_NAME)
        if f.is_file() and f not in found:
            found.append(f)
    for root in project_roots:
        if root:
            f = Path(root) / BENCH_FILE
            if f.is_file() and f not in found:
                found.append(f)
    return found


def models_view(
    home: Path,
    bench_path: str | Path | list[str | Path] | None,
    settings_models: dict[str, str] | None,
    extra: list[Result] | None = None,
    effective: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """effective: role -> {"model", "where"}: the model really called when nothing is chosen in [models] (loop key or default)."""
    results: list[Result] = []
    notes: list[str] = []
    paths = bench_path if isinstance(bench_path, list) else ([bench_path] if bench_path else [])
    existing = [Path(x) for x in paths if x and Path(x).exists()]
    if existing:
        results += load_bench_many(existing)
    else:
        notes.append("bench file not found: no local measurement is shown")
    results += load_claims(home) + list(extra or [])
    chosen = selected_models(settings_models)
    roles: list[dict[str, Any]] = []
    for role in ROLES:
        eff = (effective or {}).get(role) or {}
        sel = chosen.get(role, "") or eff.get("model", "")
        info = {"where": "models" if chosen.get(role) else eff.get("where", "")}
        local = [r for r in results if r.role == role and r.source != "claim"]
        claims = [r for r in results if r.role == role and r.source == "claim"]
        if not local and not claims and not sel:
            roles.append({"role": role, "selected": "", "measured": False, "note": "no model chosen and never measured"})
            continue
        cmp = compare(results, role, sel) if sel else None
        cols = top_two(results, role)
        roles.append(
            {
                "role": role,
                **info,
                "selected": sel,
                "measured": bool(local),
                "selected_local": _row(cmp.selected_local) if cmp else None,
                "best_local": _row(cmp.best_local) if cmp else _row(cols["local"][0] if cols["local"] else None),
                "best_claim": _row(cmp.best_claim) if cmp else _row(cols["claims"][0] if cols["claims"] else None),
                "best_claim_local": _row(cmp.best_claim_local) if cmp else None,
                "top_local": [_row(r) for r in cols["local"]],
                "top_claims": [_row(r) for r in cols["claims"]],
                "incongruities": cmp.incongruities if cmp else ([] if local else ["never measured here"]),
            }
        )
    models: dict[str, dict[str, Any]] = {}
    for r in results:
        m = models.setdefault(r.model, {"model": r.model, "by_role": []})
        m["by_role"].append(_row(r) | {"role": r.role})
    return {"min_sample": MIN_SAMPLE, "roles": roles, "models": sorted(models.values(), key=lambda m: m["model"]), "notes": notes}
