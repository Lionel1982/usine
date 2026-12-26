"""photo.scene: read one photo on the human's terms, cut it into reusable elements, keep the scene for several styles.

The engine of the work is usine/scene.py (pure, tested). This file only plugs it to a ticket: the photo is an attachment
(artifact), the marks and comment are the owner's, the vision model is the factory's usual one (llm.ask_json).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import scene
from ..adapters.base import AdapterError, Result, RunContext
from ..contracts import Artifact
from . import artdir as AD
from .llm import ask_json


def _photo(ctx: RunContext) -> tuple[str, Any]:
    ids = ctx.inputs.get("photo") or ctx.inputs.get("image") or ctx.inputs.get("attachments") or []
    ids = ids if isinstance(ids, list) else [ids]
    for i in ids:
        a = ctx.artifacts.store.get(Artifact, i) if isinstance(i, str) else None
        if a is not None and a.name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            return a.name, ctx.artifacts.path(a)
    raise AdapterError("inputs.photo (or an image among the attachments) is required")


def read(ctx: RunContext) -> Result:
    """inputs: photo|attachments, mode (one_shot|deep), comment, focus [..], focus_notes {..}, styles [..], project_id."""
    name, path = _photo(ctx)
    mode = str(ctx.inputs.get("mode") or "deep")

    def ask(prompt: str, schema: dict[str, Any], images: list[str]) -> Any:
        return ask_json(ctx, "vision", prompt, schema, images=[AD.b64(images[0])])

    home = ctx.settings.home if ctx.settings is not None else ctx.state
    project_id = str(ctx.inputs.get("project_id") or "")
    if not project_id:  # a recipe step does not carry the project: it is the ticket's
        from ..contracts import Ticket

        tk = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
        project_id = str(getattr(tk, "project_id", "") or "")
    try:
        sc = scene.build(home, path, ask, project_id=project_id, mode=mode,
                         comment=str(ctx.inputs.get("comment") or ""), focus=ctx.inputs.get("focus") or [],
                         focus_notes=ctx.inputs.get("focus_notes") or {})
    except scene.CapabilityMissing as e:
        raise AdapterError(str(e)) from e
    outputs: dict[str, Any] = {"mode": mode, "elements": len(sc.get("elements", [])), "note": sc.get("note", "")}
    if mode == "deep":
        styles = ctx.inputs.get("styles") or ctx.params.get("styles") or list(scene.DEFAULT_STYLES)
        outputs["scene"] = ctx.save_json("scene/scene.json", sc).id
        variants = scene.style_variants(sc, styles, home=home)
        outputs["variants"] = ctx.save_json("scene/variants.json", variants).id
        for n, v in enumerate(variants, 1):  # one ready prompt per style, for the media.image steps of the recipe
            outputs[f"prompt_{n}"] = v["prompt"]
        outputs["scene_id"] = sc["id"]
    if mode == "deep" and ctx.inputs.get("model3d", True) is not False:
        cont = _plan_3d(ctx, sc, outputs)
        if cont:
            return Result(outputs=outputs, continuation=cont)
    ctx.log(f"photo.scene {name}: {outputs['elements']} element(s), mode {mode}")
    return Result(outputs=outputs)


def assemble3d(ctx: RunContext) -> Result:
    """inputs: scene (artifact id of scene.json), models {folder: artifact id of its GLB}. Places the finished models like the photo."""
    import json

    from .. import modeler, scene3d

    blender = modeler.blender_exe()
    if not blender:
        raise AdapterError("capacité manquante: Blender (assemblage 3D)")
    a = ctx.artifacts.store.get(Artifact, str(ctx.inputs.get("scene") or ""))
    if a is None:
        raise AdapterError("inputs.scene (the scene.json artifact of photo.scene) is required")
    sc = json.loads(ctx.artifacts.path(a).read_text(encoding="utf-8"))
    wanted: dict[str, Any] = dict(ctx.inputs.get("models") or {})
    for n, folder in (ctx.params.get("folders") or {}).items():  # recipe form: model_<n> = the output of the 3D step of element n
        wanted[folder] = ctx.inputs.get(f"model_{n}")
    glbs: dict[str, str] = {}
    for folder, val in wanted.items():
        ids = val.get("files") if isinstance(val, dict) else val
        for aid in ids if isinstance(ids, list) else [ids]:
            m = ctx.artifacts.store.get(Artifact, aid) if isinstance(aid, str) else None
            if m is not None and m.name.lower().endswith(".glb"):
                glbs[folder] = str(ctx.artifacts.path(m))
                break
    out = ctx.state / "scene_assembled.glb"
    try:
        rep = scene3d.assemble(blender, sc, glbs, out)
    except RuntimeError as e:
        raise AdapterError(str(e)) from e
    art = ctx.save_file("result/scene.glb", out, kind="file", mime="model/gltf-binary")
    ctx.save_json("scene/placement.json", rep)
    ctx.log(f"scene.assemble3d: {len(rep['placed'])} element(s) placed, missing models: {rep['missing']}")
    return Result(outputs={"glb": art.id, "placed": len(rep["placed"]), "missing": rep["missing"]})


def _plan_3d(ctx: RunContext, sc: dict[str, Any], outputs: dict[str, Any]) -> list[dict[str, Any]]:
    """Follow-up tasks: each chosen element is modelled ALONE (clean reference image, then the 3D workflow the modeler's evidence
    picks, never a named one), then everything is placed like the photo. What is left aside is written in the result."""
    from .. import lines, skills
    from .. import scene as S
    from ..contracts import new_id
    from .studio_media import list_workflows

    chosen, left = S.rank_for_3d(sc, int(ctx.params.get("max_3d") or S.MAX_3D_ELEMENTS))
    outputs["left_out_3d"] = left
    if not chosen:
        outputs["model3d"] = "no element to model"
        return []
    from .. import modeler

    rows = skills.journal(ctx.settings.home) if ctx.settings is not None else []
    w3 = lines._workflow_3d(list_workflows(), "", True, modeler.history(rows))
    if not w3:
        outputs["model3d"] = "capacité manquante: aucun workflow 3D utilisable, scène 3D non assemblée"
        return []
    field = lines.first_load_image(w3)
    home = ctx.settings.home if ctx.settings is not None else ctx.state
    tasks: list[dict[str, Any]] = []
    model_ids: list[str] = []
    folders: dict[str, str] = {}
    for n, p in enumerate(chosen, 1):
        crop = Path(home) / "scenes" / sc["id"] / p["folder"] / "crop.png"
        crop_art = ctx.save_file(f"scene/{p['folder']}/crop.png", crop, kind="file", mime="image/png")
        img = {"id": new_id("tsk"), "title": f"Référence propre de {p['folder']} (base 3D)", "capability": "media.image", "depends_on": [],
               "inputs": {"image": crop_art.id, "request": f"{p.get('label','')}: {p.get('description','')}"[:400]},
               "params": {"study_reference": True, "quality": "qualite", "count": 1,
                          "format": "portrait" if p["kind"] == "character" else "carre",
                          "suffix": "one single subject, fully visible, front view, plain white background, no shadow, no text"},
               "max_attempts": 2}
        mdl = {"id": new_id("tsk"), "title": f"Modèle 3D de {p['folder']}", "capability": "media.workflow", "depends_on": [img["id"]],
               "inputs": {"image": {"from_task": img["id"]}}, "params": {"workflow": w3["name"], "image_field": field}, "max_attempts": 2}
        tasks += [img, mdl]
        model_ids.append(mdl["id"])
        folders[str(n)] = p["folder"]
    asm = {"id": new_id("tsk"), "title": "Scène 3D assemblée comme sur la photo", "capability": "scene.assemble3d", "depends_on": model_ids,
           "inputs": {"scene": outputs["scene"], **{f"model_{n}": {"from_task": mid} for n, mid in enumerate(model_ids, 1)}},
           "params": {"folders": folders}, "max_attempts": 2}
    outputs["model3d"] = f"{len(chosen)} element(s) modelled, {len(left)} left aside"
    outputs["modelled_3d"] = [p["folder"] for p in chosen]
    return [*tasks, asm]
