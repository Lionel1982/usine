"""Mechanical checks on an image, without any model (Pillow only).

Taken back from the delivery-contract branch (26/12): the contract named these detectors but none was ever written.
Each function answers one question and returns a plain dict ``{"ok": bool, "detail": str, ...measures}``: nothing here
judges beauty. They catch what image models do wrong over and over: a checkerboard "transparency" painted into the pixels,
a sprite that is really a sheet of several poses, a busy background where a plain one was asked, a picture that was
upscaled from something small, a missing alpha channel.
"""

from __future__ import annotations

from typing import Any

from PIL import Image, ImageChops, ImageStat

PATCH = 128  # corner patch used to look for a painted checkerboard


def _rgb(img: Image.Image) -> Image.Image:
    return img.convert("RGB")


def _mean_diff(a: Image.Image, b: Image.Image) -> float:
    return float(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])


def check_alpha(img: Image.Image, required: bool = True) -> dict[str, Any]:
    """The image has a transparency channel that is really used (not fully opaque)."""
    has = img.mode in ("RGBA", "LA") or "transparency" in img.info
    if not has:
        return {"ok": not required, "detail": "no alpha channel", "has_alpha": False}
    lo, hi = img.convert("RGBA").getchannel("A").getextrema()
    used = lo < 250
    return {"ok": used or not required, "detail": "alpha is fully opaque" if not used else "alpha used", "has_alpha": True, "alpha_min": lo, "alpha_max": hi}


def check_painted_checkerboard(img: Image.Image) -> dict[str, Any]:
    """A fake transparency grid baked into the pixels: two tones alternating in squares in at least two corners."""
    g = _rgb(img).convert("L")
    w, h = g.size
    if min(w, h) < 48:
        return {"ok": True, "detail": "too small to tell", "corners": 0}
    n = min(PATCH, w, h)
    corners = [(0, 0), (w - n, 0), (0, h - n), (w - n, h - n)]
    hits = 0
    cell_seen = 0
    for x0, y0 in corners:
        patch = g.crop((x0, y0, x0 + n, y0 + n))
        for s in range(4, n // 3 + 1):
            ex = n - 2 * s
            if ex < 8:
                break
            base = patch.crop((0, 0, ex, ex))
            d1 = _mean_diff(base, patch.crop((s, 0, s + ex, ex)))
            d2 = _mean_diff(base, patch.crop((2 * s, 0, 2 * s + ex, ex)))
            v1 = _mean_diff(base, patch.crop((0, s, ex, s + ex)))
            v2 = _mean_diff(base, patch.crop((0, 2 * s, ex, 2 * s + ex)))
            if d1 > 10 and v1 > 10 and d2 < 0.35 * d1 and v2 < 0.35 * v1:
                hits += 1
                cell_seen = s
                break
    return {"ok": hits < 2, "detail": f"a checkerboard of about {cell_seen}px squares is painted in {hits} corners" if hits >= 2 else "no painted checkerboard", "corners": hits, "cell_px": cell_seen}


def check_flat_background(img: Image.Image, tolerance: float = 6.0) -> dict[str, Any]:
    """The border of the image is one plain colour (a character or object on a plain background)."""
    rgb = _rgb(img)
    w, h = rgb.size
    t = max(2, min(w, h) // 25)
    strips = [rgb.crop((0, 0, w, t)), rgb.crop((0, h - t, w, h)), rgb.crop((0, 0, t, h)), rgb.crop((w - t, 0, w, h))]
    stds = [max(ImageStat.Stat(s).stddev) for s in strips]
    means = [ImageStat.Stat(s).mean for s in strips]
    spread = max(max(m[i] for m in means) - min(m[i] for m in means) for i in range(3))
    worst = max(stds)
    ok = worst <= tolerance and spread <= tolerance * 2
    return {"ok": ok, "detail": "plain border" if ok else f"busy border (noise {worst:.1f}, colour spread {spread:.1f})", "border_noise": round(worst, 2), "border_spread": round(spread, 2)}


def check_size(img: Image.Image, min_size: tuple[int, int] | None = None, max_size: tuple[int, int] | None = None) -> dict[str, Any]:
    w, h = img.size
    bad = []
    if min_size and (w < min_size[0] or h < min_size[1]):
        bad.append(f"smaller than {min_size[0]}x{min_size[1]}")
    if max_size and (w > max_size[0] or h > max_size[1]):
        bad.append(f"larger than {max_size[0]}x{max_size[1]}")
    return {"ok": not bad, "detail": "; ".join(bad) or "size ok", "width": w, "height": h}


def _runs(profile: list[int], floor: int = 3, min_len: int = 3) -> list[tuple[int, int]]:
    runs, start = [], None
    for i, v in enumerate(profile + [0]):
        if v > floor and start is None:
            start = i
        elif v <= floor and start is not None:
            if i - start >= min_len:
                runs.append((start, i))
            start = None
    return runs


def check_sheet_grid(img: Image.Image) -> dict[str, Any]:
    """One subject per file: several separate blocks laid out in a grid mean a sheet of poses, not one sprite."""
    rgba = img.convert("RGBA")
    rgb = rgba.convert("RGB")
    w, h = rgb.size
    scale = 128 / max(w, h) if max(w, h) > 128 else 1.0
    small = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    sa = rgba.getchannel("A").resize(small.size)
    lo, _ = sa.getextrema()
    if lo < 250:
        mask = sa.point(lambda v: 255 if v > 24 else 0)  # transparency says what is content
    else:
        corner = small.getpixel((0, 0))
        diff = ImageChops.difference(small, Image.new("RGB", small.size, corner)).convert("L")
        mask = diff.point(lambda v: 255 if v > 40 else 0)  # distance from the background colour
    mw, mh = mask.size
    cols = list(mask.resize((mw, 1), Image.BOX).tobytes())
    rows = list(mask.resize((1, mh), Image.BOX).tobytes())
    cr, rr = _runs(cols), _runs(rows)
    blocks = len(cr) * len(rr)
    ok = blocks < 2
    return {"ok": ok, "detail": "one subject" if ok else f"{len(cr)} columns x {len(rr)} rows of separate blocks: this looks like a sheet", "columns": len(cr), "rows": len(rr)}


def check_upscaled_blur(img: Image.Image, threshold: float = 0.7) -> dict[str, Any]:
    """The picture carries no detail beyond half its resolution: it was upscaled from a smaller one.\n\n    Smooth renders sit near 1.0 and a 2x upscale near 0.1-0.3, hence the threshold."""
    g = _rgb(img).convert("L")
    w, h = g.size
    if min(w, h) < 64:
        return {"ok": True, "detail": "too small to tell", "residual": None}
    back = g.resize((max(1, w // 2), max(1, h // 2)), Image.LANCZOS).resize((w, h), Image.LANCZOS)
    residual = _mean_diff(g, back)
    return {"ok": residual > threshold, "detail": "detail beyond half resolution" if residual > threshold else f"no detail beyond half resolution (residual {residual:.2f}): upscaled or blurred", "residual": round(residual, 3)}


# what each kind of picture must pass (only checks that need no judgement)
KINDS: dict[str, dict[str, Any]] = {
    "sprite": {"alpha": True, "checkerboard": True, "flat_bg": False, "sheet": True, "blur": True, "min": (16, 16), "max": (2048, 2048)},
    "icon": {"alpha": True, "checkerboard": True, "flat_bg": False, "sheet": False, "blur": True, "min": (16, 16), "max": (1024, 1024)},
    "background": {"alpha": False, "checkerboard": True, "flat_bg": False, "sheet": False, "blur": True, "min": (256, 256), "max": None},
    "plain": {"alpha": False, "checkerboard": True, "flat_bg": True, "sheet": False, "blur": True, "min": (64, 64), "max": None},
    "generic": {"alpha": False, "checkerboard": True, "flat_bg": False, "sheet": False, "blur": True, "min": None, "max": None},
}


def inspect(img: Image.Image, kind: str = "generic") -> dict[str, Any]:
    """Run the checks of a kind. Returns the findings (the failed checks) and ok."""
    spec = KINDS.get(kind) or KINDS["generic"]
    results = {"size": check_size(img, spec["min"], spec["max"])}
    if spec["alpha"]:
        results["alpha"] = check_alpha(img, True)
    if spec["checkerboard"]:
        results["checkerboard"] = check_painted_checkerboard(img)
    if spec["flat_bg"]:
        results["flat_background"] = check_flat_background(img)
    if spec["sheet"]:
        results["sheet"] = check_sheet_grid(img)
    if spec["blur"]:
        results["upscaled"] = check_upscaled_blur(img)
    problems = [f"{k}: {v['detail']}" for k, v in results.items() if not v["ok"]]
    return {"kind": kind if kind in KINDS else "generic", "ok": not problems, "problems": problems, "checks": results}
