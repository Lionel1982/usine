"""The orchestrator's craft: observations, evaluations and consolidated methods (21/12, first learning demonstration).

Question asked by the owner: can the agent that orchestrates productions learn from its missions and do better on new ones?

Three layers, kept apart on purpose:

  1. OBSERVATION (the hook).  `collect_finished` runs between two waves (orchestrator._meta_tick), reads what the store already
     holds about a finished ticket that really exercised orchestration, and writes one fact sheet `experience:<ticket>`.
     It calls no model and never touches a method, a skill or an instruction.  It is off unless switched on (USINE_EXPERIENCE=1
     or the meta key `experience.enabled`), so merging this code changes nothing in a running factory.
  2. EVALUATION.  A mission is graded with the frozen scale `bareme/orchestrateur-v1.json` (its SHA-256 is stored with every
     grade).  Criteria 1-8 judge the orchestration, 9-10 the result; `attribute` tells a good result earned by orchestration from
     luck, and a failure caused by a decision from a failure despite correct orchestration.  There is no global score.
  3. CONSOLIDATION (explicit, never in the hook).  `propose_hypothesis` registers a candidate method, which must cite real
     observations of missions whose outcome is attributable to a decision.  `consolidate` applies fixed rules to the grades:
     a model can suggest a method, it can never give it a status.  Every consolidation is a numbered version and `rollback`
     brings an earlier one back (nothing is deleted).

Status ladder of a method: hypothesis -> experimented -> validated -> reusable, or rejected.  Only validated/reusable methods are
shown to the Planner by default; hypotheses and experimented ones are shown, labelled, only in a run designated as an experiment.
Validated knowledge is never rewritten by `consolidate`: a regression against it is recorded as `contested` and left to `rollback`.

State lives in the store's `meta` table (no schema change), like the Goal Ledger and the project structure.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any

from .contracts import Decision, Run, Task, Ticket, TicketStatus, now
from .events import EventBus

log = logging.getLogger("usine.experience")

JOB = "orchestrateur"
BAREME_PATH = Path(__file__).parent / "bareme" / "orchestrateur-v1.json"
KEY_OBS = "experience:"  # + ticket id: the fact sheet
KEY_EVAL = "experience.eval:"  # + ticket id: a graded mission
KEY_EVALS = "experience.evals"  # list of graded ticket ids
KEY_INDEX = "experience.index"  # ticket id -> "collected" | "skipped"
KEY_OFFER = "experience.offer:"  # + ticket id: what the Planner was shown
KEY_ENABLED = "experience.enabled"
KEY_CRAFT = "craft:" + JOB
NON_PRODUCTION = ("review.", "plan.", "deliver.")
FINAL = (TicketStatus.DONE, TicketStatus.FAILED)
GROUPS = ("A", "B")
ARMS = ("baseline", "control", "method")
MODES = ("off", "confirmed", "experiment")
CONFIRMED = ("validated", "reusable")
CASES = ("grace_orchestration", "hasard", "malgre_orchestration_correcte", "mauvaise_decision", "non_attribuable")
USABLE_SOURCE_CASES = ("grace_orchestration", "mauvaise_decision")  # only these may inspire a method
_LOCK = threading.Lock()
_BAREME: dict[str, Any] = {}


# ------------------------------------------------------------------ the frozen scale


def bareme() -> dict[str, Any]:
    if not _BAREME:
        data = json.loads(BAREME_PATH.read_text(encoding="utf-8"))
        _BAREME.update(data)
        # hashed on the parsed content, so a line-ending change by git cannot unfreeze the scale
        _BAREME["sha256"] = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    return _BAREME


def bareme_hash() -> str:
    return str(bareme()["sha256"])


def enabled(store: Any) -> bool:
    return os.environ.get("USINE_EXPERIENCE", "").lower() in ("1", "true", "yes") or bool(store.meta_get(KEY_ENABLED, False))


# ------------------------------------------------------------------ 1. observation (the hook)


def _events(store: Any, ticket_id: str) -> list[Any]:
    return store.events(ticket_id=ticket_id, limit=20000)


def eligibility(store: Any, ticket: Ticket) -> dict[str, Any]:
    """Does this ticket really exercise orchestration?  A pure function of signals the store already records."""
    tasks = store.find(Task, ticket_id=ticket.id)
    caps = sorted({t.capability for t in tasks if not t.capability.startswith(NON_PRODUCTION)})
    replans = [t.id for t in tasks if t.params.get("replan")]
    kinds = {e.type for e in _events(store, ticket.id)}
    spawned = "goal.spawned" in kinds
    reoriented = "recovery.reoriented" in kinds
    final = ticket.status in FINAL
    reasons = []
    if len(caps) >= 3:
        reasons.append("3+ production capabilities")
    if replans:
        reasons.append("replanned after a failure")
    if spawned:
        reasons.append("subgoal added by the meta-planner")
    if reoriented:
        reasons.append("recovery reoriented the plan")
    return {
        "eligible": bool(final and reasons),
        "final": final,
        "reasons": reasons,
        "signals": {"production_capabilities": caps, "replans": len(replans), "goal_spawned": spawned, "reoriented": reoriented},
    }


def observe(store: Any, ticket_id: str) -> dict[str, Any]:
    """The fact sheet of a finished ticket.  Facts only, each with the ids of the records it comes from."""
    from .contracts import Artifact

    ticket = store.require(Ticket, ticket_id)
    tasks = store.find(Task, ticket_id=ticket_id)
    runs = store.find(Run, ticket_id=ticket_id)
    arts = [a for a in store.find(Artifact, ticket_id=ticket_id) if not (a.metadata or {}).get("deleted")]
    decisions = store.find(Decision, ticket_id=ticket_id)
    events = _events(store, ticket_id)
    refs: set[str] = {ticket_id}

    def ref(x: str) -> str:
        refs.add(x)
        return x

    comp_of: dict[str, str] = {}
    for r in runs:
        comp_of[r.task_id] = r.component_id
    plan = [
        {"ref": ref(t.id), "capability": t.capability, "depends_on": list(t.depends_on), "status": str(t.status), "attempts": t.attempts,
         "component": comp_of.get(t.id, ""), "reason": (t.status_reason or "")[:200]}
        for t in tasks
    ]
    failures = [{"ref": ref(r.id), "task": r.task_id, "component": r.component_id, "error": (r.error or "")[:300]} for r in runs if str(r.status) == "failed"]
    failures += [{"ref": ref(t.id), "task": t.id, "component": comp_of.get(t.id, ""), "error": (t.status_reason or "")[:300]} for t in tasks if str(t.status) in ("failed", "blocked")]
    corrections = [{"ref": ref(t.id), "kind": "replan", "why": str(t.params.get("replan"))[:500]} for t in tasks if t.params.get("replan")]
    keep = ("recovery.", "goal.spawned", "goal.blocked", "repair.")
    corrections += [{"ref": ref(f"evt_{e.id}"), "kind": e.type, "why": (e.summary or "")[:200]} for e in events if e.type.startswith(keep)]
    decided = [{"ref": ref(d.id), "question": d.question[:200], "answer": (d.answer_text or str(d.answer))[:200]} for d in decisions]
    decided += [{"ref": ref(f"evt_{e.id}"), "question": (e.summary or "")[:200], "answer": str((e.data or {}).get("label", ""))[:200]} for e in events if e.type == "decision.auto_answered"]
    inspections = [{"ref": ref(t.id), "capability": t.capability, "verdict": (t.outputs or {}).get("verdict"), "status": str(t.status)} for t in tasks if t.capability in ("review.verdict", "review.visual_compare")]
    inspections += [{"ref": ref(f"evt_{e.id}"), "capability": e.type, "verdict": None, "status": (e.summary or "")[:160]} for e in events if e.type == "ticket.evidence"]
    artifacts = [{"ref": ref(a.id), "name": a.name, "version": a.version, "sha256": a.sha256[:16]} for a in arts]
    try:
        from . import patterns

        pattern = patterns.pattern_of(store, ticket_id)
    except Exception:
        pattern = ""
    plan_task = next((t for t in tasks if t.capability == "plan.request"), None)
    return {
        "schema": "usine.experience@1",
        "ticket": ticket_id,
        "job": JOB,
        "request": (ticket.goal or ticket.title)[:4000],
        "title": ticket.title,
        "status": str(ticket.status),
        "eligibility": eligibility(store, ticket),
        "plan": {"tasks": plan, "pattern": pattern, "recipe": str(((plan_task.outputs or {}).get("recipe") if plan_task else "") or ""), "line": str(((plan_task.outputs or {}).get("line") if plan_task else "") or "")},
        "components": sorted({c for c in comp_of.values() if c}),
        "decisions": decided,
        "failures": failures,
        "corrections": corrections,
        "artifacts": artifacts,
        "inspections": inspections,
        "criteria": [str(c)[:240] for c in (ticket.acceptance or [])],
        "lessons": [],  # never filled by the hook: lessons are hypotheses, see propose_hypothesis
        "collected_at": now().isoformat(),
        "refs": sorted(refs),
    }


def collect(store: Any, ticket_id: str) -> dict[str, Any] | None:
    """Write the fact sheet of one finished, eligible ticket.  Idempotent; writes nothing else."""
    with _LOCK:
        index = dict(store.meta_get(KEY_INDEX, {}) or {})
        if ticket_id in index:
            return store.meta_get(KEY_OBS + ticket_id) if index[ticket_id] == "collected" else None
        ticket = store.require(Ticket, ticket_id)
        if ticket.status not in FINAL:
            return None
        sheet = observe(store, ticket_id)
        if not sheet["eligibility"]["eligible"]:
            index[ticket_id] = "skipped"
            store.meta_set(KEY_INDEX, index)
            return None
        store.meta_set(KEY_OBS + ticket_id, sheet)
        index[ticket_id] = "collected"
        store.meta_set(KEY_INDEX, index)
    EventBus(store).emit(
        "experience.collected", f"fact sheet kept ({', '.join(sheet['eligibility']['reasons'])})",
        ticket_id=ticket_id, data={"reasons": sheet["eligibility"]["reasons"], "refs": len(sheet["refs"])},
    )
    return sheet


def collect_finished(host: Any) -> list[str]:
    """The hook.  Called between waves; collects every finished ticket not seen yet.  A failure never reaches production."""
    store = host.engine.store
    if not enabled(store):
        return []
    done: list[str] = []
    seen = set(store.meta_get(KEY_INDEX, {}) or {})
    for t in store.find(Ticket, status=[str(s) for s in FINAL]):
        if t.id in seen:
            continue
        try:
            if collect(store, t.id):
                done.append(t.id)
        except Exception:
            log.warning("experience collection failed on %s", t.id, exc_info=True)
    return done


def sheet(store: Any, ticket_id: str) -> dict[str, Any] | None:
    return store.meta_get(KEY_OBS + ticket_id)


# ------------------------------------------------------------------ 2. evaluation


def attribute(levels: dict[int, int | None], *, has_decision_link: bool, external_cause: bool = False, variance: bool = False) -> str:
    """Read the grades of one mission as one of the cases below.  Two separate readings, never merged into a score:
    orchestration (criteria 1-8) and result (9-10)."""
    orch = [v for i, v in levels.items() if 1 <= i <= 8 and v is not None]
    res = [levels.get(9), levels.get(10)]
    if not orch or any(r is None for r in res):
        return "non_attribuable"
    weak = any(v <= 1 for v in orch)
    good = all(r >= 2 for r in res)  # type: ignore[operator]
    bad = any(r <= 1 for r in res)  # type: ignore[operator]
    if good:
        return "grace_orchestration" if (not weak and has_decision_link and not variance) else "hasard"
    if bad and not weak and external_cause:
        return "malgre_orchestration_correcte"
    if bad and weak and has_decision_link:
        return "mauvaise_decision"
    return "non_attribuable"


def _norm_levels(levels: dict[Any, Any]) -> dict[int, int | None]:
    out: dict[int, int | None] = {}
    for k, v in levels.items():
        i = int(k)
        if not 1 <= i <= 10:
            raise ValueError(f"unknown criterion {k}")
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 3):
            raise ValueError(f"criterion {i}: level must be 0..3 or None (not evaluated), got {v!r}")
        out[i] = v
    missing = sorted(set(range(1, 11)) - set(out))
    if missing:
        raise ValueError(f"every criterion must be graded or marked not evaluated; missing {missing}")
    return out


def record_evaluation(
    store: Any, ticket_id: str, *, mission: str, group: str, arm: str, levels: dict[Any, Any], grader: str,
    applied_methods: list[str] | tuple[str, ...] = (), decision_links: list[dict[str, str]] | None = None,
    external_cause: bool = False, variance: bool = False, notes: str = "",
) -> dict[str, Any]:
    """Keep the grades of one mission, with the scale's hash.  decision_links = [{criterion, ref, info}] : the decision (a ref of
    the fact sheet) that connects a criterion to the outcome, with the information available when it was taken."""
    store.require(Ticket, ticket_id)
    if group not in GROUPS or arm not in ARMS:
        raise ValueError("group must be A or B and arm baseline, control or method")
    lv = _norm_levels(levels)
    obs = sheet(store, ticket_id)
    links = list(decision_links or [])
    for link in links:
        if not obs or link.get("ref") not in obs["refs"]:
            raise ValueError(f"decision link {link.get('ref')!r} is not a record of the fact sheet of {ticket_id}")
        if not str(link.get("info", "")).strip():
            raise ValueError("a decision link must say what information was available at the time")
    doc = {
        "ticket": ticket_id, "mission": mission, "group": group, "arm": arm, "grader": grader, "bareme": bareme_hash(),
        "levels": {str(k): v for k, v in sorted(lv.items())}, "applied_methods": list(applied_methods), "decision_links": links,
        "external_cause": bool(external_cause), "variance": bool(variance), "notes": notes[:2000],
        "case": attribute(lv, has_decision_link=bool(links), external_cause=external_cause, variance=variance),
        "success": lv[9] is not None and lv[9] >= 2,  # a delivered but non conforming mission is not a success
        "at": now().isoformat(),
    }
    with _LOCK:
        store.meta_set(KEY_EVAL + ticket_id, doc)
        evals = list(store.meta_get(KEY_EVALS, []) or [])
        if ticket_id not in evals:
            store.meta_set(KEY_EVALS, [*evals, ticket_id])
    EventBus(store).emit("experience.evaluated", f"{mission}/{arm}: {doc['case']}", ticket_id=ticket_id, data={"case": doc["case"], "bareme": doc["bareme"][:12]})
    return doc


def evaluations(store: Any) -> list[dict[str, Any]]:
    return [d for tid in (store.meta_get(KEY_EVALS, []) or []) if (d := store.meta_get(KEY_EVAL + tid))]


# ------------------------------------------------------------------ 3. methods and consolidation


def _slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def craft(store: Any) -> dict[str, Any]:
    state = store.meta_get(KEY_CRAFT)
    if not state:
        state = {"current": 0, "methods": {}, "versions": [{"v": 0, "at": now().isoformat(), "reason": "initial state", "snapshot": {}}]}
    return state


def _save(store: Any, state: dict[str, Any]) -> None:
    store.meta_set(KEY_CRAFT, state)


def propose_hypothesis(
    store: Any, text: str, *, targets: list[int], cites: list[dict[str, str]], condition: dict[str, list[str]] | None = None, source: str = "rule",
) -> dict[str, Any]:
    """Register a candidate method.  `source` says who suggested it (a rule, a model name, a person) and carries no authority.
    The gate: it must cite records of fact sheets, of missions whose outcome is attributable to a decision."""
    if not text.strip():
        raise ValueError("a method needs a text")
    if not targets or any(not 1 <= int(t) <= 8 for t in targets):
        raise ValueError("a method targets orchestration criteria (1-8)")
    if not cites:
        raise ValueError("a hypothesis must cite at least one observation")
    for c in cites:
        obs = sheet(store, c.get("ticket", ""))
        if not obs or c.get("ref") not in obs["refs"]:
            raise ValueError(f"unknown observation {c!r}: no such record in a collected fact sheet")
        ev = store.meta_get(KEY_EVAL + c["ticket"])
        if not ev or ev["case"] not in USABLE_SOURCE_CASES:
            raise ValueError(f"mission {c['ticket']} cannot inspire a method: its outcome is not attributable to a decision")
    mid = "m-" + hashlib.sha1(_slug(text).encode()).hexdigest()[:8]
    with _LOCK:
        state = craft(store)
        m = state["methods"].get(mid)
        if m is None:
            m = {"id": mid, "text": text.strip(), "targets": sorted({int(t) for t in targets}), "condition": condition or {}, "status": "hypothesis", "source": source, "evidence": [], "history": []}
            state["methods"][mid] = m
        for c in cites:
            if c not in m["evidence"]:
                m["evidence"].append(c)
        _save(store, state)
    return m


def _pairs(evals: list[dict[str, Any]], method_id: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    h = bareme_hash()
    ok = [e for e in evals if e["bareme"] == h]
    by_mission: dict[str, dict[str, dict[str, Any]]] = {}
    for e in ok:
        by_mission.setdefault(e["mission"], {})[e["arm"]] = e
    out = []
    for arms in by_mission.values():
        m, c = arms.get("method"), arms.get("control")
        if m and c and method_id in m["applied_methods"]:
            out.append((m, c))
    return out


def _delta(m: dict[str, Any], c: dict[str, Any]) -> dict[int, int]:
    return {int(k): m["levels"][k] - c["levels"][k] for k in m["levels"] if m["levels"][k] is not None and c["levels"].get(k) is not None}


def _fits(condition: dict[str, list[str]], obs: dict[str, Any] | None) -> bool:
    if not condition or not obs:
        return False
    lines, caps = condition.get("lines") or [], condition.get("capabilities") or []
    ok_line = not lines or obs["plan"].get("line") in lines
    have = {t["capability"] for t in obs["plan"]["tasks"]}
    return ok_line and set(caps) <= have


def consolidate(store: Any, reason: str = "consolidation") -> dict[str, Any]:
    """Apply the fixed rules to the grades.  Never called by the hook; the only writer of method statuses.
    hypothesis -> experimented: an evaluated mission confirms the method was applied.
    -> validated: on two distinct missions, against the control of the same mission, a targeted criterion rises and none falls.
    -> rejected: a criterion falls, or two pairs show no gain.  -> reusable: validated and its conditions are written and met.
    A validated method is never rewritten here: a later regression is only recorded as `contested`."""
    with _LOCK:
        state = craft(store)
        evals = evaluations(store)
        changes: list[dict[str, Any]] = []
        for mid, m in state["methods"].items():
            if m["status"] == "rejected":
                continue
            pairs = _pairs(evals, mid)
            applied = [e for e in evals if mid in e["applied_methods"] and e["arm"] == "method" and e["bareme"] == bareme_hash()]
            deltas = [(m_, c_, _delta(m_, c_)) for m_, c_ in pairs]
            falls = [(m_["ticket"], k) for m_, _c, d in deltas for k, v in d.items() if v < 0]
            gains = [m_ for m_, _c, d in deltas if any(d.get(t, 0) >= 1 for t in m["targets"]) and m_["case"] != "hasard" and not m_["variance"]]
            gain_missions = {g["mission"] for g in gains}
            new, why = m["status"], ""
            if m["status"] in CONFIRMED:
                if falls:
                    contested = sorted({t for t, _ in falls})
                    if contested != m.get("contested"):
                        m["contested"] = contested
                        changes.append({"method": mid, "from": m["status"], "to": m["status"], "why": f"contested by {', '.join(contested)} (use rollback to restore an earlier version)"})
                continue
            if m["status"] == "hypothesis" and applied:
                new, why = "experimented", f"applied in {', '.join(sorted({e['ticket'] for e in applied}))}"
            if falls:
                new, why = "rejected", f"a criterion fell against the control: {falls[0][1]} on {falls[0][0]}"
            elif len(gain_missions) >= 2:
                new, why = "validated", f"gain on {sorted(m['targets'])} on missions {sorted(gain_missions)} against their controls"
                if _fits(m["condition"], sheet(store, gains[0]["ticket"])) and all(_fits(m["condition"], sheet(store, g["ticket"])) for g in gains):
                    new = "reusable"
            elif len(pairs) >= 2 and not gain_missions:
                new, why = "rejected", "no gain on the targeted criteria over two paired missions"
            if new != m["status"]:
                m["history"].append({"from": m["status"], "to": new, "why": why, "at": now().isoformat()})
                changes.append({"method": mid, "from": m["status"], "to": new, "why": why})
                m["status"] = new
        if changes:
            v = state["current"] + 1
            state["versions"].append({"v": v, "at": now().isoformat(), "reason": reason, "snapshot": json.loads(json.dumps(state["methods"]))})
            state["current"] = v
        _save(store, state)
    if changes:
        EventBus(store).emit("experience.consolidated", f"craft version {state['current']}: {len(changes)} change(s)", data={"version": state["current"], "changes": changes})
    return {"version": state["current"], "changes": changes, "bareme": bareme_hash()}


def rollback(store: Any, version: int, reason: str = "") -> dict[str, Any]:
    """Bring an earlier version back as a NEW version (history is append-only; the state replaced is kept as a version first)."""
    with _LOCK:
        state = craft(store)
        target = next((x for x in state["versions"] if x["v"] == version), None)
        if target is None:
            raise ValueError(f"no version {version}; known: {[x['v'] for x in state['versions']]}")
        v = state["current"] + 1
        state["versions"].append({"v": v, "at": now().isoformat(), "reason": "state before rollback", "snapshot": json.loads(json.dumps(state["methods"]))})
        v += 1
        state["methods"] = json.loads(json.dumps(target["snapshot"]))
        state["versions"].append({"v": v, "at": now().isoformat(), "reason": f"rollback to v{version}" + (f": {reason}" if reason else ""), "snapshot": json.loads(json.dumps(state["methods"]))})
        state["current"] = v
        _save(store, state)
    EventBus(store).emit("experience.rolled_back", f"craft restored to the content of v{version} (now v{v})", data={"from_version": version, "version": v})
    return {"version": v, "restored": version}


# ------------------------------------------------------------------ what the Planner is shown


def planner_block(store: Any, mode: str = "confirmed") -> tuple[str, list[str]]:
    """mode off: nothing (the control).  confirmed: validated and reusable methods.  experiment: also hypotheses and experimented
    ones, labelled unproven.  Returns the text and the ids shown."""
    if mode not in MODES or mode == "off":
        return "", []
    state = craft(store)
    methods = state["methods"].values()

    def line(m: dict[str, Any]) -> str:
        cond = m.get("condition") or {}
        scope = f" (only when: {json.dumps(cond, ensure_ascii=False)})" if cond else ""
        flag = " [CONTESTED by later missions]" if m.get("contested") else ""
        return f"- [{m['id']}] {m['text']}{scope}{flag}"

    confirmed = [m for m in methods if m["status"] in CONFIRMED]
    trial = [m for m in methods if m["status"] in ("hypothesis", "experimented")] if mode == "experiment" else []
    if not confirmed and not trial:
        return "", []
    out = [f"ORCHESTRATION METHODS (kept by the factory from measured missions, craft version {state['current']}):"]
    if confirmed:
        out += ["CONFIRMED (validated on several missions; use them inside their conditions):", *[line(m) for m in confirmed]]
    if trial:
        out += ["EXPERIMENTAL (NOT PROVEN, being tested: apply one only if it clearly fits, and name its id in the plan's spec):", *[line(m) for m in trial]]
    return "\n".join(out), [m["id"] for m in [*confirmed, *trial]]


def record_offer(store: Any, ticket_id: str, mode: str, ids: list[str]) -> None:
    state = craft(store)
    store.meta_set(KEY_OFFER + ticket_id, {"mode": mode, "version": state["current"], "methods": ids, "at": now().isoformat()})
    EventBus(store).emit("experience.offered", f"{len(ids)} method(s) shown to the planner ({mode})", ticket_id=ticket_id, data={"mode": mode, "methods": ids, "version": state["current"]})
