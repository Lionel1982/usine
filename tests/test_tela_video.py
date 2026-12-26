"""Optional Tela provider: registered, licence-gated, offline-only."""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from usine.adapters.base import AdapterError, RunContext
from usine.builtins import tela
from usine.contracts import Artifact, Task


@pytest.fixture
def u(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    app = build(load())
    yield app
    app.close()


def _ctx(u, tmp_path, params=None, inputs=None):
    task = Task(ticket_id="tkt_tela", title="Vidéo Tela", capability="media.video", params=params or {})
    return RunContext(
        task=task, inputs=inputs or {"request": "un dragon survole la mer"},
        run_id="run_tela", workdir=tmp_path / "work", artifacts=u.artifacts,
        deadline=time.monotonic() + 60, settings=u.settings,
    )


def test_tela_is_registered_as_an_optional_media_video_provider(u):
    manifest = u.registry.components.get("builtin.tela-video")
    assert manifest is not None
    assert manifest.execution.config["callable"] == "usine.builtins.tela:video"
    assert any(c.name == "media.video" for c in manifest.capabilities)
    assert "tela" in manifest.requirements.exclusive


def test_check_is_unavailable_without_binary_or_licence(u, tmp_path, monkeypatch):
    manifest = u.registry.components["builtin.tela-video"]
    monkeypatch.delenv("USINE_TELA_BIN", raising=False)
    monkeypatch.setattr(tela.shutil, "which", lambda _name: None)
    ok, why = tela.check(manifest, u.settings)
    assert not ok and "absent" in why

    executable = tmp_path / "tela.exe"
    executable.write_text("fake", encoding="ascii")
    monkeypatch.setenv("USINE_TELA_BIN", str(executable))
    monkeypatch.delenv("USINE_TELA_LICENSE_OK", raising=False)
    ok, why = tela.check(manifest, u.settings)
    assert not ok and "licen" in why.lower()

    monkeypatch.setenv("USINE_TELA_LICENSE_OK", "1")
    ok, why = tela.check(manifest, u.settings)
    assert ok and "Tela" in why

    monkeypatch.delenv("USINE_TELA_LICENSE_OK")
    (u.settings.home / "tela_license.json").write_text(
        json.dumps({"license_ok": True, "basis": "test attestation"}), encoding="utf-8"
    )
    ok, _ = tela.check(manifest, u.settings)
    assert ok

    (u.settings.home / "tela_license.json").write_text(json.dumps({"license_ok": True}), encoding="utf-8")
    ok, _ = tela.check(manifest, u.settings)
    assert not ok, "une attestation sans base ne suffit pas"


def test_command_is_always_offline_and_maps_duration_and_format(tmp_path):
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"png")
    ctx = SimpleNamespace(
        params={"prompt": "un dragon", "seconds": 4, "format": "paysage", "seed": 42, "first_frame": str(frame)},
        inputs={}, artifacts=SimpleNamespace(store=None),
    )
    cmd = tela.build_command("tela", ctx, tmp_path / "out.mp4")
    assert cmd[:3] == ["tela", "render", "--offline"]
    assert "--prompt" in cmd and "--frames" in cmd and cmd[cmd.index("--frames") + 1] == "96"
    assert cmd[cmd.index("--size") + 1] == "1344x768"
    assert cmd[cmd.index("--seed") + 1] == "42"
    assert cmd[cmd.index("--first-frame") + 1] == str(frame)
    assert cmd[-2:] == ["-o", str(tmp_path / "out.mp4")]


def test_unknown_size_and_missing_prompt_are_refused(tmp_path):
    ctx = SimpleNamespace(params={"prompt": "x", "size": "huge"}, inputs={}, artifacts=SimpleNamespace(store=None))
    with pytest.raises(AdapterError, match="taille invalide"):
        tela.build_command("tela", ctx, tmp_path / "out.mp4")
    ctx = SimpleNamespace(params={}, inputs={}, artifacts=SimpleNamespace(store=None))
    with pytest.raises(AdapterError, match="aucun prompt"):
        tela.build_command("tela", ctx, tmp_path / "out.mp4")


def test_video_runs_offline_saves_the_mp4_and_reports_provider(u, tmp_path, monkeypatch):
    executable = tmp_path / "tela.exe"
    executable.write_text("fake", encoding="ascii")
    monkeypatch.setenv("USINE_TELA_BIN", str(executable))
    monkeypatch.setenv("USINE_TELA_LICENSE_OK", "1")
    calls = []

    def fake_run(cmd, cwd, timeout, env=None, shell=None):
        calls.append((cmd, cwd, timeout, env))
        out = Path(cmd[cmd.index("-o") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        return 0, "rendered"

    monkeypatch.setattr(tela.host, "run_command", fake_run)
    ctx = _ctx(u, tmp_path, {"seconds": 3})
    result = tela.video(ctx)
    assert result.outputs["provider"] == "tela"
    assert result.outputs["video"].startswith("art_")
    assert len(calls) == 1
    assert "render" in calls[0][0] and "--offline" in calls[0][0]
    assert calls[0][3]["TELA_OFFLINE"] == "1"
    artifacts = [a for a in u.store.find(Artifact, ticket_id="tkt_tela") if a.name == "result/video.mp4"]
    assert len(artifacts) == 1 and artifacts[0].mime == "video/mp4"


def test_video_refuses_to_run_without_licence_attestation(u, tmp_path, monkeypatch):
    executable = tmp_path / "tela.exe"
    executable.write_text("fake", encoding="ascii")
    monkeypatch.setenv("USINE_TELA_BIN", str(executable))
    monkeypatch.delenv("USINE_TELA_LICENSE_OK", raising=False)
    (u.settings.home / "tela_license.json").unlink(missing_ok=True)
    monkeypatch.setattr(tela.host, "run_command", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ne doit pas lancer Tela")))
    with pytest.raises(AdapterError, match="licence"):
        tela.video(_ctx(u, tmp_path))


def test_home_tela_json_configures_binary_attestation_and_extra_args(u, tmp_path, monkeypatch):
    exe = tmp_path / "tela.exe"
    exe.write_text("fake", encoding="ascii")
    for key in ("USINE_TELA_BIN", "USINE_TELA_LICENSE_OK", "USINE_TELA_CHECKPOINT", "USINE_TELA_TEXT_ENCODER",
                "USINE_TELA_VRAM_BUDGET", "USINE_TELA_SPILL_DIR", "USINE_TELA_QUANT", "USINE_TELA_ARGS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(tela.shutil, "which", lambda _name: None)
    cfg = {
        "license_ok": True, "basis": "test", "bin": str(exe), "checkpoint": "ck.safetensors",
        "text_encoder": "te.safetensors", "vram_budget": "6gb", "spill_dir": str(tmp_path / "spill"),
        "quant": ["dit=int8", "text=nvfp4"], "args": ["--sampler", "euler", "--steps", "25"],
        "models": str(tmp_path / "models"),
    }
    (u.settings.home / "tela.json").write_text(json.dumps(cfg), encoding="utf-8")
    manifest = u.registry.components["builtin.tela-video"]
    ok, why = tela.check(manifest, u.settings)
    assert ok, why
    ctx = _ctx(u, tmp_path, {"seconds": 1})
    cmd = tela.build_command(str(exe), ctx, tmp_path / "out.mp4")
    assert cmd[cmd.index("--checkpoint") + 1] == "ck.safetensors"
    assert cmd[cmd.index("--text-encoder") + 1] == "te.safetensors"
    assert cmd[cmd.index("--vram-budget") + 1] == "6gb"
    assert cmd[cmd.index("--spill-dir") + 1] == str(tmp_path / "spill")
    assert cmd.count("--quant") == 2
    assert cmd[cmd.index("--steps") + 1] == "25"
    assert cmd[-2:] == ["-o", str(tmp_path / "out.mp4")]

def test_staging_dir_renders_there_and_copies_into_workdir(u, tmp_path, monkeypatch):
    executable = tmp_path / "tela.exe"
    executable.write_text("fake", encoding="ascii")
    monkeypatch.setenv("USINE_TELA_BIN", str(executable))
    monkeypatch.setenv("USINE_TELA_LICENSE_OK", "1")
    stage = tmp_path / "stage"
    monkeypatch.setenv("USINE_TELA_STAGING_DIR", str(stage))
    calls = []

    def fake_run(cmd, cwd, timeout, env=None, shell=None):
        calls.append(cmd)
        out = Path(cmd[cmd.index("-o") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        return 0, "rendered"

    monkeypatch.setattr(tela.host, "run_command", fake_run)
    ctx = _ctx(u, tmp_path, {"seconds": 1})
    result = tela.video(ctx)
    cmd = calls[0]
    rendered = Path(cmd[cmd.index("-o") + 1])
    assert str(rendered).startswith(str(stage))
    assert (tmp_path / "work" / "out" / "tela.mp4").read_bytes().startswith(b"\x00\x00\x00\x18ftyp")
    assert result.outputs["provider"] == "tela"
