"""14/12 (the owner's 2-minute video request gave nothing): the first step failed on "params.schema is required", every other step
fell with it, and no component could make a video anyway. What is tested here: the schema / instructions put under inputs are
moved to params, the structured writer accepts a missing schema, a planned ticket gets ONE new plan before failing, the
recipe and the video component are there, and the video helpers (length asked, number of shots, any storyboard shape)."""

import pytest

from usine.builtins import planner as P
from usine.builtins import video as V
from usine.contracts import Task, TaskStatus, Ticket, TicketStatus
from usine.engine import Engine
from usine.store import Store


@pytest.fixture
def eng(tmp_path):
    return Engine(Store(tmp_path / "usine.db"))


def test_schema_given_as_input_moves_to_params():
    t = P.normalise_task(
        {"key": "a", "title": "Définir le style", "capability": "content.structured", "inputs": {"schema": {"type": "object"}}}
    )
    assert t["params"] == {"schema": {"type": "object"}, "instructions": "Définir le style"} and t["inputs"] == {}
    other = P.normalise_task({"key": "b", "title": "x", "capability": "software.generate", "inputs": {"schema": 1}})
    assert other["inputs"] == {"schema": 1} and other["params"] == {}
    [task] = P.instantiate(
        [{"key": "a", "title": "Style", "capability": "content.structured", "inputs": {"schema": {"type": "object"}}}], "req", []
    )
    assert task["params"]["schema"] == {"type": "object"}


def test_structured_writer_without_schema(monkeypatch, tmp_path):
    from usine.builtins import structured as S

    seen = {}

    def fake_ask(ctx, role, prompt, schema, **k):
        seen.update(schema=schema, prompt=prompt)
        return {"style": "animé"}

    monkeypatch.setattr(S, "ask_json", fake_ask)
    monkeypatch.setattr(S, "_brief", lambda ctx: "BRIEF")
    task = Task(ticket_id="tkt_x", title="Définir le concept artistique", capability="content.structured")

    class Ctx:
        params = {}
        inputs = {"schema": {"type": "object", "properties": {"style": {"type": "string"}}}}

    Ctx.task = task
    r = S.structured(Ctx())
    assert r.outputs == {"style": "animé"} and seen["schema"]["properties"]["style"] and "Définir le concept artistique" in seen["prompt"]
    Ctx.inputs = {}
    S.structured(Ctx())
    assert seen["schema"] == {"type": "object"}


def _planned_ticket(eng):
    t = eng.create_ticket("Vidéo")
    eng.activate(t.id)
    plan = Task(ticket_id=t.id, title="plan", capability="plan.request", inputs={"request": "une vidéo"})
    eng.add_tasks(t.id, [plan])
    step = Task(ticket_id=t.id, title="concept", capability="content.structured", max_attempts=1)
    after = Task(ticket_id=t.id, title="animation", capability="software.generate", depends_on=[step.id])
    eng.complete_run(eng.start_run(plan.id, "builtin.planner").id, new_tasks=[step, after])
    return t, step, after


def test_a_failed_plan_gets_one_new_plan_then_fails(eng):
    t, step, after = _planned_ticket(eng)
    eng.fail_run(eng.start_run(step.id, "builtin.content-structured").id, "params.schema is required")
    assert eng.store.require(Ticket, t.id).status == TicketStatus.ACTIVE
    tasks = eng.store.find(Task, ticket_id=t.id)
    again = [x for x in tasks if x.capability == "plan.request" and x.params.get("replan")]
    assert len(again) == 1 and "params.schema is required" in again[0].params["replan"] and again[0].status == TaskStatus.READY
    assert again[0].inputs == {"request": "une vidéo"}
    assert (
        eng.store.require(Task, step.id).status == TaskStatus.CANCELLED and eng.store.require(Task, after.id).status == TaskStatus.CANCELLED
    )
    # the second plan fails the same way: no third plan, the ticket fails
    s2 = Task(ticket_id=t.id, title="concept 2", capability="content.structured", max_attempts=1)
    eng.complete_run(eng.start_run(again[0].id, "builtin.planner").id, new_tasks=[s2])
    eng.fail_run(eng.start_run(s2.id, "builtin.content-structured").id, "boom")
    assert eng.store.require(Ticket, t.id).status == TicketStatus.FAILED
    assert len([x for x in eng.store.find(Task, ticket_id=t.id) if x.capability == "plan.request"]) == 2


def test_a_failed_planning_is_not_planned_again(eng):
    t = eng.create_ticket("x")
    eng.activate(t.id)
    plan = Task(ticket_id=t.id, title="plan", capability="plan.request", max_attempts=1)
    eng.add_tasks(t.id, [plan])
    eng.fail_run(eng.start_run(plan.id, "builtin.planner").id, "no plan")
    assert eng.store.require(Ticket, t.id).status == TicketStatus.FAILED


def test_video_recipe_and_component_are_installed(tmp_path):
    from importlib import resources

    from usine.registry import Registry

    reg = Registry(Store(tmp_path / "r.db"))
    ids = reg.load_dir(resources.files("usine") / "components")
    assert "builtin.video-comfy" in ids and "media.video" in reg.capabilities()
    assert "short-video" in P.load_recipes()
    r = P.load_recipes()["short-video"]
    assert [t["capability"] for t in r["tasks"]] == ["media.video", "deliver.package"]


def test_duration_and_shots():
    assert V.duration_from_text("génère une courte vidéo de 2min mettant en scène un woombat") == 120
    assert V.duration_from_text("un clip de 45 secondes") == 45
    assert V.duration_from_text("1 min 30 s de combat") == 90
    assert V.duration_from_text("une vidéo de combat") == 30
    assert V.plan_scenes(120) == 24 and V.plan_scenes(3) == 1 and V.plan_scenes(10000) == 60


def test_any_storyboard_shape_becomes_n_shots():
    sb = V.normalise_storyboard(
        {"style_animation": "cartoon", "scene_list": [{"scene_number": 1, "description": "un wombat"}, {"description": "des crabes"}]}, 3
    )
    assert sb["style"] == "cartoon" and [s["image_prompt"] for s in sb["scenes"]] == ["un wombat", "des crabes", "un wombat"]
    assert V.normalise_storyboard({"data": {"scenes": ["a", "b", "c"]}}, 2)["scenes"][1]["motion_prompt"] == "b"
    assert V.normalise_storyboard({"nothing": 1}, 4)["scenes"] == []


# ---------------------------------------------------------------- the whole pipeline against a fake ComfyUI and the real ffmpeg
@pytest.fixture
def u(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    app = build(load())
    yield app
    app.close()


def _video_ctx(u, tmp_path, **inputs):
    import time

    from usine.adapters.base import RunContext

    t = Task(ticket_id="tkt_video", title="Vidéo", capability="media.video", params={"seconds": 15})
    return RunContext(
        task=t, inputs=inputs, run_id="run_v", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 120, settings=u.settings
    )


def _no_studio(monkeypatch):
    """The Studio must never be called: any HTTP request to port 3100 fails the test."""
    import urllib.request

    real = urllib.request.urlopen

    def guard(req, *a, **k):
        url = req if isinstance(req, str) else req.full_url
        assert ":3100" not in url, f"the factory called the Studio: {url}"
        return real(req, *a, **k)

    monkeypatch.setattr(urllib.request, "urlopen", guard)


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_video_pipeline_end_to_end(u, tmp_path, monkeypatch):
    import json

    from fake_comfy import use

    from usine.builtins import comfy as C

    srv, calls, root = use(monkeypatch, tmp_path)
    _no_studio(monkeypatch)
    sb = {
        "style": "cartoon",
        "scenes": [
            {"image_prompt": "un wombat", "motion_prompt": "il saute"},
            {"image_prompt": "des crabes de l'espace", "motion_prompt": "ils attaquent"},
        ],
    }
    r = V.video(_video_ctx(u, tmp_path, storyboard=sb))
    assert r.outputs["shots"] == 3 and r.outputs["skipped"] == [] and 1.0 <= r.outputs["seconds"] <= 2.5  # 8 frames at 16 fps per shot
    assert [c[0] for c in calls] == ["qwen"] * 3 + ["wan"] * 3 and "cartoon" in calls[0][1]  # images first, then animations
    wan = calls[3][2]
    assert wan["8"]["inputs"]["width"] == 928 and wan["8"]["inputs"]["height"] == 528 and wan["8"]["inputs"]["length"] == 81
    assert wan["5"]["inputs"]["image"].startswith("usine/") and (root / "input" / wan["5"]["inputs"]["image"]).exists()
    prog = C.read_progress(u.settings.home, "tkt_video")
    assert prog["termine"] and prog["fait"] == 3 and prog["total"] == 3 and "plan_01.mp4" in prog["fichiers"]
    assert C.busy() is None  # the marker is gone once ComfyUI is done
    # a second run takes the finished shots back: nothing sent to ComfyUI
    calls.clear()
    V.video(_video_ctx(u, tmp_path, storyboard=sb))
    assert calls == []
    assert json.loads((u.settings.home / "media" / "tkt_video" / "progress.json").read_text(encoding="utf-8"))["fait"] == 3
    srv.shutdown()


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_a_finished_video_is_reworked_from_a_new_ticket(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)
    sb = {"scenes": [{"image_prompt": f"scene {k}", "motion_prompt": "x"} for k in (1, 2, 3)]}
    V.video(_video_ctx(u, tmp_path, storyboard=sb))
    old = u.settings.home / "media" / "tkt_video"
    before = (old / "plan_02.mp4").read_bytes()
    calls.clear()
    ctx = _video_ctx(u, tmp_path, source="tkt_video", redo=2)
    ctx.task.ticket_id = "tkt_retouche"  # a finished ticket takes no new task: the rework has its own
    r = V.video(ctx)
    new = u.settings.home / "media" / "tkt_retouche"
    assert [c[0] for c in calls] == ["qwen", "wan"] and r.outputs["shots"] == 3
    assert (old / "plan_02.mp4").read_bytes() == before and not (old / "plan_02.v1.mp4").exists()
    assert (new / "video.mp4").exists() and (new / "plan_02.v1.mp4").exists()
    for bad in ("tkt_unknown", "../tkt_video"):
        ctx = _video_ctx(u, tmp_path, source=bad, redo=1)
        ctx.task.ticket_id = "tkt_other"
        with pytest.raises(V.AdapterError):
            V.video(ctx)
    srv.shutdown()


def test_shot_numbers_from_any_form():
    assert V.shot_numbers("2,3", 3) == [2, 3] and V.shot_numbers([3, "1", 9, 0], 3) == [1, 3]
    assert V.shot_numbers(2, 3) == [2] and V.shot_numbers(None, 3) == [] and V.shot_numbers("plan 2 et 2", 3) == [2]


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_one_shot_can_be_made_again_without_losing_the_old_one(u, tmp_path, monkeypatch):
    import json

    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)
    sb = {"scenes": [{"image_prompt": f"scene {k}", "motion_prompt": f"move {k}"} for k in (1, 2, 3)]}
    first = _video_ctx(u, tmp_path, storyboard=sb)
    V.video(first)
    cache = u.settings.home / "media" / "tkt_video"
    seeds = json.loads((cache / "shots.json").read_text(encoding="utf-8"))["shots"]["2"]
    assert seeds["image_seed"] and seeds["motion_seed"] and seeds["image_prompt"] == "scene 2"

    calls.clear()
    again = _video_ctx(u, tmp_path, redo="2")
    V.video(again)
    assert [c[0] for c in calls] == ["qwen", "wan"] and "scene 2" in calls[0][1]
    assert (cache / "plan_02.v1.mp4").exists() and (cache / "plan_02.v1.png").exists() and (cache / "plan_02.mp4").exists()
    # the same task run again (retry after a stop) does not redo the shot a second time
    calls.clear()
    V.video(again)
    assert calls == [] and not (cache / "plan_02.v2.mp4").exists()

    calls.clear()
    V.video(_video_ctx(u, tmp_path, reanimate=[3]))  # the image is kept, only the animation is made again
    assert [c[0] for c in calls] == ["wan"] and (cache / "plan_03.v1.mp4").exists() and not (cache / "plan_03.v1.png").exists()
    srv.shutdown()


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_a_redo_that_fails_keeps_the_previous_shot(u, tmp_path, monkeypatch):
    import json

    from fake_comfy import use

    srv, _calls, _root = use(monkeypatch, tmp_path, fail_if=("crabes",))
    sb = {"scenes": [{"image_prompt": f"scene {k}", "motion_prompt": "x"} for k in (1, 2, 3)]}
    V.video(_video_ctx(u, tmp_path, storyboard=sb))
    cache = u.settings.home / "media" / "tkt_video"
    before = (cache / "plan_02.mp4").read_bytes()
    saved = json.loads((cache / "storyboard.json").read_text(encoding="utf-8"))
    saved["scenes"][1]["image_prompt"] = "crabes"  # edited by hand, then asked again
    (cache / "storyboard.json").write_text(json.dumps(saved), encoding="utf-8")
    r = V.video(_video_ctx(u, tmp_path, redo=[2]))
    assert r.outputs["shots"] == 3 and "out of memory" in r.outputs["skipped"][0]
    assert (cache / "plan_02.mp4").read_bytes() == before and (cache / "plan_02.png").exists()
    srv.shutdown()


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_video_skips_a_failing_shot_but_not_too_many(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path, fail_if=("crabes",))
    sb = {
        "scenes": [
            {"image_prompt": "un wombat", "motion_prompt": "saute"},
            {"image_prompt": "crabes", "motion_prompt": "x"},
            {"image_prompt": "un arbre", "motion_prompt": "y"},
        ]
    }
    r = V.video(_video_ctx(u, tmp_path, storyboard=sb))
    assert r.outputs["shots"] == 2 and len(r.outputs["skipped"]) == 1 and "out of memory" in r.outputs["skipped"][0]
    sb2 = {
        "scenes": [
            {"image_prompt": "crabes", "motion_prompt": "x"},
            {"image_prompt": "crabes 2", "motion_prompt": "y"},
            {"image_prompt": "un wombat", "motion_prompt": "z"},
        ]
    }
    t = _video_ctx(u, tmp_path, storyboard=sb2)
    t.task.ticket_id = "tkt_other"
    with pytest.raises(V.AdapterError, match="2 shot"):
        V.video(t)
    srv.shutdown()


def test_code_loops_say_the_factory_makes_a_video(tmp_path, monkeypatch):
    from usine.builtins import comfy as C
    from usine.host import GpuGate, GpuRefused

    monkeypatch.setenv("USINE_MEDIA_BUSY", str(tmp_path / "busy.json"))
    gate = GpuGate("http://127.0.0.1:9", None, None)
    monkeypatch.setattr(gate, "unload_ollama", lambda: [])
    assert gate.blocked() is None
    p = C.Progress(tmp_path / "m", "tkt_w", "Vidéo du wombat", "video", total=24)
    p.step("plan 3 : animation (Wan 2.2, 5 s)", 2)
    key, why = gate.blocked()
    assert key == "media:tkt_w" and "vidéo" in why and "plan 3 sur 24" in why and "Studio" not in why
    with pytest.raises(GpuRefused, match="plan 3 sur 24"):
        gate.enter("generate")
    p.finish()
    assert gate.blocked() is None


# ---------------------------------------------------------------- 17/12: art direction shared by the shots and the videos
@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_shots_share_the_fiche_the_seed_and_the_reference(u, tmp_path, monkeypatch):
    import json

    from fake_comfy import use

    srv, calls, root = use(monkeypatch, tmp_path)
    verdicts = []

    def expert(ctx, role, prompt, schema, **k):
        if "reference sheet of a production" in prompt:  # 23/12: the sheet itself is checked against the fiche, first of all
            return {"score": 9, "brief_score": 9, "issues": []}
        verdicts.append(len(k.get("images") or []))
        return {"score": 4 if len(verdicts) == 2 else 9, "issues": ["the coat is red instead of blue"] if len(verdicts) == 2 else []}

    monkeypatch.setattr("usine.builtins.llm.ask_json", expert)
    bible = {"style": "gouache film", "palette": "teal and amber", "characters": [{"name": "Mona", "description": "a girl of ten, blue coat, black bob"}]}
    sb = {"bible": bible, "scenes": [{"image_prompt": f"shot {k} in the street", "motion_prompt": "walks", "characters": ["Mona"]} for k in (1, 2, 3)]}
    V.video(_video_ctx(u, tmp_path, storyboard=sb))
    qwen = [c for c in calls if c[0] == "qwen"]
    sheet, shots_calls = qwen[0], qwen[1:4]
    assert "Character reference sheet" in sheet[1] and "no scenery" in sheet[1] and "LoadImage" not in {n["class_type"] for n in sheet[2].values()}
    assert len({c[2]["11"]["inputs"]["seed"] for c in shots_calls}) == 1  # the common seed of the fiche, not one random seed per shot
    assert all("gouache film" in c[1] and "a girl of ten, blue coat, black bob" in c[1] for c in qwen)  # the same words everywhere
    assert all("LoadImage" in {n["class_type"] for n in c[2].values()} and "reference image" in c[1] for c in shots_calls)
    cache = u.settings.home / "media" / "tkt_video"
    assert (cache / "bible.json").exists() and (cache / "plan_01.png").exists()
    shots = json.loads((cache / "shots.json").read_text(encoding="utf-8"))["shots"]
    assert shots["2"]["coherence"]["rerolled"] and not shots["1"]["coherence"].get("rerolled") and not shots["3"]["coherence"].get("rerolled")
    assert verdicts[0] == 2  # the expert sees the reference and the shot
    assert "coat is red" in " ".join(c[1] for c in qwen[4:])  # the remarks went into the second try of shot 2
    assert [c[0] for c in calls].count("wan") == 3


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_a_second_video_of_a_project_with_an_owner_art_direction_takes_the_same_fiche_and_reference(u, tmp_path, monkeypatch):
    from fake_comfy import use

    from usine.contracts import Project, Ticket

    srv, calls, _root = use(monkeypatch, tmp_path)
    monkeypatch.setattr("usine.builtins.llm.ask_json", lambda *a, **k: {"score": 9, "issues": []})
    from usine import structure

    u.store.put(Project(id="film", name="Film"))
    structure.ensure(u.store, u.store.get(Project, "film"))
    structure.edit(u.store, "film", {"action": "add_item", "section": "art", "text": "ink and watercolour"})  # confirmed by the owner
    for tid in ("tkt_a", "tkt_b"):
        u.store.put(Ticket(id=tid, title=tid, project_id="film"))
    first = _video_ctx(u, tmp_path, storyboard={"style": "ink and watercolour", "scenes": [{"image_prompt": "a fox", "motion_prompt": "runs"}]})
    first.task.ticket_id = "tkt_a"
    first.params["seconds"] = 5
    V.video(first)
    calls.clear()
    second = _video_ctx(u, tmp_path, storyboard={"style": "something else entirely", "scenes": [{"image_prompt": "an owl", "motion_prompt": "flies"}]})
    second.task.ticket_id = "tkt_b"
    second.params["seconds"] = 5
    V.video(second)
    qwen = next(c for c in calls if c[0] == "qwen")
    assert "ink and watercolour" in qwen[1] and "something else" not in qwen[1]  # the project's art direction wins
    assert "LoadImage" in {n["class_type"] for n in qwen[2].values()}  # and the first video's picture is the reference
    assert (u.settings.home / "art" / "film" / "bible.json").exists() and (u.settings.home / "art" / "film" / "reference.png").exists()


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_a_second_video_of_an_unconfirmed_project_does_not_inherit_the_first_ones_fiche(u, tmp_path, monkeypatch):
    from fake_comfy import use

    from usine.contracts import Project, Ticket

    srv, calls, _root = use(monkeypatch, tmp_path)
    monkeypatch.setattr("usine.builtins.llm.ask_json", lambda *a, **k: {"score": 9, "issues": []})
    u.store.put(Project(id="film", name="Film"))
    for tid in ("tkt_a", "tkt_b"):
        u.store.put(Ticket(id=tid, title=tid, project_id="film"))
    first = _video_ctx(u, tmp_path, storyboard={"style": "ink and watercolour", "scenes": [{"image_prompt": "a fox", "motion_prompt": "runs"}]})
    first.task.ticket_id = "tkt_a"
    first.params["seconds"] = 5
    V.video(first)
    calls.clear()
    second = _video_ctx(u, tmp_path, storyboard={"style": "something else entirely", "scenes": [{"image_prompt": "an owl", "motion_prompt": "flies"}]})
    second.task.ticket_id = "tkt_b"
    second.params["seconds"] = 5
    V.video(second)
    qwen = next(c for c in calls if c[0] == "qwen")
    # 23/12 (B02A01 -> B02A06): nothing the owner confirmed, so the fox's fiche and picture stay with the fox
    assert "ink and watercolour" not in qwen[1] and "something else" in qwen[1]
    assert "LoadImage" not in {n["class_type"] for n in qwen[2].values()}


def test_the_expert_waits_for_the_card_and_never_stops_a_video(u, tmp_path, monkeypatch):
    from usine.builtins import artdir as A

    monkeypatch.setattr(V.time, "sleep", lambda s: None)
    answers = [V.CardBusy("ComfyUI worked a moment ago"), {"score": 7, "issues": ["hair is longer"]}]

    def expert(ctx, role, prompt, schema, **k):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    monkeypatch.setattr("usine.builtins.llm.ask_json", expert)
    png = tmp_path / "a.png"
    png.write_bytes(b"x")
    bible = A.normalise({"style": "s"})
    v = V._judge(_video_ctx(u, tmp_path), bible, {"image_prompt": "p"}, png, png)
    assert v["score"] == 7 and v["issues"] == ["hair is longer"] and answers == []
    monkeypatch.setattr("usine.builtins.llm.ask_json", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no model")))
    assert V._judge(_video_ctx(u, tmp_path), bible, {"image_prompt": "p"}, png, None)["note"] == "unchecked"


# ---------------------------------------------------------------- 22/12: the attached photo is the identity truth
SOURCE_FACTS = {
    "people": [
        {
            "name": "Man with black glasses",
            "description": "Adult man, curly dark brown hair, full dark beard, black-rimmed glasses, dark T-shirt, seated at the "
            "foreground with one hand near his mouth.",
            "position": "foreground right, seated",
            "closest_to_camera": True,
            "wearing_brown": False,
        },
        {
            "name": "Man in brown puffer jacket",
            "description": "Adult man, short dark hair, glasses, short dark beard, brown quilted hooded puffer jacket over a white "
            "T-shirt, light grey jeans, standing in the middle of the photo.",
            "position": "centre, standing",
            "closest_to_camera": False,
            "wearing_brown": True,
        },
    ],
    "setting": "A bar or restaurant interior with dark walls, round red tables and wooden chairs.",
}


def _grounded_storyboard(*, characters=None):
    characters = characters or [
        {"name": "Man with black glasses", "description": "a generic spiky-haired warrior in glowing armour"},
        {"name": "Man in brown puffer jacket", "description": "a mysterious swordsman in a long tattered coat"},
    ]
    return {
        "style": "dynamic shonen anime",
        "bible": {
            "style": "dynamic shonen anime",
            "palette": "warm reds, deep browns, electric blue highlights",
            "characters": characters,
            "places": [{"name": "Neon arena", "description": "a ruined city arena at sunset"}],
        },
        "scenes": [
            {
                "image_prompt": "Medium shot: the two men face each other in the arena",
                "motion_prompt": "they dash at each other",
                "characters": ["Man with black glasses", "Man in brown puffer jacket"],
                "place": "Neon arena",
            },
            {
                "image_prompt": "Close-up on the man with glasses charging a punch",
                "motion_prompt": "the camera pushes in",
                "characters": ["Man with black glasses"],
                "place": "Neon arena",
            },
        ],
    }


def test_the_source_photo_is_analysed_and_its_real_cast_grounds_the_storyboard(u, tmp_path, monkeypatch):
    ctx = _video_ctx(u, tmp_path)
    calls = []

    def fake_ask(ctx_, role, prompt, schema, **kw):
        calls.append({"role": role, "prompt": prompt, "schema": schema, "images": kw.get("images") or []})
        return _grounded_storyboard()

    monkeypatch.setattr(V, "ask_json", fake_ask)
    sb = V._storyboard(ctx, 2, 10, None, source_facts=SOURCE_FACTS)
    assert calls and calls[0]["role"] == "writer" and not calls[0]["images"]  # the writer works from the analysis, not the raw photo
    prompt = calls[0]["prompt"]
    assert "SOURCE PHOTO ANALYSIS" in prompt
    assert "Man with black glasses" in prompt and "black-rimmed glasses" in prompt
    assert "brown quilted hooded puffer jacket" in prompt and "must not become a long coat" in prompt
    assert "closest_to_camera" in prompt and "RULES FOR THE SOURCE PEOPLE" in prompt
    # The model had paraphrased/ignored the descriptions in its bible: they are replaced by the observed facts.
    by_name = {c["name"]: c["description"] for c in sb["bible"]["characters"]}
    assert by_name["Man with black glasses"] == SOURCE_FACTS["people"][0]["description"]
    assert by_name["Man in brown puffer jacket"] == SOURCE_FACTS["people"][1]["description"]
    assert "glowing armour" not in by_name["Man with black glasses"]
    assert "tattered coat" not in by_name["Man in brown puffer jacket"]


LEGACY_WORDS = ("puffer", "tattered", "anime", "manteau marron", "le personnage au premier plan", "fight staging")


def _writer_prompt(u, tmp_path, monkeypatch, *, request, source_facts):
    ctx = _video_ctx(u, tmp_path, request=request)
    seen = []

    def fake_ask(ctx_, role, prompt, schema, **kw):
        seen.append(prompt)
        return _grounded_storyboard()

    monkeypatch.setattr(V, "ask_json", fake_ask)
    V._storyboard(ctx, 2, 10, None, source_facts=source_facts)
    return seen[0]


def test_the_writer_prompt_has_no_fight_or_project_specific_wording(u, tmp_path, monkeypatch):
    """23/12 (B10M04 Nautilus): every video was asked for « a fight or a climax » and a brown puffer jacket."""
    nautilus = "Demonstration mecanique du Nautilus : coque en coupe, helice, de 22 a 26 s"
    prompt = _writer_prompt(u, tmp_path, monkeypatch, request=nautilus, source_facts=None)
    assert "a fight or a climax" not in prompt
    assert "Do not add a fight" in prompt and "step by step" in prompt
    low = prompt.lower()
    assert not [w for w in LEGACY_WORDS if w in low]


def test_a_photo_without_people_adds_no_people_rules(u, tmp_path, monkeypatch):
    """The analysis answered people: [] for the Nautilus, yet the prompt still demanded the foreground man in brown."""
    facts = {"people": [], "setting": "a brass submarine hull cut in half"}
    prompt = _writer_prompt(u, tmp_path, monkeypatch, request="demonstration du Nautilus", source_facts=facts)
    assert "SOURCE PHOTO ANALYSIS" in prompt and "brass submarine hull" in prompt
    assert "RULES FOR THE SOURCE PEOPLE" not in prompt
    assert "do NOT invent characters" in prompt
    assert not [w for w in LEGACY_WORDS if w in prompt.lower()]


def test_source_analysis_waits_for_the_comfy_grace_instead_of_failing(u, tmp_path, monkeypatch):
    """22/12: the first media.video step after an image got « GPU réservé : file ComfyUI occupée » and died in 0.09 s."""
    from usine.adapters.base import CardBusy

    ctx = _video_ctx(u, tmp_path)
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"fake source photo")
    calls = []

    def flaky(ctx_, role, prompt, schema, **kw):
        calls.append(role)
        if len(calls) == 1:
            raise CardBusy("GPU réservé : file ComfyUI occupée")
        return SOURCE_FACTS

    monkeypatch.setattr(V, "ask_json", flaky)
    monkeypatch.setattr(V.time, "sleep", lambda s: None)
    assert V._analyse_source(ctx, photo) == SOURCE_FACTS
    assert calls == ["vision", "vision"]


def test_a_storyboard_that_replaces_the_source_people_is_refused():
    generic = {
        "bible": {"characters": [{"name": "Protagonist", "description": "spiky hair, tactical armour"}]},
        "scenes": [{"image_prompt": "fight", "motion_prompt": "x", "characters": ["Protagonist"]}],
    }
    problem = V._source_cast_check(generic, SOURCE_FACTS)
    assert problem and "Man with black glasses" in problem and "Man in brown puffer jacket" in problem
    good = _grounded_storyboard()
    assert V._source_cast_check(good, SOURCE_FACTS) is None
    # the brown-clothed person exists in the photo: the story must not turn him into a second stranger
    only_hero = _grounded_storyboard()
    for scene in only_hero["scenes"]:
        scene["characters"] = [c for c in scene["characters"] if c != "Man in brown puffer jacket"]
    problem = V._source_cast_check(only_hero, SOURCE_FACTS)
    assert problem and "Man in brown puffer jacket" in problem


def test_a_redo_ticket_keeps_the_photo_of_its_source_ticket(u, tmp_path):
    """redo_shot creates a ticket without a request: the source ticket's image still fixes the art-direction key."""
    from usine.contracts import Request, Ticket

    photo = u.artifacts.put_bytes("inputs/photo.jpg", b"\xff\xd8 source", filename="photo.jpg", mime="image/jpeg")
    request = Request(text="combat", attachments=[photo.id])
    u.store.put(request)
    u.store.put(Ticket(id="tkt_source", title="source", request_id=request.id, project_id="animation-2d"))
    u.store.put(Ticket(id="tkt_redo", title="redo", project_id="animation-2d"))
    ctx = _video_ctx(u, tmp_path, source="tkt_source", redo="2")
    ctx.task.ticket_id = "tkt_redo"
    assert V._source_image(ctx) == u.artifacts.path(photo)


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_a_recipe_video_finds_the_request_photo_and_generates_an_anime_sheet_from_it(u, tmp_path, monkeypatch):
    """The short-video recipe only gave `request` as input. The attachment must still reach the video component."""
    import json

    from fake_comfy import use

    from usine.contracts import Request, Ticket

    srv, calls, _root = use(monkeypatch, tmp_path)
    photo = u.artifacts.put_bytes(
        "inputs/photo.jpg", b"\xff\xd8\xff\xe0 fake source photo", filename="photo.jpg", mime="image/jpeg"
    )
    request = Request(text="combat, style animé", attachments=[photo.id])
    u.store.put(request)
    ticket = Ticket(id="tkt_video", title="Combat Épique en Style Animé", request_id=request.id, project_id="animation-2d")
    u.store.put(ticket)
    # a first production had written a generic fiche for the project; this ticket must not inherit it
    stale = u.settings.home / "art" / "animation-2d"
    stale.mkdir(parents=True, exist_ok=True)
    (stale / "bible.json").write_text(
        '{"style":"generic shonen","characters":[{"name":"Protagonist","description":"spiky hair, tactical gear"}]}',
        encoding="utf-8",
    )
    seen = []

    def fake_llm(ctx, role, prompt, schema, **kw):
        if schema is V.SOURCE_ANALYSIS_SCHEMA:
            seen.append(("vision", kw.get("images") or [], prompt))
            return SOURCE_FACTS
        if schema is V.STORYBOARD_SCHEMA:
            seen.append(("writer", kw.get("images") or [], prompt))
            return _grounded_storyboard()
        return {"score": 9, "brief_score": 9, "issues": []}

    monkeypatch.setattr(V, "ask_json", fake_llm)
    monkeypatch.setattr("usine.builtins.llm.ask_json", fake_llm)
    ctx = _video_ctx(u, tmp_path, request="combat, style animé")
    ctx.params["seconds"] = 5
    r = V.video(ctx)
    assert r.outputs["shots"] == 1 and r.outputs["skipped"] == []
    assert [kind for kind, _images, _prompt in seen[:2]] == ["vision", "writer"]
    assert len(seen[0][1]) == 1  # the vision model really received the source photo
    assert "generic shonen" not in seen[1][2] and "tactical gear" not in seen[1][2]  # no poisoned project bible
    qwen = [c for c in calls if c[0] == "qwen"]
    assert len(qwen) == 2  # the anime character sheet, then the only shot
    sheet_prompt, sheet_graph = qwen[0][1], qwen[0][2]
    assert "Using the attached photo of the real people" in sheet_prompt and "Man with black glasses" in sheet_prompt
    assert "LoadImage" in {n["class_type"] for n in sheet_graph.values()}
    assert "spiky" not in sheet_prompt and "tactical" not in sheet_prompt
    cache = u.settings.home / "media" / "tkt_video"
    analysis = u.artifacts.latest("tkt_video", "planning/source_analysis.json")
    assert analysis is not None and "brown quilted hooded puffer jacket" in u.artifacts.read_text(analysis)
    bible = json.loads((cache / "bible.json").read_text(encoding="utf-8"))
    assert bible["style"] == "dynamic shonen anime"
    assert bible["characters"][0]["description"] == SOURCE_FACTS["people"][0]["description"]
    srv.shutdown()
