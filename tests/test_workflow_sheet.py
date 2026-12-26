from usine import modeler

RECIPES = {"image": {}, "short-video": {}, "python-data-app": {}}


def _crop(src):
    return {"class_type": "ImageCropV2", "inputs": {"image": [src, 0], "crop_region": {"x": 0, "y": 0, "width": 512, "height": 512}}}


def test_a_workflow_that_cuts_its_one_image_in_quarters_needs_a_sheet_not_a_single_picture():
    graph = {"1": {"class_type": "LoadImage", "inputs": {"image": "sheet.png"}}, "2": _crop("1"), "3": _crop("1"), "4": _crop("1"), "5": _crop("1"),
             "9": {"class_type": "SaveGLB", "inputs": {}}}
    assert modeler.profile_of("3d_anything", graph)["needs_several_views"] is True


def test_the_name_with_underscores_counts_and_a_plain_one_image_workflow_does_not():
    plain = {"1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}}, "9": {"class_type": "SaveGLB", "inputs": {}}}
    assert modeler.profile_of("3d_pixal3d_multi_views", plain)["needs_several_views"] is True
    assert modeler.profile_of("3d_trellis2", plain)["needs_several_views"] is False

from usine import lines  # noqa: E402


def _w(name, needs=False, fields=None):
    return {"name": name, "title": name, "fields": fields or [{"key": "1.image", "node": "LoadImage"}],
            "profile": {"gives": "3d", "available": True, "needs_several_views": needs, "traits": ["textured"]}}


def test_multiview_never_enters_the_single_image_ranking_or_reference():
    single, multi = _w("3d_single"), _w("3d_plain_name", needs=True)
    assert [r["workflow"]["name"] for r in modeler.rank([single, multi], "une figurine de guerriere", True, [])] == ["3d_single"]
    assert modeler.best([multi], "une figurine de guerriere", True, []) is None


def test_a_graph_detected_multiview_gets_a_2x2_square_sheet_before_the_3d_step():
    single, multi = _w("3d_single"), _w("3d_plain_name", needs=True)
    r = lines.choose("une figurine de guerriere elfique", [], RECIPES, [single, multi])
    assert r.line == "model-3d" and r.workflow == "3d_plain_name"
    keys = [t["key"] for t in r.tasks]
    assert keys[:3] == ["image", "sheet", "model"]
    sheet = next(t for t in r.tasks if t["key"] == "sheet")
    assert sheet["capability"] == "media.image" and sheet["params"]["format"] == "carre"
    prompt = sheet["params"]["suffix"].lower()
    for required in ("2x2", "four equal quadrants", "top-left", "top-right", "bottom-left", "bottom-right",
                     "front", "back", "left side", "right side", "whole character from head to toe", "midline", "cut into its four quadrants"):
        assert required in prompt, required
    assert "side by side" not in prompt


def test_a_sheet_first_workflow_still_works_when_it_is_the_only_3d_option():
    r = lines.choose("une figurine de guerriere elfique", [], RECIPES, [_w("3d_only_multiview", needs=True)])
    assert r.line == "model-3d" and [t["key"] for t in r.tasks][:3] == ["image", "sheet", "model"]
