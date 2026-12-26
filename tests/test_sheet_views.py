"""26/12: the 4-view turnaround sheet is composed from four separate pictures, so the grid is exact and the views differ."""
from PIL import Image, ImageDraw

from usine import start_image as SI


def _fig(path, w, h, color):
    im = Image.new("RGB", (640, 900), "white")
    ImageDraw.Draw(im).rectangle((320 - w // 2, 450 - h // 2, 320 + w // 2, 450 + h // 2), fill=color)
    im.save(path)
    return path


def test_composed_sheet_is_a_clean_2x2_grid_whatever_the_views_framing(tmp_path):
    views = {"front": _fig(tmp_path / "f.png", 200, 700, "red"), "back": _fig(tmp_path / "b.png", 220, 500, "blue"),
             "left": _fig(tmp_path / "l.png", 120, 800, "green"), "right": _fig(tmp_path / "r.png", 130, 600, "black")}
    out = SI.compose_sheet(views, tmp_path / "sheet.png")
    assert SI.sheet_problems(out) == []
    im = Image.open(out)
    assert im.size == (1024, 1024)
    assert im.getpixel((256, 256)) == (255, 0, 0)       # front: top-left
    assert im.getpixel((768, 256)) == (0, 0, 255)       # back: top-right
    assert im.getpixel((256, 768)) == (0, 128, 0)       # left: bottom-left
    assert im.getpixel((768, 768)) == (0, 0, 0)         # right: bottom-right


def test_views_alike_sees_a_repeated_picture_and_not_two_different_ones(tmp_path):
    a = _fig(tmp_path / "a.png", 200, 700, "red")
    same = _fig(tmp_path / "s.png", 200, 700, "red")
    other = _fig(tmp_path / "o.png", 400, 300, "blue")
    assert SI.views_alike(a, same)
    assert not SI.views_alike(a, other)


def test_a_row_of_figures_never_enters_a_workflow_as_it_is(tmp_path):
    """26/12 (FIG25): four figures in one picture went to a one-picture workflow, which modelled the four of them."""
    from types import SimpleNamespace

    from PIL import Image, ImageDraw

    from usine.builtins import studio_media as M

    row = Image.new("RGB", (1024, 512), "white")
    d = ImageDraw.Draw(row)
    for i, x in enumerate((100, 350, 600, 850)):
        d.rectangle((x - 40, 60, x + 40, 450), fill=("red", "blue", "green", "black")[i])
    row.save(tmp_path / "row.png")
    ctx = SimpleNamespace(workdir=tmp_path, log=lambda *_: None)
    out = M._single_figure(ctx, tmp_path / "row.png", "3d_pixal3d_trellis2_image_to_model")
    assert out != tmp_path / "row.png"
    assert len(SI.figure_bands(out)) == 1
    assert Image.open(out).getpixel((Image.open(out).width // 2, 250)) == (255, 0, 0)  # the first (front) one
    # a clean 2x2 sheet going to a multi-view workflow is left alone; the same picture going to a one-picture workflow is cut
    sheet = tmp_path / "sheet.png"
    s = Image.new("RGB", (1024, 1024), "white")
    d = ImageDraw.Draw(s)
    for x, y in ((180, 100), (690, 100), (180, 610), (690, 610)):
        d.rectangle((x, y, x + 150, y + 300), fill="black")
    s.save(sheet)
    assert M._single_figure(ctx, sheet, "3d_pixal3d_multi_views") == sheet
