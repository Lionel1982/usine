"""20/12 (ticket root-cause fix, capacity 1 of 2): render.multiview renders a REAL, already-produced
.glb with Blender (modeler.preview), never a text-to-image guess, and fails loudly -- never silently -- when Blender
or a real GLB reference is missing. See usine/builtins/render3d.py for why ComfyUI's Preview3DAdvanced/Save3DAdvanced
could not be used instead (verified live: they have no IMAGE output when run headlessly)."""

import time
from pathlib import Path

import pytest

from usine.adapters.base import AdapterError, RunContext
from usine.builtins import render3d as R
from usine.contracts import Task


@pytest.fixture
def u(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    app = build(load())
    yield app
    app.close()


def _ctx(u, tmp_path, inputs=None, params=None):
    t = Task(ticket_id="tkt_3d", title="Rendu multi-angles", capability="render.multiview", params=params or {})
    wd = tmp_path / "work"
    wd.mkdir(exist_ok=True)
    return RunContext(
        task=t, inputs=inputs or {}, run_id="run_r", workdir=wd, artifacts=u.artifacts,
        deadline=time.monotonic() + 60, settings=u.settings,
    )


def _glb_artifact(u, tmp_path, name="model.glb"):
    f = tmp_path / name
    f.write_bytes(b"glTF-fake-binary-content")
    return u.artifacts.put_file("result/" + name, f, ticket_id="tkt_3d", kind="file", mime="model/gltf-binary")


def test_renders_one_real_image_per_angle_from_the_actual_glb(u, tmp_path, monkeypatch):
    art = _glb_artifact(u, tmp_path)
    rendered = []

    def fake_preview(glb, out_png, angles="0,90,180,270", timeout=240):
        rendered.append((Path(glb).name, angles))
        Path(out_png).write_bytes(b"PNGDATA")
        return Path(out_png)

    monkeypatch.setattr(R.modeler, "blender_exe", lambda: r"C:\Program Files\Blender Foundation\Blender\blender.exe")
    monkeypatch.setattr(R.modeler, "preview", fake_preview)

    ctx = _ctx(u, tmp_path, inputs={"glb": art.id})
    result = R.multiview(ctx)

    assert result.outputs["count"] == 4
    assert result.outputs["angles"] == [0, 90, 180, 270]
    assert len(result.outputs["images"]) == 4
    assert [a for _, a in rendered] == ["0", "90", "180", "270"]
    expected_name = Path(u.artifacts.path(art)).name
    assert all(name == expected_name for name, _ in rendered)  # every call rendered the SAME real file, never a prompt


def test_accepts_the_whole_producer_output_dict_from_a_bare_from_reference(u, tmp_path, monkeypatch):
    """engine.resolve_inputs() hands the WHOLE producer outputs dict when the plan used {"from": "<key>"} without a
    .field -- media.workflow's own outputs shape is {"files": [...], "workflow": ..., "values": {...}}."""
    art = _glb_artifact(u, tmp_path)
    monkeypatch.setattr(R.modeler, "blender_exe", lambda: "blender.exe")
    monkeypatch.setattr(R.modeler, "preview", lambda glb, out_png, angles="0", timeout=240: (Path(out_png).write_bytes(b"x"), Path(out_png))[1])

    ctx = _ctx(u, tmp_path, inputs={"glb": {"files": [art.id], "workflow": "3d_x", "values": {}}}, params={"angles": [45]})
    result = R.multiview(ctx)
    assert result.outputs["count"] == 1 and result.outputs["angles"] == [45]


def test_chooses_the_glb_from_a_mixed_output_even_when_a_png_comes_first(u, tmp_path, monkeypatch):
    """ART-002: a correction image in the same task output must not hide the still-valid GLB."""
    art = _glb_artifact(u, tmp_path)
    img = tmp_path / "correction.png"
    img.write_bytes(b"PNGDATA")
    png = u.artifacts.put_file("result/correction.png", img, ticket_id="tkt_3d", kind="image", mime="image/png")
    seen = []
    monkeypatch.setattr(R.modeler, "blender_exe", lambda: "blender.exe")
    monkeypatch.setattr(R.modeler, "preview", lambda glb, out_png, angles="0", timeout=240: (seen.append(Path(glb).name), Path(out_png).write_bytes(b"x"), Path(out_png))[2])
    ctx = _ctx(u, tmp_path, inputs={"glb": {"files": [png.id, art.id], "workflow": "3d_x", "values": {}}}, params={"angles": [0]})
    result = R.multiview(ctx)
    assert seen == [Path(u.artifacts.path(art)).name]
    assert result.outputs["source_glb"] == Path(u.artifacts.path(art)).name


def test_chooses_the_latest_glb_version_and_reports_its_source_artifact(u, tmp_path, monkeypatch):
    first = _glb_artifact(u, tmp_path, "model.glb")
    v2 = tmp_path / "model_v2.glb"
    v2.write_bytes(b"glTF-second-version")
    latest = u.artifacts.put_file("result/model.glb", v2, ticket_id="tkt_3d", kind="file", mime="model/gltf-binary")
    assert latest.version == 2
    seen = []
    monkeypatch.setattr(R.modeler, "blender_exe", lambda: "blender.exe")
    monkeypatch.setattr(R.modeler, "preview", lambda glb, out_png, angles="0", timeout=240: (seen.append(Path(glb).name), Path(out_png).write_bytes(b"x"), Path(out_png))[2])
    ctx = _ctx(u, tmp_path, inputs={"glb": {"files": [first.id, latest.id]}}, params={"angles": [0]})
    result = R.multiview(ctx)
    assert seen == [Path(u.artifacts.path(latest)).name]
    assert result.outputs["source_glb_artifact"] == latest.id
    assert result.outputs["source_glb_version"] == 2
    assert result.outputs["source_glb_kind"] == "file"


def test_refuses_without_a_real_glb_reference(u, tmp_path, monkeypatch):
    """inputs == {} (the exact ticket defect for the OLD media.image step) must be a hard error here,
    not a made-up render."""
    monkeypatch.setattr(R.modeler, "blender_exe", lambda: "blender.exe")
    ctx = _ctx(u, tmp_path, inputs={})
    with pytest.raises(AdapterError, match="inputs.glb"):
        R.multiview(ctx)


def test_refuses_a_non_3d_file(u, tmp_path, monkeypatch):
    f = tmp_path / "concept.png"
    f.write_bytes(b"not a model")
    art = u.artifacts.put_file("result/concept.png", f, ticket_id="tkt_3d", kind="image", mime="image/png")
    monkeypatch.setattr(R.modeler, "blender_exe", lambda: "blender.exe")
    ctx = _ctx(u, tmp_path, inputs={"glb": art.id})
    with pytest.raises(AdapterError, match="not a .glb"):
        R.multiview(ctx)


def test_refuses_loudly_when_blender_is_missing_never_silently(u, tmp_path, monkeypatch):
    art = _glb_artifact(u, tmp_path)
    monkeypatch.setattr(R.modeler, "blender_exe", lambda: None)
    ctx = _ctx(u, tmp_path, inputs={"glb": art.id})
    with pytest.raises(AdapterError, match="Blender"):
        R.multiview(ctx)


def test_refuses_when_blender_renders_nothing(u, tmp_path, monkeypatch):
    art = _glb_artifact(u, tmp_path)
    monkeypatch.setattr(R.modeler, "blender_exe", lambda: "blender.exe")
    monkeypatch.setattr(R.modeler, "preview", lambda glb, out_png, angles="0", timeout=240: None)
    ctx = _ctx(u, tmp_path, inputs={"glb": art.id})
    with pytest.raises(AdapterError, match="produced no image"):
        R.multiview(ctx)


def test_check_reports_blender_missing_clearly(monkeypatch):
    monkeypatch.setattr(R.modeler, "blender_exe", lambda: None)
    ok, detail = R.check(None, None)
    assert ok is False and "Blender" in detail
