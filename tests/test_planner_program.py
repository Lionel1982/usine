"""16/12: a request to build a program cannot be planned as a mere description (mini-game « livré » with nothing built)."""

import pytest

from usine.builtins import planner


@pytest.mark.parametrize("request_", ["développe un mini jeu type pokémon 1", "crée une application de liste de courses", "code-moi un petit jeu"])
def test_building_a_program_is_recognised(request_):
    assert planner.asks_for_program(request_)


@pytest.mark.parametrize("request_", ["écris les règles d'un jeu de société", "fais une image pour mon jeu", "crée de nouvelles cartes pour le jeu"])
def test_other_requests_about_a_game_are_not(request_):
    assert not planner.asks_for_program(request_)


def test_tests_and_package_are_added_by_code():
    build = {"id": "a", "title": "w", "capability": "software.generate", "depends_on": [], "inputs": {}, "params": {"project": "app"}}
    out = planner._finish_program([build], {"software.test": {}, "deliver.package": {}})
    assert [t["capability"] for t in out] == ["software.generate", "software.test", "deliver.package"]
    assert out[1]["depends_on"] == ["a"] and out[2]["depends_on"] == [out[1]["id"]]
    assert planner._finish_program(out, {"software.test": {}, "deliver.package": {}}) == out


def test_the_web_app_recipe_loads():
    r = planner.load_recipes()["web-app"]
    assert [t["capability"] for t in r["tasks"]] == ["software.generate", "software.test", "deliver.package"]


def test_a_description_only_plan_is_refused(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from usine.adapters.base import AdapterError

    only_schema = {"key": "s", "title": "Données", "capability": "content.structured", "depends_on": []}
    monkeypatch.setattr(planner, "ask_json", lambda *a, **k: {"recipe": "", "tasks": [only_schema], "title": "t", "spec": "s", "acceptance": [], "unknowns": []})
    monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
    ctx = SimpleNamespace(
        inputs={"request": "développe un mini jeu"}, params={}, settings=None, task=SimpleNamespace(ticket_id="t"),
        catalogue={"content.structured": {}, "software.generate": {}},
        artifacts=SimpleNamespace(store=SimpleNamespace(get=lambda *a: None, meta_get=lambda *a: None)),
    )
    with pytest.raises(AdapterError, match="PROGRAM"):
        planner.plan(ctx)


def test_one_figurine_with_listed_traits_is_one_result():
    """24/12 : la demande de l'character (visage, yeux, joues, nez, bouche, cheveux...) est devenue cinq tickets de figurine."""
    goal = ("CHARACTER-TICKET \u2014 Figurine manga en r\u00e9sine imprimable. Cr\u00e9e une figurine de collection : une jeune aventuri\u00e8re. "
            "Visage expressif, grands yeux anime, joues arrondies, nez discret, bouche simple. Cheveux longs, veste courte, jupe, bottes.")
    assert planner.asks_for_one_object(goal)
    assert not planner.asks_for_one_object("Fais 12 figurines de personnages : un chevalier, une mage, un archer")
    assert not planner.asks_for_one_object("une figurine de guerrier et une figurine de mage")
    assert not planner.asks_for_one_object("un plan de communication : site, flyers, affiches")
