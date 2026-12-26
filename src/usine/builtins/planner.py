"""plan.request: understand a request and turn it into a spec and a task graph.

The planner is domain-agnostic. It sees the request, the attached files, the capabilities currently
available (from the registry, never a fixed list) and the recipes (known result types). It either
instantiates a recipe, or composes a graph from available capabilities. A capability that does not
exist is refused: the plan must be executable with what is installed.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
import tomllib
from importlib import resources as pkg_resources
from pathlib import Path
from typing import Any

from .. import (
    agent_profiles,
    agent_roster,
    formation,
    modeler,
    patterns,
    plan_ledger,
    plan_memory,
    planning,
    product,
    skills,
    staffing,
    structure,
    team_selection,
)
from ..adapters.base import AdapterError, PlanTooLargeError, Question, Result, RunContext
from ..contracts import Artifact, Project, new_id
from . import plan_check
from .llm import ask_json, preflight_models

PLAN_SCHEMA = {
    "type": "object",
    "required": ["title", "spec", "acceptance", "unknowns", "recipe", "subgoals", "tasks"],
    "properties": {
        "title": {"type": "string"},
        "spec": {"type": "string"},
        "acceptance": {"type": "array", "items": {"type": "string"}},
        "unknowns": {"type": "array", "items": {"type": "string"}},
        "recipe": {"type": "string"},
        "skills": {"type": "array", "items": {"type": "string"}},
        "question": {"type": "string"},
        "question_options": {"type": "array", "items": {"type": "string"}},
        "recommended": {"type": "integer"},
        "recommendation_why": {"type": "string"},
        "blueprint": product.blueprint_schema(),
        "staffing": {
            "type": "object",
            "properties": {
                "primary_profession": {"type": "object"},
                "required_capabilities": {"type": "array", "items": {"type": "string"}},
                "complementary_professions": {"type": "array", "items": {"type": "object"}},
                "missing_capabilities": {"type": "array", "items": {"type": "string"}},
                "ambiguities": {"type": "array", "items": {"type": "string"}},
                "rationale": {"type": "string"},
            },
        },
        "subgoals": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["subgoal_id", "title", "objective", "justification", "criterion_ids"],
                "properties": {
                    "subgoal_id": {"type": "string"},
                    "title": {"type": "string"},
                    "objective": {"type": "string"},
                    "justification": {"type": "string"},
                    "criterion_ids": {"type": "array", "items": {"type": "string"}},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "required": {"type": "boolean"},
                    "success_criteria": {"type": "array", "items": {"type": "string"}},
                    "expected_outputs": {"type": "array", "items": {"type": "string"}},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                    "criticality": {"type": "string", "enum": ["obligatoire", "importante", "facultative"]},
                    "criticality_why": {"type": "string"},
                    "deferable": {"type": "boolean"},
                },
            },
        },
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["key", "title", "capability"],
                "properties": {
                    "key": {"type": "string"},
                    "title": {"type": "string"},
                    "capability": {"type": "string"},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "inputs": {"type": "object"},
                    "params": {"type": "object"},
                    "contract": {"type": "object"},
                    "subgoal_id": {"type": "string"},
                    "justification": {"type": "string"},
                    "criterion_ids": {"type": "array", "items": {"type": "string"}},
                    "success_criteria": {"type": "array", "items": {"type": "string"}},
                    "expected_outputs": {"type": "array", "items": {"type": "string"}},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}

SYSTEM = (
    "You are the lead planner of an integration factory. You turn a request into a precise production specification and "
    "a dependency graph of executable tasks. You are not a dispatcher and you are not limited to existing recipes: "
    "compose a new chain by combining several catalogue capabilities whenever that is the best route to the result "
    "(for example design -> image or 3D generation -> inspection -> local correction -> re-inspection -> export). "
    "Use artifacts and explicit depends_on links to connect the chain. Never invent a capability: use only catalogue "
    "capabilities, and expose an unknown or missing capability instead of silently dropping a production step. "
    "Prefer a recipe only when it genuinely matches; otherwise build the chain yourself. Include independent quality "
    "checks and correction tasks when the catalogue provides them. Write the title, spec, acceptance criteria and "
    "unknowns in the language of the request."
)

_TEAM_SELECTION_LOG = logging.getLogger("usine.team_selection")


def load_recipes(settings: Any = None) -> dict[str, dict[str, Any]]:
    recipes: dict[str, dict[str, Any]] = {}
    folders: list[Any] = [pkg_resources.files("usine") / "recipes"]
    if settings is not None:
        folders.append(Path(settings.home) / "recipes")
    for folder in folders:
        try:
            entries = list(folder.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            continue
        for f in entries:
            if f.name.endswith(".toml"):
                r = tomllib.loads(f.read_text(encoding="utf-8-sig"))
                recipes[r["id"]] = r
    return recipes


def recipes_for(
    recipes: dict[str, dict[str, Any]], kind: str | None = None, families: dict[str, dict[str, Any]] | None = None
) -> dict[str, dict[str, Any]]:
    """Recipes offered to a project whose contract kind is `kind`.

    A recipe may declare `requires = ["card-game"]` (capability families). It is offered only when the
    project's kind satisfies every family (a kind satisfies itself and the families it extends).
    No kind (no contract, or an empty kind) keeps today's behaviour: every recipe is offered."""
    if not kind:
        return dict(recipes)
    from ..connection import load_families, satisfies

    families = families if families is not None else load_families()
    return {rid: r for rid, r in recipes.items() if all(satisfies(kind, fam, families) for fam in r.get("requires", []))}


def _fill(value: Any, request: str, attachments: list[str], ids: dict[str, str], project: Any = None) -> Any:
    if isinstance(value, str):
        if value == "{request}":
            return request
        pm = re.fullmatch(r"\{project:(\w+)\}", value)
        if pm:
            if project is None or pm.group(1) not in project.settings:
                raise AdapterError(f"this kind of result needs the project setting {pm.group(1)!r} (usine.toml, [[projects]] settings)")
            return project.settings[pm.group(1)]
        m = re.fullmatch(r"\{attachment:(\d+)\}", value)
        if m:
            i = int(m.group(1))
            if i >= len(attachments):
                raise AdapterError(f"this kind of result needs an attached file (#{i + 1}); attach it to the request")
            return attachments[i]
        return value
    if isinstance(value, dict):
        am = re.fullmatch(r"\{?attachment:(\d+)\}?", str(value.get("from", ""))) if set(value) <= {"from", "field"} else None
        if am:  # {"from": "attachment:1"}: the model meant the attached file, written as {attachment:1}
            return _fill(f"{{attachment:{am.group(1)}}}", request, attachments, ids, project)
        if set(value) == {"from"}:
            return {"from_task": ids[value["from"]]}
        if set(value) == {"from", "field"}:  # one output of an earlier step, not all of them
            return {"from_task": ids[value["from"]], "key": value["field"]}
        return {k: _fill(v, request, attachments, ids, project) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, request, attachments, ids, project) for v in value]
    return value


def files_needed(tasks: list[dict[str, Any]]) -> int:
    """How many attached files these recipe / plan tasks read ({attachment:N})."""
    return max((int(n) + 1 for n in re.findall(r"\{attachment:(\d+)\}", json.dumps(tasks))), default=0)


def normalise_task(t: dict[str, Any]) -> dict[str, Any]:
    """14/12 (video request): the planner put content.structured's schema under inputs, the component wants it under params,
    and the step failed at once. Settings of a component given as inputs are moved to params; a missing instruction is the
    step's title."""
    t = {**t, "inputs": dict(t.get("inputs") or {}), "params": dict(t.get("params") or {})}
    for field in ("criticality", "deferable", "criticality_why"):
        if field in t and field not in t["params"]:
            t["params"][field] = t[field]
    if t["capability"] == "media.workflow" and not (t["params"].get("workflow") or t["inputs"].get("workflow")):
        # Pragmatic recovery for a real production plan: the model sometimes
        # selects the generic media.workflow capability but omits the concrete
        # installed workflow. Pick a local 3D image-to-model workflow rather
        # than spending a production attempt on ``workflow=None``.
        try:
            from .studio_media import list_workflows

            candidates = [w["name"] for w in list_workflows() if "3d" in w["name"].lower() and "image" in w["name"].lower()]
            if candidates:
                t["params"]["workflow"] = candidates[0]
        except Exception:
            pass
    if t["capability"] == "content.structured":
        for k in ("schema", "instructions"):
            if k in t["inputs"] and k not in t["params"]:
                t["params"][k] = t["inputs"].pop(k)
        t["params"].setdefault("instructions", t.get("title", ""))
    for k, v in list(t["inputs"].items()):  # 18/12: « {from: gen_images} » as a whole input is the output of that step, not a file name
        m = isinstance(v, str) and re.fullmatch(r"\{\s*from\s*:\s*([\w-]+)\s*\}", v.strip())
        if m:
            t["inputs"][k] = {"from": m.group(1)}
            if m.group(1) not in (t.get("depends_on") or []):
                t["depends_on"] = [*(t.get("depends_on") or []), m.group(1)]
    if t["capability"] == "media.workflow" and isinstance(t["params"].get("values"), dict):
        # 18/12: the planner wrote « {from: gen_cartoon_image} » as the VALUE of a workflow's image field: a literal string that
        # no one resolves (the 3D step would have been refused by ComfyUI). It is the output of that step: an input, and a dependency.
        values = dict(t["params"]["values"])
        for k, v in list(values.items()):
            m = isinstance(v, str) and re.fullmatch(r"\{\s*from\s*:\s*([\w-]+)\s*\}", v.strip())
            if m:
                del values[k]
                t["inputs"].setdefault("image", {"from": m.group(1)})
                t["params"].setdefault("image_field", k)
                if m.group(1) not in (t.get("depends_on") or []):
                    t["depends_on"] = [*(t.get("depends_on") or []), m.group(1)]
        t["params"]["values"] = values
    return t


def _verify_without_command(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """software.verify tasks (already instantiated: real ids) whose params.command is empty."""
    return [t for t in tasks if t["capability"] == "software.verify" and not (t.get("params") or {}).get("command")]


_MEDIA_EXTENSIONS = {".mp4", ".mov", ".webm", ".avi", ".mkv", ".gif", ".wav", ".mp3", ".ogg", ".flac", ".glb", ".gltf", ".fbx", ".blend", ".stl", ".3mf", ".obj", ".png", ".jpg", ".jpeg", ".webp"}


def _unproduced_deliverables(tasks: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """26/12 (B03D06): the package listed cabane.mp4 but no task rendered a video. Every file a deliver.package names must have
    a producer in the plan: its exact name, or at least its extension, appears in another task (script, params, title). The
    README is written by the factory itself. Returns (package title, file) for each file nobody makes."""
    import json

    out: list[tuple[str, str]] = []
    for pk in tasks:
        if pk.get("capability") != "deliver.package":
            continue
        files = (pk.get("params") or {}).get("files")
        if not isinstance(files, list):
            continue
        text = " ".join(
            json.dumps([t.get("title"), t.get("params"), t.get("inputs")], ensure_ascii=False, default=str).lower()
            for t in tasks if t is not pk and t.get("capability") != "deliver.package"
        ).replace("\\\\", "/")
        for f in files:
            name = str(f).replace("\\", "/").rsplit("/", 1)[-1].lower()
            if not name or name == "readme.md":
                continue
            ext = "." + name.rsplit(".", 1)[-1] if "." in name else ""
            if ext not in _MEDIA_EXTENSIONS:  # code files are often written by the generating task itself: only media/models are checked
                continue
            if name in text or (ext and ext in text):
                continue
            out.append((pk.get("title") or pk.get("id", ""), str(f)))
    return out


def _invalid_media_workflows(tasks: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Reject media.workflow tasks before ComfyUI is invoked when the plan did
    not select a real installed workflow."""
    from .studio_media import list_workflows

    available = {w["name"] for w in list_workflows()}
    out = []
    for t in tasks:
        if t.get("capability") != "media.workflow":
            continue
        name = (t.get("params") or {}).get("workflow") or (t.get("inputs") or {}).get("workflow")
        # A missing name is handled by the existing capability-required-param
        # path / adapter diagnostic; this guard focuses on names that were
        # explicitly selected but are not installed.
        if name is not None and name not in available:
            out.append((t.get("title") or t.get("id", ""), str(name)))
    return out


def _unknown_workflow_inputs(tasks: list[dict[str, Any]]) -> list[tuple[str, str, list[str], list[str]]]:
    """25/12 (méduse B02A01): the plan filled `1.image` of image_qwen_image_2_1_image_edit, a node that workflow does not have, and
    the run failed in ComfyUI's builder (`workflow ...: unknown input 1.image`). Same check as studio_media.build_workflow, made at
    planning time: (task, workflow, unknown keys, the image inputs the workflow really has) for every `params.values` key that
    names a missing node, so the planner is told the real ones and replans instead of burning a run."""
    import json
    from pathlib import Path

    from .studio_media import list_workflows

    flows = {w["name"]: w for w in list_workflows()}
    out = []
    for t in tasks:
        if t.get("capability") != "media.workflow":
            continue
        params = t.get("params") or {}
        name = params.get("workflow") or (t.get("inputs") or {}).get("workflow")
        values = params.get("values")
        if name not in flows or not isinstance(values, dict):
            continue
        try:
            graph = json.loads(Path(flows[name]["file"]).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        bad = [k for k in values if not isinstance(graph.get(str(k).partition(".")[0]), dict) or not str(k).partition(".")[2]]
        if bad:
            images = [f"{n}.image" for n, node in graph.items() if isinstance(node, dict) and node.get("class_type") == "LoadImage"]
            out.append((t.get("title") or t.get("id", ""), str(name), [str(k) for k in bad], images))
    return out


def _misused_media_capabilities(tasks: list[dict[str, Any]]) -> list[str]:
    """A generation capability must not be used as an inspection/review step."""
    words = ("contrôle", "controle", "inspection", "qualité", "qualite", "compare", "comparaison", "vérification", "verification")
    return [
        t.get("title") or t.get("id", "")
        for t in tasks
        if t.get("capability") == "media.workflow" and any(w in str(t.get("title", "")).lower() for w in words)
    ]


def _repair_misused_media_capabilities(tasks: list[dict[str, Any]], catalogue: dict[str, Any]) -> list[str]:
    """Repair the common planner mistake instead of burning a replan attempt."""
    if "review.visual_compare" not in catalogue:
        return []
    words = ("contrôle", "controle", "inspection", "qualité", "qualite", "compare", "comparaison", "vérification", "verification")
    changed = []
    for t in tasks:
        if t.get("capability") == "media.workflow" and any(w in str(t.get("title", "")).lower() for w in words):
            t["capability"] = "review.visual_compare"
            changed.append(t.get("title") or t.get("id", ""))
    return changed


def _repair_single_unwired_control(tasks: list[dict[str, Any]]) -> list[str]:
    """Carry the sole upstream result into a structured control/report task.

    This fixes the recurring planner shape where depends_on was used as if it
    transmitted data. It is intentionally limited to control-like tasks with
    one producer, so ordinary plans are not silently rewritten.
    """
    by_id = {t.get("id"): t for t in tasks}
    changed = []
    words = ("intégrité", "integrite", "rapport", "fiche", "contrôle", "controle", "vérification", "verification")
    for t in tasks:
        if t.get("capability") != "content.structured" or len(t.get("depends_on") or []) != 1:
            continue
        if not any(w in str(t.get("title", "")).lower() for w in words):
            continue
        dep = by_id.get(t["depends_on"][0])
        if dep and not _referenced_task_ids(t.get("inputs")) and not _referenced_task_ids(t.get("params")):
            t.setdefault("inputs", {})["upstream"] = {"from_task": dep["id"]}
            changed.append(t.get("title") or t.get("id", ""))
    return changed


def _repair_multiview_source(tasks: list[dict[str, Any]]) -> list[str]:
    """Keep 3D rendering wired to a model, not to an image-producing correction.

    Review corrections are allowed to create new artifacts, but a correction task
    is not automatically a new GLB producer.  The old generic ``last task`` wiring
    could therefore feed a PNG into ``render.multiview`` after a local correction.
    At planning time the only reliable contract is the capability and task role:
    choose the latest non-correction media.workflow task and make the dependency
    explicit.  The runtime contract still validates the resulting artifact suffix.
    """
    model_tasks = [
        t for t in tasks
        if t.get("capability") == "media.workflow"
        and not any(w in str(t.get("title", "")).lower() for w in ("correction", "corriger", "iteration", "itération"))
    ]
    if not model_tasks:
        return []
    changed: list[str] = []
    for t in tasks:
        if t.get("capability") != "render.multiview":
            continue
        inputs = t.setdefault("inputs", {})
        current = inputs.get("glb")
        current_id = current.get("from_task") if isinstance(current, dict) else None
        # Preserve an explicitly wired, non-correction producer. This matters
        # when a graph contains several successive GLBs: the dependency chosen
        # by the planner is authoritative and must not be replaced globally.
        current_task = next((x for x in tasks if x.get("id") == current_id), None)
        current_is_model = current_task in model_tasks
        if current_is_model:
            continue
        # Otherwise choose the nearest preceding valid model, not simply the
        # last model in the whole plan.
        position = next((i for i, x in enumerate(tasks) if x is t), len(tasks))
        candidates = [x for x in model_tasks if next((i for i, y in enumerate(tasks) if y is x), -1) < position]
        if not candidates:
            # Leave the graph unchanged; runtime contract validation will emit
            # the explicit "no real GLB" diagnostic instead of inventing one.
            continue
        source = candidates[-1]
        if current_id != source.get("id"):
            inputs["glb"] = {"from_task": source["id"]}
            deps = list(t.get("depends_on") or [])
            t["depends_on"] = [source["id"], *[d for d in deps if d != source["id"]]]
            changed.append(t.get("title") or t.get("id", ""))
    return changed


def _repair_web_capture_page(tasks: list[dict[str, Any]]) -> list[str]:
    """export.web_capture needs inputs.page: the output of the step that wrote the page. The planner kept
    forgetting it (rejected plan of ticket, a full planner call each time). When the page is
    unambiguous, wire it: the code-writing task the capture depends on, else the nearest preceding one."""
    writers = ("software.generate", "software.change", "software.repair")
    changed: list[str] = []
    for i, t in enumerate(tasks):
        if t.get("capability") != "export.web_capture":
            continue
        if (t.get("inputs") or {}).get("page") is not None or (t.get("params") or {}).get("page") is not None:
            continue
        by_id = {x.get("id"): x for x in tasks}
        deps = [by_id[d] for d in (t.get("depends_on") or []) if d in by_id and by_id[d].get("capability") in writers]
        before = [x for x in tasks[:i] if x.get("capability") in writers]
        source = (deps or before or [None])[-1]
        if source is None:
            continue
        t.setdefault("inputs", {})["page"] = {"from_task": source["id"]}
        if source["id"] not in (t.get("depends_on") or []):
            t["depends_on"] = [*(t.get("depends_on") or []), source["id"]]
        changed.append(t.get("title") or t.get("id", ""))
    return changed


_WANTS_GIF = re.compile(r"\bgifs?\b", re.I)
_WANTS_CAPTURE_PNG = re.compile(r"capture\s+(?:png|d['’]?[ée]cran|de la page)|png de capture|\bscreenshot\b|capture\.png", re.I)
_ABOUT_PAGE = re.compile(r"\b(html|page|svg|web)\b", re.I)
_SECONDS = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:s\b|sec(?:onde)?s?\b)", re.I)
_FPS = re.compile(r"(\d+)\s*(?:images?\s*(?:/|par)\s*s(?:econde)?|ips|fps)", re.I)
CAPTURE_CONSTRAINT = (
    "Do NOT write the GIF, the PNG capture or any other picture/video: a later step (export.web_capture) captures the page "
    "you write into those files. Your job is the page and its code only."
)


def _ensure_capture_step(tasks: list[dict[str, Any]], request: str, catalogue: dict[str, Any]) -> list[dict[str, Any]]:
    """24/12 (B02A01): the brief listed a GIF and a PNG capture of an animated page and the plan gave everything to software.generate,
    which wrote text into boucle.gif. When the request wants a GIF or a capture of a page and the plan writes that page, a distinct
    export.web_capture step is planned after the writer (the files are ITS outputs); the writer is told not to produce them, and the
    steps that waited for the writer (tests, review, package) now also wait for the capture. Otherwise the plan is returned unchanged."""
    if "export.web_capture" not in catalogue or any(t.get("capability") == "export.web_capture" for t in tasks):
        return tasks
    gif, png = bool(_WANTS_GIF.search(request)), bool(_WANTS_CAPTURE_PNG.search(request))
    writers = [t for t in tasks if t.get("capability") == "software.generate"]
    if not (gif or png) or not writers or not _ABOUT_PAGE.search(request):
        return tasks
    writer = writers[-1]
    params: dict[str, Any] = {"formats": [f for f, wanted in (("png", png or gif), ("gif", gif)) if wanted]}
    if (m := _SECONDS.search(request)):
        params["seconds"] = float(m.group(1).replace(",", "."))
    if (m := _FPS.search(request)):
        params["fps"] = int(m.group(1))
    capture = {"id": new_id("tsk"), "title": "Capturer la page (GIF animé et capture PNG)", "capability": "export.web_capture",
               "depends_on": [writer["id"]], "inputs": {"page": {"from_task": writer["id"]}}, "params": params}
    writer.setdefault("params", {})["constraints"] = (str(writer["params"].get("constraints") or "") + "\n" + CAPTURE_CONSTRAINT).strip()
    for t in tasks:
        if t is not writer and (writer["id"] in (t.get("depends_on") or []) or t.get("capability") == "deliver.package"):
            t["depends_on"] = [*(t.get("depends_on") or []), capture["id"]]
    return [*tasks, capture]


def _project_importable(project: Any) -> bool:
    """True only when project.import can really copy something: a Project with an existing root folder.

    A project can be a plain grouping created on screen (no root, or a root that no longer exists). In that case
    project.import always fails with "not configured with a root folder" / "project folder not found"."""
    root = str(getattr(project, "root", "") or "")
    return bool(root) and Path(root).is_dir()


def _invalid_followup_import(tasks: list[dict[str, Any]], followup: bool, project: Any) -> bool:
    """A V2 reuses the files already delivered in its ticket. It must never try to import a project from disk when
    there is nothing importable to read: that step fails and sends the new version into a replan."""
    return bool(followup and not _project_importable(project) and any(t.get("capability") == "project.import" for t in tasks))


def _fix_verify_commands(ctx: Any, tasks: list[dict[str, Any]]) -> str | None:
    """20/12 (autonomous planner ticket, ticket): software.verify needs params.command, now documented
    in the prompt (instruction 7 below), but a plan can still arrive without it -- until this guard, that only failed at
    execution ("no verification command", AdapterError), spending a retry for nothing. Deduce a command from the
    project's own entry point when its files already exist (a replan, or a follow-up on a project software.generate
    already wrote); a task that still lacks one is reported so the caller can ask the model again, by name -- the same
    mechanism already used for "unknown capabilities" (plan()'s `for _ in range(2)` retry loop).

    Mutates `tasks` in place (sets params.command where it could be deduced) and returns a feedback message to put in
    front of the model, or None when every task was fixed or none needed it."""
    from . import software

    by_id = {t["id"]: t for t in tasks}
    missing = []
    for t in _verify_without_command(tasks):
        prefix = (t.get("params") or {}).get("project", "app")
        generator = next(
            (by_id[d] for d in t.get("depends_on", []) if d in by_id and by_id[d]["capability"] == "software.generate"),
            None,
        )
        if generator is not None:
            prefix = (generator.get("params") or {}).get("project", prefix)
        files = software.load_project(ctx, prefix)
        entry = software.entry_point(files) if files else None
        if entry:
            t["params"] = {**(t.get("params") or {}), "project": prefix, "command": ["{python}", "{project}/" + entry]}
        else:
            missing.append(t.get("title") or t["id"])
    if not missing:
        return None
    return (
        f"\n\nYour plan was rejected: task(s) {missing} use software.verify without params.command, and no existing "
        "project file lets me guess one. software.verify needs params.command: a list like "
        '["{python}", "{project}/main.py", ...], using the placeholders {python} {project} {out} and any input whose '
        'name ends in "file" (e.g. {sample_file}).'
    )


def _required_params_schema(ctx: Any, capability: str) -> dict[str, Any]:
    """The JSON schema a capability's manifest declares for params (registry.catalogue()'s "inputs" of that
    capability), or {} when the manifest declares none. ctx.catalogue carries it already (orchestrator.py builds
    it from Registry.catalogue(), which copies each CapabilitySpec.inputs verbatim)."""
    return (ctx.catalogue.get(capability) or {}).get("inputs") or {}


_INSPECTORS = ("review.visual_compare", "software.verify")


def _deliver_after_inspections(tasks: list[dict[str, Any]]) -> list[str]:
    """21/12: deliver.package refuses artifacts nobody validated, and only an inspector task validates them. In the
    Observatoire des Brumes plan the visual comparison existed but nothing made the delivery wait for it: the packager
    ran first, refused (``result/image_1.png=uninspected``) and the whole plan was declared failed. Every inspector of
    the plan now precedes every delivery, unless that would create a cycle (an inspector that already depends on it)."""
    by_id = {t.get("id"): t for t in tasks}

    def ancestors(task_id: Any) -> set[Any]:
        seen: set[Any] = set()
        stack = list((by_id.get(task_id) or {}).get("depends_on") or [])
        while stack:
            d = stack.pop()
            if d not in seen:
                seen.add(d)
                stack.extend((by_id.get(d) or {}).get("depends_on") or [])
        return seen

    changed: list[str] = []
    for deliver in (t for t in tasks if t.get("capability") == "deliver.package"):
        deps = list(deliver.get("depends_on") or [])
        for insp in (t for t in tasks if t.get("capability") in _INSPECTORS):
            if insp["id"] in deps or insp["id"] in ancestors(deliver["id"]) or deliver["id"] in ancestors(insp["id"]):
                continue
            deps.append(insp["id"])
            changed.append(deliver.get("title") or deliver["id"])
        deliver["depends_on"] = deps
    return changed


def _stub_code_tasks(tasks: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """21/12: a task whose `code` holds nothing but imports, comments and `pass` runs fine and 'succeeds' while
    producing nothing (the Observatoire des Brumes assembly step was ``import bpy`` + one comment). Flag those so the
    plan is rejected at planning time instead of after the run has been burnt."""
    out = []
    for t in tasks:
        for bag in (t.get("params") or {}, t.get("inputs") or {}):
            code = bag.get("code")
            if not isinstance(code, str):
                continue
            body = [ln.strip() for ln in code.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            if not any(not (ln.startswith(("import ", "from ")) or ln == "pass") for ln in body):
                out.append((t.get("title") or t.get("id", ""), t.get("capability", "")))
                break
    return out


def _missing_required_params(ctx: Any, tasks: list[dict[str, Any]]) -> list[tuple[str, str, list[str]]]:
    """20/12: the generic counterpart of _fix_verify_commands. software.verify needed a bespoke guard because
    nothing declared machine-readably that it requires params.command -- the planner's prompt had to say so by hand,
    and only that one capability was checked. A manifest's capability can now declare "inputs": {"required": [...]},
    the same JSON-schema "required" list already used by page.assemble's capability (there it names a task INPUT,
    e.g. "texts"; for software.verify it names a task PARAM, "command" -- the one declared field covers both kinds
    of requirement, so a required name is satisfied by either dict). Any task of that capability still missing one
    of those names is caught here, for every capability the registry knows about, present or future, with no
    planner change needed when a new one is added. Returns (task title or id, capability, missing names) for every
    task still missing something after the capability-specific fixers (_fix_verify_commands...) had a chance
    to run first."""
    out = []
    for t in tasks:
        schema = _required_params_schema(ctx, t["capability"])
        required = schema.get("required") or []
        # 25/12: "one of" requirements, `"anyOf": [{"required": ["template"]}, {"required": ["scad"]}]` (3d.parametric.scad
        # needs a template OR an OpenSCAD source): a plan without either was only refused at run time.
        alternatives = [a.get("required") or [] for a in schema.get("anyOf") or [] if isinstance(a, dict) and a.get("required")]
        if not required and not alternatives:
            continue
        params = t.get("params") or {}
        inputs = t.get("inputs") or {}
        missing = [k for k in required if not params.get(k) and not inputs.get(k)]
        if alternatives and not any(all(params.get(k) or inputs.get(k) for k in alt) for alt in alternatives):
            missing.append(" or ".join("+".join(alt) for alt in alternatives))
        if missing:
            out.append((t.get("title") or t["id"], t["capability"], missing))
    return out


_FILE_PRODUCING_CAPABILITIES = ("media.image", "media.workflow", "render.multiview")


def _referenced_task_ids(value: Any) -> set[str]:
    """Every task id a task's (already instantiated) inputs/params point to via {"from_task": id} -- the only
    form that actually carries data across a graph edge; depends_on alone only orders execution (see _fill())."""
    ids: set[str] = set()
    if isinstance(value, dict):
        if isinstance(value.get("from_task"), str):
            ids.add(value["from_task"])
        for v in value.values():
            ids |= _referenced_task_ids(v)
    elif isinstance(value, list):
        for v in value:
            ids |= _referenced_task_ids(v)
    return ids


def _unknown_task_references(tasks: list[dict[str, Any]]) -> list[tuple[str, list[str]]]:
    """A task input/param that already carries {"from_task": id} must point to a task of THIS plan.

    26/12: the equerre replan wrote {"from_task": "task_01"} literally; instantiate() leaves that form alone and
    engine.add_tasks then raised GraphError("reads outputs of unknown task task_01"). Reject it as plan feedback so
    the planner is told to use {"from": "<key>"} and can replan instead of killing the ticket.
    """
    ids = {t["id"] for t in tasks}
    out = []
    for t in tasks:
        refs = _referenced_task_ids(t.get("inputs")) | _referenced_task_ids(t.get("params"))
        bad = sorted(refs - ids)
        if bad:
            out.append((str(t.get("title") or t.get("id")), bad))
    return out


def _unwired_dependencies(tasks: list[dict[str, Any]]) -> list[tuple[str, str, list[str]]]:
    """20/12 (ticket, "Comparaison visuelle concept vs 3D"): a task had depends_on pointing at the
    three tasks that made the concept art, the 3D model and the renders, yet inputs == {} -- depends_on only
    ordered it AFTER those tasks, it never carried their pictures or files to it. The model received no context and
    truthfully answered "no concept art or 3D model renders provided", with a similarity_score of 0 -- and the task
    still reported "succeeded" (it returned valid structured JSON), so the ticket sailed on as if the comparison had
    actually happened. Any task that depends on a file-producing task (media.image, media.workflow, render.multiview)
    but references NONE of its dependencies through {"from": "<key>"} (-> {"from_task": id} once instantiated) in its
    inputs or params is almost certainly the same wiring bug: reject the plan instead of letting an unwired capability
    call a model for nothing. review.*, plan.*, deliver.* and software.test are exempt: they read the ticket's own
    artifacts or project files as a whole (review.py's _current/_latest, the packager, the project's own files), by
    design, not through declared inputs."""
    by_id = {t["id"]: t for t in tasks}
    out = []
    for t in tasks:
        if t["capability"].startswith(("review.", "plan.", "deliver.")) or t["capability"] == "software.test":
            continue  # these read the ticket's own artifacts/project files as a whole, by design, not through declared inputs

        producers = [by_id[d] for d in t.get("depends_on", []) if d in by_id and by_id[d]["capability"] in _FILE_PRODUCING_CAPABILITIES]
        if not producers:
            continue
        referenced = _referenced_task_ids(t.get("inputs")) | _referenced_task_ids(t.get("params"))
        if not referenced & {p["id"] for p in producers}:
            out.append((t.get("title") or t["id"], t["capability"], [p.get("title") or p["id"] for p in producers]))
    return out


def _wire_unwired_producers(tasks: list[dict[str, Any]]) -> list[str]:
    """Last resort for _unwired_dependencies: carry the results of the file producers a task depends on into its inputs.

    A plan rejected twice for the same wiring slip (B07 comic strip, 23/12) failed the whole ticket for edges that only
    ordered execution. The edge is kept (so the order holds) and the producer's result is added under inputs.upstream
    (upstream_2, ... when there are several), so the task receives the data it was waiting for.
    Returns the titles of the tasks that were wired."""
    by_id = {t["id"]: t for t in tasks}
    changed = []
    for t in tasks:
        if t["capability"].startswith(("review.", "plan.", "deliver.")) or t["capability"] == "software.test":
            continue
        producers = [d for d in t.get("depends_on", []) if d in by_id and by_id[d]["capability"] in _FILE_PRODUCING_CAPABILITIES]
        if not producers:
            continue
        referenced = _referenced_task_ids(t.get("inputs")) | _referenced_task_ids(t.get("params"))
        if not referenced & set(producers):
            inputs = t.setdefault("inputs", {})
            for n, pid in enumerate(producers, start=1):
                name = "upstream" if n == 1 else f"upstream_{n}"
                while name in inputs:
                    name += "_"
                inputs[name] = {"from_task": pid}
            changed.append(t.get("title") or t["id"])
    return changed


def _mentions_key(value: Any, key: str) -> bool:
    if isinstance(value, dict):
        if value.get("from") == key:
            return True
        return any(_mentions_key(v, key) for v in value.values())
    if isinstance(value, list):
        return any(_mentions_key(v, key) for v in value)
    return False


def _drop_planning_tasks(tasks: list[dict[str, Any]], catalogue: dict[str, Any]) -> list[str]:
    """The planner is the step that is running: a plan that contains a `plan.*` step the catalogue does not offer (« unknown
    capabilities ['plan.request'] », 23/12) planned its own planning. Such a step is removed (and the edges toward it),
    unless another step reads its result, in which case the plan is left alone and rejected as before."""
    dropped = []
    for t in list(tasks):
        cap = str(t.get("capability") or "")
        if not cap.startswith("plan.") or cap in catalogue:
            continue
        key = t.get("key")
        if any(o is not t and _mentions_key([o.get("inputs"), o.get("params")], key) for o in tasks):
            continue
        tasks.remove(t)
        for o in tasks:
            if key in (o.get("depends_on") or []):
                o["depends_on"] = [d for d in o["depends_on"] if d != key]
        dropped.append(cap)
    return dropped


def _replace_missing_attachment(value: Any, n_attachments: int, source_key: str | None) -> Any:
    """Replace every `{attachment:N}` that points past the attached files: by the result of the task it depends on when it has
    one, otherwise the entry is removed (the missing-parameter check then decides if the task can still run)."""
    gone = object()

    def walk(v: Any) -> Any:
        if isinstance(v, str):
            m = re.fullmatch(r"\{attachment:(\d+)\}", v)
            if m and int(m.group(1)) >= n_attachments:
                return {"from": source_key} if source_key else gone
            return v
        if isinstance(v, dict) and set(v) <= {"from", "field"}:
            # 24/12: models also write the same missing file as {"from": "attachment:3"} (without braces). _fill
            # accepted that form and raised "needs an attached file (#3)" after this repair had skipped it.
            m = re.fullmatch(r"\{?attachment:(\d+)\}?", str(v.get("from", "")))
            if m and int(m.group(1)) >= n_attachments:
                return {"from": source_key} if source_key else gone
            return v
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                r = walk(x)
                if r is not gone:
                    out[k] = r
            return out
        if isinstance(v, list):
            return [r for r in (walk(x) for x in v) if r is not gone]
        return v

    r = walk(value)
    return {} if r is gone else r


def _repair_missing_attachments(tasks: list[dict[str, Any]], n_attachments: int) -> int:
    """A request without attached file whose plan reads `{attachment:N}` (« no attached files are available », 23/12, twice):
    the prompt already says there is none, yet the reference comes back. Wire it to the upstream result instead."""
    fixed = 0
    for t in tasks:
        for field in ("inputs", "params"):
            before = json.dumps(t.get(field) or {}, sort_keys=True)
            if "attachment:" not in before:
                continue
            source = next((d for d in (t.get("depends_on") or [])), None)
            t[field] = _replace_missing_attachment(t.get(field) or {}, n_attachments, source)
            fixed += before != json.dumps(t[field], sort_keys=True)
    return fixed


def _dummy_verify_commands(tasks: list[dict[str, Any]]) -> list[tuple[str, str, list[str]]]:
    """20/12 (ticket, "Nouvelle inspection technique et visuelle"): params.command =
    ["python", "-c", "print('Re-verifying corrected asset...')"] and params.glb_file = "{task_07_correction}" --
    present, but never substituted into the command (that placeholder has no dot-key, so _resolve_task_references
    never touches it either): the command inspects nothing, "verified": true only means the print() succeeded. Any
    software.verify task given a *_file (or *file) param whose command never places it as a {placeholder} is the
    same hollow check: reject the plan so a real command is written instead."""
    out = []
    for t in tasks:
        if t["capability"] != "software.verify":
            continue
        params = t.get("params") or {}
        command = params.get("command")
        if not isinstance(command, list) or not command:
            continue
        file_params = [k for k in params if k != "command" and (k.endswith("_file") or k.endswith("file"))]
        if not file_params:
            continue
        cmd_text = " ".join(str(c) for c in command)
        unused = [k for k in file_params if "{" + k + "}" not in cmd_text]
        if unused:
            out.append((t.get("title") or t["id"], t["capability"], unused))
    return out


def instantiate(tasks: list[dict[str, Any]], request: str, attachments: list[str], project: Any = None) -> list[dict[str, Any]]:
    """Recipe / plan tasks with symbolic keys -> engine task dicts with real ids."""
    tasks = [normalise_task(t) for t in tasks]
    ids = {t["key"]: new_id("tsk") for t in tasks}
    out = []
    for t in tasks:
        deps = []
        for d in t.get("depends_on", []):
            if d not in ids:
                raise AdapterError(f"task {t['key']!r} depends on unknown task {d!r}")
            deps.append(ids[d])
        out.append(
            {
                "id": ids[t["key"]],
                "title": t["title"],
                "capability": t["capability"],
                "depends_on": deps,
                "inputs": _fill(t.get("inputs", {}), request, attachments, ids, project),
                "params": _fill(t.get("params", {}), request, attachments, ids, project),
                "contract": t.get("contract", {}),
                "subgoal_id": t.get("subgoal_id", ""),
                "justification": t.get("justification", ""),
                "criterion_ids": t.get("criterion_ids", []),
                "success_criteria": t.get("success_criteria", []),
                "expected_outputs": t.get("expected_outputs", []),
                "evidence": t.get("evidence", []),
            }
        )
    return out


def _attachments_info(ctx: RunContext, attachments: list[str]) -> list[dict[str, Any]]:
    info = []
    for a in attachments:
        art = ctx.artifacts.store.get(Artifact, a) if isinstance(a, str) and a.startswith("art_") else None
        info.append({"name": art.name, "kind": art.kind, "size_bytes": art.size_bytes} if art else {"path": a})
    return info


def _decompose_task(ctx: RunContext, request: str, attachments: list[str]) -> Result | None:
    """Width check (spec section 5.1): a wide request is not planned, it becomes one plan.decompose task.
    Deterministic only (no model call here), and only when plan.decompose is installed, the task does not
    opt out (params.no_decompose) and the ticket is not already at the maximum depth."""
    from ..contracts import Ticket
    from . import decompose as dec

    store = ctx.artifacts.store
    width_key = f"{WIDTH_META_PREFIX}{ctx.task.ticket_id}"
    recorded = store.meta_get(width_key)
    answered_unsure = recorded == "unsure" and bool(ctx.params.get("decisions"))
    if asks_for_program(request) or asks_for_one_object(request):  # one program, one figurine: its features are not separate tickets
        return None
    if "plan.decompose" not in ctx.catalogue or ctx.params.get("no_decompose") or (ctx.params.get("decisions") and not answered_unsure):
        return None
    ticket = store.get(Ticket, ctx.task.ticket_id)
    max_depth = int(dec._setting(ctx.settings, "decompose", "max_depth", 3))
    if ticket is not None and int(getattr(ticket, "depth", 0) or 0) + 1 > max_depth:
        return None
    if answered_unsure:
        verdict = width_from_answer(ctx.params["decisions"])
        store.meta_set(width_key, verdict)
    elif recorded in ("wide", "narrow"):
        verdict = recorded  # a request is classified once
    else:
        verdict = dec.width(request, ask=_width_ask(ctx))
        store.meta_set(width_key, verdict)
    if verdict == "unsure":
        return Result(question=Question(text=WIDTH_QUESTION, options=list(WIDTH_OPTIONS), recommended=0), log="request width unsure: asking a human")
    if verdict != "wide":
        return None
    items = dec.extract_items(request)
    task = {
        "id": new_id("tsk"),
        "title": "Split the request into child tickets",
        "capability": "plan.decompose",
        "depends_on": [],
        "inputs": {"request": request, "project_id": ctx.inputs.get("project_id"), "attachments": attachments},
        "params": {},
    }
    return Result(
        outputs={"width": "wide", "items": items, "tasks": 1},
        new_tasks=[task],
        log=f"wide request ({len(items)} enumerated items): plan.decompose instead of a plan",
    )


WIDTH_META_PREFIX = "ticket.width."  # store meta key: ticket id -> "wide" | "narrow" | "unsure"
WIDTH_QUESTION = "Is this request one single result, or several distinct results that should become separate tickets?"
WIDTH_OPTIONS = ("narrow: plan it as one ticket", "wide: split it into child tickets")


def width_from_answer(decisions: list[dict[str, Any]]) -> str:
    """The human's answer to the width question -> "wide" or "narrow" (the last answer wins)."""
    for d in reversed(decisions or []):
        if d.get("question") != WIDTH_QUESTION and len(decisions) > 1:
            continue
        answer = str(d.get("label") or d.get("text") or "").strip().lower()
        return "wide" if answer.startswith("wide") or "split" in answer else "narrow"
    return "narrow"


def _width_ask(ctx: RunContext) -> Any:
    """The model call for an ambiguous long request, only when workflow.width_model is on (default off:
    no model call, the width check stays deterministic)."""
    wf = getattr(ctx.settings, "workflow", None) if ctx.settings is not None else None
    if not getattr(wf, "width_model", False):
        return None

    def ask(prompt: str, schema: dict[str, Any]) -> Any:
        return ask_json(ctx, "decomposer", prompt, schema)

    return ask


# written by followup.py when the version being completed is a program
PROGRAM_NOTE = "The program is under app/."


def _connection_guard(ctx: RunContext) -> None:
    """Fail early when the project HAS a contract and is known to be not connected (unmanaged projects,
    or projects whose status is unknown, are planned as today)."""
    pid = ctx.inputs.get("project_id")
    if not pid:
        return
    store = ctx.artifacts.store
    project = store.get(Project, pid)
    if project is None or project.contract is None:
        return
    from ..connection import not_connected_message, status_for_planning

    status = status_for_planning(store, ctx.settings, project)
    if status is not None and status.state == "not_connected":
        raise AdapterError(not_connected_message(status))


def _refuse_oversized_plan(ctx: RunContext, tasks: list[dict[str, Any]]) -> None:
    """A plan with more than plan.max_tasks tasks (default 15) is too big for ONE ticket. On a CHILD ticket the planner
    refuses it with PlanTooLargeError (the orchestrator records a size failure and the engine re-splits the child once).
    A root ticket keeps its current behaviour: the plan is accepted."""
    from ..contracts import Ticket
    from . import decompose as dec

    ticket = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
    if ticket is None or ticket.parent_id is None:
        return
    limit = int(dec._setting(ctx.settings, "plan", "max_tasks", dec.DEFAULT_MAX_TASKS))
    if len(tasks) > limit:
        raise PlanTooLargeError(f"the plan has {len(tasks)} tasks (max {limit}): too big for one ticket")


def _apply_templates(ctx: RunContext, tasks: list[dict[str, Any]], request: str, spec: str) -> tuple[list[dict[str, Any]], list[str]]:
    """workflow.templates (default off): enforce templates.apply_template on a plan that has
    implementation steps. Returns (tasks, corrections). On a template error, or when a correction would
    drop a task whose outputs another task reads, the plan is kept unchanged and the reason logged."""

    from .. import templates as tpl

    wf = getattr(ctx.settings, "workflow", None) if ctx.settings is not None else None
    if not getattr(wf, "templates", False) or not any(t["capability"] == tpl.IMPLEMENT for t in tasks):
        return tasks, []
    logger = logging.getLogger("usine.templates")
    files = [f for t in tasks for f in (t.get("params") or {}).get("files", []) if isinstance(f, str)]
    kind = tpl.classify(files, f"{request}\n{spec}")
    steps = [{**t, "files": list((t.get("params") or {}).get("files", []))} for t in tasks]
    try:
        res = tpl.apply_template(steps, kind)
    except tpl.TemplateError as e:
        logger.warning("template %s not applied: %s", kind, e)
        return tasks, [f"template {kind} not applied: {e}"]
    kept = {s["id"] for s in res.steps}
    referenced = set(re.findall(r"'from_task': '([^']+)'", repr([t.get("inputs") for t in tasks])))
    if referenced - kept:
        logger.warning("template %s not applied: it would drop tasks whose outputs are used", kind)
        return tasks, [f"template {kind} not applied: it would drop tasks whose outputs are used"]
    out = []
    for s in res.steps:
        params = dict(s.get("params") or {})
        if s.get("status") == "waiting_decision":
            params["needs_decision"] = s.get("status_reason", "")
        task = {
            "id": s["id"],
            "title": s["title"],
            "capability": s["role"],
            "depends_on": list(s["depends_on"]),
            "inputs": dict(s.get("inputs") or {}),
            "params": params,
        }
        if s.get("model"):
            task["component_hint"] = s["model"]
        out.append(task)
    for msg in res.corrections:
        logger.info("plan for task %s: %s", ctx.task.id, msg)
    return out, [f"template {kind}: {m}" for m in res.corrections]


def _families(settings: Any) -> dict[str, dict[str, Any]]:
    from ..connection import load_families

    return load_families(getattr(settings, "home", None))


def choose_line(ctx: RunContext, request: str, attachments: list[str], recipes: dict[str, Any]) -> Any:
    """15/12: the production line, chosen by rules before any model call (usine/lines.py)."""
    from .. import lines

    try:
        from .studio_media import list_workflows

        wfs = list_workflows() if "media.workflow" in ctx.catalogue else []
    except Exception:
        wfs = []
    rows = skills.journal(ctx.settings.home) if getattr(ctx.settings, "home", None) else []
    return lines.choose(
        request, _attachments_info(ctx, attachments), recipes, wfs, forced=str(ctx.inputs.get("line") or ""), journal=modeler.history(rows)
    )


POSE_SUFFIX = (
    "the whole body fully visible from head to feet with a clear margin all around, both hands and both feet visible, "
    "natural lively pose exactly as the request describes it (weight on one leg, hips and shoulders at an angle), "
    "not a stiff straight standing pose, plain white background, no shadow, no text"
)


_SKETCHES = re.compile(r"esquisses?|croquis|sketch(?:es)?|planche de (?:pose|croquis|recherche)", re.I)


def _with_sketches(raw: list[dict[str, Any]], request: str) -> list[dict[str, Any]]:
    """24/12 (the owner: the line must make everything the request names): a request that asks for sketches before the final
    picture gets a sketch sheet first (three poses of the same subject), and the picture the 3D is made from follows it.

    24/12 (the owner, FIG01 v3b): putting the sketch step first in the list did NOT order it: it had no dependency, so it ran
    AFTER the 3D model, and the 3D model received the raw text image, never the sketches. The sketches were not connected
    to anything except the visual comparison. They now feed the concept-art step explicitly, which feeds the 3D model:
    esquisses -> concept art final -> 3D. The sketch sheet is kept under its own name, not overwriting the retained concept.
    """
    if not _SKETCHES.search(request or ""):
        return raw
    first = next((t for t in raw if t.get("capability") == "media.image"), None)
    if first is None or any(t.get("key") == "sketches" for t in raw) or set(first.get("inputs") or {}) - {"request"}:
        return raw
    sketches = {
        "key": "sketches", "title": "Esquisses : vues de face, trois-quarts, profil et dos", "capability": "media.image",
        "depends_on": [], "inputs": {"request": "{request}"},
        "params": {"quality": "qualite", "count": 1, "format": "paysage", "sketch_sheet": True,
                   "save_as": "result/esquisses",
                   "suffix": "one character turnaround sketch sheet: four quick pencil sketches of the same subject seen from four different angles (front view, three-quarter view, side view, back view), whole body in each, same outfit and proportions, plain white background, no text"},
    }
    out = []
    for t in raw:
        if t is first:
            out.append(sketches)
            # The retained concept art is the next picture, and it must actually receive the sketches as an image input.
            t = {**t,
                 "title": "Concept art final retenu (d'après les esquisses)" if re.search(r"concept[_\s-]*art", request or "", re.I) else t.get("title"),
                 "depends_on": list(dict.fromkeys([*(t.get("depends_on") or []), "sketches"])),
                 "inputs": {**(t.get("inputs") or {}), "image": {"from": "sketches"}},
                 "params": {**(t.get("params") or {}), "from_sketches": True}}
            if re.search(r"concept[_\s-]*art", request or "", re.I):
                t["params"]["save_as"] = "result/concept_art"
        out.append(t)
    return out

_NAMED_MODEL = re.compile(r"(?<![\w/.-])([A-Za-z0-9][A-Za-z0-9_-]*\.(?:glb|gltf))\b", re.I)


def _name_model_file(tasks: list[dict[str, Any]], request: str) -> None:
    """25/12 (the heroine: « Livrer : esquisses.png, concept_art.png, figurine.glb... »): the 3D model is saved under the name the
    request gives it. Without that the judge found « figurine.glb absent » at every round while ComfyUI_00092.glb sat there."""
    found = _NAMED_MODEL.search(request or "")
    models = [t for t in tasks if t.get("capability") == "media.workflow" and isinstance(t.get("params"), dict)]
    if found and len(models) == 1 and not models[0]["params"].get("save_as"):
        models[0]["params"]["save_as"] = "result/" + found.group(1)


def _frame_full_body(tasks: list[dict[str, Any]], request: str) -> None:
    """24/12 (the owner: the figure must be whole, posed, not stiff like a broom): the picture a 3D model is made from is portrait
    for a full-body subject (a square frame leaves the feet on the edge) and is told to follow the pose of the request. The
    model cannot add a pose the picture does not have."""
    from .. import lines

    if not re.search(lines.FULL_BODY, request or "", flags=re.I):
        return
    for t in tasks:
        params = t.get("params")
        if t.get("capability") == "media.image" and isinstance(params, dict) and "full body" in str(params.get("suffix", "")):
            if params.get("format") in (None, "carre"):
                params["format"] = "portrait"
            params["suffix"] = "one single character, " + POSE_SUFFIX


def _plan_from_route(
    ctx: RunContext, route: Any, request: str, attachments: list[str], recipes: dict[str, Any], project: Any
) -> Result | None:
    """A sure line is planned without the model: the recipe or the line's own tasks, a title from the request."""
    if route.recipe:
        r = recipes.get(route.recipe)
        if not r:
            return None
        raw, acceptance = r["tasks"], r.get("acceptance", [])
    else:
        raw, acceptance = route.tasks, []
    missing = sorted({t["capability"] for t in raw} - set(ctx.catalogue))
    if missing:
        return None  # the line needs a component that is not installed: let the model compose something else
    tasks = instantiate(_with_sketches(raw, request), request, attachments, project)
    _frame_full_body(tasks, request)
    _name_model_file(tasks, request)
    _repair_misused_media_capabilities(tasks, {k: v for k, v in getattr(ctx, "catalogue", {}).items()})
    if _invalid_media_workflows(tasks):
        return None
    if (
        _fix_verify_commands(ctx, tasks)
        or _missing_required_params(ctx, tasks)
        or _unwired_dependencies(tasks)
        or _dummy_verify_commands(tasks)
    ):
        return None  # a sure line's task needs params it does not have and cannot be deduced here: let the model plan it
    tasks, corrections = _apply_templates(ctx, tasks, request, request)
    tasks = _ensure_capture_step(tasks, request, ctx.catalogue)
    first = re.split(r"(?<=[.!?])\s|\n", request.strip(), maxsplit=1)[0]
    title = first if len(first) <= 90 else first[:88].rsplit(" ", 1)[0] + "…"
    spec = f"{request.strip()}\n\nLigne de production : {route.summary()}."
    tasks = _with_review(ctx, tasks)
    outputs: dict[str, Any] = {
        "recipe": route.recipe, "line": route.line, "workflow": route.workflow,
        "tasks": len(tasks), "missing_capabilities": [],
    }
    if len(request) >= 500:
        try:
            info = product.prepare_for_plan(ctx, None, request, tasks, attachments)
        except Exception:
            import logging

            logging.getLogger("usine.product").warning("blueprint de ligne non enregistré", exc_info=True)
            info = None
        if info:
            outputs["blueprint_id"] = info["blueprint"]["blueprint_id"]
            outputs["asset_requirements"] = len(info["blueprint"].get("assets") or [])
            outputs["coverage_gaps"] = info["coverage"].get("gaps") or []
    return Result(
        outputs=outputs,
        ticket_update={k: v for k, v in {"title": title, "spec": spec, "acceptance": acceptance}.items() if v},
        new_tasks=tasks,
        log=f"line={route.line} ({route.why}); recipe={route.recipe or 'line tasks'}; {len(tasks)} task(s)"
        + (f"; workflow={route.workflow}" if route.workflow else "")
        + "".join(f"; {m}" for m in corrections),
    )


# 16/12 (mini-game marked « livré » with nothing built: its one step only described the data): a request to BUILD a program
# is planned with a step that writes it; the tests and the package are then added by code
_BUILD = re.compile(
    r"\b(developpe\w*|cree[rz]?|code[rz]?|programme[rz]?|fais|faire|fabrique\w*|construi\w+|realise\w*)\b"
    r"(?:(?!regle|carte|image|scenario|histoire|liste|idee|dessin).){0,30}?\b(jeu|jeux|appli|application|programme|logiciel|site web|site)\b"
)
_WRITES_CODE = ("software.generate", "software.change")
# 17/12 (owner): a production made by a ComfyUI workflow (3D model...) is reviewed too, by default
_MAKES_MODEL = ("media.workflow",)


def asks_for_program(request: str) -> bool:
    from ..lines import norm

    return bool(_BUILD.search(norm(request)))


# 24/12 (CHARACTER-TICKET) : ? visage expressif, grands yeux, joues, nez, bouche... ? enumeres dans UNE demande de figurine ont donne
# cinq tickets (un par trait du visage), chacun faisant une figurine entiere : cinq images et cinq 3D pour un seul objet, et la pose
# (dans la demande mere) perdue. Un objet physique unique (figurine, statuette, sculpture, maquette) est un seul resultat.
_OBJECT_NOUNS = r"(?:figurine|statuette|sculpture|maquette|miniature|garage kit)"
_ONE_OBJECT = re.compile(r"\b" + _OBJECT_NOUNS + r"\b")
_MANY_OBJECTS = re.compile(r"\b" + _OBJECT_NOUNS + r"s\b|\b\d+\s+(?:\w+\s+)?" + _OBJECT_NOUNS + r"|\b(?:plusieurs|serie|lot|collection de)\b")
_AN_OBJECT = re.compile(r"\b(?:une?|a|one)\s+(?:\w+\s+){0,2}" + _OBJECT_NOUNS + r"\b")


def asks_for_one_object(request: str) -> bool:
    """True when the request names ONE physical object to make (a figurine...): what it lists are its traits, not tickets.
    Not when it asks for several (plural, a number, ? plusieurs ?, ? une figurine de X et une figurine de Y ?)."""
    from ..lines import norm

    text = norm(request)
    return bool(_ONE_OBJECT.search(text)) and not _MANY_OBJECTS.search(text) and len(_AN_OBJECT.findall(text)) <= 1


def _with_review(ctx: RunContext, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A plan that writes a program ends with the judge and its experts (16/12, owner). Not for the direct requests of an
    application, which must stay quick. Switching the judge off on the Components page removes the step."""
    from ..contracts import Ticket

    ticket = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
    if "review.panel" not in ctx.catalogue or (ticket is not None and ticket.flow == "app_live"):
        return tasks
    if not any(t["capability"] in _WRITES_CODE + _MAKES_MODEL for t in tasks) or any(t["capability"] == "review.panel" for t in tasks):
        return tasks
    used = {d for t in tasks for d in t.get("depends_on", [])}
    last = [t["id"] for t in tasks if t["id"] not in used]
    corrections = {k: v.get("handles", []) for k, v in ctx.catalogue.items() if v.get("handles")}
    if "review.visual_compare" in ctx.catalogue and any(t["capability"] == "media.workflow" for t in tasks):
        visual_id = new_id("tsk")
        tasks = [*tasks, {"id": visual_id, "title": "Comparaison visuelle concept art ↔ production",
                          "capability": "review.visual_compare", "depends_on": last, "inputs": {}, "params": {"round": 1}}]
        last = [visual_id]
    return [*tasks, {"id": new_id("tsk"), "title": "Juge", "capability": "review.panel", "depends_on": last,
                     "inputs": {}, "params": {"correction_capabilities": corrections}}]


def _finish_program(tasks: list[dict[str, Any]], catalogue: dict[str, Any]) -> list[dict[str, Any]]:
    """A plan that writes a program also tests it and packages it, whether or not the model thought of it."""
    build = next((t for t in tasks if t["capability"] == "software.generate"), None)
    if build is None:
        return tasks
    project = build["params"].get("project", "app")
    last = build
    for cap, title, params in (
        ("software.test", "Lancer les tests", {"project": project, "max_rounds": 3}),
        ("deliver.package", "Rassembler le résultat", {"include": [project, "result"]}),
    ):
        found = next((t for t in tasks if t["capability"] == cap), None)
        if found is None and cap in catalogue:
            found = {"id": new_id("tsk"), "title": title, "capability": cap, "depends_on": [last["id"]], "inputs": {}, "params": params}
            tasks = [*tasks, found]
        last = found or last
    return tasks


def _line_falls_short(ctx: RunContext, request: str, route: Any, recipes: dict[str, Any]) -> bool:
    """A ready-made line must not drop a capability the request needs (rig an attached model, make a QR code): then plan it."""
    try:
        from .. import capability_engine

        tasks = (recipes.get(route.recipe) or {}).get("tasks", []) if route.recipe else route.tasks
        return capability_engine.line_is_insufficient(ctx, request, {str(t.get("capability")) for t in tasks})
    except Exception:
        import logging

        logging.getLogger("usine.capability_engine").warning("line check failed", exc_info=True)
        return False


EXTERNAL_DESCRIPTION_CHARS = 220


def _short_description(text: str, limit: int = EXTERNAL_DESCRIPTION_CHARS) -> str:
    """First sentence(s) of a description, cut at a sentence or word boundary within `limit`."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    stop = max(cut.rfind(". "), cut.rfind("; "))
    if stop >= limit // 3:
        return cut[: stop + 1]
    return cut[: cut.rfind(" ")].rstrip(",;:- ") + "..." if " " in cut else cut


def catalogue_for_prompt(catalogue: dict[str, Any], full: bool = False) -> dict[str, str]:
    """The catalogue as the planner reads it. Descriptions of tools that come from external MCP servers
    (`mcp.*`) are written for the tool's own users and take 85% of the prompt (41 of 48 thousand characters
    measured on 23/12): the planner only needs what the tool is for, and the exact parameters are checked
    after the plan (`_missing_required_params`). The factory's own capabilities are kept whole."""
    out = {}
    for k, v in catalogue.items():
        d = v.get("description", "") if isinstance(v, dict) else str(v)
        out[k] = d if full or not str(k).startswith("mcp.") else _short_description(d)
    return out


def _catalogue_shown(ctx: RunContext, catalogue: dict[str, Any], request: str) -> tuple[dict[str, str], list[str]]:
    """The catalogue as the prompt shows it: the factory's own capabilities whole, the MCP ones that fit the request
    (tool search) or were unlocked for this ticket, and an index of exact names for the rest."""
    full = bool(ctx.params.get("full_catalogue"))
    if full:
        return catalogue_for_prompt(catalogue, full=True), []
    try:
        from .. import capability_search

        ticket_id = str(ctx.inputs.get("ticket_id") or getattr(ctx.task, "ticket_id", "") or "")
        keep, other = capability_search.narrow_catalogue(catalogue, request, capability_search.unlocked(ctx.artifacts.store, ticket_id))
    except Exception:  # noqa: BLE001 - narrowing is an optimisation, never a reason to fail a plan
        return catalogue_for_prompt(catalogue), []
    hidden = {k for k in catalogue if k.startswith("mcp.") and k not in keep}  # includes the tools that look paid: never offered
    return catalogue_for_prompt({k: v for k, v in catalogue.items() if k not in hidden}), other


MAX_PLAN_ATTEMPTS = 3  # the third one is only taken when the second came closer (see `_problem_count`)


def _plan_check_on(ctx: RunContext) -> bool:
    """OFF until measured without a wrong refusal: switched on by the meta `planning.plan_check` (or params.plan_check)."""
    if "plan_check" in ctx.params:
        return bool(ctx.params["plan_check"])
    try:
        return bool(ctx.artifacts.store.meta_get("planning.plan_check", False))
    except Exception:  # noqa: BLE001
        return False


def _problem_count(feedback: str) -> int:
    """How many separate things a refusal names (they are joined with ';' or listed one per line)."""
    text = str(feedback or "")
    return max(1, text.count(";") + 1, len(re.findall(r"(?:^|\n)\s*- ", text)))


def plan(ctx: RunContext) -> Result:
    request = ctx.inputs.get("request") or ""
    attachments = list(ctx.inputs.get("attachments") or [])
    _connection_guard(ctx)
    preflight_models(ctx, ["decomposer", "planner"])  # BANC-MODEL-001: fail once, before any 404 cascade
    structure.prepare(ctx, request)  # 17/12: the request is attached to the structure of its project, which the model then reads
    wide = _decompose_task(ctx, request, attachments)
    if wide is not None:
        return wide
    recipes = load_recipes(ctx.settings)
    project = ctx.artifacts.store.get(Project, ctx.inputs["project_id"]) if ctx.inputs.get("project_id") else None
    if project is not None and project.contract is not None:
        recipes = recipes_for(recipes, project.contract.kind, _families(ctx.settings))
    # 15/12 (« un mini jeu type ... » failed at once): a recipe that reads an attached file is not offered without one
    recipes = {k: r for k, r in recipes.items() if files_needed(r["tasks"]) <= len(attachments)}
    # Review capabilities are part of the operational catalogue: they are not
    # production steps, but the planner must see them to repair a mistaken
    # media.workflow inspection and to compose the quality loop.
    catalogue = {k: v for k, v in ctx.catalogue.items() if not k.startswith("plan.")}
    new_version = bool(ctx.inputs.get("followup"))
    # A follow-up without an attached platform Project is still a valid media
    # continuation: its delivered artifacts are the source of truth. Never let
    # the model invent a project-import step in that situation; it can only fail
    # with "no project attached" and trigger a needless V2 decision loop.
    if new_version and not _project_importable(project):
        catalogue.pop("project.import", None)
    if new_version and PROGRAM_NOTE in request:
        # a delivered program is changed, never written again from nothing
        recipes = {}
        catalogue.pop("software.generate", None)
    route = choose_line(ctx, request, attachments, recipes)
    if route.sure and not new_version and not ctx.params.get("replan") and not _line_falls_short(ctx, request, route, recipes):
        direct = _plan_from_route(ctx, route, request, attachments, recipes, project)
        if direct is not None:
            return direct
    recipe_list = [{"id": r["id"], "title": r["title"], "when": r["when"]} for r in recipes.values()]
    shown_catalogue, other_mcp = _catalogue_shown(ctx, catalogue, request)
    prompt = (
        f"REQUEST:\n{request}\n\n"
        + (f"PROJECT: {project.name} — {project.description}\n\n" if project else "")
        + f"ATTACHED FILES (in order):\n{json.dumps(_attachments_info(ctx, attachments), ensure_ascii=False)}\n\n"
        f"RECIPES (known result types):\n{json.dumps(recipe_list, ensure_ascii=False, indent=1)}\n\n"
        f"CAPABILITY CATALOGUE (only these can be used):\n{json.dumps(shown_catalogue, ensure_ascii=False, indent=1)}\n\n"
        + (("OTHER MCP CAPABILITIES (not described to save space; usable by their exact name `mcp.<server>.<tool>`):\n" + "\n".join(other_mcp) + "\n\n") if other_mcp else "")
        + ("FOLLOW-UP RULE: this is a continuation with no importable Project attached. Reuse the delivered artifacts listed in ATTACHED FILES; do not import a V1 project, ask whether to create a new scenario, or require a project attachment.\n\n" if new_version and not _project_importable(project) else "")
        + "Instructions:\n"
        "1. Write a short title and a precise specification of the expected RESULT (what the user gets, how they use it).\n"
        "2. List measurable acceptance criteria and the unknowns.\n"
        "3. If a recipe matches the expected result, set recipe to its id and leave tasks empty.\n"
        '   Otherwise set recipe to "" and list tasks: key, title, capability (from the catalogue), depends_on (keys).\n'
        '   depends_on ONLY orders execution (it runs the task after); it NEVER transmits data. To actually give an '
        'earlier task\'s result to a later one, that later task\'s inputs (or params) must itself contain '
        '{"from": "<key>"} for the value that needs it. A task that depends_on a producer but never references it this '
        'way receives nothing and the plan is rejected. "{attachment:N}" is for attached file N.\n'
        "4. Only if the work truly cannot start without a human choice, set question and 2-4 question_options.\n"
        "5. Pick each capability for what it really produces: software.* capabilities write CODE, never an image, a video or a "
        "sound. A media result (image, video, 3D model) is made in ComfyUI: media.image, media.video or media.workflow; if none fits, say it in the unknowns. "
        'To SHOW an EXISTING 3D model (a .glb already made by an earlier media.workflow task) from several angles, use '
        'render.multiview with inputs.glb = {"from": "<key of that task>"} -- never media.image, which only invents pixels '
        "from words and cannot see the model; a render task with no real GLB reference is rejected.\n"
        "5b. One image FILE = one picture = one subject and one view. Never ask for a turnaround, a character sheet or several "
        "views/copies in a single image: when several views are needed, plan separate media.image tasks (one view per file, "
        "each with its own asset and target path). For a media.image that feeds a later media.workflow (concept art for a 3D "
        "model), ALWAYS give an image-only params.prompt: a clean finished 2D concept of ONE single subject, full body, one "
        "single front view, plain neutral background, no wireframe, no polygon or mesh edges, no construction lines, no grid, "
        "no text. Never copy the final 3D deliverable's wording (GLB, triangle budget, multi-angle renders) into that prompt.\n"
        "5c. When a media.workflow makes a 3D model from an attached image or an upstream image, do NOT send the raw photo/scene to image-to-3D. First add a media.image task with params.study_reference=true: the vision model understands the subject and the image model draws ONE clean full-body front-view reference from that study. Give the study task the attached image (or the upstream task image), then feed its output into the workflow. Do this even when the request only says 'modele 3D'.\n"
        "5d. When the request explicitly asks for sketches/croquis before a final concept art and then a 3D model, make a REAL ordered chain: the sketch media.image has params.sketch_sheet=true and params.save_as='result/esquisses'; the concept-art media.image depends on it and receives its output via inputs.image={'from': '<sketch key>'} with params.from_sketches=true and params.save_as='result/concept_art'; the media.workflow then receives the concept-art output. Never leave sketches as a parallel branch: they must feed the retained concept art that feeds the 3D model. Use params.save_as for every file the request names.\n"
        "6. content.structured only ever sees the JSON you put in its inputs, as text; it CANNOT look at a picture, a 3D "
        "model or any file's pixels. It needs params.schema (a JSON schema of the expected content) and params.instructions. "
        "Never use it to compare or judge images, renders or 3D models -- review.visual_compare is added automatically "
        "after a media.workflow task for that; do not create a second, duplicate comparison step.\n"
        "7. software.verify needs params.command: a list like [\"{python}\", \"{project}/main.py\", ...]; the available "
        'placeholders are {python} {project} {out} and any input whose name ends in "file" (e.g. {sample_file}). Every '
        "*_file param you give it (glb_file, concept_file...) MUST appear as a {placeholder} inside that same command, or "
        "the check inspects nothing and the plan is rejected.\n"
    )
    prompt += (
        "\nPRODUCT-FIRST DESIGN (mandatory): fill `blueprint` BEFORE deriving `tasks`. A task list is not a product design.\n"
        "- `blueprint.intent` and `description` say what the user receives; `functional_scope`, `composition`, `user_scenarios`, "
        "`success_criteria`, `constraints` (technical/artistic) and `art_direction` bound the product.\n"
        "- `blueprint.entities` lists the logical product entities (character, object, location, scene, screen, software "
        "component, sound, data, ...). One logical character stays ONE entity even with several sprites, expressions and animations. "
        "Give each a stable snake_case entity_id, category, name, description, role, properties and relations.\n"
        "- `blueprint.assets` lists the resources required, each linked to one entity_id: asset_id, entity_id, name, type, "
        "description, required, format, dimensions, orientation, transparency, style, references, target_path, usage, tags, "
        "multiple_in_file and expected_elements. Describe identifiable assets, not generic pictures. If a sheet contains several "
        "elements, say so with multiple_in_file=true and list them in expected_elements; do not turn one character into several entities.\n"
        "- `blueprint.criteria` is the verifiable contract. Give every required criterion a stable criterion_id (crit_...), a precise "
        "text, kind (functional, quality, constraint), required=true and HOW to verify it. For a interactive request, this means "
        "concrete criteria for scenes and transitions, movement, interactions, examinable objects, inventory, dialogue, puzzles, "
        "progression and the resolution condition — not just 'the game works'. For other domains, name the observable behaviours, "
        "content or outputs, not adjectives. `success_criteria` may remain a short human summary.\n"
        "- `subgoals` is the hierarchical plan between the goal and executable tasks. Give each a stable subgoal_id, a concrete "
        "objective, why it exists, the blueprint criterion_ids it advances, and any subgoal dependencies. A subgoal is composite: "
        "it groups enough related work to merit its own outcome. Combine things that one coherent task can deliver; split when there "
        "are independent deliverables, unresolved decisions or distinct risks. Do not invent a subgoal per task and do not create "
        "a subgoal for show. Every subgoal needs executable tasks; every required criterion must be covered by at least one task.\n"
        "- Each task is terminal: `subgoal_id` links it to the hierarchy; `justification` says why this task exists now; "
        "`criterion_ids` are the blueprint criteria it contributes to; `success_criteria` states the observable pass condition; "
        "`expected_outputs` names artifacts/changes; `evidence` names the check or proof. Use only real catalogue capabilities. "
        "Avoid vague tasks such as 'improve the game', 'create assets' or 'verify quality'. Prefer the smallest useful number of "
        "coherent tasks; parallel branches only when they are actually independent. A plan that omits these fields for a blueprint "
        "is rejected before execution.\n"
        "- Derive every producer task from these asset requirements: put the produced asset_ids in params.asset_ids for a "
        "media.* producer. Put the integrated asset_ids in params.uses_assets for software.generate/software.change. "
        "Every required asset must be covered by a producer task or already be an attached input; never quietly drop one. "
        "A generated media step is only complete after inspection and integration. Add a product.audit task when that capability "
        "exists and the product has assets. Keep task inputs concrete: reference producer outputs with {\"from\": \"<key>\"}.\n"
    )
    prompt += (
        "\nARBITRATION CRITICALITY (PLAN-003 / ORCH-001 — mandatory for every task): add to each task `criticality` "
        "= `obligatoire` (required before delivery), `importante` (valuable but can be deferred) or `facultative` (optional), "
        "plus `deferable` true/false and a short `criticality_why`. Do not merely copy the numeric priority. A task that "
        "unblocks several downstream tasks must be recognisable from the dependency graph; set resource-heavy needs under "
        "the task's requirements (VRAM, exclusive, network, CPU) so the scheduler can account for them.\n"
    )

    if not attachments:
        prompt += (
            "\nIMPORTANT: this request has NO attached files. Do not write any {attachment:N} reference. "
            "For a V2/follow-up, reuse artifacts from existing project tasks through {\"from\": \"<key>\"} "
            "or create a new production step; never invent an attachment.\n"
        )
    try:
        previous_blueprint = product.load_json(
            ctx.artifacts.store, ctx.artifacts, ctx.task.ticket_id, product.BLUEPRINT_NAME
        )
    except Exception:
        previous_blueprint = None
    if previous_blueprint:
        prompt += (
            "\nEXISTING PRODUCT BLUEPRINT for this ticket — keep its stable entity/asset ids, update it for this "
            "request and use its asset ids in the derived tasks:\n"
            + product.blueprint_brief(previous_blueprint, 4500)
            + "\n"
        )
    try:
        from .. import meta as meta_ledger

        ledger_text = planning.ledger_brief(meta_ledger.summary(ctx.artifacts.store, ctx.task.ticket_id))
    except Exception:
        ledger_text = ""
    if ledger_text:
        prompt += "\n" + ledger_text + "\n"
    run_params = ctx.params or {}
    task_params = getattr(ctx.task, "params", None) or {}
    forced_agent_id = str(run_params.get("agent_id") or task_params.get("agent_id") or "")
    forced_profession_id = str(run_params.get("profession_id") or task_params.get("profession_id") or "")
    agent_id = forced_agent_id
    agent_home = getattr(ctx.settings, "home", None)
    if agent_home:
        try:  # a agents: une fiche par métier réellement présent dans le registre (jamais bloquant)
            agent_roster.ensure_roster(agent_home, getattr(ctx, "registry", None))
        except Exception:
            import logging

            logging.getLogger("usine.agent_roster").warning("roster sync failed; plan continues", exc_info=True)
    if not agent_id and forced_profession_id and agent_home:
        try:
            agent_id = agent_profiles.resolve_agent(agent_home, profession_id=forced_profession_id)
        except ValueError:
            agent_id = ""
    recommendation = []
    recommended_agent_id = ""
    if not agent_id and not forced_profession_id and agent_home:
        try:
            recommendation = agent_profiles.recommend_agent(
                agent_home, request, limit=3, store=getattr(ctx.artifacts, "store", None),
            )
            existing_profiles = agent_profiles.list_profiles(agent_home)
            # Ne pousse une fiche recommandée que lorsqu'elle est la seule fiche
            # disponible. Avec plusieurs rôles, le staffing attribue chaque
            # capacité au rôle qui la porte (staffing.assign_agents).
            if len(existing_profiles) <= 1 and recommendation and int(recommendation[0].get("score") or 0) >= 2:
                agent_id = str(recommendation[0].get("agent_id") or "")
                recommended_agent_id = agent_id
                prompt += ("\nAgent recommandé par les règles de métier : " + agent_id
                           + " (" + str(recommendation[0].get("why") or "") + ").\n")
        except Exception:
            recommendation = []
    if agent_home:
        try:
            profession_rows = staffing.profession_catalogue(agent_home)
        except Exception:
            profession_rows = []
        prompt += (
            "\nSTAFFING DECISION (PLAN-002 — mandatory when agent profiles exist or the request needs several jobs). "
            "A request is a set of production capabilities, not a title match. Decide who must exercise which capacity.\n"
            f"AVAILABLE PROFESSIONS AND AGENTS (declared profiles; no mastery is implied): {json.dumps(profession_rows, ensure_ascii=False)}\n"
            "Return `staffing` with: `primary_profession` {profession_id, title, agent_id, why, capabilities}; "
            "`required_capabilities` (capability names from CAPABILITY CATALOGUE); "
            "`complementary_professions` [{profession_id, title, agent_id, capabilities, why}]; "
            "`missing_capabilities` (needed but absent from the catalogue); `ambiguities`; `rationale`.\n"
            "A game may need a game designer (primary), a developer, an artist and a tester: list every useful role, with the "
            "capabilities it covers. Use only agent_id values from the list when assigning a role. If several agents share the same "
            "profession and none is explicitly designated, leave that role's agent_id empty and name the candidates in `ambiguities`; "
            "never silently pick one. If no profile covers a role, keep the role with agent_id empty. Capabilities absent from the "
            "catalogue go to `missing_capabilities`; they must not be hidden or turned into invented tasks. When the plan uses "
            "several professions, assign each capability to its own role instead of putting every task on one single profile.\n"
        )
    if agent_id and agent_home:
        training = bool(run_params.get("agent_training") or task_params.get("agent_training"))
        agent_text = agent_profiles.planner_block(agent_home, agent_id, include_experimental=training)
        if agent_text:
            prompt += "\n" + agent_text + "\n"
        lessons = agent_profiles.planner_lessons(agent_home, agent_id)
        if lessons:
            prompt += "\nLESSONS FROM OBSERVED FAILURES (cautions from past missions; not proof of a method):\n" + lessons + "\n"
    learnt = skills.experience(ctx.settings.home, catalogue) if getattr(ctx.settings, "home", None) else ""
    if learnt:
        prompt += f"\nWHAT FAILED BEFORE (plan so that it does not happen again):\n{learnt}\n"
    try:  # 21/12: orchestration methods consolidated from measured missions (off unless the experience hook is switched on)
        from .. import experience

        store_ = ctx.artifacts.store
        mode = str(ctx.params.get("experience_mode") or ("confirmed" if experience.enabled(store_) else "off"))
        methods_text, offered = experience.planner_block(store_, mode)
        if methods_text:
            prompt += "\n" + methods_text + "\n"
            experience.record_offer(store_, ctx.task.ticket_id, mode, offered)
    except Exception:
        pass
    try:  # methods the factory found by questioning its own results (method_lab): proved ones to prefer, refuted ones to avoid
        from .. import method_lab

        known = method_lab.brief(ctx.settings.home, request) if getattr(ctx.settings, "home", None) else ""
    except Exception:
        known = ""
    if known:
        prompt += f"\nMETHODS LEARNT FROM EARLIER PRODUCTIONS (use a proved one when it fits; they were tried on real results):\n{known}\n"
    resolution = None
    try:  # Capability Engine: what the request needs, the real state of each capability, acquisition of what is missing and acquirable
        from .. import capability_engine

        resolution = capability_engine.analyse(ctx, request, catalogue)
        if resolution is not None and resolution.needs:
            prompt += "\n" + resolution.prompt_block() + "\n"
    except Exception:
        import logging

        logging.getLogger("usine.capability_engine").warning("capability analysis failed", exc_info=True)
    skill_bank: list[dict[str, Any]] = []
    if getattr(ctx.settings, "home", None):
        try:
            from .. import skill_docs

            skill_bank = skill_docs.rank(ctx.settings.home, request, agent_id=agent_id)
        except Exception:
            skill_bank = []
    if skill_bank:
        prompt += (
            "\nREUSABLE SKILLS (summary only — the full SKILL.md instructions are loaded on demand for the chosen ones):\n"
            + "\n".join(f"- {s['name']}: {s['description']}" + (f" [{s['why']}]" if s.get("why") else "") for s in skill_bank)
            + "\nIf one or more skills clearly fit, list their exact names in `skills`. Otherwise leave `skills` empty. Never invent a skill name.\n"
        )
    pattern = patterns.DEFAULT
    try:  # ORCH-006: the chosen orchestration pattern is persisted and visible to the LLM
        store_ = ctx.artifacts.store
        prior = store_.meta_get(f"pattern.ticket.{ctx.task.ticket_id}", {}) or {}
        prior_pattern = str(prior.get("pattern") or "")
        explicit_pattern = str(ctx.params.get("pattern") or "")
        selection_scores: dict[str, Any] = {}
        selection_team: list[dict[str, Any]] = []
        if explicit_pattern in patterns.PATTERNS:
            pattern, why = explicit_pattern, "choix explicite"
        elif ctx.params.get("replan") and str(ctx.params.get("alternate_pattern") or "") in patterns.PATTERNS:
            pattern = str(ctx.params["alternate_pattern"])
            why = "changement de stratégie après échec (comparaison de deux essais)"
        elif prior_pattern in patterns.PATTERNS:
            pattern, why = prior_pattern, str(prior.get("why") or "pattern déjà choisi pour ce ticket")
        else:
            pattern, why = patterns.choose(request), "règles déterministes sur la demande"
            selection_home = getattr(ctx.settings, "home", None)
            mode = team_selection.selection_mode(selection_home)
            applied_pattern = pattern
            registry_ = getattr(ctx, "registry", None)
            ticket_id_ = ctx.task.ticket_id

            def _choose():
                started = time.perf_counter()
                selection = team_selection.choose_team(
                    request, registry=registry_, home=selection_home, store=store_,
                )
                return selection, round((time.perf_counter() - started) * 1000, 1)

            def _observe() -> None:
                try:  # jamais bloquant : une erreur est journalisée et le choix actuel est conservé
                    selection, elapsed_ms = _choose()
                    from ..events import EventBus as _ObservedBus

                    _ObservedBus(store_).emit(
                        "team.selection.observed",
                        f"équipe recommandée (observation) : {selection['pattern']} ; appliquée : {applied_pattern}",
                        ticket_id=ticket_id_,
                        data={
                            "mode": "observe",
                            "applied_pattern": applied_pattern,
                            "recommended_pattern": selection["pattern"],
                            "same": selection["pattern"] == applied_pattern,
                            "difficulty": selection.get("difficulty"),
                            "scores": selection.get("scores") or {},
                            "team": selection.get("team") or [],
                            "gaps": selection.get("gaps") or [],
                            "why": str(selection.get("why") or ""),
                            "fallback": bool(selection.get("fallback")),
                            "compute_ms": elapsed_ms,
                        },
                    )
                except Exception:
                    _TEAM_SELECTION_LOG.warning(
                        "sélection d'équipe indisponible ; le choix actuel est conservé", exc_info=True)

            if mode == "active":
                try:
                    selection, _elapsed = _choose()
                    pattern = selection["pattern"]
                    why = str(selection.get("why") or why)
                    selection_scores = selection.get("scores") or {}
                    selection_team = selection.get("team") or []
                except Exception:
                    logging.getLogger("usine.team_selection").warning(
                        "sélection d'équipe indisponible ; le choix actuel est conservé", exc_info=True)
            elif mode == "observe":
                if team_selection.BACKGROUND_OBSERVATION:
                    import threading

                    threading.Thread(target=_observe, name="team-observe", daemon=True).start()
                else:
                    _observe()
        if pattern != prior_pattern:
            patterns.record(
                store_, ctx.task.ticket_id, pattern, why,
                scores=selection_scores, team=selection_team,
            )
        shape = patterns.graph_summary(pattern)
        prompt += (
            f"\nORCHESTRATION PATTERN: {pattern} — {patterns.PATTERNS[pattern]['summary']}\n"
            f"Shape the task graph and its verification/review steps to follow this pattern: "
            f"{shape['nodes']} nodes, {shape['edges']} edges, falsifiers: {shape['falsifiers']}.\n"
        )
    except Exception:
        pass
    if getattr(ctx.settings, "home", None):
        try:
            from .. import memory

            reuse = memory.reuse_summary(ctx.settings.home, request)
            if reuse.get("matched_runs"):
                memory.record_reuse(ctx.artifacts.store, ctx.settings.home, ctx.task.ticket_id, reuse)
        except Exception:
            reuse = {}
        if reuse.get("matched_runs"):
            prompt += (
                "\nSIMILAR PAST RUNS (cumulative memory — reuse their pattern and proven skills instead of starting from scratch):\n"
                + "\n".join(
                    f"- score {m['score']}: {m['title']} | pattern {m.get('pattern')} | skills {', '.join(m.get('capabilities', []))} | artifacts {', '.join(m.get('artifacts', [])[:5])}"
                    for m in reuse["matches"]
                )
                + "\n"
            )
    if route.line != "unknown":
        prompt += (
            f"\nPRODUCTION LINE suggested by the factory's rules: {route.line} ({route.why}). Follow it unless the request clearly "
            "asks for something else.\n"
        )
    if ctx.params.get("replan"):
        try:  # 23/12: the diagnosis of the failure (attempts.begin_retry) says what kind of failure it was and what fits
            _row = ctx.artifacts.store.meta_get("attempt.compare:" + str(ctx.task.ticket_id)) or {}
            _diag = ((_row.get("retry") or {}).get("diagnosis") or {}) if isinstance(_row, dict) else {}
        except Exception:  # noqa: BLE001
            _diag = {}
        if _diag and _diag.get("cause") != "unknown":
            prompt += f"\nDIAGNOSIS OF THE FAILURE: probable cause = {_diag['cause']}; {_diag.get('advice', '')}.\n"
        prompt += (
            "\nA FIRST PLAN FOR THIS REQUEST FAILED. What failed:\n" + str(ctx.params["replan"]) + "\n"
            "Make a DIFFERENT plan that avoids these failures (other capabilities, a recipe, fewer steps). "
            "A replan MUST still include the full top-level `subgoals` array, not only subgoal_id on tasks. "
            "Each task subgoal_id must cite one of those subgoals and re-include its justification, criterion_ids, "
            "success_criteria, expected_outputs and evidence.\n"
        )
    if "media.workflow" in catalogue:  # 14/12: the owner's own ComfyUI workflows are offered by name
        try:
            from .studio_media import workflows_for_planner

            wf = workflows_for_planner()
        except Exception:
            wf = ""
        if wf:
            prompt += (
                "\n" + wf + "\nPrefer one of these workflows when it does what is asked (3D model...). A workflow whose name says "
                "minimax (an online paid service) is used ONLY when the request names it.\n"
            )
    decisions = ctx.params.get("decisions")
    if decisions:
        prompt += "\nHuman answers already given:\n" + "\n".join(
            f"- {d['question']} -> {d.get('label') or d.get('text')}" for d in decisions
        )

    prompt += (
        "\nAUTONOMY: never stop for a choice you can make yourself; pick the most robust option and summarise it in `spec`. "
        "If a question is truly unavoidable, return `question`, `question_options`, your preferred 0-based index in `recommended` "
        "and a short `recommendation_why`: the factory will adopt that recommendation automatically and continue without waiting.\n"
    )
    _store = ctx.artifacts.store
    if not ctx.params.get("no_plan_ledger"):  # 23/12: the plans refused in the last days are told to the FIRST attempt
        prompt += plan_ledger.known_block(_store)
    feedback = ""
    auto_decisions: list[dict[str, Any]] = []
    # 24/12: a similar request that was planned and went well gets the same plan (learned, scored by what the tickets became)
    reused = None if (new_version or ctx.params.get("replan") or ctx.params.get("no_plan_memory")) else plan_memory.find(_store, request, len(attachments))
    raw_ans: dict[str, Any] = {}
    problems: list[int] = []  # how many things were wrong in each refused attempt
    check_doubts: list[str] = []
    for _attempt in range(MAX_PLAN_ATTEMPTS):
        if feedback:  # the previous attempt was refused: keep the reason, the next plans must not repeat it
            plan_ledger.record_rejection(_store, feedback, ctx.task.ticket_id)
            problems.append(_problem_count(feedback))
            if _attempt >= 2 and problems[-1] >= problems[-2]:
                break  # a third try is only worth it when the second one was closer to a valid plan than the first
        selected_skills: list[str] = []
        hierarchy: dict[str, Any] | None = None
        hierarchy_warnings: list[str] = []
        if reused and _attempt == 0:
            ans = plan_memory.adapt(reused["ans"], request)
        else:
            if reused and _attempt == 1:
                plan_memory.rejected(_store, reused["id"])  # the factory refused the reused plan: the model plans again
                reused = None
            try:
                ans = ask_json(ctx, "planner", prompt + feedback, PLAN_SCHEMA, system=SYSTEM)
            except AdapterError:
                plan_ledger.record_result(_store, None, "mod?le")  # the model could not answer in the form asked: not the plan's fault
                raise
        raw_ans = copy.deepcopy(ans)
        if ans.get("question") and len(ans.get("question_options") or []) >= 2 and not decisions:
            # Autonomy: a preference the planner can settle itself must not park the ticket.
            options = [str(x) for x in ans["question_options"][:4]]
            rec = ans.get("recommended")
            if not isinstance(rec, int) or not 0 <= rec < len(options):
                rec = 0  # the planner presents its preferred option first
            choice = options[rec]
            auto = {"question": str(ans["question"]), "options": options, "choice": rec, "label": choice, "why": str(ans.get("recommendation_why") or "recommandation du planner (mode autonome)")}
            auto_decisions.append(auto)
            try:
                from ..events import EventBus

                EventBus(ctx.artifacts.store).emit("decision.auto_answered", f"autonomie : {auto['question'][:160]} -> {choice}", ticket_id=ctx.task.ticket_id, task_id=getattr(ctx.task, "id", None), data=auto)
            except Exception:
                pass
            decisions = [*(decisions or []), {"question": auto["question"], "choice": rec, "label": choice, "text": choice}]
            prompt += "\nDecisions already taken by you under autonomy (apply them as constraints; do not ask again):\n" + f"- {auto['question']} -> {choice}\n"
            feedback = ""
            continue
        raw_skills = ans.get("skills") or []
        if isinstance(raw_skills, str):
            raw_skills = [raw_skills]
        if raw_skills:
            known_skills = {s["name"] for s in skill_bank}
            unknown = [str(x) for x in raw_skills if str(x) not in known_skills]
            if unknown:
                feedback = f"\n\nYour plan was rejected: unknown skill(s) {unknown}. Use one of {sorted(known_skills)} or leave skills empty."
                continue
            try:
                from .. import skill_docs

                skill_docs.select(ctx.settings.home, [str(x) for x in raw_skills], set(catalogue))
            except (KeyError, ValueError) as e:
                feedback = f"\n\nYour plan was rejected: a chosen skill cannot be used with this catalogue ({e}). Pick another or leave skills empty."
                continue
            selected_skills = [str(x) for x in raw_skills]
        if ans["recipe"]:
            if ans["recipe"] not in recipes:
                feedback = f"\n\nYour plan was rejected: recipe {ans['recipe']!r} does not exist. Use one of {list(recipes)} or none."
                continue
            r = recipes[ans["recipe"]]
            if ans.get("blueprint"):
                try:
                    normalized_bp = product.normalise_blueprint(
                        ans["blueprint"], request, ctx.task.ticket_id, ans.get("title") or "", ans.get("tasks") or r.get("tasks") or []
                    )
                except Exception as exc:
                    feedback = f"\n\nYour plan was rejected: invalid blueprint ({exc}). Fix it and resubmit."
                    continue
                ans["blueprint"] = normalized_bp
                planning.apply_recipe_contract(ans, {**r, "id": ans["recipe"]}, normalized_bp)
                hierarchy, hierarchy_errors, hierarchy_warnings = planning.quality_gate(ans, normalized_bp, catalogue, request)
                if hierarchy_errors:
                    feedback = (
                        "\n\nYour plan was rejected by the decomposition quality gate. "
                        "Repair the hierarchy, criteria coverage and task contract before resubmitting:\n- "
                        + "\n- ".join(hierarchy_errors[:16])
                    )
                    hierarchy = None
                    continue
                tasks = instantiate(ans["tasks"], request, attachments, project)
            else:
                tasks = instantiate(r["tasks"], request, attachments, project)
            acceptance = ans["acceptance"] or r.get("acceptance", [])
        else:
            _drop_planning_tasks(ans["tasks"], catalogue)
            _repair_missing_attachments(ans["tasks"], len(attachments))
            unknown = sorted({t["capability"] for t in ans["tasks"]} - set(catalogue))
            if not ans["tasks"] or unknown:
                feedback = (
                    f"\n\nYour plan was rejected: {'no task' if not ans['tasks'] else f'unknown capabilities {unknown}'}. "
                    f"Use only: {sorted(catalogue)}."
                )
                continue
            if files_needed(ans["tasks"]) > len(attachments):
                feedback = f"\n\nYour plan was rejected: it reads an attached file but the request has {len(attachments)}. Plan without {{attachment:N}}."
                continue
            invented = sorted(set(re.findall(r"\{attachment:(?!\d+\})[^}]*\}", json.dumps(ans["tasks"]))))
            if invented:  # 18/12: « {attachment:SOURCE_IMAGE_REUSED} » was passed on as if it were a file, and the step was planned without its picture
                feedback = (
                    f"\n\nYour plan was rejected: {invented} is not a file. The only files are the ATTACHED FILES above, "
                    "as {attachment:N}. If the picture you need is not attached, make it with a media.image step and pass it with {\"from\": \"<key>\"}."
                )
                continue
            if ans.get("blueprint"):
                try:
                    normalized_bp = product.normalise_blueprint(
                        ans["blueprint"], request, ctx.task.ticket_id, ans.get("title") or "", ans.get("tasks") or []
                    )
                except Exception as exc:
                    feedback = f"\n\nYour plan was rejected: invalid blueprint ({exc}). Fix it and resubmit."
                    continue
                ans["blueprint"] = normalized_bp
                hierarchy, hierarchy_errors, hierarchy_warnings = planning.quality_gate(
                    ans, normalized_bp, catalogue, request
                )
                if hierarchy_errors:
                    feedback = (
                        "\n\nYour plan was rejected by the decomposition quality gate. "
                        "Repair the hierarchy, criteria coverage and task contract before resubmitting:\n- "
                        + "\n- ".join(hierarchy_errors[:16])
                    )
                    hierarchy = None
                    continue
            try:
                tasks = instantiate(ans["tasks"], request, attachments, project)
            except KeyError as e:  # an input points at a task key that does not exist: the model fixes it, the factory does not crash
                feedback = (
                    f"\n\nYour plan was rejected: an input uses {{\"from\": {e.args[0]!r}}} but no task has that key. "
                    "Use the key of an earlier task in this plan, or {attachment:N} for an attached file."
                )
                continue
            acceptance = ans["acceptance"]
        bogus = _unknown_task_references(tasks)
        if bogus:
            feedback = ("\n\nYour plan was rejected: " + "; ".join(
                f"task {title!r} reads unknown task id(s) {ids}" for title, ids in bogus
            ) + ". Use a task key from this plan, as {\"from\": \"<key>\"}, not a literal from_task id. "
                "A from_task value must be the id of a task created by this same plan.")
            continue
        if (
            route.line in ("unknown", "code")
            and (project is None or project.contract is None)
            and "software.generate" in catalogue
            and asks_for_program(request)
        ):
            if not any(t["capability"] in _WRITES_CODE for t in tasks):
                feedback = (
                    "\n\nYour plan was rejected: the request asks for a PROGRAM and no step writes it (describing data or rules "
                    "is not delivering). Use a recipe that builds it (web-app for a game or page used in a browser) or a "
                    "software.generate step."
                )
                continue
            tasks = _finish_program(tasks, catalogue)
        verify_feedback = _fix_verify_commands(ctx, tasks)
        if verify_feedback:
            feedback = verify_feedback
            continue
        # 21/12 (production Observatoire des Brumes): these deterministic repairs used to run AFTER the missing-param
        # rejection, so a plan whose render.multiview only lacked the `glb` wiring that _repair_multiview_source
        # supplies for free was rejected instead -- and every rejection costs a full planner call (~6 min on the
        # local model; the replan of that ticket spent 12.7 min and failed). Repair first, reject only what stays broken.
        _repair_misused_media_capabilities(tasks, catalogue)
        _repair_multiview_source(tasks)
        tasks = _ensure_capture_step(tasks, request, catalogue)
        _repair_web_capture_page(tasks)
        _deliver_after_inspections(tasks)
        stub_code = _stub_code_tasks(tasks)
        if stub_code:
            feedback = (
                "\n\nYour plan was rejected: "
                + "; ".join(f"task {t!r} ({c}) has a placeholder `code` (only imports/comments: it would run and 'succeed' "
                              "without doing anything)" for t, c in stub_code)
                + ". Write the real code, or use a capability that does the work from a prompt."
            )
            continue
        missing_params = _missing_required_params(ctx, tasks)
        if missing_params:
            feedback = "\n\nYour plan was rejected: " + "; ".join(
                f"task {title!r} uses {cap} without required param(s) {names}" for title, cap, names in missing_params
            ) + ". Add them under params: see each capability's description in the catalogue above."
            continue
        if _invalid_followup_import(tasks, new_version, project):
            feedback = (
                "Your follow-up plan tried to import a project, but no importable Project is attached "
                "(no project, or a project without a root folder). "
                "Reuse the delivered artifacts from ATTACHED FILES and continue the production directly; "
                "do not ask the user to choose between a new scenario and a technical correction."
            )
            continue
        invalid_workflows = _invalid_media_workflows(tasks)
        if invalid_workflows:
            feedback = "\n\nYour plan was rejected: " + "; ".join(
                f"task {title!r} selected unavailable ComfyUI workflow {name!r}" for title, name in invalid_workflows
            ) + (
                ". Choose one of the workflows listed in COMFYUI WORKFLOWS OF OWNER. If none of them makes this kind of medium "
                "(no installed workflow makes sound or music), do not use media.workflow for it: write it with software.generate "
                "(a script that synthesises the file, e.g. a WAV written by Python's wave module) or describe it with content.structured."
            )
            continue
        unknown_inputs = _unknown_workflow_inputs(tasks)
        if unknown_inputs:
            feedback = "\n\nYour plan was rejected: " + "; ".join(
                f"task {title!r}: workflow {name!r} has no input {', '.join(bad)} (its image inputs are: {', '.join(images) or 'none'})"
                for title, name, bad, images in unknown_inputs
            ) + ". Fill only the `<node>.<field>` inputs listed for that workflow in COMFYUI WORKFLOWS OF OWNER."
            continue
        misused = _misused_media_capabilities(tasks)
        if misused:
            feedback = (
                "\n\nYour plan was rejected: " + ", ".join(repr(x) for x in misused) +
                " uses media.workflow as an inspector. media.workflow only produces media; use review.visual_compare, "
                "software.verify, or content.structured with the correct evidence."
            )
            continue
        unproduced = _unproduced_deliverables(tasks)
        if unproduced:
            feedback = "\n\nYour plan was rejected: " + "; ".join(
                f"the package {title!r} lists {f!r} but no other task makes a file of that name or type" for title, f in unproduced
            ) + ". Add the task that really produces each file (a render step for a video, an export for a model), or remove the file from the package."
            continue
        _repair_single_unwired_control(tasks)
        if _attempt >= 1:  # second and last try: an unwired edge must not cost the ticket, the data is carried instead
            _wire_unwired_producers(tasks)
        unwired = _unwired_dependencies(tasks)
        if unwired:
            feedback = "\n\nYour plan was rejected: " + "; ".join(
                f'task {title!r} ({cap}) depends_on {producers} but never references them with {{"from": "<key>"}} in its '
                "inputs/params -- depends_on only orders execution, it never transmits data" for title, cap, producers in unwired
            ) + '. Add the missing {"from": "<key>"} reference(s) under inputs, or drop the unused depends_on.'
            continue
        dummy_verify = _dummy_verify_commands(tasks)
        if dummy_verify:
            feedback = "\n\nYour plan was rejected: " + "; ".join(
                f"task {title!r} ({cap}) is given {names} but params.command never uses it as a {{placeholder}}: the check "
                "would inspect nothing" for title, cap, names in dummy_verify
            ) + ". Reference every *_file param inside params.command, e.g. [\"{python}\", \"-c\", \"...{glb_file}...\"]."
            continue
        tasks, corrections = _apply_templates(ctx, tasks, request, ans.get("spec") or "")
        _refuse_oversized_plan(ctx, tasks)
        if resolution is not None and _attempt == 0 and getattr(getattr(ctx.settings, "capability_engine", None), "enforce_plan", True):
            from .. import capability_engine

            problems = capability_engine.plan_problems(resolution, tasks)
            if problems:  # a usable mandatory capability left out, or a stage not fed by its producer: sent back once
                feedback = "\n\nYour plan was rejected by the capability check: " + "; ".join(problems[:6]) + ". Use the capabilities listed in the CAPABILITY ANALYSIS."
                continue
        # 24/12: a valid plan can still answer another question than the request (a dimensioned drawing planned as a picture, a
        # stated requirement that no task carries). One general check against the request; refused once with the reason, never
        # repaired by dropping something, and a plan the planner keeps after the second try goes on with the doubt written down.
        if not (reused and _attempt == 0) and _plan_check_on(ctx):
            doubts, opinions = plan_check.check(ctx, request, ans, tasks)
            if doubts and _attempt == 0:
                feedback = ("\n\nYour plan was rejected by the plan check: " + "; ".join(doubts[:4])
                            + ". Plan again for exactly what the request asks, keeping every requirement it states.")
                continue
            check_doubts = doubts + opinions
        if selected_skills:
            for t in tasks:
                params = dict(t.get("params") or {})
                params["skills"] = selected_skills
                t["params"] = params
        tasks = _with_review(ctx, tasks)
        try:  # every task receives the approved skills of its capability: the use of a skill no longer depends on the model's choice
            from .. import capability_engine
            from .. import product as _product

            plan_domain = str(((ans.get("blueprint") or {}).get("domain")) or _product._infer_domain(request, tasks) or "")
            skills_trace: list[dict[str, Any]] = []
            attached = capability_engine.attach_skills(getattr(ctx.settings, "home", None), tasks, domain=plan_domain, trace=skills_trace)
            selected_skills = list(dict.fromkeys([*selected_skills, *attached]))
            from ..events import EventBus as _SkillBus

            dropped = {x["skill"] for x in skills_trace}
            selected_skills = [x for x in selected_skills if x not in dropped]
            if skills_trace:  # traceable: which skills were kept out of this plan and why
                try:
                    _SkillBus(ctx.artifacts.store).emit("skills.excluded", f"{len(skills_trace)} competence(s) non retenue(s) pour ce plan ({plan_domain or 'domaine inconnu'})",
                                                       ticket_id=ctx.task.ticket_id, task_id=getattr(ctx.task, "id", None), data={"domain": plan_domain, "excluded": skills_trace[:30]})
                except Exception:
                    pass
        except Exception:
            pass
        task_capabilities = [str(t.get("capability") or "") for t in tasks]
        raw_staffing = ans.get("staffing")
        roster_raw = None
        if agent_home and not forced_agent_id and not forced_profession_id:
            try:
                roster_raw = agent_roster.staffing_proposal(agent_home, getattr(ctx, "registry", None), task_capabilities)
            except Exception:
                roster_raw = None
        effective_staffing = raw_staffing
        if roster_raw:
            raw_dict = raw_staffing if isinstance(raw_staffing, dict) else {}
            raw_complementary = raw_dict.get("complementary_professions") or raw_dict.get("complementary") or []
            roster_roles = 1 + len(roster_raw.get("complementary_professions") or [])
            if not raw_dict or (not raw_complementary and roster_roles >= 2):
                effective_staffing = dict(roster_raw)
                for key in ("required_capabilities", "missing_capabilities", "rationale"):
                    if raw_dict.get(key):
                        effective_staffing[key] = raw_dict[key]
        staffing_args = {
            "home": agent_home, "request": request, "catalogue": ctx.catalogue,
            "task_capabilities": task_capabilities, "explicit_agent_id": forced_agent_id,
            "explicit_profession_id": forced_profession_id, "recommended_agent_id": recommended_agent_id,
        }
        try:
            staffing_decision = staffing.normalise_decision(effective_staffing, **staffing_args)
        except Exception:
            import logging

            logging.getLogger("usine.staffing").warning("staffing proposal could not be normalised; deterministic fallback", exc_info=True)
            staffing_decision = staffing.normalise_decision(None, **staffing_args)
        formed_agents: list[dict[str, Any]] = []
        if agent_home and not forced_agent_id and run_params.get("form_agents", True) is not False:
            try:
                formed_agents = formation.form_missing_agents(
                    agent_home, staffing_decision, request, ticket_id=str(ctx.task.ticket_id or ""))
                if formed_agents:
                    staffing_decision = staffing.normalise_decision(effective_staffing, **staffing_args)
            except Exception:
                import logging

                logging.getLogger("usine.formation").warning("agent formation failed; plan continues", exc_info=True)
                formed_agents = []
        forced_default_agent = agent_id if (forced_agent_id or forced_profession_id) else ""
        staffing_assignment = staffing.assign_agents(staffing_decision, tasks, forced_agent_id=forced_default_agent)
        try:
            ctx.save_json("planning/staffing.json", staffing_decision)
        except Exception:
            import logging

            logging.getLogger("usine.staffing").warning("staffing decision artifact not saved", exc_info=True)
        try:
            from ..events import EventBus

            EventBus(ctx.artifacts.store).emit(
                "staffing.decided",
                "décision métier : " + str((staffing_decision.get("primary") or {}).get("title") or "non résolue")
                + f" ({staffing_decision.get('state')})",
                ticket_id=ctx.task.ticket_id, task_id=getattr(ctx.task, "id", None),
                data=staffing.summary(staffing_decision),
            )
        except Exception:
            pass
        for row in formed_agents:
            try:
                from ..events import EventBus

                EventBus(ctx.artifacts.store).emit(
                    "agent.formed", f"agent formé : {row['title']} ({row['agent_id']})",
                    ticket_id=ctx.task.ticket_id, task_id=getattr(ctx.task, "id", None), data=row)
            except Exception:
                pass
        if hierarchy:
            planning.fill_missing_contracts(tasks, hierarchy)
        product_plan: dict[str, Any] | None = None
        try:
            product_plan = product.prepare_for_plan(ctx, ans.get("blueprint"), request, tasks, attachments)
        except Exception:
            # A blueprint persistence problem must not destroy an otherwise valid executable plan.
            import logging

            logging.getLogger("usine.product").warning("blueprint produit non enregistré", exc_info=True)
        missing = sorted({t["capability"] for t in tasks} - set(ctx.catalogue))
        update = {"title": ans["title"][:120] or None, "spec": ans["spec"], "acceptance": acceptance, "unknowns": ans["unknowns"]}
        update = {k: v for k, v in update.items() if v}
        log = (
            f"recipe={ans['recipe'] or 'custom'}; {len(tasks)} task(s)"
            + (f"; missing capabilities: {missing}" if missing else "")
            + "".join(f"; {m}" for m in corrections)
            + (f"; skills loaded on demand: {', '.join(selected_skills)}" if selected_skills else "")
        )
        outputs: dict[str, Any] = {
            "recipe": ans["recipe"], "tasks": len(tasks), "missing_capabilities": missing,
            "skills": selected_skills, "auto_decisions": auto_decisions, "pattern": pattern,
            "capability_analysis": ([{"capability": n.capability, "state": n.state, "chosen": n.chosen, "mandatory": n.mandatory} for n in resolution.needs]
                                    if resolution is not None else []),
            "staffing": staffing.summary(staffing_decision), "staffing_assignments": staffing_assignment,
            "agents_formed": formed_agents,
        }
        log += (
            f"; staffing: {staffing_decision.get('state')}, primary "
            f"{(staffing_decision.get('primary') or {}).get('title') or 'non résolue'}, "
            f"{len(staffing_decision.get('complementary') or [])} rôle(s) complémentaire(s)"
        )
        if staffing_decision.get("missing_capabilities"):
            log += "; staffing missing: " + ", ".join(staffing_decision["missing_capabilities"])
        if product_plan:
            bp, coverage = product_plan["blueprint"], product_plan["coverage"]
            outputs.update({
                "blueprint_id": bp["blueprint_id"],
                "product_entities": len(bp.get("entities") or []),
                "asset_requirements": len(bp.get("assets") or []),
                "coverage_gaps": coverage.get("gaps") or [],
            })
            log += (
                f"; blueprint: {len(bp.get('entities') or [])} entité(s), "
                f"{len(bp.get('assets') or [])} ressource(s), {len(coverage.get('gaps') or [])} écart(s) de couverture"
            )
        if hierarchy:
            final_bp = (product_plan or {}).get("blueprint") or ans.get("blueprint") or {}
            decomposition = planning.hierarchy_artifact(ctx.task.ticket_id, final_bp, hierarchy, tasks)
            report = planning.quality_report(ctx.task.ticket_id, final_bp, hierarchy, tasks, hierarchy_warnings)
            try:
                ctx.save_json(planning.DECOMPOSITION_NAME, decomposition)
                ctx.save_json(planning.QUALITY_NAME, report)
            except Exception:
                import logging

                logging.getLogger("usine.planning").warning("planning artifacts not saved", exc_info=True)
            outputs.update({
                "plan_subgoals": len(decomposition.get("subgoals") or []),
                "plan_criteria": len(decomposition.get("criteria") or []),
                "plan_quality": "pass",
                "plan_warnings": hierarchy_warnings,
            })
            log += f"; hierarchy: {len(decomposition.get('subgoals') or [])} sous-objectif(s), {len(decomposition.get('criteria') or [])} critère(s) vérifiable(s)"
            if hierarchy_warnings:
                log += f"; {len(hierarchy_warnings)} avertissement(s) de complétion automatique"
        (plan_ledger.record_result(_store, _attempt) if not ctx.params.get("_no_model_probe") else None)
        _mem = (plan_memory.remember(_store, request, raw_ans, ctx.task.ticket_id, reused["id"] if reused else None, len(attachments)) if not ctx.params.get("_no_model_probe") else None)
        if check_doubts:
            outputs["plan_check_doubts"] = check_doubts  # kept after the second try: said, not hidden
        if reused:
            outputs["plan_reused"] = reused["id"]
            log += "; plan reused from a similar request that worked (no planner call)"
        return Result(
            outputs=outputs,
            ticket_update=update,
            new_tasks=tasks,
            log=log,
        )
    plan_ledger.record_rejection(_store, feedback, ctx.task.ticket_id)
    plan_ledger.record_result(_store, None, "contrat")  # the model answered, but the plan breaks the contract of a plan
    if not attachments and "attachment" in feedback.lower():
        raise AdapterError(
            "the planner could not produce an executable plan [contrat]: no attached files are available; "
            "the proposed plan still referenced {attachment:N}. Reuse an upstream artifact with {from: task_key}."
        )
    raise AdapterError("the planner could not produce an executable plan [contrat]" + feedback[:500])
