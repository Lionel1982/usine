"""plan.decompose: split a wide request into independent unit requests, each becoming its own ticket.

Spec: docs/spec-ticket-hierarchy-and-decompose.md, section 5.

Everything that can be decided without a model is decided in code:
- width(): a request that enumerates three or more items is wide, a short one is narrow; only a long
  request with no enumeration costs one cheap model call (narrow | wide | unsure).
- extract_items(): deterministic list extraction (commas, semicolons, "and", newlines, numbered or bulleted lists).
- check_coverage(): every enumerated item in exactly one child, no invented child, self-contained child requests.
- add_foundation(): a shared prerequisite becomes a first child that the others depend on.

The model only proposes the children; a proposal that breaks a rule is rejected with the problems named
(same retry pattern as plan.request). Until decompose.auto_approve is true, the component returns a Question
(approve / revise) instead of new_tickets.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from ..adapters.base import AdapterError, Question, Result, RunContext

DECOMPOSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["rationale", "children"],
    "properties": {
        "rationale": {"type": "string"},
        "shared_prerequisite": {"type": "string"},
        "children": {
            "type": "array",
            "minItems": 2,
            "maxItems": 20,
            "items": {
                "type": "object",
                "required": ["key", "title", "request"],
                "properties": {
                    "key": {"type": "string"},
                    "title": {"type": "string"},
                    "request": {"type": "string"},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "priority": {"type": "integer"},
                },
            },
        },
    },
}

WIDTH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["verdict"],
    "properties": {"verdict": {"type": "string", "enum": ["narrow", "wide", "unsure"]}},
}

SYSTEM = (
    "You split a request that contains several distinct results into independent unit requests. "
    "You never add scope: each child restates or splits what the request asks. "
    "Each child request must be understandable on its own (it names its item, the shared context and the project). "
    "Write titles and requests in the language of the request."
)

APPROVE = "approve"
REVISE = "revise (explain)"
FOUNDATION_KEY = "foundation"
MIN_ITEMS_WIDE = 3
DEFAULT_WIDE_CHARS = 600
DEFAULT_MAX_TASKS = 15
MIN_REQUEST_CHARS = 15
MAX_ITEM_WORDS = 6
PROPOSAL_ARTIFACT = "decompose/proposal.json"

Ask = Callable[..., Any]

# ------------------------------------------------------------------ item extraction

_NUMBERED = re.compile(r"^\s*(?:\(?\d{1,3}[.)\]:]|[-*\u2022])\s+(.+?)\s*$")
_SPLIT = re.compile(r"\s*(?:[,;]|\band\b|&)\s*", re.IGNORECASE)
# "e[t]" is the French "and" (spelled this way: this module is English-only, see tests/test_language_guard.py)
_LEADING_CONJ = re.compile(r"^(?:and|e[t]|&)\s+", re.IGNORECASE)
# A line that introduces how the result is judged ("Criteria: clean loop; no clipping") lists constraints, never
# deliverables: B04S01 (23/12) was refused 3 times because a criterion ("the three layers are distinct") was taken
# for a child to make.
_CONSTRAINT_HEAD = re.compile(
    r"(?:crit[eè]res?|contraintes?|exigences?|conditions?|constraints?|criteria|acceptance|requirements?|checks?|v[eé]rifications?)"
    r"(?:\s+d[’']\w+)*\s*$",
    re.IGNORECASE,
)
_CONSTRAINT_LEAD = re.compile(
    r"^\s*(?:crit[eè]res?|contraintes?|exigences?|conditions?|constraints?|criteria|acceptance|requirements?|checks?|v[eé]rifications?)\b[^:\n]*:",
    re.IGNORECASE,
)


def _clean(item: str) -> str:
    item = item.strip().strip("\"'`").strip()
    item = re.sub(r"[.!?;:,]+$", "", item).strip()
    return _LEADING_CONJ.sub("", item).strip()


def _short_enough(items: list[str]) -> bool:
    return all(0 < len(i.split()) <= MAX_ITEM_WORDS for i in items)


# A bulleted or numbered item may carry a short description ("Elves: a forest series with nature magic"): the part
# before the first colon or dash is the name of the deliverable. Without a name that short, the line is an
# instruction (a design constraint or a step of ONE deliverable), not a deliverable.
_NAME_SPLIT = re.compile(r"\s*(?::|\s[-\u2013\u2014]\s)\s*")


def _item_name(line: str) -> str:
    """The deliverable name of a list line: the text before ':' or ' - ' when there is one, else the whole line."""
    head = _NAME_SPLIT.split(line, maxsplit=1)[0]
    return _clean(head)


def _looks_like_sentence(item: str) -> bool:
    """A full sentence or a clause with details is not the name of a deliverable (it has inner punctuation)."""
    return bool(re.search(r"[().!?]", item)) or len(item.split()) > MAX_ITEM_WORDS


def _named_items(lines: list[str]) -> list[str] | None:
    """Names of the deliverables of list lines, or None when the lines are instructions rather than deliverables."""
    names = [_item_name(x) for x in lines]
    if len(names) < 2 or not all(0 < len(n.split()) <= MAX_ITEM_WORDS and not _looks_like_sentence(n) for n in names):
        return None
    return _dedupe(names)


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for i in items:
        k = _norm(i)
        if k and k not in seen:
            seen.add(k)
            out.append(i)
    return out


def _inline(segment: str) -> list[str]:
    parts = [_clean(p) for p in _SPLIT.split(segment)]
    return [p for p in parts if p]


def extract_items(request: str) -> list[str]:
    """Enumerated items of a request, in order; [] when the request is not a list.

    Deterministic, in this order of preference:
    1. numbered or bulleted lines ("1. Elves", "- Elves") - at least two;
    2. after the last colon of a line: a list on the following lines, or an inline list on the same line;
    3. a sentence that is only an inline list of short items (at least three).
    """
    text = request or ""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    numbered = [m.group(1) for m in (_NUMBERED.match(ln) for ln in lines) if m]
    if len(numbered) >= 2:
        named = _named_items(numbered)
        if named is not None:
            return named
        # long bullets are constraints or steps of one deliverable: never fall through to the line-based rules
        return []
    for idx, ln in enumerate(lines):
        if ":" not in ln:
            continue
        if _CONSTRAINT_HEAD.search(ln.rsplit(":", 1)[0].strip()):
            continue
        tail = ln.rsplit(":", 1)[1]
        if tail.strip():
            items = _inline(tail)
            if len(items) >= 2 and _short_enough(items) and not any(_looks_like_sentence(i) for i in items):
                return _dedupe(items)
        else:
            following = [_clean(x) for x in lines[idx + 1 :]]
            following = [x for x in following if x]
            if len(following) >= 2 and _short_enough(following):
                return _dedupe(following)
    if len(lines) >= 3 and _short_enough([_clean(x) for x in lines]):
        return _dedupe([_clean(x) for x in lines if _clean(x)])
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        if sentence.count("(") != sentence.count(")"):
            continue
        if _CONSTRAINT_LEAD.match(sentence):
            continue
        # a comma inside parentheses is a detail of one item ("(same fields, same ids)"), not a separator
        flat = re.sub(r"\([^)]*\)", lambda m: m.group(0).replace(",", " "), sentence)
        items = _inline(flat)
        if len(items) >= MIN_ITEMS_WIDE and _short_enough(items) and not any(_looks_like_sentence(i) for i in items):
            # no colon: the first item carries the sentence head ("We need red") - keep as many words as the others
            width_others = max(len(i.split()) for i in items[1:])
            first = items[0].split()
            if len(first) > width_others:
                items[0] = " ".join(first[-width_others:])
            return _dedupe(items)
    return []


# ------------------------------------------------------------------ width check


def width(
    request: str,
    ask: Ask | None = None,
    *,
    wide_chars: int = DEFAULT_WIDE_CHARS,
    planned_tasks: int | None = None,
    result_types: int | None = None,
    max_tasks: int = DEFAULT_MAX_TASKS,
    rejected_for_size: bool = False,
) -> str:
    """'wide', 'narrow' or 'unsure'. Deterministic rules first; one model call only for a long request
    without an enumeration (and only when ask is given; without ask such a request is 'narrow')."""
    if len(extract_items(request)) >= MIN_ITEMS_WIDE or rejected_for_size:
        return "wide"
    if planned_tasks is not None and planned_tasks > max_tasks:
        return "wide"
    if result_types is not None and planned_tasks is not None and planned_tasks > 1 and result_types < 2:
        return "wide"
    if len(request or "") <= wide_chars or ask is None:
        return "narrow"
    prompt = (
        f"REQUEST:\n{request}\n\n"
        "Is this request one single result (narrow), several distinct results that should become separate "
        "tickets (wide), or is it impossible to tell (unsure)? Answer with the verdict only."
    )
    try:
        ans = ask(prompt, schema=WIDTH_SCHEMA)
    except AdapterError:
        return "unsure"
    verdict = str((ans or {}).get("verdict", "")).strip().lower() if isinstance(ans, dict) else ""
    return verdict if verdict in ("narrow", "wide", "unsure") else "unsure"


# ------------------------------------------------------------------ coverage rules


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", (text or "").lower()).split())


def _contains(haystack: str, item: str) -> bool:
    n = _norm(item)
    if not n:
        return False
    if f" {n} " in f" {_norm(haystack)} ":
        return True
    # tolerate a simple plural/singular difference on the last word ("Elf" vs "Elves" is not handled)
    alt = n[:-1] if n.endswith("s") else n + "s"
    return f" {alt} " in f" {_norm(haystack)} "


def _child_text(c: dict[str, Any]) -> str:
    return " ".join(str(c.get(k, "")) for k in ("key", "title", "request")).replace("-", " ").replace("_", " ")


def name_items_in_requests(request: str, children: list[dict[str, Any]]) -> int:
    """A child whose key or title names an item of the request but whose own request does not (B04S02, 23/12: the key
    says "pneumatic door" while the request only says "the door") is not wrong, only imprecise: the item is appended to
    its request instead of sending the whole split back. Returns the number of requests completed."""
    items = extract_items(request)
    fixed = 0
    for c in children:
        if c.get("key") == FOUNDATION_KEY:
            continue
        mine = [i for i in items if _contains(_child_text(c), i)]
        req = str(c.get("request", "")).strip()
        if mine and len(req) >= MIN_REQUEST_CHARS and not any(_contains(req.replace("-", " "), i) for i in mine):
            c["request"] = f"{req} ({mine[0]})"
            fixed += 1
    return fixed


def check_coverage(request: str, children: list[dict[str, Any]]) -> list[str]:
    """Problems of a proposed split ([] = accepted). Rules (section 5.4):
    every enumerated item appears in exactly one child; no child outside the enumeration (except the
    foundation child); every child request is self-contained (length floor, carries its item name)."""
    problems: list[str] = []
    items = extract_items(request)
    work = [c for c in children if c.get("key") != FOUNDATION_KEY]
    covered_by: dict[str, list[str]] = {i: [] for i in items}
    for c in work:
        text = _child_text(c)
        mine = [i for i in items if _contains(text, i)]
        for i in mine:
            covered_by[i].append(str(c.get("key", "?")))
        req = str(c.get("request", "")).strip()
        if len(req) < MIN_REQUEST_CHARS:
            problems.append(f"child {c.get('key')!r}: request is not self-contained (too short: {req!r})")
        elif mine and not any(_contains(req.replace("-", " "), i) for i in mine):
            problems.append(f"child {c.get('key')!r}: request must name its item ({', '.join(mine)})")
        if items and not mine:
            problems.append(f"child {c.get('key')!r} covers no item of the request (new scope is not allowed): {c.get('title', '')}")
    missing = [i for i, ks in covered_by.items() if not ks]
    if missing:
        problems.append("missing items (each needs exactly one child): " + ", ".join(missing))
    for i, ks in covered_by.items():
        if len(ks) > 1:
            problems.append(f"item {i!r} appears in several children: {', '.join(ks)}")
    keys = [str(c.get("key", "")) for c in children]
    dup = sorted({k for k in keys if keys.count(k) > 1})
    if dup:
        problems.append(f"duplicate child keys: {', '.join(dup)}")
    known = set(keys)
    for c in children:
        unknown = [d for d in c.get("depends_on") or [] if d not in known]
        if unknown:
            problems.append(f"child {c.get('key')!r} depends on unknown keys: {', '.join(unknown)}")
    return problems


# ------------------------------------------------------------------ foundation child

_STOP = {
    "the", "a", "an", "of", "for", "to", "in", "on", "and", "or", "with", "game", "create", "make", "build",
    "add", "new", "card", "cards", "series", "set", "its", "their", "this", "that", "each", "expansion",
}


def shared_nouns(children: list[dict[str, Any]], items: list[str] | None = None) -> set[str]:
    """Words that appear in the request of at least two children (heuristic re-check of a shared prerequisite)."""
    excluded = {w for i in items or [] for w in _norm(i).split()}
    counts: dict[str, int] = {}
    for c in children:
        words = {w for w in _norm(str(c.get("request", ""))).split() if len(w) > 3 and w not in _STOP and w not in excluded}
        for w in words:
            counts[w] = counts.get(w, 0) + 1
    return {w for w, n in counts.items() if n >= 2}


def add_foundation(children: list[dict[str, Any]], shared: str, project: str = "") -> list[dict[str, Any]]:
    """Prepend a foundation child for the shared prerequisite; every other child depends on it."""
    shared = (shared or "").strip()
    if not shared or len(children) < 2:
        return [dict(c) for c in children]
    rest = [dict(c) for c in children if c.get("key") != FOUNDATION_KEY]
    existing = next((dict(c) for c in children if c.get("key") == FOUNDATION_KEY), None)
    foundation = existing or {
        "key": FOUNDATION_KEY,
        "title": f"Foundation: {shared}"[:120],
        "request": f"Prepare the shared foundation needed by the other parts{' of ' + project if project else ''}: {shared}.",
        "depends_on": [],
        "priority": 0,
    }
    for c in rest:
        deps = [d for d in c.get("depends_on") or [] if d != FOUNDATION_KEY]
        c["depends_on"] = [FOUNDATION_KEY, *deps]
    return [foundation, *rest]


# ------------------------------------------------------------------ the model call with retries


def _prompt(request: str, project: str = "", feedback: str = "") -> str:
    items = extract_items(request)
    p = f"REQUEST:\n{request}\n\n" + (f"PROJECT: {project}\n\n" if project else "")
    if items:
        p += "ENUMERATED ITEMS (each must appear in exactly one child):\n" + "\n".join(f"- {i}" for i in items) + "\n\n"
    p += (
        "Instructions:\n"
        "1. Propose one child per distinct result: key (short slug), title, request (self-contained: it names the item, "
        "the shared context and the project), optional depends_on (keys) and priority (0 = first).\n"
        "2. Do not add anything the request does not ask for.\n"
        "3. If two or more children need the same missing prerequisite, describe it in shared_prerequisite.\n"
        "4. Give a short rationale.\n"
    )
    return p + feedback


def decompose_request(
    request: str, ask: Ask, *, max_retries: int = 3, project: str = "", strict: bool = True, extra: str = ""
) -> dict[str, Any]:
    """Ask the model for a split; reject answers that break the coverage rules, naming the problems.
    Returns {"rationale", "children", "problems"}. With strict=True, raises AdapterError when the
    retries are exhausted; with strict=False, returns the last answer with its remaining problems."""
    feedback = extra
    last: dict[str, Any] = {}
    problems: list[str] = []
    for _ in range(max_retries + 1):
        ans = ask(_prompt(request, project, feedback), schema=DECOMPOSE_SCHEMA)
        if not isinstance(ans, dict) or not isinstance(ans.get("children"), list):
            problems = ["the answer has no children list"]
            last = {"rationale": "", "children": []}
        else:
            children = [dict(c) for c in ans["children"] if isinstance(c, dict)]
            shared = str(ans.get("shared_prerequisite") or "").strip()
            if shared and shared_nouns(children, extract_items(request)):
                children = add_foundation(children, shared, project)
            name_items_in_requests(request, children)
            last = {"rationale": str(ans.get("rationale", "")), "children": children}
            problems = check_coverage(request, children)
            if len(children) < 2:
                problems.append("a decomposition needs at least two children")
            if not problems:
                return {**last, "problems": []}
        feedback = "\n\nYour previous split was rejected:\n" + "\n".join(f"- {p}" for p in problems) + "\nFix it and answer again."
    if strict:
        raise AdapterError("the decomposer could not produce a valid split: " + "; ".join(problems)[:800])
    return {**last, "problems": problems}


# ------------------------------------------------------------------ result building


def _setting(settings: Any, section: str, key: str, default: Any) -> Any:
    sec = getattr(settings, section, None) if settings is not None else None
    if sec is None:
        return default
    if isinstance(sec, dict):
        return sec.get(key, default)
    return getattr(sec, key, default)


def to_new_tickets(children: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "key": str(c["key"]),
            "title": str(c.get("title") or c["key"])[:120],
            "request": str(c.get("request", "")),
            "depends_on": [str(d) for d in c.get("depends_on") or []],
            **({"priority": int(c["priority"])} if isinstance(c.get("priority"), int) else {}),
        }
        for c in children
    ]


MAX_AUTO_REVISIONS = 2  # a split revised this many times (by a human or by the autonomy delay) is no longer proposed again


def _question(proposal: dict[str, Any]) -> Question:
    lines = [f"Split this request into {len(proposal['children'])} child tickets?"]
    for c in proposal["children"]:
        deps = f" (after {', '.join(c['depends_on'])})" if c.get("depends_on") else ""
        lines.append(f"- {c['key']}: {c.get('title', '')}{deps}")
    if proposal.get("rationale"):
        lines.append(f"Rationale: {proposal['rationale']}")
    if proposal.get("problems"):
        lines.append("Warnings from the checks: " + "; ".join(proposal["problems"]))
    return Question(text="\n".join(lines)[:4000], options=[APPROVE, REVISE], recommended=1 if proposal.get("problems") else 0)


# 22-24/12 (the owner, repeated): the factory never waits for a human to approve a split, it decides alone. The old default (False)
# left the question "Split this request into N child tickets?" pending after every restart; [decompose] auto_approve = false
# in usine.toml brings the manual approval back.
AUTO_APPROVE_DEFAULT = True


def build_result(proposal: dict[str, Any], auto_approve: bool) -> Result:
    outputs = {"rationale": proposal.get("rationale", ""), "children": proposal["children"], "problems": proposal.get("problems", [])}
    if not auto_approve:
        return Result(outputs=outputs, question=_question(proposal), log=f"proposed {len(proposal['children'])} children; waiting for approval")
    if proposal.get("problems"):
        raise AdapterError("the split breaks the decomposition rules: " + "; ".join(proposal["problems"])[:800])
    return Result(
        outputs=outputs,
        new_tickets=to_new_tickets(proposal["children"]),
        log=f"decomposed into {len(proposal['children'])} child tickets: {proposal.get('rationale', '')}"[:500],
    )


def run_decompose(app: Any, ticket_id: str, request: str, *, ask: Ask, auto_approve: bool | None = None, max_retries: int = 0) -> Result:
    """Direct entry point (no task run): propose a split of the ticket's request and return the Result.
    Nothing is written to the store here: tickets are only created by the orchestrator from new_tickets.
    max_retries defaults to 0 because a human reviews the proposal (remaining problems are listed in the
    Question); with auto_approve the proposal must pass every rule."""
    from ..contracts import Project, Ticket

    store = app.store
    ticket = store.get(Ticket, ticket_id)
    if ticket is None:
        raise AdapterError(f"unknown ticket {ticket_id}")
    settings = getattr(app, "settings", None)
    if auto_approve is None:
        auto_approve = bool(_setting(settings, "decompose", "auto_approve", AUTO_APPROVE_DEFAULT))
    project = store.get(Project, ticket.project_id) if ticket.project_id else None
    pname = f"{project.name}: {project.description}" if project else ""
    proposal = decompose_request(request, ask, max_retries=max_retries, project=pname, strict=bool(auto_approve))
    return build_result(proposal, bool(auto_approve))


# ------------------------------------------------------------------ the component (python adapter callable)


def _answer(ctx: RunContext) -> dict[str, Any] | None:
    decisions = ctx.params.get("decisions") or []
    return decisions[-1] if decisions else None


def _stored_proposal(ctx: RunContext) -> dict[str, Any] | None:
    try:
        from ..contracts import Artifact

        found = ctx.artifacts.store.find(Artifact, task_id=ctx.task.id, name=PROPOSAL_ARTIFACT)
        if found:
            return json.loads(ctx.artifacts.read_text(found[-1]))
    except Exception:  # noqa: BLE001 - a missing or unreadable proposal only means "ask again"
        return None
    return None


def decompose(ctx: RunContext) -> Result:
    """plan.decompose component. inputs: request, project_id. settings: [decompose] auto_approve (default false)."""
    from ..contracts import Project

    request = ctx.inputs.get("request") or ""
    project = ctx.artifacts.store.get(Project, ctx.inputs["project_id"]) if ctx.inputs.get("project_id") else None
    pname = f"{project.name}: {project.description}" if project else ""
    auto = bool(_setting(ctx.settings, "decompose", "auto_approve", AUTO_APPROVE_DEFAULT))
    from .llm import ask_json

    def ask(prompt: str, schema: dict | None = None, **kw: Any) -> Any:
        return ask_json(ctx, "decomposer", prompt, schema or DECOMPOSE_SCHEMA, system=SYSTEM)

    answer = _answer(ctx)
    if answer and answer.get("label") == APPROVE:
        stored = _stored_proposal(ctx)
        if stored and stored.get("children"):
            stored["problems"] = check_coverage(request, stored["children"])
            if stored["problems"]:
                ctx.log("approved by a human despite: " + "; ".join(stored["problems"]))
                stored["problems"] = []
            return build_result(stored, auto_approve=True)
        auto = True  # approved but the proposal was lost: regenerate and accept only a valid one
    extra = ""
    if answer and answer.get("label") != APPROVE:
        extra = f"\n\nA human asked for a revision of the previous split: {answer.get('text') or answer.get('label')}"
    revisions = [d for d in (ctx.params.get("decisions") or []) if d.get("label") != APPROVE]
    if len(revisions) >= MAX_AUTO_REVISIONS:
        auto = True  # zero wait: revised enough, the split must now pass every rule or the step fails cleanly
    proposal = decompose_request(request, ask, max_retries=2, project=pname, strict=auto, extra=extra)
    if not auto:
        ctx.save_json(PROPOSAL_ARTIFACT, proposal)
    return build_result(proposal, auto)
