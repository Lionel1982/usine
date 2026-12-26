"""Workflow templates: which roles (steps) a story gets, and the mandatory rules enforced in code.

See docs/spec-workflow-roles-and-lineage.md, section 4. Everything here is deterministic: no model is
called. A planner may add steps; it may never remove a mandatory one. `apply_template` re-adds what is
missing, wires the mandatory dependencies, and refuses over-splitting.

A step is a plain dict:
    {"id": str, "role": capability, "title": str, "depends_on": [ids], "files": [paths], "model": str | None}
`Task` objects are accepted too (role = capability, files = params["files"], model = component_hint),
and `to_tasks` turns the result back into `Task` objects for `Engine.add_tasks`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from .contracts import Task, new_id

log = logging.getLogger(__name__)

# ------------------------------------------------------------------ vocabulary

ENGINE_ONLY = "engine-only"
UI = "ui"
NEW_FEATURE_WITH_UI = "new-feature-with-ui"
CONTENT = "content"
KINDS = (ENGINE_ONLY, UI, NEW_FEATURE_WITH_UI, CONTENT)

IMPLEMENT = "software.change"
ACCEPT = "software.verify"
CODE_REVIEW = "code.review"
UX = "ux.design"
UI_DESIGN = "ui.design"
UI_TEST = "ui.test"
MERGE = "merge.verify"
DECOMPOSE = "plan.decompose"
PLAN_REVIEW = "plan.review"
CONTENT_DESIGN = "content.design"
CONTENT_REVIEW = "content.review"
SIMULATE = "game.simulate"

REVIEW_ROLES = frozenset({CODE_REVIEW, PLAN_REVIEW, CONTENT_REVIEW})

MAX_STEPS_PER_STORY = 8
MAX_CHILDREN_PER_EPIC = 12
MAX_REVIEW_CHAIN = 2

DEFAULT_UI_DIRS = ("ui/", "web/", "static/", "frontend/", "templates/", "components/", "screens/", "pages/")
UI_EXTENSIONS = (".html", ".css", ".scss", ".jsx", ".tsx", ".vue", ".svelte")
CONTENT_WORDS = ("card", "cards", "text", "texts", "level", "levels", "dialogue", "dialogues", "content", "story text")
SCREEN_WORDS = ("screen", "page", "view", "dialog", "menu", "button", "layout")
NEW_FEATURE_WORDS = ("new feature", "new screen", "new page", "add a screen", "add a page", "new flow")

# template order of roles per kind; IMPLEMENT may appear several times (parallel implementation steps)
TEMPLATES: dict[str, tuple[tuple[str, str], ...]] = {
    ENGINE_ONLY: ((IMPLEMENT, "implement"), (CODE_REVIEW, "code review"), (ACCEPT, "story acceptance")),
    UI: (
        (UX, "UX design"),
        (UI_DESIGN, "UI design"),
        (IMPLEMENT, "implement"),
        (UI_TEST, "UI test"),
        (CODE_REVIEW, "code review"),
        (ACCEPT, "story acceptance"),
    ),
    NEW_FEATURE_WITH_UI: (
        (UX, "UX design"),
        (UI_DESIGN, "UI design"),
        (IMPLEMENT, "implement engine"),
        (IMPLEMENT, "implement UI"),
        (UI_TEST, "UI test"),
        (CODE_REVIEW, "code review"),
        (MERGE, "merge verify"),
        (ACCEPT, "story acceptance"),
    ),
    CONTENT: (
        (CONTENT_DESIGN, "design content"),
        (CONTENT_REVIEW, "content review"),
        (IMPLEMENT, "implement"),
        (SIMULATE, "balance / simulate"),
        (ACCEPT, "story acceptance"),
    ),
}


class TemplateError(ValueError):
    """The plan breaks a hard limit (over-splitting, too many children, review-only chain)."""


@dataclass
class TemplateResult:
    kind: str
    steps: list[dict[str, Any]]
    corrections: list[str] = field(default_factory=list)  # every change made to the planner's answer
    waiting: list[dict[str, Any]] = field(default_factory=list)  # steps needing a human decision

    def roles(self) -> list[str]:
        return [s["role"] for s in self.steps]

    def by_role(self, role: str) -> list[dict[str, Any]]:
        return [s for s in self.steps if s["role"] == role]


# ------------------------------------------------------------------ classifier


def is_ui_file(path: str, ui_dirs: tuple[str, ...] = DEFAULT_UI_DIRS) -> bool:
    p = str(path).replace("\\", "/").lower()
    parts = "/" + p
    if any(("/" + d.lower().strip("/") + "/") in parts for d in ui_dirs):
        return True
    return p.endswith(UI_EXTENSIONS)


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    t = " " + " ".join("".join(c if c.isalnum() else " " for c in text.lower()).split()) + " "
    return any(f" {w} " in t for w in words)


def classify(files: list[str] | None = None, text: str = "", ui_dirs: tuple[str, ...] = DEFAULT_UI_DIRS) -> str:
    """Pick a story kind from the files it touches and its text. Deterministic; precedence:
    new feature with UI > UI change > content > engine only."""
    files = list(files or [])
    ui = any(is_ui_file(f, ui_dirs) for f in files) or _has_word(text, SCREEN_WORDS)
    if ui and _has_word(text, NEW_FEATURE_WORDS):
        return NEW_FEATURE_WITH_UI
    if ui:
        return UI
    if _has_word(text, CONTENT_WORDS):
        return CONTENT
    return ENGINE_ONLY


# ------------------------------------------------------------------ building


def build_template(kind: str, titles: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """The default steps of a kind, each depending on the previous role group (parallel IMPLEMENT
    steps share their dependencies)."""
    if kind not in TEMPLATES:
        raise TemplateError(f"unknown story kind {kind!r}")
    steps: list[dict[str, Any]] = []
    prev_group: list[str] = []
    group: list[str] = []
    group_role = None
    for role, title in TEMPLATES[kind]:
        if role != group_role or role != IMPLEMENT:
            if group:
                prev_group = group
            group, group_role = [], role
        s = _step(role, (titles or {}).get(role, title), list(prev_group))
        steps.append(s)
        group.append(s["id"])
    return steps


def _step(role: str, title: str, depends_on: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    return {"id": new_id("tsk"), "role": role, "title": title, "depends_on": list(depends_on or []), "files": [], "model": None, **extra}


def _normalize(step: Any) -> dict[str, Any]:
    if isinstance(step, Task):
        return {
            "id": step.id,
            "role": step.capability,
            "title": step.title,
            "depends_on": list(step.depends_on),
            "files": list(step.params.get("files", [])),
            "model": step.component_hint,
        }
    s = dict(step)
    role = s.pop("capability", None) or s.get("role")
    if not role:
        raise TemplateError(f"step without role: {step!r}")
    s["role"] = role
    s.setdefault("id", new_id("tsk"))
    s.setdefault("title", role)
    s["depends_on"] = list(s.get("depends_on") or [])
    s["files"] = list(s.get("files") or [])
    s.setdefault("model", None)
    return s


def to_tasks(steps: list[dict[str, Any]], ticket_id: str) -> list[Task]:
    out = []
    for s in steps:
        params: dict[str, Any] = {}
        if s.get("files"):
            params["files"] = list(s["files"])
        if s.get("status") == "waiting_decision":
            params["needs_decision"] = s.get("status_reason", "")
        out.append(
            Task(
                id=s["id"],
                ticket_id=ticket_id,
                title=s["title"],
                capability=s["role"],
                depends_on=list(s["depends_on"]),
                params=params,
                component_hint=s.get("model"),
            )
        )
    return out


# ------------------------------------------------------------------ rules


def apply_template(
    steps: list[Any],
    kind: str,
    *,
    models: list[str] | None = None,
    screens: int | list[str] | None = None,
    new_flow: bool = False,
    max_steps: int = MAX_STEPS_PER_STORY,
    ui_dirs: tuple[str, ...] = DEFAULT_UI_DIRS,
) -> TemplateResult:
    """Enforce the mandatory rules on a planner's steps for a story of `kind`.

    - mandatory roles of the template are re-added if dropped (logged in `corrections`);
    - UX and UI are merged into one `ui.design` step for a one-screen story without a new flow;
    - 2+ implementation steps => one `merge.verify` depending on all of them, acceptance depends on it;
    - an implementation step touching UI files => a `ui.test` step after it;
    - `plan.decompose` => `plan.review` after it, before anything that used the decomposition;
    - reviewers get a model different from the reviewed steps' models (or wait for a decision);
    - more than `max_steps` steps, or a review-only chain longer than 2, raises TemplateError.
    """
    if kind not in TEMPLATES:
        raise TemplateError(f"unknown story kind {kind!r}")
    res = TemplateResult(kind=kind, steps=[_normalize(s) for s in steps])
    _check_unique_ids(res.steps)
    _readd_mandatory(res)
    one_screen = (screens if isinstance(screens, int) else len(screens) if screens is not None else None) == 1
    if one_screen and not new_flow:
        _merge_ux_ui(res)
    _rule_merge_verify(res)
    _rule_ui_test(res, ui_dirs)
    _rule_plan_review(res)
    _rule_reviewer_models(res, models)
    if len(res.steps) > max_steps:
        raise TemplateError(f"{len(res.steps)} steps in one story (max {max_steps}): split the story instead")
    _check_review_chain(res.steps)
    return res


def check_epic_children(children: int | list[Any], max_children: int = MAX_CHILDREN_PER_EPIC) -> None:
    n = children if isinstance(children, int) else len(children)
    if n > max_children:
        raise TemplateError(f"{n} children in one epic (max {max_children})")


def _correct(res: TemplateResult, msg: str) -> None:
    res.corrections.append(msg)
    log.info("template %s: %s", res.kind, msg)


def _check_unique_ids(steps: list[dict[str, Any]]) -> None:
    ids = [s["id"] for s in steps]
    if len(set(ids)) != len(ids):
        raise TemplateError("duplicate step id")


def _ids(steps: list[dict[str, Any]], role: str) -> list[str]:
    return [s["id"] for s in steps if s["role"] == role]


def _add_dep(step: dict[str, Any], dep: str) -> None:
    if dep != step["id"] and dep not in step["depends_on"]:
        step["depends_on"].append(dep)


def _readd_mandatory(res: TemplateResult) -> None:
    order = [r for r, _ in TEMPLATES[res.kind]]
    titles = dict(reversed(TEMPLATES[res.kind]))
    roles_order = list(dict.fromkeys(order))
    for i, role in enumerate(roles_order):
        if _ids(res.steps, role):
            continue
        # depend on the closest preceding role present, be depended on by the closest following one
        before = next((_ids(res.steps, r) for r in reversed(roles_order[:i]) if _ids(res.steps, r)), [])
        new = _step(role, titles[role], before)
        after_ids = next((_ids(res.steps, r) for r in roles_order[i + 1 :] if _ids(res.steps, r)), [])
        for s in res.steps:
            if s["id"] in after_ids:
                for b in before:
                    if b in s["depends_on"]:
                        s["depends_on"].remove(b)
                _add_dep(s, new["id"])
        res.steps.append(new)
        _correct(res, f"mandatory step {role} was missing: re-added ({new['id']})")


def _merge_ux_ui(res: TemplateResult) -> None:
    ux = [s for s in res.steps if s["role"] == UX]
    ui = [s for s in res.steps if s["role"] == UI_DESIGN]
    if not ux or not ui:
        return
    keep = ui[0]
    for gone in ux:
        for d in gone["depends_on"]:
            _add_dep(keep, d)
        if gone["id"] in keep["depends_on"]:
            keep["depends_on"].remove(gone["id"])
        for s in res.steps:
            if gone["id"] in s["depends_on"]:
                s["depends_on"].remove(gone["id"])
                _add_dep(s, keep["id"])
        res.steps.remove(gone)
    keep["title"] = "UX and UI design"
    _correct(res, "one-screen story: UX and UI merged into one ui.design step")


def _rule_merge_verify(res: TemplateResult) -> None:
    impl = _ids(res.steps, IMPLEMENT)
    if len(impl) < 2:
        return
    merges = [s for s in res.steps if s["role"] == MERGE]
    if merges:
        merge = merges[0]
    else:
        merge = _step(MERGE, "merge verify", [])
        res.steps.append(merge)
        _correct(res, f"{len(impl)} implementation steps: merge.verify added ({merge['id']})")
    missing = [i for i in impl if i not in merge["depends_on"]]
    for i in missing:
        _add_dep(merge, i)
    if missing and merges:
        _correct(res, f"merge.verify now depends on every implementation step ({len(missing)} added)")
    # anything between implementation and merge (UI test, code review) keeps running before the merge
    for s in res.steps:
        if s["role"] in (UI_TEST, CODE_REVIEW) and any(i in s["depends_on"] for i in impl):
            if merge["id"] not in s["depends_on"] and not _depends_on(res.steps, s["id"], merge["id"]):
                _add_dep(merge, s["id"])
    for acc in res.steps:
        if acc["role"] == ACCEPT and merge["id"] not in acc["depends_on"]:
            _add_dep(acc, merge["id"])
            _correct(res, "story acceptance now depends on merge.verify")


def _rule_ui_test(res: TemplateResult, ui_dirs: tuple[str, ...]) -> None:
    for s in list(res.steps):
        if s["role"] != IMPLEMENT or not any(is_ui_file(f, ui_dirs) for f in s["files"]):
            continue
        tests = [t for t in res.steps if t["role"] == UI_TEST]
        if any(s["id"] in t["depends_on"] for t in tests):
            continue
        if tests:
            _add_dep(tests[0], s["id"])
            _correct(res, f"step {s['id']} touches UI files: ui.test {tests[0]['id']} now runs after it")
        else:
            t = _step(UI_TEST, f"UI test of {s['title']}", [s["id"]])
            for other in res.steps:
                if other["role"] in (CODE_REVIEW, MERGE, ACCEPT) and s["id"] in other["depends_on"]:
                    _add_dep(other, t["id"])
            res.steps.append(t)
            _correct(res, f"step {s['id']} touches UI files: ui.test added ({t['id']})")


def _rule_plan_review(res: TemplateResult) -> None:
    for dec in [s for s in res.steps if s["role"] == DECOMPOSE]:
        reviews = [r for r in res.steps if r["role"] == PLAN_REVIEW and dec["id"] in r["depends_on"]]
        if reviews:
            review = reviews[0]
        else:
            review = _step(PLAN_REVIEW, "review the decomposition", [dec["id"]])
            res.steps.append(review)
            _correct(res, f"plan.decompose {dec['id']} had no plan.review: added ({review['id']})")
        for s in res.steps:
            if s is not review and dec["id"] in s["depends_on"] and s["role"] != PLAN_REVIEW:
                _add_dep(s, review["id"])


def _rule_reviewer_models(res: TemplateResult, models: list[str] | None) -> None:
    by_id = {s["id"]: s for s in res.steps}
    for r in res.steps:
        if r["role"] not in REVIEW_ROLES:
            continue
        reviewed = {by_id[d]["model"] for d in _ancestors_non_review(res.steps, r["id"]) if by_id[d].get("model")}
        if not reviewed:
            continue
        if r.get("model") and r["model"] not in reviewed:
            continue
        options = [m for m in (models or []) if m not in reviewed]
        if options:
            old = r.get("model")
            r["model"] = options[0]
            _correct(res, f"reviewer {r['id']} uses {options[0]} (reviewed by {sorted(reviewed)}, was {old})")
        else:
            r["model"] = None
            r["status"] = "waiting_decision"
            r["status_reason"] = f"no model other than {sorted(reviewed)} available to review"
            res.waiting.append({"step_id": r["id"], "question": f"Which model should do {r['role']}? Only {sorted(reviewed)} available."})
            _correct(res, f"reviewer {r['id']} waits for a decision: {r['status_reason']}")


def _ancestors_non_review(steps: list[dict[str, Any]], sid: str) -> list[str]:
    """Closest non-review steps upstream of sid (the work a reviewer reviews)."""
    by_id = {s["id"]: s for s in steps}
    out, seen, frontier = [], set(), list(by_id[sid]["depends_on"])
    while frontier:
        d = frontier.pop()
        if d in seen or d not in by_id:
            continue
        seen.add(d)
        if by_id[d]["role"] in REVIEW_ROLES:
            frontier.extend(by_id[d]["depends_on"])
        else:
            out.append(d)
    return out


def _depends_on(steps: list[dict[str, Any]], sid: str, target: str) -> bool:
    by_id = {s["id"]: s for s in steps}
    seen, frontier = set(), [sid]
    while frontier:
        n = frontier.pop()
        if n in seen or n not in by_id:
            continue
        seen.add(n)
        if target in by_id[n]["depends_on"]:
            return True
        frontier.extend(by_id[n]["depends_on"])
    return False


def _check_review_chain(steps: list[dict[str, Any]]) -> None:
    by_id = {s["id"]: s for s in steps}
    memo: dict[str, int] = {}

    def length(sid: str, stack: frozenset[str]) -> int:
        if sid in memo:
            return memo[sid]
        s = by_id[sid]
        if s["role"] not in REVIEW_ROLES or sid in stack:
            return 0
        best = max((length(d, stack | {sid}) for d in s["depends_on"] if d in by_id), default=0)
        memo[sid] = best + 1
        return memo[sid]

    for s in steps:
        if length(s["id"], frozenset()) > MAX_REVIEW_CHAIN:
            raise TemplateError(f"review-only chain longer than {MAX_REVIEW_CHAIN} ending at {s['id']}")


# ------------------------------------------------------------------ epic level


def _child_ref(child: Any, default_project: str | None) -> tuple[str, str | None]:
    if isinstance(child, dict):
        cid = child.get("id")
        project = child.get("project_id", child.get("project"))
    else:
        cid = getattr(child, "id", None)
        project = getattr(child, "project_id", None)
    if not cid:
        raise TemplateError(f"epic child without id: {child!r}")
    return str(cid), (project or default_project)


def apply_epic_template(
    children: list[Any],
    epic_steps: list[dict[str, Any]] | None = None,
    *,
    default_project: str | None = None,
    max_children: int = MAX_CHILDREN_PER_EPIC,
) -> TemplateResult:
    """Epic-level rule: two or more child stories of the same project => one `merge.verify` step at the epic
    level, depending on all of those stories.

    `children` are child tickets (`Ticket` objects or dicts with `id` and `project_id`/`project`). A child without
    a project uses `default_project` (usually the epic's own project); a child with no project at all is left out,
    because nothing says it shares a code base with the others. Epic steps are dicts like story steps, plus
    `project` and `scope = "epic"`; their `depends_on` lists child TICKET ids. Existing `merge.verify` steps in
    `epic_steps` are reused (matched by `project`) and completed, never duplicated. Deterministic, no model call.
    """
    check_epic_children(children, max_children)
    res = TemplateResult(kind="epic", steps=[dict(s) for s in (epic_steps or [])])
    for s in res.steps:
        s["depends_on"] = list(s.get("depends_on") or [])
        s.setdefault("role", s.pop("capability", None))
        s.setdefault("id", new_id("tsk"))
    by_project: dict[str, list[str]] = {}
    for c in children:
        cid, project = _child_ref(c, default_project)
        if project:
            ids = by_project.setdefault(project, [])
            if cid not in ids:
                ids.append(cid)
    for project in sorted(by_project):
        ids = by_project[project]
        if len(ids) < 2:
            continue
        merges = [s for s in res.steps if s.get("role") == MERGE and s.get("project") == project]
        if merges:
            merge = merges[0]
            missing = [i for i in ids if i not in merge["depends_on"]]
            for i in missing:
                _add_dep(merge, i)
            if missing:
                _correct(res, f"epic merge.verify {merge['id']} of project {project} now depends on every story ({len(missing)} added)")
        else:
            merge = _step(MERGE, f"merge verify ({project})", ids, project=project, scope="epic")
            res.steps.append(merge)
            _correct(res, f"{len(ids)} stories of project {project}: epic merge.verify added ({merge['id']})")
    return res
