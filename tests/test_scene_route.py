from usine import lines
from usine.builtins import planner


def test_a_photo_and_a_complete_scene_go_to_the_scene_recipe():
    r = lines.choose("A partir de cette photo, genere une scene complete dans trois styles, ET une scene 3D",
                     [{"name": "dragon.png"}], recipes={"image": {}, "scene-from-photo": {}})
    assert r.line == "scene" and r.recipe == "scene-from-photo" and r.sure


def test_without_a_photo_or_without_the_words_nothing_changes():
    assert lines.choose("une scene complete", [], recipes={"scene-from-photo": {}}).line != "scene"
    assert lines.choose("modele 3d de cette figurine", [{"name": "a.png"}], recipes={"scene-from-photo": {}}).line == "model-3d"


def test_the_recipe_is_wired():
    rec = planner.load_recipes()["scene-from-photo"]
    keys = [t["key"] for t in rec["tasks"]]
    assert keys[0] == "scene" and set(keys) >= {"style1", "style2", "style3", "deliver"}
    for t in rec["tasks"]:
        for d in t.get("depends_on", []):
            assert d in keys
