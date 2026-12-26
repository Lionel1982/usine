"""backlog.import component: manifest, dry run by default, Decision before a real import unless backlog.auto_import.
The backlog file is a temporary copy; the real one (<WORKDIR>/backlog.json) is never touched."""

import json
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

BOM = "\ufeff"


def item(id_, **kw):
    base = {"id": id_, "app": "regnes", "statut": "valide", "priorite": "haute", "titre": f"Title {id_}", "resume": f"Summary of {id_}", "_emb": [0.1, 0.2]}
    return {**base, **kw}


@pytest.fixture
def backlog(tmp_path):
    path = tmp_path / "backlog.json"
    data = {"items": [item("E130"), item("E131", apres=["E130"]), item("E071", priorite="basse"), item("T9", app="other")]}
    path.write_text(BOM + json.dumps(data), encoding="utf-8")
    return path


def make_app(tmp_path, settings=None):
    from usine.app import build
    from usine.config import load
    from usine.contracts import Project

    app = build(load(tmp_path / "home"))
    app.store.put(Project(id="regnes", name="Regnes", settings=settings or {}))
    return app


@pytest.fixture
def u(tmp_path):
    app = make_app(tmp_path)
    yield app
    app.close()


def raw(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))["items"]


ROOT = Path(__file__).resolve().parents[1] / "src" / "usine"


def test_manifest_declares_script_component_with_capability():
    m = tomllib.loads((ROOT / "components" / "builtin.backlog-importer.toml").read_text(encoding="utf-8"))
    assert m["id"] == "builtin.backlog-importer" and m["kind"] == "script"
    assert [c["name"] for c in m["capabilities"]] == ["backlog.import"]
    assert m["execution"]["config"]["callable"] == "usine.builtins.backlog:import_backlog"


def test_dry_run_is_the_default_and_writes_nothing(u, backlog):
    from usine.builtins.backlog import run_import

    before = backlog.read_bytes()
    res = run_import(u, str(backlog), "regnes", select={"ids": ["E130"]})
    assert res.outputs["dry_run"] is True and res.outputs["would_create"][0]["item"] == "E130"
    assert res.question is None and backlog.read_bytes() == before


def test_real_import_without_auto_import_asks_a_decision(u, backlog):
    from usine.builtins.backlog import APPROVE, run_import

    before = backlog.read_bytes()
    res = run_import(u, str(backlog), "regnes", select={"ids": ["E130"]}, dry_run=False)
    assert res.question is not None and APPROVE in res.question.options
    assert res.outputs["created"] == [] and backlog.read_bytes() == before


def test_approved_real_import_creates_the_ticket(u, backlog):
    from usine.builtins.backlog import run_import

    res = run_import(u, str(backlog), "regnes", select={"ids": ["E130"]}, dry_run=False, approved=True)
    assert res.question is None and res.outputs["created"][0]["item"] == "E130"
    assert {i["id"]: i.get("circuit") for i in raw(backlog)}["E130"] == "platform"


def test_auto_import_setting_skips_the_decision(tmp_path, backlog):
    from usine.builtins.backlog import run_import

    app = make_app(tmp_path, {"backlog": {"auto_import": True}})
    try:
        res = run_import(app, str(backlog), "regnes", select="next", dry_run=False, max_items=1)
        assert res.question is None and [c["item"] for c in res.outputs["created"]] == ["E130"]
    finally:
        app.close()


def test_excluded_and_max_items_are_passed_through(u, backlog):
    from usine.builtins.backlog import run_import

    res = run_import(u, str(backlog), "regnes", select="next", max_items=1, excluded=["E130"])
    assert [w["item"] for w in res.outputs["would_create"]] == ["E071"]
    assert {"item": "E130", "reason": "excluded"} not in res.outputs["would_create"]


def _ctx(u, **inputs):
    task = SimpleNamespace(ticket_id=None, params={}, id="task-x")
    return SimpleNamespace(task=task, params=task.params, inputs=inputs, artifacts=SimpleNamespace(store=u.store), settings=None)


def test_component_callable_defaults_to_dry_run(u, backlog):
    from usine.builtins.backlog import import_backlog

    before = backlog.read_bytes()
    res = import_backlog(_ctx(u, app="regnes", path=str(backlog), select={"ids": ["E130"]}))
    assert res.outputs["dry_run"] is True and backlog.read_bytes() == before


def test_component_callable_real_import_needs_decision_then_imports(u, backlog):
    from usine.builtins.backlog import APPROVE, CANCEL, import_backlog

    ctx = _ctx(u, app="regnes", path=str(backlog), select={"ids": ["E130"]}, dry_run=False)
    assert import_backlog(ctx).question is not None
    ctx.task.params["decisions"] = [{"label": CANCEL}]
    assert import_backlog(ctx).outputs.get("cancelled") is True
    ctx.task.params["decisions"] = [{"label": APPROVE}]
    res = import_backlog(ctx)
    assert res.outputs["created"][0]["item"] == "E130"


def test_component_without_backlog_path_fails_clearly(u):
    from usine.adapters.base import AdapterError
    from usine.builtins.backlog import import_backlog

    with pytest.raises(AdapterError, match="backlog.path"):
        import_backlog(_ctx(u, app="regnes"))
