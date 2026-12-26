"""24/12 : l'image de depart d'une figure est regardee avant la 3D ; au plus deux nouvelles images, jamais de blocage."""

from pathlib import Path
from types import SimpleNamespace

from usine import start_image as SI

DYNAMIC = ("POSE dynamique mais stable (pas debout fig\u00e9 comme un balai), poids du corps sur une jambe, l'autre genou fl\u00e9chi")
STRAIGHT = "une guerri\u00e8re en pose droite, de face, bras le long du corps, pose neutre"


def _ctx(meta=None, params=None):
    store = SimpleNamespace(meta_get=lambda k: (meta or {}).get(k))
    return SimpleNamespace(params=params or {}, artifacts=SimpleNamespace(store=store), log=lambda *_: None)


def _seen(**kw):
    base = {"whole_body": True, "legs": 2, "feet_visible": 2, "arms": 2, "legs_crossed_or_overlapping": False, "pose": "relaxed"}
    base.update(kw)
    return base


def test_the_pose_asked_is_read_from_the_request():
    assert SI.pose_asked(DYNAMIC) == "dynamic"          # « pas fig\u00e9 comme un balai » est une pose vivante, pas une pose droite
    assert SI.pose_asked(STRAIGHT) == "straight"
    assert SI.pose_asked("une figurine de chevalier") == "free"


def test_a_straight_pose_is_never_refused_for_its_pose():
    seen = SI.inspect(_ctx(), Path("x.png"), ask=lambda *a, **k: _seen(pose="stiff_upright"))
    assert SI.defects(seen, "straight") == [] and SI.defects(seen, "free") == []
    assert [t for _, t in SI.defects(seen, "dynamic")] == ["the pose is stiff and upright like a broom, a lively pose was asked"]


def test_cut_off_crossed_or_extra_limbs_are_defects_whatever_the_pose():
    seen = SI.inspect(_ctx(), Path("x.png"), ask=lambda *a, **k: _seen(whole_body=False, legs=3, legs_crossed_or_overlapping=True, feet_visible=1))
    texts = " | ".join(t for _, t in SI.defects(seen, "free"))
    assert "not whole" in texts and "more limbs" in texts and "crosses" in texts


def test_at_most_two_new_pictures_then_the_best_goes_on_with_its_defects():
    answers = iter([_seen(pose="stiff_upright"), _seen(pose="stiff_upright", legs_crossed_or_overlapping=True), _seen(pose="stiff_upright")])
    made = []

    def regen(extra):
        made.append(extra)
        return [Path(f"img{len(made) + 1}.png")]

    files, rec = SI.gate(_ctx(), [Path("img1.png")], regen, DYNAMIC, ask=lambda *a, **k: next(answers))
    assert len(made) == 2 and all("lively stable pose" in m or "legs clearly apart" in m for m in made)
    assert rec["kept_attempt"] == 1 and files == [Path("img1.png")]  # equal or worse pictures: the first one stays
    assert rec["defects_kept"] and len(rec["attempts"]) == 3


def test_a_better_second_picture_is_kept_and_a_good_first_one_makes_no_new_picture():
    seq = iter([_seen(pose="stiff_upright"), _seen(pose="dynamic")])
    files, rec = SI.gate(_ctx(), [Path("a.png")], lambda extra: [Path("b.png")], DYNAMIC, ask=lambda *a, **k: next(seq))
    assert files == [Path("b.png")] and rec["kept_attempt"] == 2 and rec["defects_kept"] == []
    files, rec = SI.gate(_ctx(), [Path("a.png")], lambda extra: 1 / 0, STRAIGHT, ask=lambda *a, **k: _seen(pose="stiff_upright"))
    assert files == [Path("a.png")] and rec["defects_kept"] == []


def test_a_vision_model_that_does_not_answer_never_blocks():
    def silent(*a, **k):
        raise RuntimeError("no model")

    files, rec = SI.gate(_ctx(), [Path("a.png")], lambda extra: [Path("b.png")], DYNAMIC, ask=silent)
    assert files == [Path("a.png")] and rec is None


def test_it_is_off_until_the_meta_says_on_and_only_for_a_figure_going_to_3d():
    params = {"suffix": "single object, full body, front view, centered"}
    goal = "cree un personnage de guerriere"
    assert not SI.enabled(_ctx(), goal)
    assert SI.enabled(_ctx({"start_image.check": "on"}, params), goal)
    assert not SI.enabled(_ctx({"start_image.check": "on"}, {}), goal)
    assert not SI.enabled(_ctx({"start_image.check": "on"}, params), "un phare sur une falaise")
    assert not SI.enabled(_ctx({"start_image.check": "on"}, {**params, "start_image_check": False}), goal)


# --- 24/12, 12h : une planche de trois vues ne part jamais en 3D comme image de depart -------------------------------------


def _picture(path, figures, prop=False):
    """A white picture 600x400 with a dark 'figure' (body + head) at each given centre (fraction of the width)."""
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (600, 400), (255, 255, 255))
    d = ImageDraw.Draw(im)
    for cx in figures:
        x = int(cx * 600)
        d.rectangle((x - 40, 120, x + 40, 380), fill=(90, 90, 90))
        d.ellipse((x - 25, 30, x + 25, 110), fill=(90, 90, 90))
    if prop:  # a small sword apart from the body: a prop, not a figure
        d.rectangle((int(figures[0] * 600) + 80, 150, int(figures[0] * 600) + 86, 300), fill=(90, 90, 90))
    im.save(path)
    return path


def test_a_sheet_of_three_views_is_three_figures_and_one_figure_is_one(tmp_path):
    assert len(SI.figure_bands(_picture(tmp_path / "a.png", [0.5]))) == 1
    assert len(SI.figure_bands(_picture(tmp_path / "b.png", [0.17, 0.5, 0.83]))) == 3
    assert len(SI.figure_bands(_picture(tmp_path / "c.png", [0.5], prop=True))) == 1


def test_only_one_pose_of_the_sketch_sheet_goes_to_the_final_picture(tmp_path):
    from PIL import Image

    sheet = _picture(tmp_path / "sheet.png", [0.17, 0.5, 0.83])
    one = SI.pick_panel(sheet, _ctx(params={}))
    assert one != sheet and len(SI.figure_bands(one)) == 1
    assert Image.open(one).size[0] == Image.open(one).size[1]          # square, the figure keeps its whole height
    single = _picture(tmp_path / "single.png", [0.5])
    assert SI.pick_panel(single, _ctx(params={})) == single            # nothing to cut


def test_several_figures_make_one_new_picture_then_the_largest_is_cut_out_and_nothing_blocks(tmp_path):
    sheet = _picture(tmp_path / "sheet.png", [0.17, 0.5, 0.83])
    asked = []

    def regen(extra):
        asked.append(extra)
        return [sheet]                                                  # the model made a sheet again

    files, rec = SI.figure_guard(_ctx(), [sheet], regen)
    assert len(asked) == SI.FIGURE_RETRIES and "ONE single character" in asked[0]
    assert rec["cut_to_one_figure"] and rec["figures_seen"] == [3, 3]
    assert len(SI.figure_bands(files[0])) == 1                          # what goes to the 3D is one large figure

    good = _picture(tmp_path / "good.png", [0.5])
    files, rec = SI.figure_guard(_ctx(), [sheet], lambda e: [good])
    assert files == [good] and rec["figures_seen"] == [3, 1] and "cut_to_one_figure" not in rec

    files, rec = SI.figure_guard(_ctx(), [good], lambda e: 1 / 0)        # a single figure: no new picture is asked
    assert files == [good] and rec["figures_seen"] == [1]


def test_the_figure_guard_is_for_figures_going_to_3d_only():
    suffix = "one single character, the whole body fully visible, full body, plain white background"
    assert SI.figure_guard_on(_ctx(params={"suffix": suffix}), "une jeune aventurière fantasy")
    assert not SI.figure_guard_on(_ctx(params={"suffix": suffix, "figure_guard": False}), "une jeune aventurière fantasy")
    assert not SI.figure_guard_on(_ctx(params={"suffix": suffix}), "un phare sur une falaise")
    assert not SI.figure_guard_on(_ctx(params={}), "une jeune aventurière fantasy")
