"""Récupération de production : ne pas abandonner/regénérer un projet presque fini.

Cas réel ticket : syntaxe JS invalide, test DOM en Node,
réparations qui répètent le même patch, puis replanification qui régénère.
"""

import json
import time
import types

from usine.adapters import python_call
from usine.adapters.base import AdapterError, RunContext
from usine.artifacts import ArtifactStore
from usine.builtins import edits, llm, software
from usine.contracts import ComponentManifest, Task, TaskStatus, TicketStatus
from usine.engine import Engine
from usine.store import Store


def test_a_non_repairable_javascript_syntax_error_is_refused_at_generation():
    answer = {
        "files": [
            {"path": "logic.js", "content": "function broken( {\n  return 1;\n}\n"},
            {"path": "tests/logic.test.js", "content": "const test = require('node:test');\n"},
        ]
    }
    problem = software._generation_errors(answer)
    assert problem and "logic.js" in problem and "parses" in problem


def test_generation_checks_the_javascript_parser_not_only_python():
    answer = {
        "files": [
            {"path": "logic.js", "content": "function broken( {\n  return 1;\n}\n"},
            {"path": "tests/logic.test.js", "content": "const test = require('node:test');\n"},
        ]
    }
    assert software._generation_errors(answer)


def test_generation_rejects_a_node_test_that_uses_document_without_a_dom():
    answer = {
        "files": [
            {"path": "logic.js", "content": "const value = 1;\n"},
            {"path": "tests/logic.test.js", "content": "document.getElementById('x');\n"},
        ]
    }
    problem = software._generation_errors(answer)
    assert problem and "document/window" in problem and "no DOM" in problem


def test_js_quote_repair_fixes_the_real_apostrophe_case_and_still_checks_syntax():
    broken = (
        "const terminalScreen = { innerHTML: '' };\n"
        "function show() {\n"
        "  terminalScreen.innerHTML = '<p>La station est abandonnée. L'explosion a tout changé.</p>';\n"
        "}\n"
    )
    assert edits.syntax_problems({"logic.js": broken})
    fixed, count = edits.repair_js_quotes(broken)
    assert count == 1
    assert "`<p>La station est abandonnée. L'explosion a tout changé.</p>`" in fixed
    assert not edits.syntax_problems({"logic.js": fixed})


def test_js_quote_repair_leaves_already_valid_code_untouched():
    valid = "const message = 'l\\'équipe est là';\nconst other = \"l'équipe\";\n"
    fixed, count = edits.repair_js_quotes(valid)
    assert fixed == valid and count == 0


def test_rejected_patch_diff_tells_the_model_exactly_what_to_correct():
    old = {"logic.js": "const value = 1;\n"}
    rejected = {"summary": "s", "files": [{"path": "logic.js", "content": "const value = 2;\n"}]}
    context = software._rejected_patch_context(rejected, old, "app")
    assert "PREVIOUS REJECTED CHANGE" in context
    assert "-const value = 1;" in context and "+const value = 2;" in context


def test_ask_json_puts_the_rejected_patch_in_the_next_prompt(monkeypatch):
    prompts = []

    def fake_model(ctx, role, prompt, **kw):
        prompts.append(prompt)
        value = 1 if len(prompts) == 1 else 2
        return types.SimpleNamespace(text=json.dumps({"value": value}), raw={}, retried_without_format=False)

    def check(answer):
        return "value 1 is forbidden" if answer["value"] == 1 else None

    monkeypatch.setattr(llm, "ask_model", fake_model)
    ctx = types.SimpleNamespace(params={}, settings=types.SimpleNamespace(models={"coder": "qwen"}, llm=None), log=lambda m: None)
    answer = llm.ask_json(
        ctx,
        "coder",
        "fix it",
        {"type": "object", "required": ["value"], "properties": {"value": {"type": "integer"}}},
        retries=1,
        check=check,
        rejected_context=lambda obj, problem: f"REJECTED PATCH: value={obj['value']}; {problem}",
    )
    assert answer == {"value": 2}
    assert "REJECTED PATCH: value=1; value 1 is forbidden" in prompts[1]


def test_repair_falls_back_to_deterministic_quotes_when_the_model_never_produces_a_valid_patch(monkeypatch, tmp_path):
    broken = (
        "const screen = { innerHTML: '' };\n"
        "function show() {\n"
        "  screen.innerHTML = '<p>L'équipe s'éloigne lentement.</p>';\n"
        "}\n"
    )
    files = {"logic.js": broken, "tests/logic.test.js": "assert.ok(true);\n" * 3}
    saved = []
    ctx = types.SimpleNamespace(
        task=types.SimpleNamespace(capability="software.repair", ticket_id="t", priority=1, id="task"),
        params={"project": "app", "failure": "SyntaxError: Unexpected identifier"},
        inputs={},
        remaining_s=60,
        workdir=tmp_path,
        save_text=lambda name, content, **kw: saved.append((name, content)),
    )
    monkeypatch.setattr(software, "load_project", lambda *a: dict(files))
    monkeypatch.setattr(software, "_brief", lambda ctx: "brief")
    monkeypatch.setattr(software, "binary_files", lambda *a: [])
    monkeypatch.setattr(software, "ask_json", lambda *a, **k: (_ for _ in ()).throw(AdapterError("model returned invalid JS")))

    result = software.repair(ctx)
    assert result.outputs["strategy"] == "deterministic_quotes"
    assert result.outputs["files"] == ["logic.js"]
    assert "`<p>L'équipe s'éloigne lentement.</p>`" in saved[0][1]
    assert not edits.syntax_problems({"logic.js": saved[0][1]})


def test_a_passing_software_test_is_an_authorising_inspection(monkeypatch, tmp_path):
    ctx = types.SimpleNamespace(
        task=types.SimpleNamespace(ticket_id="t"),
        params={"project": "app"},
        workdir=tmp_path,
        remaining_s=60,
        save_text=lambda *a, **k: None,
    )
    files = {"logic.js": "module.exports = 1;\n", "tests/logic.test.js": "assert.ok(1);\n" * 3}
    monkeypatch.setattr(software, "load_project", lambda *a: files)
    monkeypatch.setattr(software, "binary_files", lambda *a: [])
    monkeypatch.setattr(software, "_run_pytest", lambda *a, **k: (True, "3 passed"))
    result = software.test(ctx)
    assert result.outputs["passed"] is True and result.outputs["verified"] is True


def test_exhausted_repair_keeps_the_code_and_does_not_replan_regeneration(tmp_path):
    eng = Engine(Store(tmp_path / "usine.db"))
    ticket = eng.create_ticket("jeu existant")
    eng.activate(ticket.id)
    plan = Task(ticket_id=ticket.id, title="plan", capability="plan.request", status=TaskStatus.SUCCEEDED)
    code = Task(ticket_id=ticket.id, title="generate", capability="software.generate", status=TaskStatus.SUCCEEDED, depends_on=[plan.id])
    repair = Task(ticket_id=ticket.id, title="repair", capability="software.repair", status=TaskStatus.FAILED, depends_on=[code.id])
    package = Task(ticket_id=ticket.id, title="package", capability="deliver.package", status=TaskStatus.BLOCKED, depends_on=[repair.id])
    for task in (plan, code, repair, package):
        eng.store.put(task)

    result = eng.refresh(ticket.id)

    assert result.status == TicketStatus.FAILED
    assert eng.store.require(Task, code.id).status == TaskStatus.SUCCEEDED
    assert not [x for x in eng.store.find(Task, ticket_id=ticket.id) if x.capability == "plan.request" and x.params.get("replan")]
    assert any(e.type == "repair.exhausted" for e in eng.store.events(ticket_id=ticket.id))


def test_isolated_worker_roundtrips_unicode_verification_log(monkeypatch, tmp_path):
    """Le worker isolé et le parent doivent échanger l'UTF-8 (logs ✔/✖, prose française) sous Windows."""
    store = Store(tmp_path / "usine.db")
    arts = ArtifactStore(store, tmp_path / "artifacts")
    arts.put_text("app/index.html", "<h1>ok</h1>", ticket_id="tkt_utf8")
    task = Task(
        ticket_id="tkt_utf8",
        title="unicode verify",
        capability="software.verify",
        params={"project": "app", "command": ["node", "-e", "console.log('✔ vérifié')"]},
    )
    wd = tmp_path / "run"
    wd.mkdir()
    ctx = RunContext(task=task, inputs={}, run_id="run_utf8", workdir=wd, artifacts=arts, deadline=time.monotonic() + 60)
    manifest = ComponentManifest(
        id="test.verify.utf8",
        kind="script",
        capabilities=[{"name": "software.verify"}],
        execution={"adapter": "python", "timeout_s": 60, "config": {"callable": "usine.builtins.software:verify", "isolate_worker": True}},
    )
    monkeypatch.setattr(python_call, "_trace", lambda *a, **k: None)
    result = python_call.PythonAdapter()._run_isolated(manifest, ctx)
    assert result.outputs["verified"] is True
    assert "✔ vérifié" in result.outputs["log"]
