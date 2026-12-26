from PIL import Image, ImageDraw

from usine import start_image as SI


def _sheet(tmp_path, boxes):
    im = Image.new("RGB", (1024, 1024), "white")
    d = ImageDraw.Draw(im)
    for b in boxes:
        d.rectangle(b, fill=(120, 60, 60))
    p = tmp_path / "s.png"
    im.save(p)
    return p


def test_four_views_in_a_two_by_two_grid_pass(tmp_path):
    boxes = [(x + 190, y + 60, x + 320, y + 450) for x, y in ((0, 0), (512, 0), (0, 512), (512, 512))]
    assert SI.sheet_problems(_sheet(tmp_path, boxes)) == []


def test_four_figures_in_a_row_are_caught_before_the_3d(tmp_path):
    boxes = [(40 + i * 250, 80, 150 + i * 250, 940) for i in range(4)]  # FIG10, 26/12: one row of four tall figures
    assert any("horizontal middle" in p for p in SI.sheet_problems(_sheet(tmp_path, boxes)))


def test_a_bad_sheet_is_drawn_again_with_the_grid_rule_then_the_good_one_is_kept(tmp_path):
    class Ctx:
        params = {"suffix": "character turnaround reference sheet"}

        def log(self, *_):
            pass

    bad = _sheet(tmp_path, [(40 + i * 250, 80, 150 + i * 250, 940) for i in range(4)])
    sub = tmp_path / "g"
    sub.mkdir()
    good = _sheet(sub, [(x + 190, y + 60, x + 320, y + 450) for x, y in ((0, 0), (512, 0), (0, 512), (512, 512))])
    asked = []
    files, rec = SI.sheet_guard(Ctx(), [bad], lambda extra: asked.append(extra) or [good])
    assert files == [good] and rec["remaining"] == [] and "2x2" in asked[0] and SI.sheet_guard_on(Ctx())