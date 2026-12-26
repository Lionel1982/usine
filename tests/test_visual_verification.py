"""B02A01 (23/12): a jellyfish video with human legs was approved. The reviewers never saw a picture, the reference sheet drew
the "character" as a standing human and nothing compared the pictures with the words of the request."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from usine import review
from usine.app import build
from usine.builtins import artdir as A
from usine.builtins import video
from usine.config import load

BIBLE = {
    "style": "elegant vector art",
    "palette": "navy and cyan",
    "negative": "",
    "seed": 11,
    "characters": [{"name": "Medusa", "description": "A bioluminescent jellyfish with a glowing bell and six arms."}],
    "places": [],
    "reference": "",
    "version": 1,
}


def test_sheet_prompt_keeps_non_human_subjects_non_human():
    p = A.sheet_prompt(BIBLE)
    assert "Character reference sheet" in p and "no scenery" in p
    assert "never as a human or humanoid figure" in p and "respect every count" in p
    assert "standing" not in p  # a stance that only a person has
    assert A.sheet_prompt(BIBLE, hint="legs on the jellyfish").endswith("Correction: legs on the jellyfish")


def test_shot_judge_and_sheet_judge_check_anatomy_against_the_words():
    sc = {"image_prompt": "a jellyfish drifting", "characters": ["Medusa"]}
    assert "DESCRIPTIONS" in A.judge_prompt(BIBLE, sc, True) and "even when the reference shows the same defect" in A.judge_prompt(BIBLE, sc, True)
    sheet = A.sheet_judge_prompt(BIBLE)
    assert "six arms" in sheet and "human legs" in sheet and "brief_score" in sheet


def test_reference_prompt_repeats_the_anatomy_rule():
    sc = {"image_prompt": "a jellyfish drifting", "characters": ["Medusa"]}
    assert A.ANATOMY_RULE in A.image_prompt(BIBLE, sc, with_reference=True)


class _Prog:
    def step(self, *a, **k):
        pass

    def tick(self, *a, **k):
        pass


class _Comfy:
    def __init__(self, tmp: Path):
        self.n = 0
        self.tmp = tmp

    def to_input(self, p, name):
        return name

    def run(self, g, left, tick):
        return g

    def outputs(self, g):
        self.n += 1
        f = self.tmp / f"out{self.n}.png"
        f.write_bytes(b"png" + bytes([self.n]))
        return [f]


def _sheet_env(tmp_path, monkeypatch, answers):
    prompts, calls = [], []
    monkeypatch.setattr(video.C, "qwen_graph", lambda prompt, seed, steps, prefix, fmt, images=None: prompts.append((prompt, seed)) or prompt)
    monkeypatch.setattr(video, "_left", lambda ctx: 600.0)

    def fake_ask(ctx, role, prompt, schema, images=None, **kw):
        calls.append((role, bool(images)))
        return answers.pop(0)

    import usine.builtins.llm as llm

    monkeypatch.setattr(llm, "ask_json", fake_ask)
    ctx = SimpleNamespace(task=SimpleNamespace(ticket_id="tkt_x"), log=lambda m: None, params={})
    cache, home = tmp_path / "cache", tmp_path / "home"
    cache.mkdir()
    home.mkdir()
    return ctx, cache, home, prompts, calls


def test_a_reference_sheet_that_contradicts_the_fiche_is_made_again_with_the_remarks(tmp_path, monkeypatch):
    ctx, cache, home, prompts, calls = _sheet_env(
        tmp_path, monkeypatch,
        [{"score": 8, "brief_score": 2, "issues": ["human legs under the jellyfish"]}, {"score": 9, "brief_score": 9, "issues": []}],
    )
    video._ensure_sheet(ctx, _Comfy(tmp_path), cache, home, "k", BIBLE, True, _Prog())
    assert len(prompts) == 2 and "human legs under the jellyfish" in prompts[1][0] and prompts[0][1] != prompts[1][1]
    assert calls == [("writer", True), ("writer", True)]
    assert A.reference_path(home, cache, "k") is not None


def test_a_reference_sheet_that_stays_wrong_is_not_used(tmp_path, monkeypatch):
    bad = {"score": 8, "brief_score": 2, "issues": ["legs"]}
    ctx, cache, home, prompts, _ = _sheet_env(tmp_path, monkeypatch, [dict(bad), dict(bad)])
    video._ensure_sheet(ctx, _Comfy(tmp_path), cache, home, "k", BIBLE, True, _Prog())
    assert len(prompts) == 2 and A.reference_path(home, cache, "k") is None  # the first shot becomes the reference instead


def test_a_sheet_the_expert_cannot_judge_is_accepted(tmp_path, monkeypatch):
    ctx, cache, home, prompts, _ = _sheet_env(tmp_path, monkeypatch, [])
    video._ensure_sheet(ctx, _Comfy(tmp_path), cache, home, "k", BIBLE, True, _Prog())  # fake_ask raises IndexError
    assert len(prompts) == 1 and A.reference_path(home, cache, "k") is not None


def test_the_first_shot_is_judged_against_the_words_not_taken_for_granted(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(video, "_judge", lambda ctx, bible, sc, png, ref: seen.append(ref) or {"score": 9, "issues": []})
    monkeypatch.setattr(video.C, "clear_busy", lambda *a: None)
    monkeypatch.setattr(video, "_free_ollama", lambda *a, **k: None)
    cache, home = tmp_path / "cache", tmp_path / "home"
    cache.mkdir()
    home.mkdir()
    (cache / "plan_01.png").write_bytes(b"x")
    A.keep_reference(home, cache, "k", cache / "plan_01.png")
    shots = {"shots": {"1": {"is_reference": True}}}
    ctx = SimpleNamespace(task=SimpleNamespace(ticket_id="t"), log=lambda m: None)
    video._expert_pass(ctx, SimpleNamespace(free=lambda: None), cache, home, "k", [1], [{"image_prompt": "x"}], BIBLE, True, _Prog(), shots)
    assert seen == [None] and shots["shots"]["1"]["coherence"]["score"] == 9


# ---------------------------------------------------------------------------------------------- the reviewers see the pictures
def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "0")
    return build(load())


def _tiny_video(tmp_path) -> Path | None:
    ff = video.ffmpeg_path()
    if not ff:
        return None
    out = tmp_path / "v.mp4"
    r = subprocess.run([ff, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=160x90:d=2:r=10", "-pix_fmt", "yuv420p", str(out)],
                       capture_output=True, timeout=120)
    return out if r.returncode == 0 and out.is_file() else None


def test_reviewers_receive_still_frames_of_a_video(tmp_path, monkeypatch):
    clip = _tiny_video(tmp_path)
    if clip is None:
        pytest.skip("ffmpeg not available")
    u = _app(tmp_path / "home", monkeypatch)
    try:
        t = u.engine.create_ticket("une meduse")
        u.artifacts.put_bytes("result/video.mp4", clip.read_bytes(), ticket_id=t.id)
        ctx = SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=t.id))
        text, pictures, facts = review._inspection(ctx)
        assert len(pictures) == review.VIDEO_FRAMES
        assert facts["inventory"][0]["frames"] == review.VIDEO_FRAMES and "regarde-les" in text
    finally:
        u.close()


def test_a_video_without_ffmpeg_is_still_inventoried(tmp_path, monkeypatch):
    u = _app(tmp_path / "home", monkeypatch)
    try:
        monkeypatch.setattr(video, "ffmpeg_path", lambda: None)
        t = u.engine.create_ticket("une meduse")
        u.artifacts.put_bytes("result/video.mp4", b"\x00\x00\x00\x18ftypmp42", ticket_id=t.id)
        ctx = SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=t.id))
        text, pictures, facts = review._inspection(ctx)
        assert pictures == [] and facts["inventory"][0]["frames"] == 0 and "média binaire" in text
    finally:
        u.close()


def test_expert_is_told_to_compare_pictures_with_the_request_and_to_check_deliverables(tmp_path, monkeypatch):
    got = {}

    def fake_ask(ctx, role, prompt, schema, **kw):
        got.update(prompt=prompt, images=kw.get("images"))
        return {"summary": "ok", "items": []}

    monkeypatch.setattr(review, "ask_json", fake_ask)
    monkeypatch.setattr(review, "production", lambda ctx: ("WHAT WAS ASKED: a jellyfish", ["aGk="]))
    monkeypatch.setattr(review, "_model_defects", lambda ctx: [])
    ctx = SimpleNamespace(params={}, log=lambda m: None)
    review.expert(ctx)
    assert "six arms" in got["prompt"] and "human legs" in got["prompt"] and "INVENTAIRE" in got["prompt"]
    assert got["images"] == ["aGk="]


# ---------------------------------------------------------------------------------------------- B02A06: no leak between requests
def _two_tickets(u, owner_art: bool = False):
    from usine import structure
    from usine.contracts import Project

    p = Project(id="banc", name="Banc", description="Banc animation 2D")
    u.store.put(p)
    jelly = u.engine.create_ticket("meduse", goal="Boucle d'une meduse bioluminescente", project_id=p.id)
    cat = u.engine.create_ticket("chat", goal="12 images aquarelle : le chat et la tasse", project_id=p.id)
    st = structure.ensure(u.store, p)
    structure.add_item(st, "art", "Elegant vector art, bioluminescent glows, neon cyan", src="deduced", ticket=jelly.id)
    structure.add_item(st, "art", "Style vectoriel, meduse bioluminescente dans un ocean sombre", src="delivery", ticket=jelly.id)
    structure.add_item(st, "characters", "Medusa : a bioluminescent jellyfish", src="video", ticket=jelly.id)
    if owner_art:
        structure.add_item(st, "art", "Aquarelle douce, tons pastel", src="owner")
    structure.save(u.store, p.id, st)
    return p, jelly, cat


def _ctx(u, ticket):
    import time

    from usine.adapters.base import RunContext
    from usine.contracts import Task

    task = Task(ticket_id=ticket.id, title="t", capability="media.image")
    return RunContext(task=task, inputs={}, run_id="r", workdir=u.settings.home, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)


def test_another_requests_art_direction_never_reaches_a_picture_prompt(tmp_path, monkeypatch):
    from usine import structure
    from usine.builtins import studio_media

    u = _app(tmp_path, monkeypatch)
    try:
        p, jelly, cat = _two_tickets(u)
        assert structure.facts(_ctx(u, cat), "art") == ""  # nothing the owner wrote, nothing this request made
        prompt = studio_media._prompt(_ctx(u, cat))
        assert "chat" in prompt and "jellyfish" not in prompt.lower() and "bioluminescent" not in prompt.lower() and "meduse" not in prompt.lower()
        assert "bioluminescent" in structure.facts(_ctx(u, jelly), "art")  # its own request keeps what it made
    finally:
        u.close()


def test_the_owners_art_direction_still_goes_into_every_picture_of_the_project(tmp_path, monkeypatch):
    from usine.builtins import studio_media

    u = _app(tmp_path, monkeypatch)
    try:
        p, jelly, cat = _two_tickets(u, owner_art=True)
        prompt = studio_media._prompt(_ctx(u, cat))
        assert "Aquarelle douce" in prompt and "bioluminescent" not in prompt.lower()
    finally:
        u.close()


def test_each_video_of_an_unconfirmed_project_has_its_own_fiche_and_reference(tmp_path, monkeypatch):
    from usine import structure

    u = _app(tmp_path, monkeypatch)
    try:
        p, jelly, cat = _two_tickets(u)
        k1, alone1 = video._art_key(_ctx(u, jelly), jelly)
        k2, alone2 = video._art_key(_ctx(u, cat), cat)
        assert alone1 and alone2 and k1 != k2 and jelly.id in k1 and cat.id in k2
        assert A.scope_dir(tmp_path, tmp_path / "c", k1) != A.scope_dir(tmp_path, tmp_path / "c", k2)
        # what is deduced or delivered by another request does not seed the fiche; the owner's lines would
        assert structure.bible_seed(u.store, p.id, owner_only=True) is None
        assert structure.bible_seed(u.store, p.id)["characters"][0]["name"] == "Medusa"
        structure.edit(u.store, p.id, {"action": "add_item", "section": "art", "text": "Aquarelle douce"})
        k3, alone3 = video._art_key(_ctx(u, cat), cat)
        assert not alone3 and k3 == "banc"  # the owner confirmed a style: one fiche for the project, as before
    finally:
        u.close()
