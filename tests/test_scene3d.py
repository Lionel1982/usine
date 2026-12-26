from usine import scene3d


def _scene():
    return {"pieces": [
        {"folder": "personnage-1", "kind": "character", "bbox_1000": [100, 200, 300, 900]},
        {"folder": "personnage-2", "kind": "character", "bbox_1000": [600, 300, 800, 800]},
        {"folder": "objet-1", "kind": "object", "bbox_1000": [900, 500, 960, 700]},
        {"folder": "decor", "kind": "background"}]}


def test_plan_places_by_photo_and_scales_once():
    p = scene3d.plan(_scene(), {"personnage-1": "a.glb", "personnage-2": "b.glb", "objet-1": "c.glb", "x-9": "z.glb"})
    by = {i["folder"]: i for i in p["items"]}
    assert by["personnage-1"]["height_m"] == 1.7  # the tallest character
    assert abs(by["personnage-2"]["height_m"] - 1.7 * 500 / 700) < 0.01
    assert by["personnage-1"]["x"] < 0 < by["personnage-2"]["x"]  # left stays left
    assert by["personnage-1"]["y"] > by["personnage-2"]["y"] - 5 and by["personnage-1"]["y"] <= 0
    assert p["missing"] == ["x-9"]


def test_no_matching_model_is_a_clear_error(tmp_path):
    import pytest

    with pytest.raises(RuntimeError, match="no model"):
        scene3d.assemble("blender", _scene(), {"zzz": "a.glb"}, tmp_path / "s.glb")


def test_cap_keeps_characters_first_then_the_biggest_and_says_what_is_left():
    from usine import scene

    sc = {"pieces": [
        {"folder": "objet-1", "kind": "object", "label": "lamp", "bbox_1000": [0, 0, 500, 500]},
        {"folder": "personnage-1", "kind": "character", "bbox_1000": [0, 0, 100, 100]},
        {"folder": "personnage-2", "kind": "character", "bbox_1000": [0, 0, 300, 300]},
        {"folder": "animal-1", "kind": "animal", "bbox_1000": [0, 0, 50, 50]},
        {"folder": "decor", "kind": "background"}]}
    chosen, left = scene.rank_for_3d(sc, 3)
    assert [p["folder"] for p in chosen] == ["personnage-2", "personnage-1", "animal-1"]
    assert left == [{"folder": "objet-1", "label": "lamp", "why": "over the cap of 3 modelled element(s)"}]
    assert scene.rank_for_3d(sc, 0)[0] == []


def test_an_object_as_wide_as_the_picture_is_the_setting_not_an_element():
    from usine import scene

    sc = {"pieces": [
        {"folder": "animal-1", "kind": "animal", "bbox_1000": [0, 31, 1000, 967]},
        {"folder": "objet-2", "kind": "object", "label": "Mountains", "bbox_1000": [0, 337, 1000, 800]},
        {"folder": "objet-1", "kind": "object", "label": "Moon", "bbox_1000": [345, 75, 610, 337]}]}
    chosen, left = scene.rank_for_3d(sc, 3)
    assert [p["folder"] for p in chosen] == ["animal-1", "objet-1"]
    assert left[0]["folder"] == "objet-2" and "setting" in left[0]["why"]
