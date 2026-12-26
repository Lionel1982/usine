"""Quality video pipeline: motion plan, identity anchoring per segment, sampled visual check,
targeted repair with a brake, and temporal continuity (overlap/fade + interpolation + final check)."""
from __future__ import annotations

import json
import time

import pytest

from usine.builtins import video as V
from usine.contracts import Task


def test_motion_plan_is_completed_and_validated_against_the_request():
    sb = V.normalise_storyboard(
        {"scenes": [{"image_prompt": "hero in street", "motion_prompt": "walk", "camera_motion": "pan left",
                     "action": "walks", "duration_s": 5}]}, 1
    )
    sc = sb["scenes"][0]
    assert sc["camera_motion"] == "pan left" and sc["action"] == "walks" and sc["duration_s"] == 5.0
    # a storyboard without the plan fields is completed with harmless defaults, not rejected
    old = V.normalise_storyboard({"scenes": [{"image_prompt": "a", "motion_prompt": "run"}]}, 1)["scenes"][0]
    assert "camera_motion" not in old
    V.complete_motion_plan({"scenes": [old]})
    assert old["camera_motion"] and old["action"] == "run" and old["duration_s"] == float(V.CLIP_MAX_S)
    assert V.validate_motion_plan({"scenes": [old]}, 5) == []
    old["camera_motion"] = ""
    assert any("no camera movement" in p for p in V.validate_motion_plan({"scenes": [old]}, 5))
    old["camera_motion"] = "pan"
    old["duration_s"] = 1.0
    assert any("shorter" in p for p in V.validate_motion_plan({"scenes": [old]}, 30))


def test_verify_segment_refuses_below_threshold_and_never_dies_without_a_model(tmp_path, monkeypatch):
    def ask(ctx, role, prompt, schema, **k):
        assert role == "vision" and schema is V.SEGMENT_VERDICT_SCHEMA
        return {"score": 8, "identity_score": 2, "anatomy_ok": True, "counts_ok": True, "style_ok": True,
                "artifacts_ok": True, "issues": ["face does not match the photo"]}

    monkeypatch.setattr("usine.builtins.llm.ask_json", ask)
    png = tmp_path / "f.png"
    png.write_bytes(b"x")
    v = V._verify_segment(None, {"style": "anime"}, {"action": "walks"}, [png], None)  # type: ignore[arg-type]
    assert v["ok"] is False and v["identity_score"] == 2 and "face" in v["issues"][0]

    monkeypatch.setattr("usine.builtins.llm.ask_json", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no model")))
    v = V._verify_segment(None, {"style": "anime"}, {"action": "walks"}, [png], None)  # type: ignore[arg-type]
    assert v["ok"] is True and v["checked"] is False


@pytest.fixture
def u(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    app = build(load())
    yield app
    app.close()


def _video_ctx(u, tmp_path, **inputs):
    from usine.adapters.base import RunContext

    t = Task(ticket_id="tkt_video", title="Vidéo", capability="media.video", params={"seconds": 10})
    return RunContext(task=t, inputs=inputs, run_id="run_v", workdir=tmp_path, artifacts=u.artifacts,
                      deadline=time.monotonic() + 300, settings=u.settings)


def _storyboard():
    return {
        "style": "anime",
        "scenes": [
            {"image_prompt": "hero in street", "motion_prompt": "walk", "camera_motion": "slow push-in",
             "action": "walks", "duration_s": 5},
            {"image_prompt": "hero close", "motion_prompt": "run", "camera_motion": "steady follow",
             "action": "runs", "duration_s": 5},
        ],
    }


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_quality_pipeline_anchors_samples_repairs_and_checks_continuity(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)
    segment_verdicts: list[dict] = []
    continuity_calls: list[dict] = []

    def fake_ask(ctx, role, prompt, schema, **kw):
        if schema is V.SEGMENT_VERDICT_SCHEMA:
            assert role == "vision" and len(kw.get("images") or []) == 5  # 4 sampled frames + reference
            segment_verdicts.append({"prompt": prompt, "images": len(kw.get("images") or [])})
            if len(segment_verdicts) == 1:  # first attempt of segment 1 refused (identity too low)
                return {"score": 5, "identity_score": 3, "anatomy_ok": True, "counts_ok": True, "style_ok": True,
                        "artifacts_ok": True, "issues": ["face does not match the photo"], "defect_region": "face"}
            return {"score": 9, "identity_score": 8, "anatomy_ok": True, "counts_ok": True, "style_ok": True,
                    "artifacts_ok": True, "issues": []}
        if schema is V.CONTINUITY_SCHEMA:
            continuity_calls.append({"images": len(kw.get("images") or [])})
            return {"continuity_ok": True, "score": 9, "issues": []}
        return {"score": 9, "issues": []}

    monkeypatch.setattr("usine.builtins.llm.ask_json", fake_ask)
    ctx = _video_ctx(u, tmp_path, storyboard=_storyboard())
    ctx.params["quality"] = "qualite"
    ctx.params["seconds"] = 10
    r = V.video(ctx)
    assert r.outputs["shots"] == 2 and r.outputs["skipped"] == []
    cache = u.settings.home / "media" / "tkt_video"
    shots = json.loads((cache / "shots.json").read_text(encoding="utf-8"))
    seg = shots["shots"]
    # segment 1 was refused once then accepted; segment 2 starts from the true last frame of segment 1
    assert len(segment_verdicts) == 3  # seg1 attempt1, seg1 attempt2, seg2
    assert seg["1"]["repair_attempt"] == 2 and seg["1"]["segment_verdict"]["ok"] is True
    assert seg["2"]["anchored_from"] == "plan_01.mp4" and "anchored_from" not in seg["1"]
    assert seg["2"]["segment_verdict"]["ok"] is True
    assert seg["1"]["sampled_frames"]
    assert len(list((cache / "frames" / "seg_01").glob("frame_*.png"))) == 4
    # only one still image (segment 1): segment 2 reuses the last frame of segment 1
    kinds = [c[0] for c in calls]
    assert kinds.count("qwen") == 1 and kinds.count("wan") == 3  # wan: seg1 attempt1, seg1 attempt2, seg2
    # the second segment's Wan starts from the copied last frame, not from a fresh Qwen image
    assert (cache / "plan_02.png").exists() and (cache / "plan_02.last.png").exists()
    # overlap+fade + interpolation: 2 clips of ~0.5 s overlap by ~0.125 s -> under 1.5 s at 32 fps
    dur = V._probe_seconds(V.ffmpeg_path(), cache / "video.mp4")
    assert dur is not None and 0.6 <= dur <= 1.5
    # final continuity check ran before delivery and recorded its verdict
    assert len(continuity_calls) == 1 and shots["final_continuity"]["ok"] is True
    srv.shutdown()


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_brake_stops_repair_when_the_refused_segment_does_not_change(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)

    def always_refuse(ctx, role, prompt, schema, **kw):
        if schema is V.SEGMENT_VERDICT_SCHEMA:
            return {"score": 4, "identity_score": 2, "anatomy_ok": True, "counts_ok": True, "style_ok": True,
                    "artifacts_ok": True, "issues": ["hand artefacts"]}
        if schema is V.CONTINUITY_SCHEMA:
            return {"continuity_ok": True, "score": 8, "issues": []}
        return {"score": 9, "issues": []}

    monkeypatch.setattr("usine.builtins.llm.ask_json", always_refuse)
    ctx = _video_ctx(u, tmp_path, storyboard=_storyboard())
    ctx.params["quality"] = "qualite"
    ctx.params["seconds"] = 5  # one segment
    ctx.params["segment_attempts"] = 4
    V.video(ctx)
    cache = u.settings.home / "media" / "tkt_video"
    shots = json.loads((cache / "shots.json").read_text(encoding="utf-8"))
    s1 = shots["shots"]["1"]
    # fake frames are identical between attempts -> unchanged after the first repair -> brake at attempt 2
    assert s1.get("brake") == "unchanged"
    assert [c[0] for c in calls].count("wan") == 2  # not 4: the brake stopped the loop after one repair
    srv.shutdown()


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_sampling_and_last_frame_helpers(tmp_path):
    import subprocess

    ff = V.ffmpeg_path()
    clip = tmp_path / "clip.mp4"
    subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1", "-r", "16",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)], check=True)
    frames = V._sample_frames(ff, clip, tmp_path / "frames", n=4)
    assert len(frames) == 4 and all(f.exists() and f.stat().st_size > 0 for f in frames)
    last = V._last_frame(ff, clip, tmp_path / "last.png")
    assert last is not None and last.exists() and last.stat().st_size > 0