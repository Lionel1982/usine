"""26/12: the mechanical image checks of the delivery contract exist for real (no model)."""

import random

from PIL import Image, ImageDraw

from usine import imagechecks as C


def _noise(w, h, seed=1):
    rnd = random.Random(seed)
    img = Image.new("RGB", (w, h))
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(w * h)])
    return img


def _sprite(w=160, h=160):
    """A detailed subject on a transparent background."""
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    img.paste(_noise(80, 100).convert("RGBA"), (40, 30))
    return img


def test_a_clean_sprite_passes():
    r = C.inspect(_sprite(), "sprite")
    assert r["ok"], r["problems"]


def test_a_painted_checkerboard_is_found():
    img = Image.new("RGB", (256, 256))
    d = ImageDraw.Draw(img)
    for y in range(0, 256, 16):
        for x in range(0, 256, 16):
            v = 235 if (x // 16 + y // 16) % 2 == 0 else 190
            d.rectangle([x, y, x + 15, y + 15], fill=(v, v, v))
    img.paste(_noise(80, 80), (88, 88))
    r = C.check_painted_checkerboard(img)
    assert not r["ok"] and r["corners"] >= 2
    assert C.check_painted_checkerboard(_noise(256, 256))["ok"]  # noise is not a checkerboard
    assert C.check_painted_checkerboard(Image.new("RGB", (256, 256), (255, 255, 255)))["ok"]


def test_a_sheet_of_poses_is_not_one_sprite():
    img = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    for x, y in ((10, 10), (110, 10), (10, 110), (110, 110)):
        img.paste(_noise(80, 80).convert("RGBA"), (x, y))
    r = C.check_sheet_grid(img)
    assert not r["ok"] and r["columns"] == 2 and r["rows"] == 2
    assert C.check_sheet_grid(_sprite())["ok"]


def test_an_upscaled_picture_is_found():
    small = _noise(40, 40)
    up = small.resize((320, 320), Image.LANCZOS)  # a bilinear 8x gives 0.85: the check prefers a missed case to a false alarm
    assert not C.check_upscaled_blur(up)["ok"]
    assert C.check_upscaled_blur(_noise(320, 320))["ok"]


def test_plain_background_and_size():
    plain = Image.new("RGB", (200, 200), (255, 255, 255))
    plain.paste(_noise(60, 60), (70, 70))
    assert C.check_flat_background(plain)["ok"]
    assert not C.check_flat_background(_noise(200, 200))["ok"]
    assert not C.check_size(Image.new("RGB", (8, 8)), (16, 16))["ok"]
    assert not C.check_alpha(Image.new("RGB", (32, 32)), True)["ok"]
    assert not C.check_alpha(Image.new("RGBA", (32, 32), (0, 0, 0, 255)), True)["ok"]
