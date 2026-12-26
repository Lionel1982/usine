"""Method lab (21/12, owner): the factory questions HOW it made a delivered result, tries another way, and keeps only what is proved.

the owner: the factory must not apply fixed production recipes. It must see that a result is limited, understand that the limit may
come from its own method (the first representation of the product, how it was cut into parts, the provider, the way parts were
assembled, the tools, the checks), imagine another way, test it on a bounded experiment and keep it only if an observable result
improves. Nothing here names a product, a part or a defect: the rules are the reasoning loop and the proofs, not the cases.

It is not an engine or a second planner. It reads what the factory already records (blueprint, manifest, tasks, files, renders,
the notes the factory wrote about its own delivery) and runs one bounded loop on a COPY of the delivery:

    observe   what the product is meant to be made of (blueprint) against how it is really made (probes of the delivered file,
              the production trace, what the renders show)
    diagnose  limits seen -> hypotheses about the METHOD (a closed list of method dimensions, not a list of defects) ->
              experiments, each with a prediction and an observable it must change
    try       one experiment, a few bounded steps; a model writes small programs that run headless on the copy
              (restricted imports, own folder, time limit); every step is kept, so the trial can be replayed or reversed
    measure   the same probes and the same render before and after; invariants (nothing lost, still renders); a model compares
              the two renders in both orders; a model says whether the predicted change really happened
    keep      adopted only when the prediction came true, nothing was lost and the result is not worse; the method (a general
              rule + the program that worked) goes to the method journal and, from there, to the planner's prompt.
              A refuted hypothesis is kept too: it is what stops the factory from trying it again.

The original delivery is never modified; no paid API is used; the engine, the safety rules and the production components are
untouched. A method is a journal row + files in the lab folder: revoking it (`revoke`) removes it from the planner's prompt.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import modeler, models
from .adapters.base import TransientError
from .adapters.ollama import validate

LAB_DIR = "method_lab"
JOURNAL_FILE = "method_journal.jsonl"
_LOCK = threading.Lock()

# The closed list of places where a production METHOD can be wrong. These are not defects: a defect is something seen, a
# dimension is where the factory can change the way it works.
DIMENSIONS = ["representation", "decomposition", "provider", "generation", "assembly", "tooling", "quality_control"]
DIMENSION_HELP = {
    "representation": "how the product was first described/modelled as a whole",
    "decomposition": "which parts were separated, and which were left merged inside another part",
    "provider": "which model/workflow/supplier made a part",
    "generation": "how a part was generated (prompt, source picture, settings)",
    "assembly": "how the parts were put together (placement, hierarchy, scale, naming)",
    "tooling": "which tools and skills were or were not used",
    "quality_control": "which checks were done, or missing, before delivering",
}
# A program written by a model may only use these modules.
ALLOWED_IMPORTS = {"bpy", "bmesh", "mathutils", "math", "random", "json", "collections", "itertools", "statistics", "re"}
FORBIDDEN_CALLS = {"open", "exec", "eval", "compile", "__import__", "input", "breakpoint"}

PROBE_SCRIPT = r'''
import bpy, bmesh, json, sys
out = sys.argv[sys.argv.index("--") + 1]
rows = []
def parts_of(me):
    bm = bmesh.new(); bm.from_mesh(me); bm.verts.ensure_lookup_table()
    seen = set(); parts = []
    for v in bm.verts:
        if v.index in seen: continue
        comp = [v]; seen.add(v.index); st = [v]
        while st:
            x = st.pop()
            for e in x.link_edges:
                w = e.other_vert(x)
                if w.index not in seen:
                    seen.add(w.index); st.append(w); comp.append(w)
        parts.append(comp)
    res = sorted(([len(c), [round(min(p.co[i] for p in c), 3) for i in range(3)], [round(max(p.co[i] for p in c), 3) for i in range(3)]] for c in parts), reverse=True)
    bm.free()
    return res
for o in bpy.context.scene.objects:
    r = {"name": o.name, "type": o.type, "parent": o.parent.name if o.parent else None,
         "collections": [c.name for c in o.users_collection], "dims": [round(x, 3) for x in o.dimensions],
         "loc": [round(x, 3) for x in o.matrix_world.translation], "render_visible": not o.hide_render}
    if o.type == "MESH":
        me = o.data
        r["verts"] = len(me.vertices); r["tris"] = sum(len(p.vertices) - 2 for p in me.polygons)
        r["materials"] = [m.name for m in me.materials if m]
        if r["verts"] < 600000:
            p = parts_of(me)
            r["loose_parts"] = len(p); r["biggest_parts"] = p[:5]
    rows.append(r)
cam = bpy.context.scene.camera
json.dump({"objects": rows, "camera": cam.name if cam else None, "engine": bpy.context.scene.render.engine}, open(out, "w"), ensure_ascii=False)
'''

SURVEY_SCRIPT = r'''
import bpy, bmesh, json, sys
from mathutils import Vector
out = sys.argv[sys.argv.index("--") + 1]
res = []
for o in bpy.context.scene.objects:
    if o.type != "MESH" or len(o.data.vertices) < 20000:
        continue
    me = o.data; mw = o.matrix_world
    bm = bmesh.new(); bm.from_mesh(me); bm.verts.ensure_lookup_table()
    seen = set(); parts = []
    for v in bm.verts:
        if v.index in seen: continue
        comp = [v]; seen.add(v.index); st = [v]
        while st:
            x = st.pop()
            for e in x.link_edges:
                w = e.other_vert(x)
                if w.index not in seen:
                    seen.add(w.index); st.append(w); comp.append(w)
        c = Vector((0, 0, 0))
        for p in comp: c += mw @ p.co
        parts.append((len(comp), c / len(comp), comp))
    ext = [mw @ Vector(b) for b in o.bound_box]
    lo = [min(p[i] for p in ext) for i in range(3)]; hi = [max(p[i] for p in ext) for i in range(3)]
    cell = [max((hi[i] - lo[i]) / 6.0, 1e-6) for i in range(3)]
    cells = {}
    for n, c, comp in parts:
        k = tuple(int((c[i] - lo[i]) / cell[i]) for i in range(3))
        d = cells.setdefault(k, {"verts": 0, "parts": 0}); d["verts"] += n; d["parts"] += 1
    top = sorted(cells.items(), key=lambda kv: -kv[1]["verts"])[:12]
    levels = {}
    for n, c, comp in parts:
        k = int((c[2] - lo[2]) / cell[2]); levels[k] = levels.get(k, 0) + n
    res.append({"object": o.name, "verts": len(me.vertices), "world_min": [round(x, 2) for x in lo], "world_max": [round(x, 2) for x in hi],
        "parts": len(parts), "cells_6x6x6_by_verts": [{"cell": list(k), "centre": [round(lo[i] + (k[i] + .5) * cell[i], 2) for i in range(3)], **v} for k, v in top],
        "verts_by_height_level": {str(k): levels[k] for k in sorted(levels)}})
    bm.free()
json.dump(res, open(out, "w"), ensure_ascii=False)
'''

RENDER_SCRIPT = r'''
import bpy, sys
out = sys.argv[sys.argv.index("--") + 1]
sc = bpy.context.scene
sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = 640, 400, 100
sc.render.filepath = out
if hasattr(sc, "eevee") and hasattr(sc.eevee, "taa_render_samples"):
    sc.eevee.taa_render_samples = 16
bpy.ops.render.render(write_still=True)
'''


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _b64(image: str) -> str:
    """Ollama wants base64; a short string that is a file path is read, anything else is taken as base64 already."""
    import base64

    if len(image) < 400 and Path(image).is_file():
        return base64.b64encode(Path(image).read_bytes()).decode()
    return image


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zà-ÿ0-9]{4,}", str(text).lower())}


# ------------------------------------------------------------------ what the lab can use


class Lab:
    """The two outside abilities the lab needs, both local: a language model (Ollama) and headless Blender.

    Tests give fakes for `ask` and `blender`; production uses the defaults, which never leave the machine."""

    def __init__(
        self,
        home: str | Path,
        *,
        url: str = "http://127.0.0.1:11434",
        text_model: str = "qwen3-coder:30b",
        vision_model: str = "qwen3-vl:8b-instruct",
        code_model: str = "qwen3-coder:30b",
        gate: Any = None,
        ask: Callable[..., Any] | None = None,
        blender: Callable[..., tuple[int, str]] | None = None,
    ):
        self.home = Path(home)
        self.url, self.gate = url.rstrip("/"), gate
        self.models = {"text": text_model, "vision": vision_model, "code": code_model}
        self._ask, self._blender = ask, blender
        self.calls: list[dict[str, Any]] = []

    # --- language model
    def ask(self, role: str, prompt: str, schema: dict[str, Any] | None = None, images: list[str] | None = None, max_tokens: int = 4000, retries: int = 2) -> Any:
        """One answer from a local model. With a schema: validated JSON, corrected up to `retries` times. Without: text."""
        if self._ask:
            return self._ask(role, prompt, schema, images)
        model = self.models["vision" if images else role]
        images = [_b64(i) for i in images or []]
        last = ""
        for _attempt in range(retries + 1 if schema else 1):
            p = prompt if not last else prompt + f"\n\nYour previous answer was rejected: {last}\nAnswer again."
            kw: dict[str, Any] = {"schema": schema, "max_tokens": max_tokens, "num_ctx": 32768}
            if images:
                kw["images"] = images
            t0 = time.monotonic()
            for wait in (0, 20, 60):  # a local server that refuses once (a model being swapped in, a parse error of its own) is asked again
                try:
                    time.sleep(wait)
                    ans = models.call(self.url, model, p, timeout=1500, gate=self.gate, who="method_lab", **kw)
                    break
                except TransientError:
                    if wait == 60:
                        raise
            self.calls.append({"role": role, "model": model, "seconds": round(time.monotonic() - t0, 1), "images": len(images or [])})
            text = ans.text.strip()
            if not schema:
                return text
            try:
                obj = json.loads(models.first_json_object(text) if not text.startswith("{") else text)
            except ValueError as e:
                last = f"invalid JSON ({e})"
                continue
            errs = validate(obj, schema)
            if not errs:
                return obj
            last = "; ".join(errs[:5])
        raise RuntimeError(f"method_lab: no valid answer from {model}: {last}")

    # --- Blender
    def blender(self, script: str, blend: str | Path | None, workdir: Path, *args: str, timeout: int = 300) -> tuple[int, str]:
        """Run a program in headless Blender on a copy; returns (exit code, stdout+stderr tail). Never touches the live Blender."""
        if self._blender:
            return self._blender(script, blend, workdir, *args)
        exe = modeler.blender_exe()
        if not exe:
            return 127, "Blender is not installed"
        workdir.mkdir(parents=True, exist_ok=True)
        prog = workdir / f"_prog_{int(time.time() * 1000)}.py"
        prog.write_text(script, encoding="utf-8")
        cmd = [exe, "-b"] + ([str(blend)] if blend else []) + ["--factory-startup", "-P", str(prog), "--", *args]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=str(workdir))
        except subprocess.TimeoutExpired:
            return 124, f"timeout after {timeout}s"
        except OSError as e:
            return 126, str(e)
        text = (r.stdout.decode("utf-8", "replace") + "\n" + r.stderr.decode("utf-8", "replace"))
        return r.returncode, text[-6000:]


# ------------------------------------------------------------------ observe


def snapshot_store(home: str | Path, dest: str | Path) -> Path:
    """A consistent copy of the factory's database (sqlite backup API), so the lab can read it without ever writing to the live one."""
    src = sqlite3.connect(f"file:{Path(home) / 'usine.db'}?mode=ro", uri=True)
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return Path(dest)


def static_check(code: str) -> str | None:
    """A program written by a model runs only if it stays inside the allowed modules and calls nothing that reaches outside Blender."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"syntax error: {e}"
    for n in ast.walk(tree):
        names = [a.name.split(".")[0] for a in n.names] if isinstance(n, ast.Import) else [(n.module or "").split(".")[0]] if isinstance(n, ast.ImportFrom) else []
        bad = [x for x in names if x not in ALLOWED_IMPORTS]
        if bad:
            return f"import not allowed: {', '.join(bad)} (allowed: {', '.join(sorted(ALLOWED_IMPORTS))})"
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in FORBIDDEN_CALLS:
            return f"call not allowed: {n.func.id}"
        if isinstance(n, ast.Attribute) and n.attr in {"system", "popen", "remove", "rmtree", "unlink", "save_as_mainfile", "open_mainfile", "quit"}:
            return f"attribute not allowed: {n.attr} (the lab saves the result itself)"
    return None


def observe(store: Any, artifacts: Any, ticket_id: str, workdir: Path, lab: Lab, *, capabilities: list[str] | None = None) -> dict[str, Any]:
    """The dossier: intent (blueprint), trace (how each part was made), notes the factory wrote about its own delivery,
    probes of the delivered file and the delivered pictures. Read-only."""
    from . import followup, product
    from .contracts import Artifact, Task, Ticket

    t = store.require(Ticket, ticket_id)
    bp = product.load_json(store, artifacts, ticket_id, "product_blueprint.json") or {}
    files = followup.delivered_files(artifacts, ticket_id)
    trace = []
    for task in sorted(store.find(Task, ticket_id=ticket_id), key=lambda x: x.created_at):
        if task.capability.startswith(("plan.", "review.")):
            continue
        listed = (task.outputs or {}).get("files")
        made = [a.name for i in listed if (a := store.get(Artifact, i))] if isinstance(listed, list) else []
        trace.append({
            "task": task.title[:100], "capability": task.capability, "status": str(task.status.value if hasattr(task.status, "value") else task.status),
            "workflow": task.params.get("workflow") or task.params.get("model") or task.params.get("tool") or "", "files": made[:4],
        })
    notes = {}
    for name, a in files.items():
        if name.lower().endswith((".md", ".txt")) and not name.startswith("quality/"):
            try:
                notes[name] = artifacts.path(a).read_text(encoding="utf-8")[:2500]
            except (OSError, UnicodeDecodeError):
                continue
    images = [str(artifacts.path(a)) for n, a in files.items() if a.mime.startswith("image/") and n.startswith("render")][:3]
    blend = next((artifacts.path(a) for n, a in files.items() if n.lower().endswith(".blend")), None)
    structure: dict[str, Any] = {}
    if blend is not None:
        copy = workdir / "baseline.blend"
        workdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(blend, copy)
        structure = probe(lab, copy, workdir / "probe_baseline.json", workdir)
    return {
        "ticket": {"id": t.id, "title": t.title, "goal": (t.goal or "")[:800]},
        "intent": {k: bp.get(k) for k in ("intent", "description", "composition", "success_criteria", "art_direction")},
        "entities": [{"name": e.get("name"), "category": e.get("category"), "requires_assets": e.get("requires_assets"), "asset_ids": e.get("asset_ids")} for e in bp.get("entities", [])],
        "assets": [{"asset_id": a.get("asset_id"), "name": a.get("name"), "type": a.get("type"), "entity_id": a.get("entity_id")} for a in bp.get("assets", [])],
        "trace": trace[:40],
        "notes": notes,
        "images": images,
        "blend": str(workdir / "baseline.blend") if blend is not None else None,
        "structure": structure,
        "capabilities": capabilities or [],
    }


def probe(lab: Lab, blend: Path, out: Path, workdir: Path) -> dict[str, Any]:
    code, log = lab.blender(PROBE_SCRIPT, blend, workdir, str(out))
    try:
        return json.loads(Path(out).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"error": f"probe failed (exit {code}): {log[-300:]}"}


def render(lab: Lab, blend: Path, out: Path, workdir: Path) -> Path | None:
    code, _ = lab.blender(RENDER_SCRIPT, blend, workdir, str(out), timeout=600)
    return out if Path(out).is_file() and Path(out).stat().st_size > 2000 else None


def structure_text(structure: dict[str, Any], limit: int = 40) -> str:
    """The probe as compact lines for a model: one per object, biggest meshes first."""
    if structure.get("error"):
        return structure["error"]
    rows = sorted(structure.get("objects", []), key=lambda r: -(r.get("verts") or 0))
    lines = ["(part boxes are in the mesh's own local coordinates, objects' dims/at are in the scene)"]
    for r in rows[:limit]:
        extra = f" verts={r['verts']} loose_parts={r.get('loose_parts')}" if r.get("verts") else ""
        lines.append(f"- {r['name']} [{r['type']}] parent={r['parent']} dims={r['dims']} at={r['loc']}{extra}")
        for p in (r.get("biggest_parts") or [])[:3]:
            lines.append(f"    part verts={p[0]} min={p[1]} max={p[2]}")
    if len(rows) > limit:
        lines.append(f"... and {len(rows) - limit} more small objects")
    return "\n".join(lines)


# ------------------------------------------------------------------ diagnose

DIAGNOSIS_SCHEMA = {
    "type": "object",
    "required": ["findings", "hypotheses", "experiments"],
    "properties": {
        "findings": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["observation", "evidence"], "properties": {"observation": {"type": "string"}, "evidence": {"type": "string"}}}},
        "hypotheses": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["dimension", "claim", "evidence"], "properties": {"dimension": {"type": "string", "enum": DIMENSIONS}, "claim": {"type": "string"}, "evidence": {"type": "string"}}}},
        "experiments": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["hypothesis", "change", "prediction", "observable", "rule"], "properties": {
            "hypothesis": {"type": "integer"}, "change": {"type": "string"}, "prediction": {"type": "string"}, "observable": {"type": "string"},
            "rule": {"type": "string"}, "cost": {"type": "string", "enum": ["low", "medium", "high"]}}}},
    },
}


def look(lab: Lab, dossier: dict[str, Any]) -> str:
    """What the delivered pictures show, described against the parts the product was meant to have (a vision model; text out)."""
    if not dossier["images"]:
        return ""
    parts = "; ".join(str(x) for x in (dossier["intent"].get("composition") or [])) or ", ".join(e["name"] for e in dossier["entities"] if e.get("name"))
    prompt = (
        "These are renders of a delivered product. It was meant to be made of: " + parts + ".\n"
        "Describe, in short plain sentences: every distinct component you can identify and where it is; and for each expected part say whether "
        "it is visible as its own component or looks fused into/painted on another one. Mention anything duplicated, oversized, floating or "
        "inconsistent in style. Describe only what you see, do not guess how it was made."
    )
    return lab.ask("vision", prompt, None, images=dossier["images"][:2], max_tokens=1200)


def diagnose(lab: Lab, dossier: dict[str, Any], seen: str, journal_text: str = "") -> dict[str, Any]:
    """Findings -> hypotheses on the method -> experiments. One structured answer from a local model."""
    caps = "; ".join(dossier.get("capabilities") or []) or "(not given)"
    dims = "\n".join(f"  - {k}: {v}" for k, v in DIMENSION_HELP.items())
    notes = "\n".join(f"[{n}]\n{t}" for n, t in dossier["notes"].items()) or "(none)"
    trace = "\n".join(f"- {r['capability']} {r['workflow']}: {r['task']} -> {', '.join(r['files'])}" for r in dossier["trace"]) or "(none)"
    prompt = (
        "You are the quality memory of a production factory. A product was delivered. Do NOT judge the product as good or bad: look for LIMITS\n"
        "that come from the factory's own METHOD, i.e. how the product was represented, cut into parts, generated and assembled.\n\n"
        f"PRODUCT INTENT\n{json.dumps(dossier['intent'], ensure_ascii=False)[:2500]}\n\n"
        f"ENTITIES THE PRODUCT WAS MEANT TO HAVE (blueprint)\n{json.dumps(dossier['entities'], ensure_ascii=False)[:1800]}\n\n"
        f"HOW IT WAS MADE (production trace)\n{trace}\n\n"
        f"NOTES THE FACTORY WROTE ABOUT ITS OWN DELIVERY\n{notes}\n\n"
        f"WHAT THE RENDERS SHOW (a vision model)\n{seen or '(no render)'}\n\n"
        f"STRUCTURE OF THE DELIVERED FILE (probe of the real file)\n{structure_text(dossier['structure'])}\n\n"
        f"WHAT THE FACTORY CAN DO TODAY (skills with a usable provider; an alternative method should rely on these, or name the skill it lacks)\n{caps}\n\n"
        f"METHODS ALREADY TRIED ON SIMILAR WORK (do not propose a refuted one again)\n{journal_text or '(none)'}\n\n"
        "TASK\n"
        "1. findings: limits of the delivered result that you can support with a fact above (a number, a name, a sentence of the notes, a visible thing). "
        "Compare the intent with the real structure: is every part the product was meant to have a separate, identifiable, replaceable part of the file? "
        "Is anything the notes admit as a limit left unsolved?\n"
        "2. hypotheses: for each finding that may come from the method, say in which dimension of the method the cause may lie:\n" + dims + "\n"
        "   Give a claim you could be wrong about and the evidence for it. Prefer the cause that, if changed, would also help future products.\n"
        "3. experiments (1 to 3, cheapest first): a change to the METHOD that can be tried now on a copy of the delivered file with a headless Blender "
        "Python program (no GPU, no network, no paid service). `prediction` = what will be different in the file if the hypothesis is true; "
        "`observable` = the exact thing to look at in the probe or the render to see it (an object count, a hierarchy, a size, a picture); "
        "`rule` = the same idea written as a general method for ANY product of this kind, without naming this product or its parts.\n"
        "Write the text fields in French. Be concrete; never invent a fact that is not in the data above."
    )
    return lab.ask("text", prompt, DIAGNOSIS_SCHEMA, max_tokens=5000)


# ------------------------------------------------------------------ try

STEP_FORMAT = (
    "Answer in this exact format and nothing else:\n"
    "THOUGHT: one or two sentences on what you learned and what you do now\n"
    "```python\n<one complete program>\n```\n"
    "STATUS: continue   (or STATUS: done, only when the change is made and the program printed proof of it)"
)


def parse_step(text: str) -> dict[str, Any] | None:
    """A model answers a step in plain text (code inside JSON strings breaks small models): thought, one python block, a status line."""
    m = re.search(r"```(?:python)?\s*\n(.*?)```", text, re.S)
    if not m:
        return None
    thought = re.search(r"THOUGHT:\s*(.*?)(?:\n```|\Z)", text, re.S)
    status = re.findall(r"STATUS:\s*(continue|done)", text, re.I)
    return {"thought": (thought.group(1).strip() if thought else "")[:400], "script": m.group(1).strip(), "done": bool(status) and status[-1].lower() == "done"}


def _wrap(user_code: str, out_blend: str) -> str:
    """The model's program runs inside a guard; the lab, not the model, saves the result."""
    return (
        "import bpy, sys, traceback\n"
        "OUT = sys.argv[sys.argv.index('--') + 1]\n"
        f"_CODE = {user_code!r}\n"
        "try:\n"
        "    exec(compile(_CODE, 'experiment', 'exec'), {'bpy': bpy, '__name__': '__lab__'})\n"
        "except BaseException:\n"
        "    traceback.print_exc(); print('LAB_ERROR'); sys.exit(3)\n"
        "bpy.ops.wm.save_as_mainfile(filepath=OUT)\n"
        "print('LAB_SAVED')\n"
    )


def _signature(structure: dict[str, Any]) -> tuple[Any, ...]:
    rows = structure.get("objects", [])
    return (len(rows), sum(r.get("tris") or 0 for r in rows), tuple(sorted(r["name"] for r in rows)), tuple(sorted(r.get("loose_parts") or 0 for r in rows)))


def run_experiment(lab: Lab, dossier: dict[str, Any], experiment: dict[str, Any], hypothesis: dict[str, Any], trial_dir: Path, max_steps: int = 5) -> dict[str, Any]:
    """A bounded loop: the code model sees the file (probe), the experiment and what its previous programs printed; each program runs on
    the copy left by the previous one. Every step keeps its program, its output and its file. Stops when the model says done, or at max_steps."""
    trial_dir.mkdir(parents=True, exist_ok=True)
    current = Path(dossier["blend"])
    steps: list[dict[str, Any]] = []
    survey = ""
    sp = trial_dir / "survey.json"
    lab.blender(SURVEY_SCRIPT, current, trial_dir, str(sp), timeout=300)
    if sp.is_file():  # computed from the file, no model: where the big meshes really hold their material, in scene coordinates
        survey = sp.read_text(encoding="utf-8")[:3500]
    for n in range(1, max_steps + 1):
        history = "\n".join(
            f"STEP {s['n']} thought: {s['thought']}\nprogram:\n{s['script'][:1800]}\noutput:\n{s['output'][-1200:]}\nresult: {s['status']}" for s in steps[-3:]
        )
        prompt = (
            "You change a 3D file with small Python programs run in headless Blender (bpy, bmesh, mathutils, math, random only; no file access, "
            "no saving: the lab saves the result after your program). The scene is already open when your program starts.\n\n"
            f"EXPERIMENT TO TRY (a change of method)\nhypothesis: {hypothesis['claim']}\nchange: {experiment['change']}\n"
            f"prediction if the hypothesis is true: {experiment['prediction']}\nobservable: {experiment['observable']}\n\n"
            f"THE FILE (probe of the starting scene)\n{structure_text(dossier['structure'], 30)}\n\n"
            f"GEOMETRY SURVEY OF THE BIG MESHES (computed from the file, scene coordinates: parts grouped by position in a 6x6x6 grid, vertices per height level)\n{survey or '(none)'}\n\n"
            f"{history or 'No step yet.'}\n\n"
            "Rules: do not trust names and the hypothesis: check the geometry itself (a mesh can hold several things; look at its parts, sizes and positions, not only the object list). First inspect when you do not know enough (print what you need, e.g. positions, sizes, how a mesh is built; the output "
            "comes back to you), then change. Keep everything the product had: do not delete geometry without putting it elsewhere. Objects "
            "you create or separate must get a clear name and keep the same world position, rotation and scale as the original. "
            "Whatever you print comes back to you at the next step. A program that only inspects is valid (STATUS: continue). "
            "Say done only when the change is made and you have printed proof of it. One program per answer.\n\n" + STEP_FORMAT
        )
        raw = lab.ask("code", prompt, None, max_tokens=6000)
        ans = parse_step(raw) if isinstance(raw, str) else raw
        if ans is None:
            steps.append({"n": n, "thought": "", "script": "", "done": False, "output": "answer had no python block: " + str(raw)[:200], "status": "refused", "file": None})
            continue
        code = ans["script"]
        step: dict[str, Any] = {"n": n, "thought": ans["thought"], "script": code, "done": bool(ans["done"])}
        problem = static_check(code)
        if problem:
            step.update(output=problem, status="refused", file=None)
        else:
            out = trial_dir / f"step{n}.blend"
            rc, text = lab.blender(_wrap(code, str(out)), current, trial_dir, str(out), timeout=300)
            ok = rc == 0 and out.is_file() and "LAB_SAVED" in text
            tail = text[-2500:]
            step.update(output=tail, status="ok" if ok else f"error (exit {rc})", file=str(out) if ok else None)
            if ok:
                current = out
                if step["done"] and _signature(probe(lab, out, trial_dir / f"probe_step{n}.json", trial_dir)) == _signature(dossier["structure"]):
                    # a model that says "done" after only looking has changed nothing: the claim is not accepted, it is told so
                    step.update(done=False, status="no_change", output=tail + "\nLAB: the scene is identical to the starting scene (same objects, same triangles). Nothing was changed, so this is not done.")
        (trial_dir / f"step{n}.py").write_text(code, encoding="utf-8")
        steps.append(step)
        if step["status"] == "ok" and step["done"]:
            break
    changed = current != Path(dossier["blend"])
    return {"steps": steps, "result": str(current) if changed else None, "finished": bool(steps and steps[-1]["done"] and steps[-1]["status"] == "ok")}


# ------------------------------------------------------------------ measure

VERDICT_SCHEMA = {
    "type": "object", "required": ["prediction_met", "explanation"],
    "properties": {"prediction_met": {"type": "boolean"}, "explanation": {"type": "string"}},
}
PAIR_SCHEMA = {
    "type": "object", "required": ["better", "reason"],
    "properties": {"better": {"type": "string", "enum": ["A", "B", "same"]}, "reason": {"type": "string"}},
}


def invariants(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Generic, deterministic: a restructuring must lose nothing. Total triangles and the extent of the scene must be kept."""
    def tot(s: dict[str, Any]) -> int:
        return sum(r.get("tris") or 0 for r in s.get("objects", []))

    def extent(s: dict[str, Any]) -> list[float]:
        rows = [r for r in s.get("objects", []) if r["type"] == "MESH"]
        if not rows:
            return [0, 0, 0]
        return [round(max(r["loc"][i] + r["dims"][i] / 2 for r in rows) - min(r["loc"][i] - r["dims"][i] / 2 for r in rows), 2) for i in range(3)]

    b, a = tot(before), tot(after)
    ext_b, ext_a = extent(before), extent(after)
    kept = b > 0 and a >= 0.97 * b
    same_extent = all(abs(x - y) <= 0.15 * max(1.0, abs(x)) for x, y in zip(ext_b, ext_a, strict=False))
    return {"triangles_before": b, "triangles_after": a, "nothing_lost": kept, "extent_before": ext_b, "extent_after": ext_a, "extent_kept": same_extent, "ok": kept and same_extent}


def diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What really changed between two probes, by object name: added, removed, and triangle changes. Deterministic."""
    b = {r["name"]: r.get("tris") or 0 for r in before.get("objects", [])}
    a = {r["name"]: r.get("tris") or 0 for r in after.get("objects", [])}
    added = {n: t for n, t in a.items() if n not in b}
    removed = {n: t for n, t in b.items() if n not in a}
    changed = {n: (b[n], a[n]) for n in b if n in a and b[n] != a[n]}
    lost = sum(x - y for x, y in changed.values() if y < x) + sum(removed.values())
    gained = sum(added.values()) + sum(y - x for x, y in changed.values() if y > x)
    # a real split moves geometry: something loses what the new parts gain. A copy only adds; a rename only renames.
    moved = lost >= 50 and 0.8 <= gained / lost <= 1.25
    return {"added": added, "removed": removed, "changed": changed, "triangles_lost": lost, "triangles_gained": gained, "geometry_moved": moved}


def diff_text(d: dict[str, Any]) -> str:
    rows = [f"added object {n}: {t} triangles" for n, t in list(d["added"].items())[:15]]
    rows += [f"removed object {n}: {t} triangles" for n, t in list(d["removed"].items())[:15]]
    rows += [f"object {n}: {x} -> {y} triangles" for n, (x, y) in list(d["changed"].items())[:15]]
    rows.append(f"total lost by existing objects: {d['triangles_lost']}, total gained by new/other objects: {d['triangles_gained']}, geometry moved from one object to another: {d['geometry_moved']}")
    return "\n".join(rows)


def compare_renders(lab: Lab, before_png: Path, after_png: Path, criteria: str) -> dict[str, Any]:
    """A blind comparison, asked twice with the pictures in both orders; the answer counts only when the two agree."""
    import base64

    def b64(p: Path) -> str:
        return base64.b64encode(Path(p).read_bytes()).decode()

    imgs = {"before": b64(before_png), "after": b64(after_png)}
    votes = {}
    for order in (("before", "after"), ("after", "before")):
        prompt = (
            "Two renders of the same product, image A then image B. Which one better satisfies these criteria? Judge only what you see.\n"
            f"CRITERIA: {criteria}\nIf they are equivalent, answer same."
        )
        r = lab.ask("vision", prompt, PAIR_SCHEMA, images=[imgs[order[0]], imgs[order[1]]], max_tokens=800)
        better = {"A": order[0], "B": order[1], "same": "same"}[r["better"]]
        votes["|".join(order)] = {"better": better, "reason": r["reason"][:300]}
    picks = {v["better"] for v in votes.values()}
    consensus = picks.pop() if len(picks) == 1 else "unclear"
    return {"votes": votes, "consensus": consensus}


def measure(lab: Lab, dossier: dict[str, Any], hypothesis: dict[str, Any], experiment: dict[str, Any], trial: dict[str, Any], trial_dir: Path) -> dict[str, Any]:
    if not trial["result"]:
        return {"verdict": "refuted", "why": "no file came out of the experiment", "improved": False}
    after_blend = Path(trial["result"])
    after = probe(lab, after_blend, trial_dir / "probe_after.json", trial_dir)
    inv = invariants(dossier["structure"], after)
    changes = diff(dossier["structure"], after)
    judged = lab.ask(
        "text",
        "A change of method was tried on a copy of a delivered 3D file.\n"
        f"HYPOTHESIS: {hypothesis['claim']}\nPREDICTION if true: {experiment['prediction']}\nOBSERVABLE: {experiment['observable']}\n\n"
        f"WHAT REALLY CHANGED (computed from the files, by object name)\n{diff_text(changes)}\n\n"
        "Did the predicted change really happen, on the thing the hypothesis is about? A new object that is a copy of something already there, "
        "or an object that is only renamed, is NOT the predicted change. Answer prediction_met=true only if the numbers above show it. "
        "Write the explanation in French, citing the numbers.",
        VERDICT_SCHEMA, max_tokens=1500,
    )
    pics = {}
    before_png = render(lab, Path(dossier["blend"]), trial_dir / "render_before.png", trial_dir)
    after_png = render(lab, after_blend, trial_dir / "render_after.png", trial_dir)
    visual: dict[str, Any] = {"consensus": "not_rendered"}
    if before_png and after_png:
        crit = "; ".join(str(c) for c in (dossier["intent"].get("success_criteria") or [])) or "overall quality and readability of the scene"
        visual = compare_renders(lab, before_png, after_png, crit + ". The scene must stay complete: nothing missing, nothing broken.")
        pics = {"before": str(before_png), "after": str(after_png)}
    not_worse = visual["consensus"] in ("after", "same")
    # The model's yes is not enough. A restructuring must show that geometry moved; any other method must show a better picture.
    evidence = changes["geometry_moved"] if hypothesis.get("dimension") == "decomposition" else visual["consensus"] == "after"
    improved = bool(judged["prediction_met"] and inv["ok"] and not_worse and evidence)
    verdict = "adopted" if improved else ("rejected" if not inv["ok"] else "refuted" if not judged["prediction_met"] or not evidence else "rejected")
    return {"verdict": verdict, "improved": improved, "prediction_met": judged["prediction_met"], "explanation": judged["explanation"], "invariants": inv,
            "visual": visual, "renders": pics, "changes": changes, "evidence": evidence, "structure_after": after}


# ------------------------------------------------------------------ keep


def journal_path(home: str | Path) -> Path:
    return Path(home) / JOURNAL_FILE


def journal(home: str | Path, limit: int = 300) -> list[dict[str, Any]]:
    try:
        lines = journal_path(home).read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def record(home: str | Path, row: dict[str, Any]) -> None:
    with _LOCK, open(journal_path(home), "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def methods(home: str | Path) -> list[dict[str, Any]]:
    """Latest state of each method: a later `revoked` row cancels an adoption."""
    state: dict[str, dict[str, Any]] = {}
    for row in journal(home, 2000):
        mid = row.get("id")
        if not mid:
            continue
        if row.get("event") == "revoke" and mid in state:
            state[mid] = {**state[mid], "status": "revoked", "revoked_at": row.get("at"), "revoked_why": row.get("why", "")}
        elif row.get("event") == "trial":
            state[mid] = row
    return list(state.values())


def revoke(home: str | Path, method_id: str, why: str = "") -> None:
    """Reversibility: the method stops being offered to the planner. Its files and proofs stay."""
    record(home, {"event": "revoke", "id": method_id, "why": why, "at": _now()})


def brief(home: str | Path, text: str = "", limit: int = 4) -> str:
    """What the planner may read: adopted methods (and refuted ones, as warnings) close to the request. Empty when none."""
    wanted = _words(text)
    rows = []
    for m in methods(home):
        if m.get("status") not in ("adopted", "refuted"):
            continue
        score = len(wanted & _words(m.get("rule", "") + " " + m.get("domain", ""))) if wanted else 1
        if score or not wanted:
            rows.append((score, m))
    rows.sort(key=lambda x: -x[0])
    lines = []
    for _, m in rows[:limit]:
        tag = "METHOD THAT WORKED (proved on a real result)" if m["status"] == "adopted" else "METHOD REFUTED (do not retry as is)"
        lines.append(f"- {tag}: {m['rule']} [trial {m['id']}: {m.get('evidence_summary', '')[:200]}]")
    return "\n".join(lines)


def reflect(
    store: Any, artifacts: Any, ticket_id: str, lab: Lab, *, out_dir: Path | None = None, capabilities: list[str] | None = None,
    max_experiments: int = 1, max_steps: int = 5, log: Callable[[str], None] = lambda s: None,
) -> dict[str, Any]:
    """The whole loop on one delivered ticket. Returns the full report (also written as report.json)."""
    out = Path(out_dir or lab.home / LAB_DIR / ticket_id)
    out.mkdir(parents=True, exist_ok=True)
    log("observe")
    dossier = observe(store, artifacts, ticket_id, out, lab, capabilities=capabilities)
    (out / "dossier.json").write_text(json.dumps(dossier, ensure_ascii=False, indent=1), encoding="utf-8")
    log("look at the renders")
    seen = look(lab, dossier)
    (out / "seen.txt").write_text(seen, encoding="utf-8")
    prior = brief(lab.home, " ".join([dossier["ticket"]["title"], json.dumps(dossier["intent"], ensure_ascii=False)]))
    log("diagnose")
    diag = diagnose(lab, dossier, seen, prior)
    (out / "diagnosis.json").write_text(json.dumps(diag, ensure_ascii=False, indent=1), encoding="utf-8")
    report: dict[str, Any] = {"ticket": dossier["ticket"], "seen": seen, "diagnosis": diag, "trials": [], "at": _now(), "models": lab.models}
    for i, exp in enumerate(diag["experiments"][:max_experiments], 1):
        hyp = diag["hypotheses"][min(max(int(exp["hypothesis"]), 0), len(diag["hypotheses"]) - 1)]
        tdir = out / f"trial{i}"
        log(f"experiment {i}: {exp['change'][:80]}")
        trial = run_experiment(lab, dossier, exp, hyp, tdir, max_steps)
        log("measure")
        res = measure(lab, dossier, hyp, exp, trial, tdir)
        mid = f"mth_{ticket_id[-6:]}_{i}_{int(time.time())}"
        winning = next((s for s in reversed(trial["steps"]) if s["status"] == "ok"), None)
        row = {
            "event": "trial", "id": mid, "at": _now(), "ticket": ticket_id, "domain": dossier["intent"].get("description") or dossier["ticket"]["title"],
            "dimension": hyp["dimension"], "hypothesis": hyp["claim"], "change": exp["change"], "prediction": exp["prediction"], "rule": exp["rule"],
            "status": res["verdict"], "improved": res["improved"], "evidence_summary": res.get("explanation", "")[:400],
            "invariants": res.get("invariants"), "visual": (res.get("visual") or {}).get("consensus"), "dir": str(tdir),
        }
        if res["verdict"] == "adopted" and winning:  # the program that worked is kept with the method: it can be replayed
            mdir = lab.home / LAB_DIR / "methods" / mid
            mdir.mkdir(parents=True, exist_ok=True)
            (mdir / "program.py").write_text("\n\n# ---- next step ----\n".join(s["script"] for s in trial["steps"] if s["status"] == "ok"), encoding="utf-8")
            (mdir / "method.json").write_text(json.dumps(row, ensure_ascii=False, indent=1), encoding="utf-8")
            row["program"] = str(mdir / "program.py")
        record(lab.home, row)
        report["trials"].append({"experiment": exp, "hypothesis": hyp, "steps": [{k: v for k, v in s.items() if k != "file"} for s in trial["steps"]], "measure": {k: v for k, v in res.items() if k != "structure_after"}, "journal_id": mid})
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report
