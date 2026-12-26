import json

import pytest
from PIL import Image

from usine import continuity, scene


def _photo(tmp_path):
    p = tmp_path / "photo.png"
    img = Image.new("RGB", (400, 300), (30, 80, 30))
    for x in range(40, 140):
        for y in range(60, 260):
            img.putpixel((x, y), (200, 40, 40))
    img.save(p)
    return p


def _fake(calls=None):
    def ask(prompt, schema, images):
        if calls is not None:
            calls.append(prompt)
        return {"elements": [
            {"kind": "character", "label": "Lea", "description": "red jacket", "position": "left", "bbox": [100, 200, 350, 870]},
            {"kind": "character", "label": "Max", "description": "blue hat", "position": "right", "bbox": [600, 200, 850, 870]},
            {"kind": "object", "label": "lamp", "description": "tall lamp", "position": "far right", "bbox": [900, 100, 960, 500]},
            {"kind": "animal", "label": "dog", "description": "brown", "bbox": [1, 1, 2, 2]},
        ], "setting": "green meadow", "lighting": "soft morning light from the left", "layout": "two people side by side"}
    return ask


def test_one_shot_analyses_nothing(tmp_path):
    called = []
    r = scene.analyze(_photo(tmp_path), _fake(called), mode="one_shot")
    assert r["elements"] == [] and not called


def test_deep_without_marks_takes_everything_and_says_so(tmp_path):
    r = scene.analyze(_photo(tmp_path), _fake(), mode="deep")
    assert r["auto_all"] and r["note"] and [e["label"] for e in r["elements"]] == ["Lea", "Max", "lamp"]


def test_focus_restricts_what_is_kept_and_words_reach_the_model(tmp_path):
    calls = []
    r = scene.analyze(_photo(tmp_path), _fake(calls), comment="la fille de gauche compte", focus=["all_characters"],
                      focus_notes={"all_characters": "celle de gauche"})
    assert [e["label"] for e in r["elements"]] == ["Lea", "Max"]  # lamp not asked; the 1-unit dog box is unusable
    assert "la fille de gauche compte" in calls[0] and "celle de gauche" in calls[0]


def test_cut_files_and_memory(tmp_path):
    home, photo = tmp_path / "home", _photo(tmp_path)
    s = scene.build(home, photo, _fake(), project_id="p1", comment="x", focus=["all_characters", "objects", "background"])
    d = home / "scenes" / s["id"]
    assert (d / "personnage-1" / "crop.png").is_file() and (d / "personnage-2" / "fiche.json").is_file()
    assert (d / "objet-1" / "crop.png").is_file() and (d / "decor" / "crop.png").is_file()
    assert json.loads((d / "scene.json").read_text(encoding="utf-8"))["setting"] == "green meadow"
    mem = continuity.Memory(home, "p1").load()
    assert {e["name"] for e in mem["entities"]} == {"Lea", "Max", "lamp"}
    assert all(e["references"][0]["validator"] == "owner" for e in mem["entities"])


def test_vision_failure_is_a_clear_missing_capability(tmp_path):
    def boom(*a):
        raise RuntimeError("no model")
    with pytest.raises(scene.CapabilityMissing, match="capacité manquante"):
        scene.analyze(_photo(tmp_path), boom, comment="x", focus=["objects"])


def test_styles_keep_the_same_scene(tmp_path):
    home = tmp_path / "home"
    s = scene.build(home, _photo(tmp_path), _fake(), comment="x", focus=["all_characters"])
    v = scene.style_variants(s, ["anime", "watercolor"], home=home)
    assert v[0]["scene"] == v[1]["scene"] and v[0]["seed"] == v[1]["seed"] and v[0]["references"] == v[1]["references"]
    assert v[0]["prompt"] != v[1]["prompt"] and "anime" in v[0]["prompt"]


def test_deep_without_marks_tells_the_model_to_list_everything(tmp_path):
    calls = []
    scene.analyze(_photo(tmp_path), _fake(calls), mode="deep")
    assert "EVERY distinct" in calls[0] and "must NOT be empty" in calls[0]
