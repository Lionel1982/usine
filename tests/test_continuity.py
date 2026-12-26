"""23/12 phase 3: the creative memory keeps validated references, versions and rules per project, and never mixes projects."""

import json

import pytest

from usine import continuity as C
from usine import outcome
from usine.builtins import artdir
from usine.contracts import Project, Ticket


def png(tmp_path, name="a.png", data=b"\x89PNG-A"):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def test_a_project_without_id_has_no_memory(tmp_path):
    with pytest.raises(C.Refused):
        C.Memory(tmp_path, "")


def test_reference_needs_owner_or_a_verified_production(tmp_path):
    m = C.Memory(tmp_path, "lsl")
    m.remember("character", "Léa", "femme rousse, veste verte")
    with pytest.raises(C.Refused):  # produced / failed run
        m.validate_reference("character", "Léa", png(tmp_path), validator="review", outcome="produced")
    with pytest.raises(C.Refused):  # empty file
        m.validate_reference("character", "Léa", png(tmp_path, "e.png", b""), validator="owner")
    with pytest.raises(C.Refused):  # unknown entity
        m.validate_reference("character", "Zoé", png(tmp_path), validator="owner")
    ref = m.validate_reference("character", "Léa", png(tmp_path), validator="review", outcome="succeeded", ticket_id="t1")
    assert ref["status"] == "active" and (m.dir / ref["file"]).is_file()


def test_a_new_reference_supersedes_the_old_and_nothing_is_lost(tmp_path):
    m = C.Memory(tmp_path, "lsl")
    m.remember("character", "Léa", "rousse")
    r1 = m.validate_reference("character", "Léa", png(tmp_path, "1.png", b"1"), validator="owner")
    same = m.validate_reference("character", "Léa", png(tmp_path, "1b.png", b"1"), validator="owner")
    assert same["v"] == r1["v"]  # identical picture: no new version
    r2 = m.validate_reference("character", "Léa", png(tmp_path, "2.png", b"2"), validator="owner")
    refs = m.load()["entities"][0]["references"]
    assert [r["status"] for r in refs] == ["superseded", "active"] and r2["v"] == 2
    assert m.references_for("Léa entre dans le bar")[0]["reference_version"] == 2
    assert m.retire_reference("character", "Léa", "visage faux")
    assert m.references_for("Léa")[0]["reference"] == ""


def test_description_versions_and_prompt_block_with_rules(tmp_path):
    m = C.Memory(tmp_path, "lsl")
    m.remember("character", "Léa", "rousse")
    m.remember("character", "Léa", "rousse, veste verte")
    m.remember("object", "lanterne", "lanterne en laiton")
    m.add_rule("Léa porte toujours sa veste verte")
    m.add_rule("léa porte toujours sa veste verte")  # same rule, not duplicated
    assert [v["v"] for v in m.load()["entities"][0]["versions"]] == [1, 2] and len(m.load()["rules"]) == 1
    block = m.prompt_block("Léa allume la lanterne")
    assert "veste verte" in block and "lanterne en laiton" in block and "règles" in block
    assert m.prompt_block("un chat") != "" and "lanterne" not in m.prompt_block("un chat")  # rules always apply, entities only when named
    assert C.Memory(tmp_path, "autre").prompt_block("Léa") == ""


def test_projects_never_mix(tmp_path):
    C.Memory(tmp_path, "lsl").remember("character", "Léa", "rousse")
    C.Memory(tmp_path, "nautilus").remember("object", "Nautilus", "sous-marin de cuivre")
    found = C.foreign_names(tmp_path, "nautilus", "Léa monte dans le Nautilus")
    assert found == [{"project": "lsl", "kind": "character", "name": "Léa"}]
    assert C.foreign_names(tmp_path, "lsl", "Léa seule") == []
    assert C.foreign_names(tmp_path, "", "Léa") == [{"project": "lsl", "kind": "character", "name": "Léa"}]


def test_stability_of_a_recurring_character(tmp_path):
    m = C.Memory(tmp_path, "lsl")
    m.remember("character", "Léa", "rousse")
    m.record_production("t1", "succeeded", "Léa au bar")
    assert not m.stable("Léa")["stable"]  # one use, no reference
    m.validate_reference("character", "Léa", png(tmp_path), validator="owner")
    m.record_production("t2", "succeeded", "Léa au bar")
    m.record_production("t3", "succeeded", "Léa dans la rue")
    assert m.stable("Léa") == {"productions": 3, "stable": False}  # t1 used it before the reference existed
    m.record_production("t1", "succeeded", "Léa au bar")  # re-logged with the reference
    assert m.stable("Léa")["stable"]
    m.remember("character", "Léa", "blonde")  # redrawn from words: no longer the same identity
    m.record_production("t4", "succeeded", "Léa")
    assert not m.stable("Léa")["stable"]


@pytest.fixture
def store(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    u = build(load())
    yield u
    u.close()


def _bible(home, pid):
    d = home / "art" / artdir.safe_key(pid)
    artdir._write(d / "bible.json", artdir.normalise({"style": "aquarelle", "palette": "ocres", "characters": [{"name": "Léa", "description": "rousse"}],
                                                      "places": [{"name": "Bar", "description": "bois sombre"}]}))
    (d / "reference.png").write_bytes(b"\x89PNG-ref")


@pytest.mark.parametrize("res,kept", [("succeeded", True), ("verified", True), ("produced", False), ("failed", False)])
def test_harvest_only_trusts_verified_productions(store, monkeypatch, res, kept):
    home = store.settings.home
    store.store.put(Project(id="lsl", name="LSL"))
    t = Ticket(title="Léa au bar", goal="vidéo", project_id="lsl")
    store.store.put(t)
    _bible(home, "lsl")
    monkeypatch.setattr(outcome, "for_ticket", lambda s, tid: {"outcome": res, "success": res == "succeeded"})
    row = C.harvest_ticket(store.store, home, t.id)
    m = C.Memory(home, "lsl")
    assert row["outcome"] == res
    assert bool(m.load()["entities"]) is kept
    if kept:
        names = {e["name"] for e in m.load()["entities"]}
        assert {"Léa", "Bar", "direction artistique"} <= names
        assert m.references_for("direction artistique")[0]["reference"].endswith(".png")
    assert json.loads(m.file.read_text(encoding="utf-8"))["productions"][0]["ticket"] == t.id


def test_image_prompt_carries_the_project_memory_and_never_another_projects(store):
    import time

    from usine.adapters.base import RunContext
    from usine.builtins import studio_media
    from usine.contracts import Task

    home = store.settings.home
    store.store.put(Project(id="lsl", name="LSL"))
    store.store.put(Project(id="nautilus", name="Nautilus"))
    C.Memory(home, "lsl").remember("character", "Léa", "rousse, veste verte")
    C.Memory(home, "nautilus").remember("object", "Nautilus", "sous-marin de cuivre")
    t = Ticket(title="image", goal="Léa devant le Nautilus", project_id="lsl")
    store.store.put(t)
    ctx = RunContext(task=Task(ticket_id=t.id, title="t", capability="media.image"), inputs={}, run_id="r", workdir=home,
                     artifacts=store.artifacts, deadline=time.monotonic() + 60, settings=store.settings)
    out = studio_media._with_continuity(ctx, "Léa devant le Nautilus")
    assert "veste verte" in out and "sous-marin" not in out


def _ctx(store, project, goal):
    import time

    from usine.adapters.base import RunContext
    from usine.contracts import Task

    store.store.put(Project(id=project, name=project)) if store.store.get(Project, project) is None else None
    t = Ticket(title="x", goal=goal, project_id=project)
    store.store.put(t)
    return RunContext(task=Task(ticket_id=t.id, title="t", capability="media.image"), inputs={}, run_id="r", workdir=store.settings.home,
                      artifacts=store.artifacts, deadline=time.monotonic() + 60, settings=store.settings)


def test_validated_pictures_reach_the_image_model_and_only_from_the_same_project(store, tmp_path):
    from usine.builtins import studio_media

    home = store.settings.home
    lea, sheet = png(tmp_path, "lea.png", b"lea"), png(tmp_path, "sheet.png", b"sheet")
    m = C.Memory(home, "lsl")
    m.remember("character", "Léa", "rousse")
    m.remember("style", "direction artistique", "aquarelle")
    m.validate_reference("character", "Léa", lea, validator="owner")
    m.validate_reference("style", "direction artistique", sheet, validator="owner")
    C.Memory(home, "autre").remember("character", "Max", "brun")
    C.Memory(home, "autre").validate_reference("character", "Max", png(tmp_path, "max.png", b"max"), validator="owner")
    refs = studio_media._continuity_refs(_ctx(store, "lsl", "Léa et Max au bar"), "Léa et Max au bar")
    assert [p.name for p in refs] == ["character-Léa-v1.png", "style-direction_artistique-v1.png"]
    assert studio_media._continuity_refs(_ctx(store, "vide", "Léa"), "Léa") == []


def test_video_fiche_starts_from_the_project_memory_and_its_validated_reference(store, tmp_path):
    from usine.builtins import artdir, video

    home = store.settings.home
    m = C.Memory(home, "lsl")
    m.remember("character", "Léa", "rousse, veste verte")
    m.remember("place", "Bar", "bois sombre")
    m.remember("style", "direction artistique", "aquarelle ocre")
    m.validate_reference("style", "direction artistique", png(tmp_path, "sheet.png", b"sheet"), validator="owner")
    ctx = _ctx(store, "lsl", "vidéo")
    seed = video._with_memory(ctx, home, "lsl", None)
    assert seed["style"] == "aquarelle ocre" and seed["characters"][0]["name"] == "Léa" and seed["places"][0]["name"] == "Bar"
    # the structure's own words win over the memory, the memory completes them
    seed = video._with_memory(ctx, home, "lsl", {"style": "encre", "characters": [{"name": "Léa", "description": "blonde"}], "places": []})
    assert seed["style"] == "encre" and seed["characters"][0]["description"] == "blonde" and seed["places"][0]["name"] == "Bar"
    cache = home / "media" / "t"
    cache.mkdir(parents=True)
    video._reuse_validated_reference(ctx, home, cache, "lsl", "lsl")
    assert artdir.reference_path(home, cache, "lsl").read_bytes() == b"sheet"
    assert video._with_memory(ctx, home, "nouveau", None) is None
