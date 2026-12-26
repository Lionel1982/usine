"""Contrôle de l'image de départ d'une figure avant la 3D (24 décembre 2026).

Pourquoi : le plan allait « image -> 3D » sans que personne ne regarde l'image. Or la 3D hérite de ses défauts : jambes croisées
(le moteur invente des membres), pieds cachés, corps coupé, pose « balai debout » alors que la demande voulait une pose vivante.
Ici UNE image est regardée par un modèle de vision (une seule image par appel, c'est ce qui compte bien), puis :

* au plus DEUX nouvelles images (avec les défauts nommés dans le prompt), jamais plus ;
* la meilleure des images faites part en 3D, avec ses défauts notés dans `start_image_check` : jamais de blocage ;
* une demande qui veut une pose droite n'est jamais refusée pour sa pose ;
* un modèle de vision qui ne répond pas laisse l'image telle quelle.

Un seul point d'appel : `builtins/studio_media.image`. Activé par le meta `start_image.check` = "on" (voir `enabled`).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import modeler
from .adapters.base import RunContext, TransientError

MAX_EXTRA_IMAGES = 2
META_KEY = "start_image.check"

# une pose vivante est DEMANDÉE ; « pas debout figé comme un balai » en est une, pas une pose droite
_NEGATED_STIFF = re.compile(r"\b(?:pas|jamais|plus|not|no|never|sans)\s+(?:\w+\s+){0,3}?(?:fig[eé]\w*|balai|raide|rigid\w*|stiff)", re.I)
_DYNAMIC = re.compile(r"pose\s+(?:dynamique|vivante|expressive|naturelle|en mouvement)|dynamic pose|lively pose|en mouvement|"
                      r"poids du corps|contrapposto|balai|appuis|walking|marche|saute|court\b|danse", re.I)
_STRAIGHT = re.compile(r"pose\s+(?:droite|neutre|raide|symetrique|symétrique)|debout\s+(?:droit|fig[eé])|garde[- ]?[aà]|\bt-?pose\b|"
                       r"\ba-?pose\b|straight pose|standing straight|stiff", re.I)

POSE_SCHEMA = {
    "type": "object",
    "required": ["whole_body", "legs", "feet_visible", "arms", "legs_crossed_or_overlapping", "pose"],
    "properties": {
        "whole_body": {"type": "boolean"},
        "legs": {"type": "integer"},
        "feet_visible": {"type": "integer"},
        "arms": {"type": "integer"},
        "legs_crossed_or_overlapping": {"type": "boolean"},
        "pose": {"type": "string", "enum": ["stiff_upright", "relaxed", "dynamic"]},
    },
}

_PROMPT = (
    "This is the starting picture of a 3D figure (one character). Look at it carefully and answer with facts only. "
    "whole_body: true only if the head, both hands or arms and both feet are inside the picture, nothing cut off. "
    "legs: how many legs you can see. feet_visible: how many feet or shoes you can see separately (a foot hidden by a long "
    "dress or cut off does not count). arms: how many arms. legs_crossed_or_overlapping: true if one leg crosses or hides the "
    "other. pose: stiff_upright if the body is straight and symmetric like a broom (feet side by side, arms hanging), "
    "relaxed if it stands naturally with a slight shift of weight, dynamic if the body is clearly in motion or strongly "
    "posed (weight on one leg, bent knee, advanced foot, turned torso, moving arms)."
)


def pose_asked(request: str) -> str:
    """"dynamic" | "straight" | "free" : what the request says about the pose (a negated « figé » is not a straight pose)."""
    text = request or ""
    cleaned = _NEGATED_STIFF.sub(" ", text)
    if _DYNAMIC.search(text):
        return "dynamic"
    if _STRAIGHT.search(cleaned):
        return "straight"
    return "free"


def enabled(ctx: RunContext, request: str) -> bool:
    """On for a figure going to 3D (the image line gives `suffix` « single object ... full body ») when the meta says so."""
    try:
        if ctx.params.get("start_image_check") is False:
            return False
        if ctx.params.get("start_image_check") is not True and ctx.artifacts.store.meta_get(META_KEY) != "on":
            return False
    except Exception:  # noqa: BLE001  never stop an image on a switch
        return False
    return bool(modeler.HUMANOID.search(request or "")) and "full body" in str(ctx.params.get("suffix") or "").lower()


def inspect(ctx: RunContext, image: Path, ask: Callable[..., Any] | None = None) -> dict[str, Any] | None:
    """What a vision model sees on ONE picture, or None when it cannot answer."""
    if ask is None:
        from .builtins import artdir as AD
        from .builtins.llm import ask_json

        def ask(c, role, prompt, schema, **kw):  # noqa: ANN001
            return ask_json(c, role, prompt, schema, images=[AD.b64(image)], retries=1)
    try:
        ans = ask(ctx, "vision", _PROMPT, POSE_SCHEMA)
    except TransientError:
        raise
    except Exception as e:  # noqa: BLE001  a picture that cannot be read never stops the image
        ctx.log(f"start image check: not readable ({e!r})")
        return None
    if not isinstance(ans, dict):
        return None
    return {
        "whole_body": bool(ans.get("whole_body")), "legs": int(ans.get("legs", 2) or 0), "feet_visible": int(ans.get("feet_visible", 2) or 0),
        "arms": int(ans.get("arms", 2) or 0), "crossed": bool(ans.get("legs_crossed_or_overlapping")), "pose": str(ans.get("pose") or "relaxed"),
    }


def defects(seen: dict[str, Any], asked: str) -> list[tuple[int, str]]:
    """(weight, text) per defect that a 3D engine will inherit. A straight pose is never a defect when the request wants one."""
    out: list[tuple[int, str]] = []
    if not seen["whole_body"]:
        out.append((3, "the figure is not whole: the head, the hands or the feet are cut off by the picture edge"))
    if seen["legs"] > 2 or seen["arms"] > 2:
        out.append((3, f"more limbs than a person has ({seen['legs']} legs, {seen['arms']} arms)"))
    if seen["crossed"]:
        out.append((2, "one leg crosses or hides the other"))
    if seen["whole_body"] and seen["feet_visible"] < 2 and not seen["crossed"]:
        out.append((2, "the two feet are not both visible"))
    if asked == "dynamic" and seen["pose"] == "stiff_upright":
        out.append((2, "the pose is stiff and upright like a broom, a lively pose was asked"))
    return out


def correction(found: list[tuple[int, str]], asked: str) -> str:
    """What the next picture must show, described as what to SEE (never a quoted fault)."""
    parts = []
    for _, text in found:
        if "not whole" in text:
            parts.append("the whole body from the top of the head to the soles of the feet fully inside the picture with a margin around it")
        elif "limbs" in text:
            parts.append("exactly two arms and exactly two legs")
        elif "crosses" in text:
            parts.append("the two legs clearly apart, no leg in front of the other")
        elif "feet" in text:
            parts.append("both feet separate and clearly visible on the ground")
        elif "broom" in text:
            parts.append("a lively stable pose: weight on one leg, the other knee bent or the foot advanced, torso turned three quarters, "
                         "one shoulder higher, arms in motion")
    return "Draw it again so that the picture shows " + "; ".join(dict.fromkeys(parts)) + "." if parts else ""


def gate(ctx: RunContext, files: list[Path], regen: Callable[[str], list[Path]], request: str,
         ask: Callable[..., Any] | None = None) -> tuple[list[Path], dict[str, Any] | None]:
    """Look at the first picture; make at most MAX_EXTRA_IMAGES new ones with the defects named; keep the best.
    Returns (files to use, record for the outputs). Never blocks: the best picture goes on, with its defects written down."""
    if not files:
        return files, None
    asked = pose_asked(request)
    tries: list[dict[str, Any]] = []
    current = files
    for attempt in range(1 + MAX_EXTRA_IMAGES):
        seen = inspect(ctx, current[0], ask)
        if seen is None:
            if not tries:
                return files, None
            break
        found = defects(seen, asked)
        tries.append({"attempt": attempt + 1, "seen": seen, "defects": [t for _, t in found], "weight": sum(w for w, _ in found), "files": current})
        if not found or attempt == MAX_EXTRA_IMAGES:
            break
        extra = correction(found, asked)
        ctx.log(f"start image check, picture {attempt + 1}: {', '.join(t for _, t in found)}; making another")
        try:
            more = regen(extra)
        except TransientError:
            raise
        except Exception as e:  # noqa: BLE001
            ctx.log(f"start image check: the new picture failed ({e!r}), the best one so far goes on")
            break
        if not more:
            break
        current = more
    best = min(tries, key=lambda t: (t["weight"], t["attempt"]))
    record = {"pose_asked": asked, "kept_attempt": best["attempt"], "defects_kept": best["defects"],
              "attempts": [{"attempt": t["attempt"], "defects": t["defects"], "seen": t["seen"]} for t in tries]}
    ctx.log(f"start image check: picture {best['attempt']} of {len(tries)} kept, defects noted: {best['defects'] or 'none'}")
    return best["files"], record


# --- 24/12, 12h (character) : une planche de trois vues est arrivee comme image de depart -----------------------------------
# Cause : l'image finale etait faite A PARTIR de la planche d'esquisses (trois poses cote a cote) ; le modele d'image a garde la
# mise en page et rendu trois petites figurines (~95 px chacune), puis la 3D a recu une figure de 95 px (mains et visage a quelques
# pixels). Deux corrections, sans modele de vision (donc sans toucher a la carte) :
#   * `pick_panel` : seule UNE pose de la planche est donnee a l'image finale ;
#   * `figure_guard` : plusieurs figures dans l'image finale = une nouvelle image (une seule fois), puis, a defaut, la plus grande
#     figure est decoupee et grande ; jamais de blocage.

FIGURE_RETRIES = 1
_FIGURE_ONLY = ("Draw it again as ONE single character only, large and centred, filling most of the picture height; "
                "no second figure, no back view, no side view, no turnaround, no sketch sheet.")


def _mask(image: Path):
    """Figure/background mask of a picture on a plain background (the background is the median colour of the border)."""
    from PIL import Image, ImageChops

    im = Image.open(image).convert("RGB")
    im.thumbnail((512, 512))
    w, h = im.size
    border = [im.getpixel((x, y)) for x in range(0, w, 4) for y in (0, h - 1)] + [im.getpixel((x, y)) for y in range(0, h, 4) for x in (0, w - 1)]
    bg = tuple(sorted(p[i] for p in border)[len(border) // 2] for i in range(3))
    diff = ImageChops.difference(im, Image.new("RGB", im.size, bg)).convert("L").point(lambda v: 255 if v > 30 else 0)
    return diff, bg


def figure_bands(image: Path) -> list[tuple[float, float, float]]:
    """The separate figures of a picture as (left, right, ink) with left/right as fractions of the width. A column is figure when
    at least 1.2 % of its pixels differ from the background; runs closer than 3 % of the width are one figure; runs narrower than
    8 % are a prop or a speck, not a figure."""
    from PIL import Image

    diff, _ = _mask(image)
    w, h = diff.size
    col = list(diff.resize((w, 1), Image.BOX).tobytes())
    on = [c > 255 * 0.012 for c in col]
    runs: list[list[int]] = []
    for x, v in enumerate(on):
        if v:
            if runs and x - runs[-1][1] <= 0.03 * w:
                runs[-1][1] = x
            else:
                runs.append([x, x])
    out = []
    for a, b in runs:
        if (b - a + 1) >= 0.08 * w:
            out.append((a / w, (b + 1) / w, sum(col[a:b + 1]) / 255.0))
    return out


def crop_band(image: Path, band: tuple[float, float, float], out: Path) -> Path:
    """The figure of this band, square, with a 6 % margin on the picture's own background colour (so it reaches the 3D large)."""
    from PIL import Image

    im = Image.open(image).convert("RGB")
    _, bg = _mask(image)
    W, H = im.size
    pad = int(0.06 * W)
    x0, x1 = max(0, int(band[0] * W) - pad), min(W, int(band[1] * W) + pad)
    part = im.crop((x0, 0, x1, H))
    side = max(part.size)
    canvas = Image.new("RGB", (side, side), bg)
    canvas.paste(part, ((side - part.size[0]) // 2, (side - part.size[1]) // 2))
    canvas.save(out)
    return out


def pick_panel(image: Path, ctx: RunContext | None = None) -> Path:
    """A sketch sheet of several poses -> the picture of ONE pose (the one with the most ink: the most worked out)."""
    try:
        bands = figure_bands(image)
        if len(bands) < 2:
            return image
        best = max(bands, key=lambda b: b[2])
        import tempfile

        tag = getattr(getattr(ctx, "task", None), "id", "sheet")
        out = crop_band(image, best, Path(tempfile.gettempdir()) / f"usine_panel_{tag}.png")
        if ctx is not None:
            ctx.log(f"sketch sheet: {len(bands)} poses seen, the one at {best[0]:.0%}-{best[1]:.0%} of the width goes to the final picture")
        return out
    except Exception as e:  # noqa: BLE001  a sheet that cannot be cut goes as it is
        if ctx is not None:
            ctx.log(f"sketch sheet: not cut ({e!r})")
        return image


def figure_guard_on(ctx: RunContext, request: str) -> bool:
    """A figure going to 3D (the image line says `single object ... full body`) : on by default, params.figure_guard = false turns it off."""
    if ctx.params.get("figure_guard") is False:
        return False
    return bool(modeler.HUMANOID.search(request or "")) and "full body" in str(ctx.params.get("suffix") or "").lower()


def figure_guard(ctx: RunContext, files: list[Path], regen: Callable[[str], list[Path]]) -> tuple[list[Path], dict[str, Any] | None]:
    """Several figures on the starting picture -> one new picture, then the largest figure cut out. Never blocks."""
    if not files:
        return files, None
    tries: list[tuple[int, int, list[Path], list]] = []
    current = files
    for attempt in range(1 + FIGURE_RETRIES):
        try:
            bands = figure_bands(current[0])
        except Exception as e:  # noqa: BLE001
            ctx.log(f"figure check: picture not readable ({e!r})")
            return files, None
        tries.append((len(bands), attempt + 1, current, bands))
        if len(bands) < 2 or attempt == FIGURE_RETRIES:
            break
        ctx.log(f"figure check: {len(bands)} figures on the picture, making another with ONE figure")
        try:
            more = regen(_FIGURE_ONLY)
        except TransientError:
            raise
        except Exception as e:  # noqa: BLE001
            ctx.log(f"figure check: the new picture failed ({e!r})")
            break
        if not more:
            break
        current = more
    n, k, best, bands = min(tries, key=lambda t: (t[0], t[1]))
    record: dict[str, Any] = {"figures_seen": [t[0] for t in tries], "kept_attempt": k}
    if n >= 2:
        biggest = max(bands, key=lambda b: b[2])
        solo = crop_band(best[0], biggest, best[0].with_name(best[0].stem + "_solo.png"))
        record["cut_to_one_figure"] = True
        ctx.log(f"figure check: still {n} figures, the largest one is cut out and goes to the 3D")
        best = [solo] + list(best[1:])
    return best, record


# --------------------------------------------------------------------------------------------------------------------------
# 26/12 (FIG10, GLB 129 coupe a la taille, visage etale) : la planche turnaround 4 vues est decoupee en 4 quarts de 2x2 par le workflow
# multi-vues. Le generateur d'images l'avait dessinee en UNE RANGEE de 4 figures : chaque quart ne contenait que des moitie de figures.
# Personne ne regardait la planche avant la 3D. Controle sans modele de vision : une vue par quart, rien sur les axes, marges.

SHEET_RETRIES = 2
_SHEET_RULE = (
    "STRICT 2x2 GRID, NOT a row: two columns and two rows of equal size. Exactly ONE complete full-body view in each of the four "
    "quadrants, centred in its own quadrant, with a wide empty white margin on all sides; the vertical and the horizontal "
    "middle lines of the picture stay completely empty white."
)


def sheet_guard_on(ctx: RunContext) -> bool:
    return "turnaround reference sheet" in str(ctx.params.get("suffix") or "").lower() and ctx.params.get("sheet_guard") is not False


def sheet_problems(image: Path) -> list[str]:
    """What is wrong with a 2x2 four-view sheet, read from the pixels (white background); empty when each quadrant holds one view."""
    from PIL import Image

    im = Image.open(image).convert("RGB")
    n = 128
    im = im.resize((n, n))
    px = im.load()
    fg = [[min(px[x, y]) < 215 for x in range(n)] for y in range(n)]
    h = n // 2

    def frac(x0, x1, y0, y1):
        cells = (x1 - x0) * (y1 - y0)
        return sum(1 for y in range(y0, y1) for x in range(x0, x1) if fg[y][x]) / cells if cells else 0.0

    out: list[str] = []
    if frac(h - 3, h + 3, 0, n) > 0.06:
        out.append("something crosses the vertical middle line")
    if frac(0, n, h - 3, h + 3) > 0.06:
        out.append("something crosses the horizontal middle line")
    for name, (x0, y0) in {"top-left": (0, 0), "top-right": (h, 0), "bottom-left": (0, h), "bottom-right": (h, h)}.items():
        if frac(x0, x0 + h, y0, y0 + h) < 0.03:
            out.append(f"the {name} quadrant is empty")
    if frac(0, 2, 0, n) > 0.04 or frac(n - 2, n, 0, n) > 0.04 or frac(0, n, 0, 2) > 0.04 or frac(0, n, n - 2, n) > 0.04:
        out.append("a view touches the border of the picture")
    return out


def sheet_guard(ctx: RunContext, files: list[Path], regen: Callable[[str], list[Path]]) -> tuple[list[Path], dict[str, Any] | None]:
    """A turnaround sheet that is not a clean 2x2 grid is drawn again (twice at most), with the grid rule; the best one goes on. Never blocks."""
    if not files:
        return files, None
    tries: list[tuple[int, int, list[Path], list[str]]] = []
    current = files
    for attempt in range(1 + SHEET_RETRIES):
        try:
            problems = sheet_problems(current[0])
        except Exception as e:  # noqa: BLE001
            ctx.log(f"sheet check: picture not readable ({e!r})")
            return files, None
        tries.append((len(problems), attempt + 1, current, problems))
        if not problems or attempt == SHEET_RETRIES:
            break
        ctx.log(f"sheet check: {'; '.join(problems)}: drawing the sheet again as a strict 2x2 grid")
        try:
            more = regen(_SHEET_RULE)
        except TransientError:
            raise
        except Exception as e:  # noqa: BLE001
            ctx.log(f"sheet check: the new sheet failed ({e!r})")
            break
        if not more:
            break
        current = more
    n, k, best, problems = min(tries, key=lambda t: (t[0], t[1]))
    return best, {"sheet_problems": [t[0] for t in tries], "kept_attempt": k, "remaining": problems}


# --------------------------------------------------------------------------------------------------------------------------
# 26/12 (the owner, planche « face + 3 fois le meme profil ») : le generateur d'images dessine mal une planche 4 vues en UNE image
# (une rangee, des profils repetes, pas de dos). Studio creation ne le demandait jamais : UNE vue par image, a partir de la meme
# reference. La planche 2x2 est donc COMPOSEE ici de quatre images separees (face, dos, gauche, droite) : la grille est exacte
# par construction et chaque vue est demandee pour elle-meme.

SHEET_VIEWS = (
    ("front", "FRONT view, the character facing the viewer, seen exactly from the front"),
    ("back", "BACK view, the character seen exactly from behind: we see the back of the head and of the clothes, the face is NOT visible"),
    ("left", "LEFT SIDE profile view, the character seen exactly from its left side (90 degrees), looking to the left of the picture"),
    ("right", "RIGHT SIDE profile view, the character seen exactly from its right side (90 degrees), looking to the right of the picture"),
)


def view_prompt(base: str, view: str) -> str:
    desc = dict(SHEET_VIEWS)[view]
    return (f"{base}. Draw the EXACT SAME character as the attached picture (same face, hairstyle, outfit, colours, proportions) as a "
            f"{desc}. Standing straight, the whole body visible from head to toe with space around it, one single character, "
            "plain white background, no shadow, no text, no other view.")


def _crop_figure(im: Any) -> Any:
    """The figure of a white-background picture, cropped to its bounding box (the whole picture if nothing is found)."""

    g = im.convert("L").point(lambda v: 255 if v < 215 else 0)
    box = g.getbbox()
    return im.crop(box) if box else im


def compose_sheet(views: dict[str, Path], out: Path, size: int = 1024) -> Path:
    """The four views on a white square, one per quadrant (front, back / left, right), same figure height, centred, with margins."""
    from PIL import Image

    half = size // 2
    figs = {k: _crop_figure(Image.open(p).convert("RGB")) for k, p in views.items()}
    target_h = int(half * 0.8)
    sheet = Image.new("RGB", (size, size), "white")
    for k, (cx, cy) in {"front": (0, 0), "back": (1, 0), "left": (0, 1), "right": (1, 1)}.items():
        f = figs[k]
        s = min(target_h / f.height, (half * 0.8) / f.width)
        f = f.resize((max(1, int(f.width * s)), max(1, int(f.height * s))), Image.LANCZOS)
        sheet.paste(f, (cx * half + (half - f.width) // 2, cy * half + (half - f.height) // 2))
    sheet.save(out)
    return out


def views_alike(a: Path, b: Path, limit: float = 0.06) -> bool:
    """True when two views are practically the same picture (a back view drawn as the front, a profile repeated)."""
    from PIL import Image, ImageChops

    def small(p: Path):
        return _crop_figure(Image.open(p).convert("RGB")).resize((48, 96)).convert("L")

    d = ImageChops.difference(small(a), small(b))
    return sum(d.getdata()) / (48 * 96 * 255) < limit
