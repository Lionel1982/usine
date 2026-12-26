from usine.builtins.planner import _repair_multiview_source


def task(i, cap, title, source=None):
    value = {"id": i, "capability": cap, "title": title, "inputs": {}}
    if source:
        value["inputs"]["glb"] = {"from_task": source}
    return value


def test_glb_correction_png_keeps_original_glb():
    model = task("m", "media.workflow", "Production du modèle 3D")
    correction = task("c", "media.workflow", "Correction locale", "m")
    render = task("r", "render.multiview", "Rendu multi-angle", "c")
    _repair_multiview_source([model, correction, render])
    assert render["inputs"]["glb"] == {"from_task": "m"}


def test_multiple_glbs_preserve_explicit_dependency():
    first = task("m1", "media.workflow", "Premier modèle 3D")
    second = task("m2", "media.workflow", "Second modèle 3D")
    render = task("r", "render.multiview", "Rendu multi-angle", "m1")
    _repair_multiview_source([first, second, render])
    assert render["inputs"]["glb"] == {"from_task": "m1"}


def test_png_without_glb_is_left_for_explicit_runtime_failure():
    image = task("i", "media.image", "Concept art")
    render = task("r", "render.multiview", "Rendu multi-angle", "i")
    _repair_multiview_source([image, render])
    assert render["inputs"]["glb"] == {"from_task": "i"}


def test_image_correction_never_replaces_3d_reference():
    model = task("m", "media.workflow", "Production du modèle 3D")
    image_fix = task("c", "media.image", "Correction de texture", "m")
    render = task("r", "render.multiview", "Rendu multi-angle", "m")
    _repair_multiview_source([model, image_fix, render])
    assert render["inputs"]["glb"] == {"from_task": "m"}
