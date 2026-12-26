"""Generic structured content and generic checks: no domain knowledge, everything comes from params.

content.structured : a prompt template + a JSON schema (both from the recipe or the planner) ->
                     validated JSON, stored as an artifact. Cards, scripts, storyboards, menus...
check.thresholds   : compare numbers in an upstream output with bounds; on failure, schedule a
                     repair of a project and a new run of the producing task, like a test failure.
"""

from __future__ import annotations

import fnmatch
import json
from typing import Any

from ..adapters.base import AdapterError, Result, RunContext
from .llm import ask_json
from .software import _brief


def structured(ctx: RunContext) -> Result:
    # 14/12: a schema or instructions given as inputs are used too, and without a schema any JSON object is accepted
    # (before: "params.schema is required" failed the step, and with it the whole video request)
    schema = ctx.params.get("schema") or ctx.inputs.get("schema") or {"type": "object"}
    instructions = ctx.params.get("instructions") or ctx.inputs.get("instructions") or ctx.task.title
    context = json.dumps({k: v for k, v in ctx.inputs.items() if k not in ("schema", "instructions")}, ensure_ascii=False, indent=1, default=str)
    if len(context) > 40000:
        context = context[:40000] + "\n…(truncated)"
    prompt = f"{_brief(ctx)}\n\nCONTEXT (JSON):\n{context}\n\nTASK:\n{instructions}"
    obj = ask_json(ctx, ctx.params.get("role", "writer"), prompt, schema)
    # A valid JSON response is not proof that a visual/quality control ran.
    # Refuse the common hollow comparison result so the graph cannot continue
    # toward correction or delivery with a zero score caused by missing inputs.
    if isinstance(obj, dict) and obj.get("similarity_score") == 0:
        text = json.dumps(obj, ensure_ascii=False).lower()
        if any(marker in text for marker in ("no concept", "no 3d", "not provided", "missing", "aucun concept", "non fourni")):
            raise AdapterError("quality comparison has insufficient evidence: score 0 with missing reference or production inputs")
    if ctx.params.get("save_as"):
        ctx.save_json(ctx.params["save_as"], obj)
    return Result(outputs=obj if isinstance(obj, dict) else {"items": obj})


def _flatten(obj: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    else:
        out[prefix] = obj
    return out


def _measures(data: Any) -> dict[str, Any]:
    if isinstance(data, dict) and "data" in data and isinstance(data["data"], dict):
        data = data["data"]  # MCP outputs keep structured content under "data"
    return _flatten(data or {})


def thresholds(ctx: RunContext) -> Result:
    """params.rules: [{"path": "by_players.*.win_rate_by_school.*", "min": 0.8, "max": 1.2}]
    inputs.data: the output to check (usually {"from_task": ...}).
    inputs.baseline: the same measure without the change. It is taken by itself when something is out of bounds and the
    producer is run with "overrides": only what the change makes worse (beyond params.tolerance) then counts."""
    flat = _measures(ctx.inputs.get("data"))
    baseline = _measures(ctx.inputs.get("baseline"))
    tolerance = float(ctx.params.get("tolerance", 0.05))
    problems, already = [], 0
    checked = 0
    for rule in ctx.params.get("rules", []):
        for path, value in flat.items():
            if not fnmatch.fnmatch(path, rule["path"]) or not isinstance(value, (int, float)):
                continue
            checked += 1
            before = baseline.get(path)
            known = isinstance(before, (int, float))
            said = f" (without the change: {before})" if known else ""
            if "min" in rule and value < rule["min"]:
                if known and value >= before - tolerance:
                    already += 1
                else:
                    problems.append(f"{path} = {value} < {rule['min']}{said}")
            if "max" in rule and value > rule["max"]:
                if known and value <= before + tolerance:
                    already += 1
                else:
                    problems.append(f"{path} = {value} > {rule['max']}{said}")
    if not checked:
        raise AdapterError("no value matched the threshold rules: the upstream output is not what was expected")
    if not problems:
        return Result(outputs={"passed": True, "checked": checked, "already_out": already})
    producer = ctx.params.get("rerun")  # task template that produces `data` again (e.g. the simulation)
    if "baseline" not in ctx.task.inputs and producer and "overrides" in (producer.get("inputs") or {}):
        from ..contracts import new_id

        base_id = new_id("tsk")
        return Result(
            outputs={"passed": False, "problems": problems},
            continuation=[
                {
                    **producer,
                    "id": base_id,
                    "title": "Measure without the change",
                    "inputs": {k: v for k, v in producer["inputs"].items() if k != "overrides"},
                },
                {
                    "title": ctx.task.title,
                    "capability": ctx.task.capability,
                    "depends_on": [base_id],
                    "inputs": {**ctx.task.inputs, "baseline": {"from_task": base_id}},
                    "params": {k: v for k, v in ctx.params.items() if k != "decisions"},
                },
            ],
        )
    round_ = int(ctx.params.get("round", 1))
    if round_ >= int(ctx.params.get("max_rounds", 3)) or not ctx.params.get("repair_project"):
        raise AdapterError("out of bounds: " + "; ".join(problems[:10]))
    from ..contracts import new_id

    repair_id, rerun_id = new_id("tsk"), new_id("tsk")
    failure = (ctx.params.get("repair_hint", "") + "\nMeasured values out of bounds:\n" + "\n".join(problems)).strip()
    cont = [
        {
            "id": repair_id,
            "title": f"Rebalance (round {round_})",
            "capability": "software.repair",
            "params": {"project": ctx.params["repair_project"], "failure": failure, "round": round_},
        },
    ]
    retest = ctx.params.get("retest")  # task template that tests the repaired project again
    retest_id = new_id("tsk") if retest else None
    if retest:
        # The repair writes new versions of the project files, which start uninspected: a passing test run
        # is what lets delivery accept them (deliver.package refuses uninspected artifacts).
        cont.append({**retest, "id": retest_id, "depends_on": [repair_id]})
    after_repair = retest_id or repair_id
    if producer:
        cont.append(
            {
                **producer,
                "id": rerun_id,
                "depends_on": [after_repair],
                "title": f"{producer.get('title', 'Measure again')} (round {round_ + 1})",
            }
        )
    cont.append(
        {
            "title": f"{ctx.task.title.split(' (round')[0]} (round {round_ + 1})",
            "capability": ctx.task.capability,
            "depends_on": [rerun_id if producer else after_repair],
            "inputs": {**ctx.task.inputs, "data": {"from_task": rerun_id}} if producer else ctx.task.inputs,
            "params": {**{k: v for k, v in ctx.params.items() if k != "decisions"}, "round": round_ + 1},
        }
    )
    return Result(outputs={"passed": False, "problems": problems}, continuation=cont)
