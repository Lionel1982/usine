"""`usine lineage <id>` and `usine tree <request_id>` (docs/spec-workflow-roles-and-lineage.md, section 6)."""

import json

import pytest

from usine.app import build
from usine.cli import main
from usine.config import init_home, load
from usine.contracts import Task


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "uh"
    init_home(str(h))
    return h


def seed(home):
    u = build(load(str(home)))
    try:
        eng = u.engine
        req = eng.create_request("Create 10 extensions")
        epic = eng.create_ticket("Extensions", request_id=req.id)
        eng.activate(epic.id)
        story = eng.create_ticket("Elves", request_id=req.id, parent_id=epic.id, depth=1)
        eng.activate(story.id)
        step = eng.add_tasks(story.id, [Task(ticket_id=story.id, title="design the Elves cards", capability="content.design")])[0]
        run = eng.start_run(step.id, "gpt-oss:20b")
        return {"req": req.id, "epic": epic.id, "story": story.id, "step": step.id, "run": run.id}
    finally:
        u.close()


def test_lineage_prints_need_to_run(home, capsys):
    ids = seed(home)
    main(["--home", str(home), "lineage", ids["run"]])
    lines = [x for x in capsys.readouterr().out.splitlines() if x.strip()]
    assert [x.split()[0] for x in lines] == ["need", "epic", "story", "step", "run"]
    assert [x.split()[1] for x in lines] == [ids["req"], ids["epic"], ids["story"], ids["step"], ids["run"]]
    assert "content.design" in lines[3]


def test_lineage_json_is_valid_and_ordered_from_the_object(home, capsys):
    ids = seed(home)
    main(["--home", str(home), "lineage", ids["step"], "--json"])
    chain = json.loads(capsys.readouterr().out)
    assert [n["level"] for n in chain] == ["step", "story", "epic", "request"]
    assert chain[0]["id"] == ids["step"]


def test_lineage_unknown_id_exits_non_zero(home):
    seed(home)
    with pytest.raises(SystemExit) as e:
        main(["--home", str(home), "lineage", "tsk_does_not_exist"])
    assert e.value.code not in (0, None)


def test_tree_prints_every_node_with_status(home, capsys):
    ids = seed(home)
    main(["--home", str(home), "tree", ids["req"]])
    out = capsys.readouterr().out
    for key in ("req", "epic", "story", "step"):
        assert out.count(ids[key]) == 1
    assert "runs=1" in out and "[" in out


def test_tree_json(home, capsys):
    ids = seed(home)
    main(["--home", str(home), "tree", ids["req"], "--json"])
    root = json.loads(capsys.readouterr().out)
    assert root["id"] == ids["req"]
    epic = root["children"][0]
    assert epic["id"] == ids["epic"] and epic["status"]
    story = epic["children"][0]
    assert story["id"] == ids["story"] and story["steps"][0]["id"] == ids["step"] and story["steps"][0]["runs"] == 1
