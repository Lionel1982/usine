"""23/12 (ticket « combat »): the video was refused, the judge had 8, then 16, then 32 pictures made again and never the
video, with the experts' complaints pasted into the picture prompts, and nothing stopped it. What is tested here: only the
refused step is made again, once; a correction that left the refused file untouched stops the loop; the corrections of a
ticket have a real budget; a complaint never reaches an image model as it was written."""

import json
import shutil
import time

import pytest

from usine import meta, review
from usine.adapters.base import AdapterError, RunContext
from usine.app import build
from usine.builtins import studio_media as M
from usine.builtins import video as V
from usine.config import load
from usine.contracts import Run, Task, TaskStatus, now

VIDEO_BLOCK = "La vidéo ne montre aucun combat animé."


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    app = build(load())
    yield app
    app.close()


def done(u, ticket_id, title, capability, outputs=None, **params):
    t = Task(ticket_id=ticket_id, title=title, capability=capability, params=params, outputs=outputs or {}, status=TaskStatus.SUCCEEDED)
    u.store.put(t)
    return t


def as_done(u, ticket_id, steps):
    """The steps of a round, finished."""
    for s in steps:
        u.store.put(Task.model_validate({**s, "ticket_id": ticket_id, "status": TaskStatus.SUCCEEDED}))


def combat(u):
    t = u.engine.create_ticket("Combat")
    for title in ("Référence de style", "Adversaire", "Décor"):
        done(u, t.id, title, "media.image", prompt=f"prompt {title}")
    done(u, t.id, "Vidéo de combat", "media.video", prompt="epic fight", seconds=30)
    return t


# ------------------------------------------------------------------ only the refused step
def test_a_refused_video_is_made_again_and_the_pictures_are_not(u):
    t = combat(u)
    steps = review.redo_steps(u.store, t.id, [], VIDEO_BLOCK)
    assert [s["capability"] for s in steps] == ["media.video"]
    assert steps[0]["params"]["feedback"] == VIDEO_BLOCK and steps[0]["params"]["seconds"] == 30


def test_a_picture_named_in_the_complaint_is_made_again_alone(u):
    t = combat(u)
    steps = review.redo_steps(u.store, t.id, [], "Décor : la ville est floue.")
    assert [(s["capability"], s["title"]) for s in steps] == [("media.image", "Refaire : Décor")]


def test_the_number_of_steps_does_not_grow_from_one_round_to_the_next(u):
    t = u.engine.create_ticket("Trois images")
    for title in ("A1", "B1", "C1"):
        done(u, t.id, title, "media.image", prompt=title)
    for _ in range(3):
        steps = review.redo_steps(u.store, t.id, [], "Le rendu est trop sombre.")
        assert [s["title"] for s in steps] == ["Refaire : A1", "Refaire : B1", "Refaire : C1"]
        as_done(u, t.id, steps)


def test_pictures_inside_a_program_do_not_multiply_either(u):
    t = u.engine.create_ticket("Jeu")
    done(u, t.id, "write", "software.generate", project="app")
    done(u, t.id, "Chat", "media.image", save_as="app/assets/cat", prompt="a cat")
    for _ in range(2):
        steps = review.redo_steps(u.store, t.id, [], "The sprite does not match the art direction.")
        assert [s["capability"] for s in steps] == ["media.image", "software.test"]
        as_done(u, t.id, steps)


# ------------------------------------------------------------------ the brakes of the verdict
@pytest.fixture
def judge(u, monkeypatch):
    monkeypatch.setattr(review, "ask_json", lambda ctx, role, prompt, schema, **k: {"decisions": [{"number": 1, "upheld": True, "reason": "vrai"}]})

    def run(ticket_id, round_, text=VIDEO_BLOCK):
        op = done(u, ticket_id, "Expert", review.EXPERT, outputs={"expert": "Expert", "items": [{"kind": "block", "text": text, "argument": "vu"}]})
        task = Task(ticket_id=ticket_id, title="Verdict", capability=review.VERDICT, params={"round": round_, "opinions": [op.id]})
        ctx = RunContext(task=task, inputs={}, run_id="run_j", workdir=u.settings.home, artifacts=u.artifacts,
                         deadline=time.monotonic() + 60, settings=u.settings)
        r = review.verdict(ctx)
        u.store.put(task.model_copy(update={"status": TaskStatus.SUCCEEDED, "outputs": r.outputs, "updated_at": now()}))
        return r

    return run


def put_video(u, ticket_id, data):
    return u.artifacts.put_bytes("result/video.mp4", data, ticket_id=ticket_id, filename="video.mp4", mime="video/mp4")


def test_a_refused_file_that_did_not_change_stops_the_loop(u, judge):
    t = combat(u)
    put_video(u, t.id, b"one")
    assert judge(t.id, 1).outputs["decision"] == "redo"
    again = judge(t.id, 2, "On ne voit pas de lutte entre les deux personnages.")  # the same complaint in other words
    assert again.outputs["decision"] == "reservations" and again.outputs["stop"] == "unchanged" and not again.new_tasks


def test_the_same_bytes_saved_again_are_not_a_change(u, judge):
    t = combat(u)
    put_video(u, t.id, b"one")
    judge(t.id, 1)
    put_video(u, t.id, b"one")
    assert judge(t.id, 2, "Autre formulation.").outputs["stop"] == "unchanged"


def test_a_refused_file_that_changed_can_be_corrected_again(u, judge):
    t = combat(u)
    put_video(u, t.id, b"one")
    judge(t.id, 1)
    put_video(u, t.id, b"two")
    r = judge(t.id, 2, "Le visage est coupé.")
    assert r.outputs["decision"] == "redo" and r.new_tasks[0]["capability"] == "media.video"


def spend(u, task, seconds):
    u.store.put(Run(task_id=task.id, ticket_id=task.ticket_id, component_id="x", metrics={"duration_s": seconds}))


def test_corrections_stop_when_the_card_budget_of_the_ticket_is_spent(u, judge):
    t = combat(u)
    put_video(u, t.id, b"one")
    redone = done(u, t.id, "Refaire : Vidéo de combat", "media.video")
    spend(u, redone, u.settings.meta.max_gpu_seconds + 1)
    r = judge(t.id, 1)
    assert r.outputs["decision"] == "reservations" and r.outputs["stop"] == "budget" and not r.new_tasks


def test_the_first_production_does_not_eat_the_correction_budget(u, judge):
    t = combat(u)
    put_video(u, t.id, b"one")
    first = next(x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "media.video")
    spend(u, first, u.settings.meta.max_gpu_seconds + 1)
    assert judge(t.id, 1).outputs["decision"] == "redo"


def test_the_number_of_correction_rounds_is_limited_and_seen_by_the_ledger(u, judge):
    t = combat(u)
    for n in range(u.settings.meta.max_corrections):
        done(u, t.id, f"Verdict {n}", review.VERDICT, outputs={"decision": "redo", "round": 1})
    put_video(u, t.id, b"new")
    assert judge(t.id, 1).outputs["stop"] == "budget"
    ledger = {"subgoals": []}
    meta._update_usage(ledger, {"resources": {"review_corrections": review.correction_usage(u.store, t.id)["rounds"]}})
    assert ledger["budget_usage"]["corrections"] == u.settings.meta.max_corrections


# ------------------------------------------------------------------ the complaint never goes into an image prompt
def _ctx(u, tmp_path, cap, params, inputs=None):
    task = Task(ticket_id="tkt_drift", title="x", capability=cap, params=params)
    return RunContext(task=task, inputs=inputs or {}, run_id="r", workdir=tmp_path, artifacts=u.artifacts,
                      deadline=time.monotonic() + 120, settings=u.settings)


COMPLAINT = "- Le héros a les cheveux verts (La vidéo ne correspond pas à la photo)"


def test_the_picture_prompt_is_rewritten_not_extended_with_the_complaint(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _ = use(monkeypatch, tmp_path)
    seen = []
    monkeypatch.setattr(M, "ask_json", lambda ctx, role, prompt, schema, **k: seen.append(prompt) or {"prompt": "a dark-haired hero"})
    M.image(_ctx(u, tmp_path, "media.image", {"prompt": "a hero", "feedback": COMPLAINT}))
    assert calls[0][2]["7"]["inputs"]["prompt"] == "a dark-haired hero"
    assert "a hero" in seen[0] and COMPLAINT in seen[0]
    srv.shutdown()


def test_without_a_rewrite_the_original_prompt_is_kept_alone(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _ = use(monkeypatch, tmp_path)

    def broken(*a, **k):
        raise AdapterError("no model")

    monkeypatch.setattr(M, "ask_json", broken)
    M.image(_ctx(u, tmp_path, "media.image", {"prompt": "a hero", "feedback": COMPLAINT}))
    assert calls[0][2]["7"]["inputs"]["prompt"] == "a hero"
    srv.shutdown()


# ------------------------------------------------------------------ a refused video gets a new storyboard and new shots
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")
def test_a_refused_video_is_staged_again_and_the_old_one_is_kept(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _ = use(monkeypatch, tmp_path)
    monkeypatch.setattr("usine.builtins.llm.ask_json", lambda *a, **k: {"score": 9, "issues": []})
    old = {"scenes": [{"image_prompt": f"seated man {k}", "motion_prompt": "still"} for k in (1, 2, 3)]}
    V.video(_ctx(u, tmp_path, "media.video", {"seconds": 15}, {"storyboard": old}))
    cache = u.settings.home / "media" / "tkt_drift"
    calls.clear()
    asked = []

    def writer(ctx, role, prompt, schema, **k):
        asked.append(prompt)
        return {"style": "anime", "scenes": [{"image_prompt": f"two fighters {k}", "motion_prompt": "punch"} for k in (1, 2, 3)]}

    monkeypatch.setattr(V, "ask_json", writer)
    ctx = _ctx(u, tmp_path, "media.video", {"seconds": 15, "feedback": VIDEO_BLOCK}, {"storyboard": old})
    V.video(ctx)
    assert VIDEO_BLOCK in asked[0] and "seated man 1" in asked[0]
    assert [c[0] for c in calls] == ["qwen"] * 3 + ["wan"] * 3
    assert all("two fighters" in c[1] and VIDEO_BLOCK not in c[1] for c in calls[:3])
    assert (cache / "plan_01.v1.mp4").exists() and (cache / "storyboard.v1.json").exists()
    assert "two fighters 1" in json.loads((cache / "storyboard.json").read_text(encoding="utf-8"))["scenes"][0]["image_prompt"]
    calls.clear()  # the same task again (a retry after a stop) takes the new shots back
    V.video(ctx)
    assert calls == [] and len(asked) == 1
    srv.shutdown()
