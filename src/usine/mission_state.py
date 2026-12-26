"""The state of a mission that must never be lost when a context is shortened or a run is resumed.

Compaction of a model's context is the usual way to lose a mission: a summary forgets the constraint that mattered,
or summarises a summary. Here the part that must survive is NOT summarised by a model. It is rebuilt, every time,
from the store (ticket, task graph, decisions, artifacts), so it is exact, and it is placed in the prompt FIRST and
in full. Only the free narrative (older steps, long tool outputs) is shortened, deterministically, to what is left of
the budget; nothing of the pack is ever dropped, only its long free texts are cut, and `lost` says what was cut.

Pack (usine.mission_state@1): goal, constraints, decisions, graph, results, artifacts, dependencies, next_steps,
resume. `render()` writes it as a short text for a prompt; `compact()` combines the pack with a long history.
Used by: the resume of an interrupted ticket, the replanning prompt, `usine state <ticket>`, /api/tickets/<id>/state.
"""

from __future__ import annotations

import re
from typing import Any

from .contracts import Artifact, Decision, DecisionStatus, Run, RunStatus, Task, TaskStatus, Ticket

SCHEMA = "usine.mission_state@1"
DONE_TASK = {TaskStatus.SUCCEEDED}
PINNED = ("goal", "constraints", "decisions", "graph", "results", "artifacts", "dependencies", "next_steps", "resume")


def _cut(text: Any, n: int) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _short_outputs(outputs: dict[str, Any], n: int = 160) -> str:
    if not outputs:
        return ""
    for key in ("summary", "text", "result", "answer", "verdict"):
        if outputs.get(key):
            return f"{key}: {_cut(outputs[key], n)}"
    keys = ", ".join(sorted(str(k) for k in outputs)[:8])
    return f"sorties: {keys}"


def build(store: Any, ticket_id: str) -> dict[str, Any]:
    t = store.require(Ticket, ticket_id)
    tasks = store.find(Task, ticket_id=ticket_id)
    by_id = {x.id: x for x in tasks}
    arts = store.find(Artifact, ticket_id=ticket_id)
    decisions = store.find(Decision, ticket_id=ticket_id)
    graph = [{"id": x.id, "title": _cut(x.title, 80), "capability": x.capability, "status": str(getattr(x.status, "value", x.status)),
              "depends_on": list(x.depends_on), "attempts": x.attempts, "why": _cut(x.status_reason, 120)} for x in tasks]
    results = [{"task": x.id, "capability": x.capability, "result": _short_outputs(x.outputs)} for x in tasks if x.status in DONE_TASK and x.outputs]
    latest: dict[str, Artifact] = {}
    for a in arts:  # only the newest version of a logical name matters
        if a.name not in latest or a.version > latest[a.name].version:
            latest[a.name] = a
    artifacts = [{"id": a.id, "name": a.name, "kind": a.kind, "version": a.version, "task": a.task_id,
                  "control": str((a.metadata or {}).get("control_state", ""))} for a in latest.values()]
    ready = [g for g in graph if g["status"] in ("ready", "pending") and all(by_id[d].status in DONE_TASK for d in g["depends_on"] if d in by_id)]
    blocked = [g for g in graph if g["status"] in ("pending",) and g not in ready]
    open_q = [d for d in decisions if d.status == DecisionStatus.OPEN]
    interrupted = []
    for x in tasks:
        if x.status == TaskStatus.RUNNING:
            for r in store.find(Run, task_id=x.id):
                if r.status == RunStatus.RUNNING:
                    interrupted.append({"task": x.id, "run": r.id, "component": r.component_id})
    pack = {
        "schema": SCHEMA,
        "ticket": {"id": t.id, "title": t.title, "status": str(getattr(t.status, "value", t.status)), "revision": t.revision, "priority": t.priority},
        "goal": t.goal or t.title,
        "constraints": {"acceptance": list(t.acceptance), "unknowns": list(t.unknowns), "spec": _cut(t.spec, 1200)},
        "decisions": [{"question": _cut(d.question, 160), "answer": _cut(d.answer_text or (d.options[d.answer].label if d.answer is not None else ""), 160),
                       "by": d.answered_by} for d in decisions if d.status == DecisionStatus.ANSWERED]
                     + [dict(h) for h in (t.decision_history or [])[-10:] if isinstance(h, dict)],
        "graph": graph,
        "results": results,
        "artifacts": artifacts,
        "dependencies": {"tickets": list(t.depends_on_tickets), "parent": t.parent_id or ""},
        "next_steps": {"ready": [g["id"] for g in ready], "blocked": [g["id"] for g in blocked],
                       "open_decisions": [{"id": d.id, "question": _cut(d.question, 160), "options": [o.label for o in d.options]} for d in open_q]},
        "resume": {"interrupted_runs": interrupted, "failed": [{"task": g["id"], "why": g["why"]} for g in graph if g["status"] == "failed"],
                   "attempts": {g["id"]: g["attempts"] for g in graph if g["attempts"]}},
    }
    assert all(k in pack for k in PINNED)
    return pack


def render(pack: dict[str, Any], max_chars: int = 6000) -> tuple[str, list[str]]:
    """The pack as prompt text, whole when it fits; else long free texts are shortened (never a section dropped).
    Returns (text, lost): `lost` names what was cut."""
    lost: list[str] = []

    def lines(spec_n: int, res_n: int, graph_why: int) -> list[str]:
        c = pack["constraints"]
        out = [f"MISSION {pack['ticket']['id']} [{pack['ticket']['status']}] r{pack['ticket']['revision']}: {pack['ticket']['title']}", f"GOAL: {pack['goal']}"]
        out += ["ACCEPTANCE: " + "; ".join(c["acceptance"]) if c["acceptance"] else "ACCEPTANCE: (none recorded)"]
        out += ["OPEN QUESTIONS: " + "; ".join(c["unknowns"]) if c["unknowns"] else "OPEN QUESTIONS: none"]
        out.append("SPEC: " + _cut(c["spec"], spec_n))
        out += ["DECISIONS: " + " | ".join(f"{d.get('question', d.get('decision', ''))} -> {d.get('answer', d.get('reason', ''))}" for d in pack["decisions"]) if pack["decisions"] else "DECISIONS: none"]
        out.append("GRAPH:")
        out += [f"  {g['id']} {g['status']:9} {g['capability']} <- {','.join(g['depends_on']) or '-'}  {_cut(g['title'], 60)}" + (f"  ({_cut(g['why'], graph_why)})" if g["why"] and graph_why else "") for g in pack["graph"]]
        out.append("RESULTS:")
        out += [f"  {r['task']} {r['capability']}: {_cut(r['result'], res_n)}" for r in pack["results"]]
        out.append("ARTIFACTS: " + ", ".join(f"{a['name']} v{a['version']} ({a['kind']}{', ' + a['control'] if a['control'] else ''})" for a in pack["artifacts"]) if pack["artifacts"] else "ARTIFACTS: none")
        d = pack["dependencies"]
        out.append(f"DEPENDS ON: tickets {', '.join(d['tickets']) or '-'}; parent {d['parent'] or '-'}")
        n = pack["next_steps"]
        out.append(f"NEXT: ready {', '.join(n['ready']) or '-'}; waiting {', '.join(n['blocked']) or '-'}" + ("; QUESTIONS TO ANSWER: " + " | ".join(q["question"] for q in n["open_decisions"]) if n["open_decisions"] else ""))
        r = pack["resume"]
        out.append("RESUME: " + ("interrupted " + ", ".join(f"{i['task']} on {i['component']}" for i in r["interrupted_runs"]) if r["interrupted_runs"] else "no interrupted run")
                   + ("; failed " + ", ".join(f"{f['task']} ({_cut(f['why'], 60)})" for f in r["failed"]) if r["failed"] else ""))
        return out

    for spec_n, res_n, why_n in ((1200, 160, 120), (400, 90, 60), (120, 50, 0)):
        text = "\n".join(lines(spec_n, res_n, why_n))
        if len(text) <= max_chars:
            if spec_n < 1200:
                lost.append("spec/results shortened")
            return text, lost
    return text, lost + ["spec/results shortened", f"pack larger than {max_chars} characters: kept whole"]


def compact(pack: dict[str, Any], history: list[str], budget_chars: int = 12000, keep_recent: int = 4) -> dict[str, Any]:
    """A long history plus the pinned pack, in `budget_chars`. The pack comes first and whole; the most recent steps
    stay verbatim (cut only when one alone is huge); older steps become one line each, oldest dropped last-in
    first-out only when even that does not fit, and the count of dropped steps is stated, never hidden."""
    head, lost = render(pack, max_chars=max(1500, budget_chars // 2))
    room = max(0, budget_chars - len(head) - 200)
    recent = history[-keep_recent:] if keep_recent else []
    older = history[: len(history) - len(recent)]
    kept_recent = [_cut(h, max(200, room // (2 * max(1, len(recent))))) for h in recent]
    room -= sum(len(h) for h in kept_recent)
    older_lines = [f"- {_cut(h, 140)}" for h in older]
    dropped = 0
    while older_lines and sum(len(x) + 1 for x in older_lines) > max(0, room):
        older_lines.pop(0)
        dropped += 1
    parts = [head]
    if dropped:
        parts.append(f"[{dropped} older step(s) left out to fit the context; the mission state above is complete]")
    if older_lines:
        parts.append("EARLIER STEPS (shortened):\n" + "\n".join(older_lines))
    if kept_recent:
        parts.append("RECENT STEPS:\n" + "\n---\n".join(kept_recent))
    text = "\n\n".join(parts)
    return {"text": text, "chars": len(text), "dropped_steps": dropped, "lost": lost, "pinned_intact": all(k in pack for k in PINNED)}
