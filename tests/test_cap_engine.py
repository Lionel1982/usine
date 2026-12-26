"""Capability Engine end to end, offline: a scripted research, a stand-in for pip, real adapters run as real subprocesses
through the real orchestrator. The network version of the same scenarios is tests/scenarios (see docs/capability-engine.md)."""

import sys

import pytest
from test_orchestration import new_ticket, py_component

from usine import acquisition, adapter_templates, capability_engine, capability_registry, skill_docs, techresearch
from usine import capability_taxonomy as tax
from usine.app import build
from usine.config import load
from usine.contracts import Run, Task, TaskStatus

OK_A = adapter_templates.HEAD + 'text = str(args.get("text") or "")\n(out_dir / "shout.txt").write_text(text.upper() + "!", encoding="utf-8")\nout_json.write_text(json.dumps({"shout": text.upper() + "!", "engine": "A"}), encoding="utf-8")\n'
OK_B = OK_A.replace('"engine": "A"', '"engine": "B"')
BAD = adapter_templates.HEAD + 'raise SystemExit("library missing")\n'
BROKEN_LATER = adapter_templates.HEAD + (
    'import pathlib\nflag = pathlib.Path(__file__).parent / "BREAK"\n'
    'if flag.exists():\n    sys.stderr.write("engine A crashed")\n    raise SystemExit(3)\n'
    'text = str(args.get("text") or "")\nout_json.write_text(json.dumps({"shout": text.upper() + "!", "engine": "A"}), encoding="utf-8")\n')


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    monkeypatch.setitem(tax.C, "text.shout", {
        "title": "Shout a text", "domain": "documents", "triggers": ["crier", "shout"], "consumes": ["text/plain"], "produces": ["text/plain"],
        "search": {"need": "shout text", "kinds": ["pypi"], "names": ["fakea", "fakeb", "fakebad"]},
        "selftest": {"inputs": {"text": "hello"}, "expect": {"contains": ["HELLO!"]}}})
    for name, code in (("fakea", OK_A), ("fakeb", OK_B), ("fakebad", BAD), ("fakeflaky", BROKEN_LATER)):
        monkeypatch.setitem(adapter_templates.TEMPLATES.setdefault("text.shout", {}), name, code)
        monkeypatch.setitem(adapter_templates.IMPORT_NAME, name, "json")

    def candidates(order):
        out = []
        for i, name in enumerate(order):
            c = techresearch.Candidate(id=f"pypi:{name}", name=name, kind="pypi", url=f"https://pypi.org/project/{name}/", version="1.0", license_raw="MIT",
                                       license={"verified": True, "compatible": True, "category": "permissive", "restrictions": [], "evidence": []},
                                       install={"method": "pip", "spec": name}, score=1.0 - i / 10)
            out.append(c)
        return out

    state = {"order": ["fakea", "fakeb"]}

    def fake_run(query, *, home=None, capability="", **kw):
        return techresearch.Report(query, capability, "now", candidates(state["order"]), chosen=f"pypi:{state['order'][0]}", rationale="scripted research", path=str(tmp_path / "r.json"))

    monkeypatch.setattr(techresearch, "run", fake_run)
    monkeypatch.setattr(acquisition.Acquirer, "_create_env", lambda self, base: (base.mkdir(parents=True, exist_ok=True), sys.executable)[1])
    monkeypatch.setattr(acquisition.Acquirer, "_pip", lambda self, py, spec: None)
    monkeypatch.setattr(acquisition.Acquirer, "_read_dependencies", lambda self, py, pkg: [])
    return state


def _join():
    for t in list(capability_engine._WORKERS.values()):
        t.join(30)


def _drain(u, rounds=12):
    for _ in range(rounds):
        u.orchestrator.run_until_idle(20)
        _join()
        if not any(t.status in (TaskStatus.READY, TaskStatus.PENDING) for t in u.store.find(Task)):
            return
    return


def test_acquisition_installs_tests_and_registers_a_skill(fake, tmp_path):
    u = build(load())
    out = capability_engine.acquirer_for(tmp_path, u.store, u.registry, u.engine.bus, u.settings).acquire("text.shout")
    assert out.ok and out.package == "fakea"
    names = [s.name for s in out.steps]
    assert names[:2] == ["research", "select"] and names.index("install") < names.index("test") < names.index("register")
    rec = capability_registry.SkillRegistry(u.store).get(out.skill_id)
    assert rec["state"] == "tested" and rec["tests"][0]["passed"] and rec["origin"]["package"] == "fakea"
    assert out.component_id in u.registry.components
    (doc,) = [d for d in skill_docs.list_all(tmp_path) if d.name.startswith("text-shout")]
    assert doc.status == "approved" and doc.approved_by == "capability-engine:functional-test" and "text.shout" in doc.tools
    u.close()


def test_a_candidate_that_fails_its_test_is_removed_and_the_next_is_tried(fake, tmp_path):
    fake["order"] = ["fakebad", "fakea"]
    u = build(load())
    acq = capability_engine.acquirer_for(tmp_path, u.store, u.registry, u.engine.bus, u.settings)
    out = acq.acquire("text.shout")
    assert out.ok and out.package == "fakea"
    assert [t["package"] for t in out.tried] == ["fakebad", "fakea"] and not out.tried[0]["ok"]
    assert "acq.text-shout-fakebad" not in u.registry.components
    assert not (tmp_path / "components" / "acq.text-shout-fakebad.json").exists()
    assert "fakebad" in acq.failed_packages("text.shout")  # remembered
    again = acq.acquire("text.shout", exclude=set())
    assert [t["package"] for t in again.tried] == ["fakea"]  # the failure is not tried again
    u.close()


def test_without_a_functional_test_nothing_is_acquired(fake, tmp_path, monkeypatch):
    monkeypatch.setitem(tax.C, "text.untestable", {"title": "x", "search": {"need": "x"}})
    u = build(load())
    out = capability_engine.acquirer_for(tmp_path, u.store, u.registry, None, u.settings).acquire("text.untestable")
    assert not out.ok and "functional test" in out.error
    u.close()


def test_a_gap_is_researched_acquired_and_the_waiting_step_runs_the_new_skill(fake, tmp_path):
    u = build(load())
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Shout", capability="text.shout", inputs={"text": "hello"})
    u.engine.add_tasks(t.id, [a])
    _drain(u)
    done = u.store.require(Task, a.id)
    assert done.status == TaskStatus.SUCCEEDED
    assert done.outputs["shout"] == "HELLO!"
    ev = [e.type for e in u.store.events(ticket_id=t.id)]
    assert "capability.gap" in ev and "capability.acquired" in ev
    rec = capability_registry.SkillRegistry(u.store).get("skill.text-shout-fakea")
    assert rec["state"] == "validated" and rec["production"]["uses"] == 1 and rec["production"]["ok"] == 1
    (run,) = u.store.find(Run, task_id=a.id)
    assert run.loaded_skills == ["text-shout-fakea"]  # the run counts as a run that used a skill
    u.close()


def test_when_the_skill_fails_an_alternative_is_found_and_finished_steps_are_not_redone(fake, tmp_path):
    fake["order"] = ["fakeflaky", "fakeb"]
    u = build(load())

    def break_engine(ctx):  # between the two uses, the first engine breaks in production
        rec = capability_registry.SkillRegistry(u.store).get("skill.text-shout-fakeflaky")
        open(rec["adapter"].replace("adapter.py", "BREAK"), "w").write("1")
        return {"broken": True}

    py_component(u, "test.breaker", "test.break", break_engine)
    t = new_ticket(u)
    first = Task(ticket_id=t.id, title="Shout 1", capability="text.shout", inputs={"text": "one"})
    brk = Task(ticket_id=t.id, title="Break", capability="test.break", depends_on=[first.id])
    second = Task(ticket_id=t.id, title="Shout 2", capability="text.shout", inputs={"text": "two"}, depends_on=[brk.id])
    u.engine.add_tasks(t.id, [first, brk, second])
    _drain(u, 25)
    assert u.store.require(Task, first.id).status == TaskStatus.SUCCEEDED and u.store.require(Task, first.id).outputs["engine"] == "A"
    done = u.store.require(Task, second.id)
    assert done.status == TaskStatus.SUCCEEDED and done.outputs["engine"] == "B"
    assert len(u.store.find(Run, task_id=first.id)) == 1  # the step that had succeeded was not run again
    broken = capability_registry.SkillRegistry(u.store).get("skill.text-shout-fakeflaky")
    assert broken["production"]["ok"] == 1 and broken["production"]["fail"] >= 1
    jobs = u.store.meta_get(capability_engine.JOBS_KEY)
    assert jobs["text.shout"]["state"] == "done" and jobs["text.shout"]["exclude"] == ["fakeflaky"]
    assert capability_registry.SkillRegistry(u.store).get("skill.text-shout-fakeb")["production"]["ok"] == 1
    u.close()


def test_attach_skills_gives_every_task_the_approved_skills_of_its_capability(fake, tmp_path):
    u = build(load())
    capability_engine.acquirer_for(tmp_path, u.store, u.registry, None, u.settings).acquire("text.shout")
    tasks = [{"key": "a", "capability": "text.shout"}, {"key": "b", "capability": "data.profile"}]
    attached = capability_engine.attach_skills(tmp_path, tasks)
    assert attached == ["text-shout-fakea"] and tasks[0]["params"]["skills"] == ["text-shout-fakea"] and "params" not in tasks[1]
    u.close()


def test_evidence_cards_only_for_capabilities_with_measured_success(fake, tmp_path):
    u = build(load())
    py_component(u, "c.good", "demo.good", lambda ctx: {"ok": 1})
    py_component(u, "c.rare", "demo.rare", lambda ctx: {"ok": 1})
    for _ in range(6):
        s = u.store.get_stats("c.good", "demo.good")
        s.runs += 1
        s.successes += 1
        u.store.put_stats(s)
    s = u.store.get_stats("c.rare", "demo.rare")
    s.runs, s.successes = 1, 1
    u.store.put_stats(s)
    written = capability_engine.sync_evidence_cards(tmp_path, u.registry, u.store)
    assert written == ["cap-demo-good"]
    doc = next(d for d in skill_docs.list_all(tmp_path) if d.name == "cap-demo-good")
    assert "6/6" in doc.instructions and doc.approved_by == "capability-engine:production-evidence"
    assert capability_engine.sync_evidence_cards(tmp_path, u.registry, u.store) == []  # nothing changed, no new version
    u.close()
