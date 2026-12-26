"""export.web_capture: a real capture of an animated page (Chromium), registered in the Capability Engine's skill registry."""

from __future__ import annotations

import io
import time
from pathlib import Path

import pytest

from usine import capability_registry
from usine import capability_taxonomy as tax
from usine.adapters.base import RunContext
from usine.app import build
from usine.builtins import software, webcapture
from usine.config import load
from usine.contracts import Task

ok, why = webcapture.check(None, None)
pytestmark = pytest.mark.skipif(not ok, reason=why)

LOOP = (
    "<!doctype html><meta charset=utf-8><body style='margin:0'><svg width=200 height=100>"
    "<rect width=200 height=100 fill='#112'/><circle cx=20 cy=50 r=15 fill='#0ff'>"
    "<animate attributeName=cx values='20;180;20' dur='1s' repeatCount=indefinite /></circle></svg>"
)


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    return build(load())


def _ctx(u, ticket, workdir, **kw):
    task = Task(ticket_id=ticket.id, title="export", capability="export.web_capture", params=kw.pop("params", {}))
    return RunContext(task=task, inputs=kw.pop("inputs", {}), run_id="r", workdir=workdir, artifacts=u.artifacts,
                      deadline=time.monotonic() + 120, settings=u.settings)


def test_frames_follow_the_animation_not_the_wall_clock(tmp_path):
    page = tmp_path / "p.html"
    page.write_text(LOOP, encoding="utf-8")
    frames = webcapture.capture_frames(page, 1, 24, 200, 100)
    assert len(frames) == 24
    assert webcapture.loop_gap(frames[0], frames[12]) > 1  # half a loop later the circle is on the other side
    assert webcapture.loop_gap(frames[0], frames[-1]) < webcapture.loop_gap(frames[0], frames[12])  # the loop closes


def test_capture_of_a_generated_project_gives_a_gif_a_png_and_the_loop_gap(tmp_path, monkeypatch):
    from PIL import Image

    u = _app(tmp_path / "home", monkeypatch)
    try:
        t = u.engine.create_ticket("meduse")
        u.artifacts.put_bytes("app/index.html", LOOP.encode(), ticket_id=t.id)
        work = tmp_path / "work"
        work.mkdir()
        res = webcapture.web_capture(_ctx(u, t, work, inputs={"page": {"project": "app", "files": ["index.html"]}}, params={"seconds": 1, "fps": 24, "width": 200, "height": 100}))
        out = res.outputs
        assert out["frames"] == 24 and out["loop_gap"] < out["step_gap"] * 3 and out["png"] and out["gif"]
        gif = u.artifacts.path(u.store.get(__import__("usine.contracts", fromlist=["Artifact"]).Artifact, out["gif"]))
        im = Image.open(io.BytesIO(gif.read_bytes()))
        assert im.format == "GIF" and im.n_frames == 24
    finally:
        u.close()


def test_a_missing_page_is_a_clear_failure(tmp_path, monkeypatch):
    from usine.adapters.base import AdapterError

    u = _app(tmp_path / "home", monkeypatch)
    try:
        t = u.engine.create_ticket("x")
        with pytest.raises(AdapterError, match="inputs.page is required"):
            webcapture.web_capture(_ctx(u, t, tmp_path))
    finally:
        u.close()


def test_the_component_and_the_taxonomy_know_the_capability(tmp_path, monkeypatch):
    u = _app(tmp_path / "home", monkeypatch)
    try:
        cands, _ = u.registry.candidates(Task(ticket_id="t", title="x", capability="export.web_capture"))
        assert [c.manifest.id for c in cands] == ["builtin.web-capture"]
        assert "export.web_capture" in tax.C and "gif animé" in tax.C["export.web_capture"]["triggers"]
    finally:
        u.close()


def test_it_is_declared_in_the_skill_registry_with_a_real_test(tmp_path, monkeypatch):
    u = _app(tmp_path / "home", monkeypatch)
    try:
        rec = webcapture.qualify(u.store, tmp_path)
        assert rec["state"] == "tested" and rec["tests"][-1]["passed"] and rec["tests"][-1]["evidence"]["frames"] == 24
        providers = capability_registry.SkillRegistry(u.store).providers("export.web_capture", usable_only=True)
        assert [p["id"] for p in providers] == [webcapture.SKILL_ID]
    finally:
        u.close()


def test_verify_resolves_a_generator_output_wired_as_a_file():
    """B02A01: html_file was given the whole output of the generating step and the verification died on « file not found »."""
    root = Path(__file__).parent
    out = {"project": "app", "files": ["index.html", "logic.js", "tests/test_logic.js"], "summary": "x"}
    tmp = root / "_tmp_verify_root"
    try:
        (tmp / "tests").mkdir(parents=True, exist_ok=True)
        for f in out["files"]:
            (tmp / f).write_text("x", encoding="utf-8")
        assert software._file_of_project_output("html_file", out, tmp) == tmp / "index.html"
        assert software._file_of_project_output("js_file", out, tmp) == tmp / "logic.js"  # not the test file
        assert software._file_of_project_output("html_file", {"id": "art_1"}, tmp) is None  # a real artifact is left to _resolve_file
        assert software._file_of_project_output("html_file", {"files": ["a.py", "b.py"]}, tmp) is None
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
