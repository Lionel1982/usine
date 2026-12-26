"""export.web_capture: PNG and animated GIF of an animated web page, by capture (Playwright + Chromium) -- not a guess.

23/12 (B02A01, SVG jellyfish loop): the request listed « une page HTML, un GIF animé, une capture PNG » and the factory had no way
to turn a page into a GIF or a PNG. Frames are taken on a DETERMINISTIC timeline, not in real time (a screenshot takes longer than a
frame): CSS/Web animations and SVG SMIL are put at t; with params.clock, timers and requestAnimationFrame follow Playwright's fake clock. So a 4 s loop at
24 fps is exactly 96 frames, and the first and the last can be compared (``loop_gap``) to prove the loop closes.

Any later export need (a poster, a contact sheet, a sprite strip) reuses ``capture_frames``.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from ..adapters.base import AdapterError, Result, RunContext

MAX_FRAMES = 480
SEEK = """async (ms) => {
  for (const a of document.getAnimations()) { a.pause(); a.currentTime = ms; }
  for (const s of document.querySelectorAll('svg')) { try { s.pauseAnimations(); s.setCurrentTime(ms / 1000); s.style.transform = 'translateZ(0)'; void s.getBoundingClientRect(); s.style.transform = ''; } catch (e) {} }
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));  // let the page paint the new time
}"""
SEEK_CLOCK = SEEK.replace("  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));  // let the page paint the new time\n", "")




_RUNS: dict[str, bool] = {}


def _runs(exe: str) -> bool:
    """True when this browser really starts. 23/12: every Playwright download on this machine was « damaged and unreadable » for
    Windows although the files were there, while the installed Chrome and Edge worked: existing is not enough."""
    import subprocess

    if exe not in _RUNS:
        try:
            r = subprocess.run([exe, "--headless", "--no-sandbox", "--disable-gpu", "--dump-dom", "data:text/html,<p>ok</p>"],
                               capture_output=True, text=True, timeout=40)
            _RUNS[exe] = r.returncode == 0 and "<p>ok</p>" in r.stdout
        except Exception:  # noqa: BLE001
            _RUNS[exe] = False
    return _RUNS[exe]


def chromium_candidates() -> list[str]:
    """This Playwright's own Chromium, one named in USINE_CHROMIUM, the ones already downloaded (newest first), then the Chrome or
    Edge of the machine. Nothing is downloaded here."""
    import glob
    import os

    from playwright.sync_api import sync_playwright

    out: list[str] = []
    with sync_playwright() as p:
        out.append(p.chromium.executable_path)
    out += [os.environ[e] for e in ("USINE_CHROMIUM", "CHROMIUM_PATH") if os.environ.get(e)]
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), str(Path.home() / "AppData" / "Local" / "ms-playwright"),
             str(Path.home() / ".cache" / "ms-playwright"), "/opt/pw-browsers"]
    found: list[str] = []
    for r in roots:
        if r:
            found += glob.glob(os.path.join(r, "chromium-*", "chrome-win64", "chrome.exe"))
            found += glob.glob(os.path.join(r, "chromium-*", "chrome-linux*", "chrome"))
            found += glob.glob(os.path.join(r, "chromium-*", "chrome-mac*", "*", "Contents", "MacOS", "*"))

    def build(f: str) -> int:
        return int(next((x.split("-")[1] for x in Path(f).parts if x.startswith("chromium-") and x.split("-")[1].isdigit()), 0))

    out += sorted(found, key=build, reverse=True)
    pf = [os.environ.get(v, "") for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    for base in pf:
        if base:
            out += [os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"), os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")]
    out += ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    seen: set[str] = set()
    return [c for c in out if c and c not in seen and not seen.add(c) and Path(c).exists()]


def chromium_exe() -> str | None:
    """The first browser that really starts (see chromium_candidates)."""
    return next((c for c in chromium_candidates() if _runs(c)), None)


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    try:
        exe = chromium_exe()
    except ImportError:
        return False, "playwright is not installed (pip install playwright ; playwright install chromium)"
    except Exception as e:  # noqa: BLE001
        return False, f"playwright cannot start: {e}"
    return (True, f"Chromium: {exe}") if exe else (False, "Chromium is not installed (playwright install chromium)")


def capture_frames(page_file: Path, seconds: float, fps: int, width: int, height: int, clock: bool = False) -> list[bytes]:
    """PNG bytes of the page at 0, 1/fps, ... (seconds*fps frames: a loop's last frame is the one before the first again)."""
    from playwright.sync_api import sync_playwright

    n = max(1, min(MAX_FRAMES, round(seconds * fps)))
    frames: list[bytes] = []
    exe = chromium_exe()
    if not exe:
        raise AdapterError("export.web_capture: no Chromium found (playwright install chromium)")
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe)
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            if clock:  # pages whose script drives the animation (timers, requestAnimationFrame) follow a fake clock
                page.clock.install(time=0)
            page.goto(page_file.resolve().as_uri())
            page.wait_for_load_state("load")
            for i in range(n):
                ms = i * 1000.0 / fps
                page.evaluate(SEEK_CLOCK if clock else SEEK, ms)
                if i and clock:
                    page.clock.run_for(1000.0 / fps)
                frames.append(page.screenshot(type="png"))
        finally:
            browser.close()
    return frames


def loop_gap(first: bytes, last: bytes, step: bytes | None = None) -> float:
    """Mean grey difference (0..255) between the last frame and the first: next to the difference between two consecutive frames it
    tells if the loop closes."""
    from PIL import Image, ImageChops, ImageStat

    def grey(b: bytes) -> Any:
        return Image.open(io.BytesIO(b)).convert("L")

    return round(ImageStat.Stat(ImageChops.difference(grey(first), grey(last))).mean[0], 3)


def _page(ctx: RunContext, raw: Any) -> Path:
    """An html artifact (id or dict), a path, or the output of a software.generate step ({"project", "files"})."""
    from ..contracts import Artifact
    from .data import _resolve_file
    from .software import _file_of_project_output, load_project, materialize

    if isinstance(raw, dict) and not raw.get("id") and raw.get("files"):
        prefix = str(raw.get("project") or "app")
        root = materialize(load_project(ctx, prefix), ctx.workdir / "page")
        found = _file_of_project_output("html_file", raw, root)
        if found is None:
            raise AdapterError(f"export.web_capture: no .html file in the project files {raw.get('files')}")
        return found
    p = _resolve_file(ctx, raw)
    if p.suffix.lower() not in (".html", ".htm", ".svg"):
        raise AdapterError(f"export.web_capture: {p.name} is not an .html or .svg page")
    del Artifact
    return p


def web_capture(ctx: RunContext) -> Result:
    raw = ctx.inputs.get("page") if ctx.inputs.get("page") is not None else ctx.params.get("page")
    if raw is None:
        raise AdapterError("export.web_capture: inputs.page is required (the html artifact, or the output of the step that wrote it)")
    page = _page(ctx, raw)
    seconds = float(ctx.params.get("seconds") or 4)
    fps = int(ctx.params.get("fps") or 24)
    width, height = int(ctx.params.get("width") or 800), int(ctx.params.get("height") or 600)
    formats = [str(f).lower() for f in (ctx.params.get("formats") or ["png", "gif"])]
    try:
        frames = capture_frames(page, seconds, fps, width, height, clock=bool(ctx.params.get("clock")))
    except AdapterError:
        raise
    except Exception as e:  # noqa: BLE001
        raise AdapterError(f"export.web_capture: the page could not be captured: {e}") from e
    from PIL import Image

    images = [Image.open(io.BytesIO(b)).convert("RGB") for b in frames]
    out: dict[str, Any] = {"frames": len(frames), "fps": fps, "seconds": seconds, "size": [width, height], "source": page.name}
    if len(frames) > 1:
        out["loop_gap"] = loop_gap(frames[0], frames[-1])
        out["step_gap"] = loop_gap(frames[-2], frames[-1])
    if "png" in formats:
        mid = ctx.workdir / "capture.png"
        mid.write_bytes(frames[len(frames) // 2])
        out["png"] = ctx.save_file("result/capture.png", mid, kind="image", mime="image/png").id
    if "gif" in formats and len(images) > 1:
        gif = ctx.workdir / "boucle.gif"
        images[0].save(gif, save_all=True, append_images=images[1:], duration=round(1000 / fps), loop=0, optimize=False)
        out["gif"] = ctx.save_file("result/boucle.gif", gif, kind="image", mime="image/gif").id
    return Result(outputs=out, log=f"{len(frames)} frame(s) of {page.name} at {fps} fps")


# ----------------------------------------------------------------------------------------- Capability Engine registry
SKILL_ID = "export.web_capture@builtin"
_TEST_PAGE = (
    "<!doctype html><meta charset=utf-8><body style='margin:0;background:#000'>"
    "<svg width=160 height=120 viewBox='0 0 160 120'><circle cx=20 cy=60 r=14 fill=#0ff>"
    "<animate attributeName=cx values='20;140;20' dur='1s' repeatCount=indefinite /></circle></svg>"
)


def functional_test(workdir: Path) -> dict[str, Any]:
    """A real capture of a one-second SVG loop: the frames must move, and the last one must be next to the first again."""
    import time

    t0 = time.monotonic()
    page = workdir / "selftest.html"
    page.write_text(_TEST_PAGE, encoding="utf-8")
    frames = capture_frames(page, 1, 24, 160, 120)
    moving = loop_gap(frames[0], frames[len(frames) // 2])
    closing = loop_gap(frames[0], frames[-1])
    passed = len(frames) == 24 and moving > 0.5 and closing < moving
    return {"passed": passed, "detail": f"{len(frames)} frames; first/middle gap {moving}, first/last gap {closing}",
            "evidence": {"frames": len(frames), "moving_gap": moving, "loop_gap": closing}, "duration_s": round(time.monotonic() - t0, 2)}


def qualify(store: Any, workdir: Path) -> dict[str, Any]:
    """Declare this builtin in the Capability Engine's skill registry and record the real test (idempotent per call: one more test)."""
    from .. import capability_registry

    skills = capability_registry.SkillRegistry(store)
    if not (skills.get(SKILL_ID) or {}).get("current"):
        skills.declare(SKILL_ID, title="PNG and animated GIF capture of a web page", component="builtin.web-capture",
                       description="Chromium captures a page on a deterministic timeline: a PNG still, an animated GIF, and the loop gap.",
                       capabilities=["export.web_capture"], execution={"mode": "in-process", "adapter": "python"}, adapter="python",
                       dependencies={"python": "", "packages": ["playwright", "Pillow"]}, origin={"builtin": True})
    ok, why = check(None, None)
    test = functional_test(workdir) if ok else {"passed": False, "detail": why, "evidence": {}, "duration_s": 0.0}
    skills.record_test(SKILL_ID, passed=test["passed"], detail=test["detail"], evidence=test["evidence"], duration_s=test["duration_s"])
    return skills.get(SKILL_ID) or {}
