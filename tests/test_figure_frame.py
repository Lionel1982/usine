"""The picture a figurine is made from: portrait, whole body, the pose of the request (24/12)."""

from usine.builtins import planner

REQ = "Cree une figurine 3D imprimable, corps entier visible, une main sur la hanche, jambe dehanchee"


def img(fmt="carre", suffix="single object, full body, front view, centered, plain white background, no shadow, no text"):
    return {"capability": "media.image", "params": {"format": fmt, "suffix": suffix}}


def test_a_full_body_subject_gets_a_portrait_frame_and_its_pose():
    tasks = [img()]
    planner._frame_full_body(tasks, REQ)
    p = tasks[0]["params"]
    assert p["format"] == "portrait" and "not a stiff" in p["suffix"] and "feet" in p["suffix"]


def test_other_requests_are_left_alone():
    tasks = [img()]
    planner._frame_full_body(tasks, "Cree un vase en ceramique")
    assert tasks[0]["params"]["format"] == "carre"


def test_a_picture_that_is_not_about_the_whole_body_keeps_its_suffix():
    tasks = [img(suffix="icon, flat colours")]
    planner._frame_full_body(tasks, REQ)
    assert tasks[0]["params"]["suffix"] == "icon, flat colours"



def test_a_request_naming_concept_art_png_gets_that_exact_deliverable_name():
    """25/12: the deliverables say 'concept_art.png' (underscore); the helper only matched 'concept art', so the retained
    image stayed image_1.png and the judge rightly reported concept_art.png missing."""
    raw = [
        {"key": "image", "title": "i", "capability": "media.image", "inputs": {"request": "{request}"}, "params": {}},
        {"key": "model", "title": "m", "capability": "media.workflow", "inputs": {"image": {"from": "image"}}, "params": {}},
    ]
    out = planner._with_sketches(raw, "Fais 3 esquisses, puis le concept_art.png final, puis le modele 3D")
    assert out[1]["params"]["save_as"] == "result/concept_art"
    assert "concept art" in out[1]["title"].lower()

def test_a_request_for_sketches_gets_a_sketch_sheet_before_the_picture():
    raw = [
        {"key": "image", "title": "i", "capability": "media.image", "inputs": {"request": "{request}"}, "params": {"format": "carre"}},
        {"key": "model", "title": "m", "capability": "media.workflow", "inputs": {"image": {"from": "image"}}, "params": {}},
    ]
    out = planner._with_sketches(raw, "Commence par 2-3 esquisses, puis un concept art, puis le modele 3D")
    assert [t["key"] for t in out] == ["sketches", "image", "model"]
    assert out[0]["params"]["sketch_sheet"] is True and out[0]["params"]["save_as"] == "result/esquisses"
    assert out[1]["depends_on"] == ["sketches"] and out[1]["inputs"]["image"] == {"from": "sketches"}
    assert out[1]["params"]["from_sketches"] is True and out[1]["params"]["save_as"] == "result/concept_art"
    assert out[2]["inputs"] == {"image": {"from": "image"}}  # 3D still consumes the retained concept art
    assert len(raw) == 2 and "depends_on" not in raw[0]  # the route's own tasks are not mutated
    assert planner._with_sketches(raw, "Cree un vase") is raw


def test_the_sketch_sheet_is_a_multiview_turnaround():
    """25/12 : les esquisses doivent montrer le sujet sous plusieurs ANGLES de vue, pas seulement plusieurs poses."""
    raw = [{"key": "image", "title": "i", "capability": "media.image", "inputs": {"request": "{request}"}, "params": {"format": "carre"}}]
    out = planner._with_sketches(raw, "Commence par 2-3 esquisses, puis un concept art, puis le modele 3D")
    suf = out[0]["params"]["suffix"].lower()
    assert "front view" in suf and "side view" in suf and "back view" in suf and "three-quarter" in suf
