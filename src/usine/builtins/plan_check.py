"""Does a VALID plan answer the request? (24/12, programme section 4.3)

A plan can pass every structural gate and still be wrong: a metric bracket drawn "in millimetres" that is planned as a picture, a
requirement of the request that no task carries. This is a general check, with no list of subjects or keywords: one short model
call compares the request with a compact view of the plan and answers (a) which deliverable the request wants, (b) which one the
plan ends with, (c) which explicit requirements of the request (a dimension, a unit, a format, a count, a named thing) no task
carries. The answer is never trusted blindly: a missing requirement must be quoted from the request and must really be absent from
the plan text, otherwise it is dropped. A refusal goes back to the planner as feedback; nothing is ever removed from the plan to
make it pass, and a check that cannot run (model down) lets the plan through.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..adapters.base import RunContext
from .llm import ask_json

SCHEMA = {
    "type": "object",
    "required": ["deliverable_wanted", "deliverable_produced", "matches", "missing"],
    "properties": {
        "deliverable_wanted": {"type": "string"},
        "deliverable_produced": {"type": "string"},
        "matches": {"type": "boolean"},
        "missing": {
            "type": "array",
            "items": {"type": "object", "required": ["quote"], "properties": {"quote": {"type": "string"}, "why": {"type": "string"}}},
        },
    },
}

SYSTEM = (
    "You check a production plan against the request it answers. You are strict but you never invent: a requirement counts only "
    "if the request states it in so many words."
)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w%./,-]+", " ", str(text or "").casefold()).split())


def summary(ans: dict[str, Any], tasks: list[dict[str, Any]]) -> str:
    """The plan as the checker sees it: goal, acceptance and, for every task, its capability, title and the first values it is given."""
    lines = [f"PLAN TITLE: {str(ans.get('title') or '')[:160]}"]
    for a in (ans.get("acceptance") or [])[:8]:
        lines.append(f"ACCEPTANCE: {str(a)[:200]}")
    for t in tasks:
        params = {k: v for k, v in (t.get("params") or {}).items() if isinstance(v, (str, int, float)) and k not in ("skills",)}
        shown = "; ".join(f"{k}={str(v)[:90]}" for k, v in list(params.items())[:4])
        lines.append(f"TASK {t.get('key') or t.get('title')}: {t.get('capability')} - {str(t.get('title') or '')[:100]} [{shown}]")
    return "\n".join(lines)


def verify(request: str, plan_text: str, answer: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(problems, doubts) of a checker answer. A problem is checkable: a requirement quoted from the request that the plan text does
    not contain; it sends the plan back. A doubt is the checker's own opinion that the plan ends with another kind of deliverable
    than the request (measured on 14 past plans, it differs on wording too often to refuse a plan on it): it is written on the plan,
    not used to refuse it. Pure function (tested without a model)."""
    problems: list[str] = []
    doubts: list[str] = []
    wanted, produced = str(answer.get("deliverable_wanted") or "").strip(), str(answer.get("deliverable_produced") or "").strip()
    if answer.get("matches") is False and wanted and produced:
        doubts.append(f"the request wants {wanted!r} but the plan ends with {produced!r}")
    req_n, plan_n = _norm(request), _norm(plan_text)
    for item in (answer.get("missing") or [])[:6]:
        quote = _norm((item or {}).get("quote") if isinstance(item, dict) else item)
        if len(quote) < 3 or quote not in req_n:
            continue  # not a quote of the request: invented
        if quote in plan_n:
            continue  # the plan does carry it
        problems.append(f"the request says {quote!r} but no task carries it")
    return problems, doubts


def check(ctx: RunContext, request: str, ans: dict[str, Any], tasks: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """(problems to send back to the planner, doubts to write on the plan); both empty when the plan answers the request or when
    the check cannot run."""
    if not tasks or not str(request or "").strip():
        return [], []
    shown = summary(ans, tasks)
    prompt = (
        f"REQUEST:\n{str(request)[:2500]}\n\n{shown}\n\n"
        "1. deliverable_wanted: the final product the request asks for, in a few words (a file kind, a program, a 3D model...).\n"
        "2. deliverable_produced: what the LAST tasks of the plan actually deliver.\n"
        "3. matches: false only if these two are different kinds of thing (a drawing with dimensions is not a picture; a program is not a "
        "document).\n"
        "4. missing: explicit requirements of the request (a dimension, a unit, a format, a count, a named element) that no task of the "
        "plan carries. Give each as an EXACT quote of the request. Leave empty when everything is carried."
    )
    try:
        answer = ask_json(ctx, "planner", prompt, SCHEMA, system=SYSTEM, retries=0)
    except Exception:  # noqa: BLE001 - a check that cannot run must not cost the plan
        return [], []
    if not isinstance(answer, dict):
        return [], []
    return verify(request, json.dumps(tasks, ensure_ascii=False, default=str) + " " + shown, answer)
