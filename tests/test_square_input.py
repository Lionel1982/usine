"""24/12 (FIG01 v3b): the Hunyuan 2.1 graph reads its picture through CLIPVisionEncode crop=center, so a tall full-body picture
lost its head and feet and the 3D model came out headless with legs cut at the calves. What is tested here: the loaders whose
picture goes through a centre crop are found; the picture is completed to a square with its own background before it is sent;
a graph without centre crop is left alone."""

import json

from PIL import Image

from usine.builtins import studio_media as M


def graph(crop):
    return {
        "2": {"class_type": "LoadImage", "inputs": {"image": "old.png"}},
        "5": {"class_type": "ImageScale", "inputs": {"image": ["2", 0], "width": 512}},
        "9": {"class_type": "CLIPVisionEncode", "inputs": {"image": ["5", 0], "crop": crop}},
        "7": {"class_type": "LoadImage", "inputs": {"image": "other.png"}},
    }


def test_the_loader_feeding_a_centre_crop_is_found_even_through_other_nodes():
    assert M._square_nodes(graph("center")) == {"2"}
    assert M._square_nodes(graph("none")) == set()


def test_a_tall_picture_becomes_a_square_with_its_background_and_nothing_cut(tmp_path):
    src = tmp_path / "grande.png"
    im = Image.new("RGB", (765, 1340), (250, 250, 250))
    im.paste((200, 0, 0), (300, 0, 465, 1340))  # a subject that touches the top and the bottom
    im.save(src)
    sq = Image.open(M.squared(src, tmp_path / "carres"))
    assert sq.size[0] == sq.size[1] and sq.size[0] >= 1340
    assert sq.getpixel((2, 2)) == (250, 250, 250)  # its own background
    c = sq.size[0] // 2
    assert sq.getpixel((c, 0 + (sq.size[0] - 1340) // 2 + 3)) == (200, 0, 0)  # the top of the subject is kept
    assert sq.getpixel((c, sq.size[0] - (sq.size[0] - 1340) // 2 - 4)) == (200, 0, 0)  # and its bottom


def test_a_small_subject_in_a_wide_picture_is_cropped_so_that_it_fills_the_square(tmp_path):
    src = tmp_path / "large.png"
    im = Image.new("RGB", (1352, 768), (212, 212, 212))
    im.paste((180, 20, 20), (640, 30, 760, 740))  # a standing figure, 120 x 710 in a 16:9 canvas
    im.save(src)
    sq = Image.open(M.squared(src, tmp_path / "carres"))
    assert sq.size[0] == sq.size[1] and sq.size[0] < 900  # not a 1352 square with a tiny figure in it
    reds = sum(1 for x in range(0, sq.size[0], 4) for y in range(0, sq.size[1], 4) if sq.getpixel((x, y)) == (180, 20, 20))
    assert reds * 16 > 0.10 * sq.size[0] ** 2  # the subject fills a good share of the square


def test_an_already_square_picture_with_a_full_subject_is_untouched(tmp_path):
    src = tmp_path / "carre.png"
    Image.new("RGB", (512, 512), (10, 200, 10)).save(src)
    assert M.squared(src, tmp_path / "carres") == src


def test_build_workflow_asks_for_the_squared_picture_only_where_a_centre_crop_needs_it(tmp_path, monkeypatch):
    f = tmp_path / "w.api.json"
    f.write_text(json.dumps(graph("center")), encoding="utf-8")
    monkeypatch.setattr(M, "list_workflows", lambda: [{"name": "w", "file": str(f), "fields": []}])
    asked = []

    def to_input(v, square=False):
        asked.append((v, square))
        return f"in_{v}"

    g = M.build_workflow("w", {"2.image": "a.png", "7.image": "b.png"}, to_input, vary_seeds=False)
    assert ("a.png", True) in asked and ("b.png", False) in asked
    assert g["2"]["inputs"]["image"] == "in_a.png"
    # a callable that knows nothing about squares (older callers, tests) still works
    g = M.build_workflow("w", {"2.image": "a.png"}, lambda v: f"x_{v}", vary_seeds=False)
    assert g["2"]["inputs"]["image"] == "x_a.png"