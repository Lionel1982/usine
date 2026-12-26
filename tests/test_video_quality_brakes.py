"""23/12: the quality video pipeline checked its segments, but a refused one stayed in the video and gave its last frame to
the next, the inspector never had the card, the brake compared pixels of attempts that never share a seed, and nobody after
it knew. What is tested here: the check really runs, a refused segment is not propagated and is reported, the attempts stop
without progress or without budget, and a failed redo gives the old shot back."""

import json
import shutil
import time

import pytest

from usine import review
from usine.adapters.base import AdapterError, CardBusy, RunContext
from usine.app import build
from usine.builtins import comfy as C
from usine.builtins import video as V
from usine.config import load
from usine.contracts import Run, Task, TaskStatus

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(V.time, "sleep", lambda s: None)
    app = build(load())
    yield app
    app.close()


def ctx_of(u, tmp_path, n=2, title="Vidéo", **params):
    t = Task(ticket_id="tkt_video", title=title, capability="media.video", params={"seconds": 5 * n, "quality": "qualite", **params})
    sb = {"style": "anime", "scenes": [{"image_prompt": f"still {k}", "motion_prompt": f"move {k}"} for k in range(1, n + 1)]}
    return RunContext(task=t, inputs={"storyboard": sb}, run_id="r", workdir=tmp_path, artifacts=u.artifacts,
                      deadline=time.monotonic() + 300, settings=u.settings)


def seg(score, *issues):
    return {"score": score, "identity_score": score, "anatomy_ok": True, "counts_ok": True, "style_ok": True, "artifacts_ok": True,
            "issues": list(issues)}


def inspector(monkeypatch, verdicts, rewrite="two fighters, clean hands", continuity=None):
    """The models: the segment verdicts in order (the last one repeats), the rewritten prompt, the final look."""
    left = list(verdicts)

    def ask(ctx, role, prompt, schema, **k):
        if schema is V.SEGMENT_VERDICT_SCHEMA:
            v = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(v, Exception):
                raise v
            return v
        if schema is V.CONTINUITY_SCHEMA:
            return continuity or {"continuity_ok": True, "score": 9, "issues": []}
        if "prompt" in schema["properties"]:
            return {"prompt": rewrite}
        return {"score": 9, "issues": []}

    monkeypatch.setattr("usine.builtins.llm.ask_json", ask)


def shots_of(u):
    return json.loads((u.settings.home / "media" / "tkt_video" / "shots.json").read_text(encoding="utf-8"))


def kinds(calls):
    return [c[0] for c in calls]


def test_the_inspector_gets_the_card_and_waits_for_it(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _ = use(monkeypatch, tmp_path)
    marker = []
    inspector(monkeypatch, [CardBusy("grace"), seg(9)])
    real = V._ask_vision
    monkeypatch.setattr(V, "_ask_vision", lambda *a, **k: marker.append(C.busy()) or real(*a, **k))
    V.video(ctx_of(u, tmp_path, 1))
    assert marker[0] is None  # our own « ComfyUI is busy » marker must not refuse our own inspector
    assert shots_of(u)["shots"]["1"]["segment_verdict"]["checked"] is True
    srv.shutdown()


def test_a_refused_segment_is_reported_and_the_next_one_does_not_start_from_it(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _ = use(monkeypatch, tmp_path)
    inspector(monkeypatch, [seg(3, "three arms"), seg(4, "three arms"), seg(9)], continuity={"continuity_ok": False, "score": 3, "issues": ["jump"]})
    r = V.video(ctx_of(u, tmp_path, 2))
    assert kinds(calls) == ["qwen", "wan", "wan", "qwen", "wan"]  # segment 2 has its own first frame
    assert r.outputs["refused"] == [{"shot": 1, "score": 4, "issues": ["three arms"]}]
    assert r.outputs["continuity"]["ok"] is False
    assert "anchored_from" not in shots_of(u)["shots"]["2"]
    srv.shutdown()


def test_the_judge_and_the_experts_read_what_the_inspector_refused(u):
    t = u.engine.create_ticket("Combat")
    u.store.put(Task(ticket_id=t.id, title="Vidéo", capability="media.video", status=TaskStatus.SUCCEEDED, outputs={
        "refused": [{"shot": 2, "score": 3, "issues": ["three arms"]}], "continuity": {"ok": False, "checked": True, "issues": ["jump"]}}))
    ctx = RunContext(task=Task(ticket_id=t.id, title="e", capability=review.EXPERT), inputs={}, run_id="r", workdir=u.settings.home,
                     artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)
    text, _ = review.production(ctx)
    assert "plan 2" in text and "three arms" in text and "jump" in text


def test_the_defects_are_not_pasted_into_the_animation_prompt(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _ = use(monkeypatch, tmp_path)
    inspector(monkeypatch, [seg(3, "three arms"), seg(9)])
    V.video(ctx_of(u, tmp_path, 1))
    wan = [c[1] for c in calls if c[0] == "wan"]
    assert len(wan) == 2 and "three arms" not in wan[1] and "two fighters, clean hands" in wan[1]
    srv.shutdown()


def test_attempts_stop_when_they_do_not_get_better_and_the_best_one_stays(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _ = use(monkeypatch, tmp_path)
    monkeypatch.setattr(V, "_frames_hash", lambda frames: str(time.perf_counter_ns()))  # real attempts never share a pixel hash
    inspector(monkeypatch, [seg(5, "blur"), seg(3, "worse"), seg(9)])
    r = V.video(ctx_of(u, tmp_path, 1, segment_attempts=5))
    assert kinds(calls).count("wan") == 2
    rec = shots_of(u)["shots"]["1"]
    assert rec["brake"] == "no_progress" and rec["segment_verdict"]["score"] == 5
    assert r.outputs["refused"][0]["issues"] == ["blur"]
    srv.shutdown()


def spent(u, seconds):
    t = Task(ticket_id="tkt_video", title="Refaire : x", capability="media.image", status=TaskStatus.SUCCEEDED)
    u.store.put(t)
    u.store.put(Run(task_id=t.id, ticket_id="tkt_video", component_id="x", metrics={"duration_s": seconds}))


def test_no_new_attempt_once_the_budget_of_the_ticket_is_spent(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _ = use(monkeypatch, tmp_path)
    spent(u, u.settings.meta.max_gpu_seconds + 1)
    inspector(monkeypatch, [seg(3, "blur"), seg(9)])
    r = V.video(ctx_of(u, tmp_path, 1))
    assert kinds(calls).count("wan") == 1 and r.outputs["shots"] == 1  # the video is still finished
    assert shots_of(u)["shots"]["1"]["brake"] == "budget"
    srv.shutdown()


def test_the_repairs_of_a_first_video_count_in_the_budget_of_the_ticket(u):
    t = u.engine.create_ticket("Combat")
    for title, n in (("Vidéo", 700.0), ("Refaire : Vidéo", 999.0)):  # a step made again already counts whole, by its run
        u.store.put(Task(ticket_id=t.id, title=title, capability="media.video", status=TaskStatus.SUCCEEDED, outputs={"repair_seconds": n}))
    assert review.correction_usage(u.store, t.id)["gpu_seconds"] == 700.0


def test_an_incomplete_motion_plan_is_asked_again_once_before_the_card_is_used(u, tmp_path, monkeypatch):
    bare = {"style": "anime", "scenes": [{"image_prompt": "a", "motion_prompt": "b"}]}
    said = []

    def ask(ctx, role, prompt, schema, check=None, **k):
        said.extend([check(bare), check(bare)])
        return bare

    monkeypatch.setattr(V, "ask_json", ask)
    ctx = ctx_of(u, tmp_path, 1)
    ctx.inputs.clear()
    V._storyboard(ctx, 1, 5, None)
    assert "no camera movement" in said[0] and said[1] is None  # a second refusal would only lose the video


def test_a_shot_that_cannot_be_made_again_gets_its_old_version_back(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _ = use(monkeypatch, tmp_path)
    inspector(monkeypatch, [seg(9)])
    V.video(ctx_of(u, tmp_path, 3))
    clip = u.settings.home / "media" / "tkt_video" / "plan_02.mp4"
    before = clip.read_bytes()

    def fails(*a, **k):
        raise AdapterError("out of memory")

    monkeypatch.setattr(C, "wan_i2v_graph", fails)
    r = V.video(ctx_of(u, tmp_path, 3, redo="2"))
    assert clip.read_bytes() == before and r.outputs["shots"] == 3 and "out of memory" in r.outputs["skipped"][0]
    srv.shutdown()
