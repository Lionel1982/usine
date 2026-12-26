"""Detail of a step (22/12): what it does now, what can be done to it, and the refusal to skip a step that a later one reads."""

import json
from types import SimpleNamespace

import pytest

from usine import step_detail
from usine.contracts import Task, TaskStatus
from usine.engine import Engine
from usine.store import Store


@pytest.fixture
def eng(tmp_path):
    return Engine(Store(tmp_path / "usine.db"))


def build(eng, tmp_path, task_id):
    return step_detail.build(eng.store, SimpleNamespace(components={}), tmp_path, task_id)


def make(eng):
    t = eng.create_ticket("Series")
    eng.activate(t.id)
    a = Task(ticket_id=t.id, title="Design the series", capability="text.generate")
    b = Task(ticket_id=t.id, title="Write the cards", capability="text.generate", depends_on=[a.id], inputs={"spec": {"from_task": a.id, "key": "text"}})
    c = Task(ticket_id=t.id, title="Independent step", capability="text.generate")
    eng.add_tasks(t.id, [a, b, c])
    return t, a, b, c


def test_detail_lists_neighbours_and_actions(eng, tmp_path):
    _, a, b, _ = make(eng)
    d = build(eng, tmp_path, a.id)
    assert d["dependents"][0]["id"] == b.id
    assert {x["id"] for x in d["actions"]} == {"retry", "skip", "cancel", "note", "pause"}
    assert build(eng, tmp_path, b.id)["depends_on"][0]["id"] == a.id


def test_skip_refused_when_a_later_step_reads_the_result(eng, tmp_path):
    _, a, _, c = make(eng)
    act = {x["id"]: x for x in build(eng, tmp_path, a.id)["actions"]}
    assert not act["skip"]["enabled"] and "Write the cards" in act["skip"]["why"]
    with pytest.raises(ValueError):
        step_detail.skip(eng, a.id)
    assert eng.store.require(Task, c.id).status != TaskStatus.SUCCEEDED
    done = step_detail.skip(eng, c.id)
    assert done.status == TaskStatus.SUCCEEDED


def test_running_step_cannot_be_retried_or_cancelled(eng, tmp_path):
    _, _, _, c = make(eng)
    run = eng.start_run(c.id, "builtin.x")
    act = {x["id"]: x for x in build(eng, tmp_path, c.id)["actions"]}
    assert not act["retry"]["enabled"] and not act["cancel"]["enabled"] and not act["skip"]["enabled"]
    assert build(eng, tmp_path, c.id)["now"]["running"] and run.id


def test_model_calls_are_read_from_the_journal_for_this_step_only(eng, tmp_path):
    _, _, _, c = make(eng)
    eng.start_run(c.id, "builtin.x")
    logs = tmp_path / "logs"
    logs.mkdir()
    import time

    t = time.time()
    rows = [
        {"t": t, "qui": "coder Independent step", "modele": "gpt-oss:20b", "secondes": 12.0, "entree": 100, "sortie": 50, "chargement_s": 3.0, "ok": True},
        {"t": t, "qui": "coder Another step", "modele": "other", "secondes": 1.0, "entree": 1, "sortie": 1, "ok": True},
        {"t": t, "qui": "coder Independent step", "modele": "gpt-oss:20b", "secondes": 5.0, "entree": 10, "sortie": 5, "ok": False, "erreur": "boom"},
    ]
    (logs / "llm_calls.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    now = build(eng, tmp_path, c.id)["now"]
    assert now["calls_totals"]["n"] == 2 and now["calls_totals"]["failed"] == 1 and now["model"] == "gpt-oss:20b"
