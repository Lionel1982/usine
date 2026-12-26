"""23/12: les échecs du Cockpit, une cause générique chacun (voir le rapport d'activité du 23/12)."""

from __future__ import annotations

import time

import pytest

from usine.adapters.base import RunContext
from usine.app import build
from usine.builtins import decompose as dec
from usine.builtins import planner
from usine.builtins import project as P
from usine.builtins import software as sw
from usine.config import load
from usine.contracts import Project, Task


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


# ---------------------------------------------------------------- 3. « empty file returned for images/frame_01.png »


def test_binary_entries_are_dropped_from_a_model_answer():
    files = {"index.html": "<html></html>"}
    answer = {"files": [{"path": "images/frame_01.png", "content": ""}, {"path": "app/index.html", "content": "<html>2</html>"}]}
    dropped = sw.drop_binary_entries(answer, ["images/frame_01.png"], files, "app")
    assert dropped == ["images/frame_01.png"]
    assert [f["path"] for f in answer["files"]] == ["app/index.html"]


def test_answer_without_binary_entry_is_untouched():
    answer = {"files": [{"path": "a.js", "content": "x"}]}
    assert sw.drop_binary_entries(answer, ["images/a.png"], {"a.js": "y"}, "app") == []
    assert len(answer["files"]) == 1


# ---------------------------------------------------------------- 4. tests en échec après 3 tours


NODE_REPORT = """C:\\x\\logic.js:8
  svg = document.getElementById('animation');
                 ^

TypeError: document.getElementById is not a function
    at Object.<anonymous> (C:\\x\\logic.js:8:18)
? tests 1
? fail 1
  'test failed'
"""


def test_failure_summary_names_the_real_cause():
    assert sw.failure_summary(NODE_REPORT) == "TypeError: document.getElementById is not a function"


def test_failure_summary_falls_back_to_the_last_line():
    assert sw.failure_summary("ok\nrien de spécial\n") == "rien de spécial"
    assert sw.failure_summary("") == ""


def test_dom_failure_hint_only_for_dom_failures():
    assert "never mentions document/window" in sw.dom_failure_hint(NODE_REPORT)
    assert "jsdom" in sw.dom_failure_hint("Error: Cannot find module 'jsdom'")
    assert sw.dom_failure_hint("AssertionError: 1 !== 2") == ""


# ---------------------------------------------------------------- 5. décomposeur


B04S01 = (
    "B04S01 - Musique chiptune bouclable de 12 secondes\n\n"
    "Compose une musique chiptune originale et bouclable de 12 secondes pour un niveau : trois couches audibles "
    "(mélodie, basse, percussions), tempo 120 BPM, tonalité en la mineur.\n"
    "Livrer : morceau.wav en 44,1 kHz stéréo 16 bits, sequence.json qui décrit les notes et la structure, et README.md.\n"
    "Critères : boucle propre sans clic ; pas de clipping ; 12 secondes exactement ; les trois couches sont distinctes."
)
B04S02 = (
    "B04S02 - Pack de cinq bruitages de vaisseau spatial\n\n"
    "Crée un pack de cinq bruitages originaux et distincts pour un vaisseau spatial : ouverture de porte pneumatique, "
    "alerte de bouclier, téléportation, impact de météore sur la coque, et démarrage du réacteur.\n"
    "Livrer cinq fichiers WAV.\nCritères : chaque son est reconnaissable ; aucun clic."
)


def test_criteria_are_not_taken_for_deliverables():
    assert dec.extract_items(B04S01) == []


def test_a_french_leading_et_is_not_part_of_the_last_item():
    items = dec.extract_items(B04S02)
    assert items[-1] == "démarrage du réacteur"
    assert len(items) == 5


def test_child_request_is_completed_with_its_item():
    children = [
        {"key": "b04s02_porte_pneumatique", "title": "Ouverture de porte pneumatique", "request": "Crée le bruitage de la porte, en WAV 48 kHz."},
        {"key": "alerte", "title": "Alerte de bouclier", "request": "Crée l'alerte de bouclier, alerte de bouclier en WAV."},
    ]
    assert dec.name_items_in_requests(B04S02, children) == 1
    assert children[0]["request"].endswith("(ouverture de porte pneumatique)")
    assert not any("must name its item" in p for p in dec.check_coverage(B04S02, children))


# ---------------------------------------------------------------- 6. planificateur


def test_planning_task_the_catalogue_does_not_offer_is_dropped():
    tasks = [
        {"key": "p", "capability": "plan.request", "title": "Planifier", "depends_on": []},
        {"key": "img", "capability": "media.image", "title": "Image", "depends_on": ["p"], "inputs": {}, "params": {}},
    ]
    assert planner._drop_planning_tasks(tasks, {"media.image": {}}) == ["plan.request"]
    assert [t["key"] for t in tasks] == ["img"]
    assert tasks[0]["depends_on"] == []


def test_planning_task_read_by_another_is_kept():
    tasks = [
        {"key": "p", "capability": "plan.request", "title": "P", "depends_on": []},
        {"key": "x", "capability": "media.image", "title": "X", "depends_on": ["p"], "inputs": {"plan": {"from": "p"}}, "params": {}},
    ]
    assert planner._drop_planning_tasks(tasks, {"media.image": {}}) == []
    assert len(tasks) == 2


def test_missing_attachment_is_wired_to_the_upstream_task_or_removed():
    tasks = [
        {"key": "a", "capability": "media.image", "title": "A", "depends_on": [], "inputs": {}, "params": {}},
        {"key": "b", "capability": "media.workflow", "title": "B", "depends_on": ["a"], "inputs": {"image": "{attachment:0}"}, "params": {"keep": 1}},
        {"key": "c", "capability": "media.workflow", "title": "C", "depends_on": [], "inputs": {"image": "{attachment:0}"}, "params": {}},
    ]
    assert planner._repair_missing_attachments(tasks, 0) == 2
    assert tasks[1]["inputs"] == {"image": {"from": "a"}}
    assert tasks[2]["inputs"] == {}
    assert planner.files_needed(tasks) == 0



def test_missing_attachment_written_as_from_is_rewired_too():
    """24/12: {"from": "attachment:3"} bypassed the repair and crashed _fill with needs an attached file (#3)."""
    tasks = [
        {"key": "a", "capability": "media.image", "title": "A", "depends_on": [], "inputs": {}, "params": {}},
        {"key": "b", "capability": "media.workflow", "title": "B", "depends_on": ["a"], "inputs": {"image": {"from": "attachment:3"}}, "params": {}},
        {"key": "c", "capability": "media.image", "title": "C", "depends_on": [], "inputs": {"image": {"from": "attachment:2"}}, "params": {}},
    ]
    assert planner._repair_missing_attachments(tasks, 2) == 2
    assert tasks[1]["inputs"] == {"image": {"from": "a"}}
    assert tasks[2]["inputs"] == {}
    assert planner.files_needed(tasks) == 0

def test_attachment_that_exists_is_left_alone():
    tasks = [{"key": "b", "capability": "x", "title": "B", "depends_on": [], "inputs": {"image": "{attachment:0}"}, "params": {}}]
    assert planner._repair_missing_attachments(tasks, 1) == 0
    assert tasks[0]["inputs"] == {"image": "{attachment:0}"}


def test_unwired_producer_is_carried_into_inputs_on_the_last_try():
    tasks = [
        {"id": "t1", "capability": "media.image", "title": "Concept", "depends_on": [], "inputs": {}, "params": {}},
        {"id": "t2", "capability": "media.image", "title": "Case 1", "depends_on": ["t1"], "inputs": {}, "params": {}},
        {"id": "t3", "capability": "media.image", "title": "Case 2", "depends_on": ["t1"], "inputs": {"ref": {"from_task": "t1"}}, "params": {}},
    ]
    assert planner._wire_unwired_producers(tasks) == ["Case 1"]
    assert tasks[1]["depends_on"] == ["t1"]
    assert tasks[1]["inputs"] == {"upstream": {"from_task": "t1"}}
    assert tasks[2]["inputs"] == {"ref": {"from_task": "t1"}}
    assert planner._unwired_dependencies(tasks) == []


# ---------------------------------------------------------------- 1. projet sans racine (project.apply aussi)


def test_apply_on_a_project_without_root_does_not_fail(u, tmp_path):
    u.store.put(Project(id="banc-07-transmedia-donnees", name="Banc 07"))
    t = Task(ticket_id="tkt_x", title="Apply", capability="project.apply", params={"project_id": "banc-07-transmedia-donnees"})
    ctx = RunContext(task=t, inputs={}, run_id="r", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)
    p = P._project(ctx)
    assert p.root.replace("\\", "/").endswith("workspaces/projects/banc-07-transmedia-donnees")


# ---------------------------------------------------------------- boucle du juge : attente avec recul


def test_card_busy_wait_doubles_and_is_capped(u):
    o = u.orchestrator
    o.card_busy_pause_s = 30.0
    o.card_busy_max_pause_s = 200.0
    waits = [o.card_busy_wait("tsk_judge") for _ in range(5)]
    assert waits == [30.0, 60.0, 120.0, 200.0, 200.0]
    assert o.card_busy_wait("tsk_other") == 30.0  # another task starts again from the base


def test_card_busy_wait_is_zero_when_the_pause_is_disabled(u):
    u.orchestrator.card_busy_pause_s = 0
    assert u.orchestrator.card_busy_wait("tsk_x") == 0.0
