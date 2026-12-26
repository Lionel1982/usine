"""16/12, owner's mission: one request mobilises several skills and resumes without redoing finished steps; an external
tool competes with a built-in component with a manifest only; every execution is followed the same way."""

import json
import sys

import pytest
from test_orchestration import new_ticket, py_component

from usine import host, tracking
from usine.adapters import AdapterError
from usine.adapters.base import CardBusy
from usine.app import build
from usine.config import load
from usine.contracts import Run, Task, TaskStatus
from usine.web import Api

TOOL = """
import json, os, pathlib, sys
state = pathlib.Path(os.environ["USINE_STATE_DIR"])
done = state / "half.txt"
if not done.exists():
    done.write_text("first half", encoding="utf-8")
    pathlib.Path(os.environ["USINE_PROGRESS_FILE"]).write_text(json.dumps({"done": 1, "total": 2}), encoding="utf-8")
    sys.exit(75)
out = pathlib.Path(sys.argv[1])
(out / "result.txt").write_text(done.read_text(encoding="utf-8") + ", second half", encoding="utf-8")
print("written")
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    return tmp_path


def test_an_external_tool_competes_with_a_manifest_only_and_resumes(home):
    script = home / "tool.py"
    script.write_text(TOOL, encoding="utf-8")
    (home / "components").mkdir()
    manifest = {
        "id": "external.tool",
        "kind": "script",
        "resume": "checkpoint",
        "capabilities": [{"name": "text.generate", "quality": 0.95, "outputs": {"required": ["text"]}}],
        "execution": {"adapter": "subprocess", "config": {"command": [sys.executable, str(script), "{out_dir}"]}},
    }
    (home / "components" / "external.tool.json").write_text(json.dumps(manifest), encoding="utf-8")
    u = build(load())
    u.orchestrator.transient_pause_s = 0
    py_component(u, "builtin.writer", "text.generate", lambda ctx: {}, quality=0.4)
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Write", capability="text.generate")
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(60)
    (row,) = tracking.executions(u.store, u.registry, home, t.id)
    assert row["status"] == TaskStatus.SUCCEEDED and row["component"] == "external.tool"
    assert row["runs"] == 2 and row["resume"] == "checkpoint"
    art = u.artifacts.latest(t.id, "result.txt")
    assert u.artifacts.read_text(art) == "first half, second half"
    u.close()


def test_missing_dependencies_and_required_values_are_refused(home):
    u = build(load())
    py_component(u, "needs.blender", "model.render", lambda ctx: {}, dependencies=["no-such-program-anywhere"])
    cands, why = u.registry.candidates(Task(ticket_id="t", title="x", capability="model.render"))
    assert cands == [] and "missing dependency: no-such-program-anywhere" in why[0]
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Page", capability="page.assemble", max_attempts=1)
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(10)
    (row,) = tracking.executions(u.store, u.registry, home, t.id)
    assert "required inputs missing: texts" in row["error"]
    u.close()


def test_one_request_uses_four_skills_and_resumes_after_an_interruption(home):
    u = build(load())
    made = []

    def texts(ctx):
        made.append("texts")
        return {"title": "Règnes <3", "tagline": "Trois royaumes", "paragraphs": ["Un jeu."], "image_prompt": "a castle", "video_prompt": "pan"}

    def image(ctx):
        made.append("image")
        assert ctx.inputs["prompt"] == "a castle"
        return {"images": [ctx.save_bytes("result/image_1.png", b"\x89PNG\r\n\x1a\n").id]}

    def video(ctx):
        made.append("video")
        if made.count("video") == 1:
            raise host.CardStopped("a direct request takes the card")
        return {"video": ctx.save_bytes("result/video.mp4", b"\0\0\0\x18ftypisom").id}

    py_component(u, "builtin.content-structured", "content.structured", texts)
    py_component(u, "builtin.image-comfy", "media.image", image)
    py_component(u, "builtin.video-comfy", "media.video", video)
    u.registry.components["builtin.planner"].execution.config.pop("check", None)  # this request is planned by rules
    res = Api(u).create_request({"text": "Fais un kit de présentation du jeu Règnes"})
    tid = res["ticket"]["id"]
    u.orchestrator.run_until_idle(60)
    # deliver.package refuses artifacts nobody inspected (aa9079c). The engine now asks for the inspection BEFORE
    # packaging: the package waits behind a quality review instead of failing a first time. Here no reviewer
    # component exists, so the delivery stays waiting and was never run (no wasted failed attempt).
    deliver = next(t for t in u.store.find(Task, ticket_id=tid) if t.capability == "deliver.package")
    review = next(t for t in u.store.find(Task, ticket_id=tid) if t.capability == "review.panel")
    assert review.params.get("preinspection") is True and review.id in deliver.depends_on
    assert deliver.status == TaskStatus.PENDING
    assert not u.store.find(Run, task_id=deliver.id)
    assert made == ["texts", "image", "video", "video"]  # only the cut step ran again
    rows = {r["capability"]: r for r in tracking.executions(u.store, u.registry, home, tid)}
    assert rows["media.video"]["interrupted"] == 1 and rows["content.structured"]["runs"] == 1
    page = u.artifacts.read_text(u.artifacts.latest(tid, "result/index.html"))
    assert 'src="image_1.png"' in page and 'src="video.mp4"' in page and "Règnes &lt;3" in page
    u.close()


def test_a_failure_of_an_external_tool_is_reported_the_same_way(home):
    u = build(load())

    def broken(ctx):
        ctx.progress(1, 3, "half way")
        raise AdapterError("tool broke")

    py_component(u, "external.broken", "text.generate", broken)
    t = new_ticket(u)
    u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title="x", capability="text.generate", max_attempts=1)])
    u.orchestrator.run_until_idle(10)
    (row,) = tracking.executions(u.store, u.registry, home, t.id)
    assert row["status"] == TaskStatus.FAILED and row["error"] == "tool broke"
    u.close()


def test_a_finished_video_shot_is_asked_again_from_the_dashboard(home):
    u = build(load())
    old = u.engine.create_ticket("A short film")
    with pytest.raises(ValueError):
        Api(u).ticket_action(old.id, {"action": "redo_shot", "shot": 2})
    (home / "media" / old.id).mkdir(parents=True)
    (home / "media" / old.id / "storyboard.json").write_text("{}", encoding="utf-8")
    new = Api(u).ticket_action(old.id, {"action": "redo_shot", "shot": 2})
    video, pack = sorted(u.store.find(Task, ticket_id=new["id"]), key=lambda t: t.capability != "media.video")
    assert video.inputs == {"source": old.id, "redo": "2"} and pack.depends_on == [video.id]
    u.close()


def test_a_lesson_learnt_by_two_tickets_is_validated(tmp_path):
    from usine.quality.checks import propose_lesson

    good, waiting = tmp_path / "pieges.md", tmp_path / "pieges_proposes.md"
    lesson = "Dans build.mjs, vérifier que les chemins de destination existent avant cpSync."
    assert propose_lesson(lesson, "R07", str(good), str(waiting)) is True
    assert propose_lesson(lesson, "R07 (simplification)", str(good), str(waiting)) is False  # the same ticket
    assert propose_lesson(lesson, "R16", str(good), str(waiting)) == "promoted"
    assert "cpSync" in good.read_text(encoding="utf-8") and "cpSync" not in waiting.read_text(encoding="utf-8")
    assert propose_lesson(lesson, "R20", str(good), str(waiting)) is False


def test_the_developer_reads_the_agents_file_of_the_repository(tmp_path):
    from usine.quality.checks import agents_file

    assert agents_file(str(tmp_path)) == ""
    (tmp_path / "AGENTS.md").write_text("Use tabs." + "x" * 9000, encoding="utf-8")
    assert agents_file(str(tmp_path)).startswith("# AGENTS.md\nUse tabs.") and len(agents_file(str(tmp_path))) < 4100


def test_a_busy_card_is_waited_for_and_never_counts_as_a_failure(home):
    u = build(load())
    u.orchestrator.card_busy_pause_s = 0
    calls = []

    def busy_four_times(ctx):
        calls.append(ctx.task.attempts)
        if len(calls) < 5:
            raise CardBusy("the card is taken")
        return {}

    py_component(u, "gen", "text.generate", busy_four_times)
    t = new_ticket(u)
    u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title="x", capability="text.generate")])
    u.orchestrator.run_until_idle(30)
    (row,) = tracking.executions(u.store, u.registry, home, t.id)
    assert row["status"] == TaskStatus.SUCCEEDED and calls == [1] * 5 and row["interrupted"] == 4
    u.close()
