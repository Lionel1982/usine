"""SKILL.md: progressive loading, human-gated proposals, versioned metadata."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from usine import skill_docs

SAMPLE = """---
name: hello-skill
description: Dit bonjour proprement.
version: 2
triggers: ["bonjour", "salutation"]
tools: ["text.generate"]
artifacts: ["result/hello.txt"]
---
# Instructions

Écrire un court message de bienvenue.

## Examples

Entrée : « dis bonjour » → sortie : « Bonjour ! »
"""


def test_summary_exposes_only_name_and_description_then_load_reads_body(tmp_path):
    (tmp_path / "skills" / "hello-skill").mkdir(parents=True)
    (tmp_path / "skills" / "hello-skill" / "SKILL.md").write_text(SAMPLE, encoding="utf-8")
    summaries = skill_docs.summaries(tmp_path)
    assert summaries == [{"name": "hello-skill", "description": "Dit bonjour proprement."}]
    assert "Écrire un court message" not in str(summaries)
    doc = skill_docs.load(tmp_path, "hello-skill")
    assert doc.version == 2 and "Écrire un court message" in doc.instructions and "Bonjour !" in doc.examples
    assert doc.tools == ["text.generate"] and doc.artifacts == ["result/hello.txt"]
    selected = skill_docs.select(tmp_path, ["hello-skill"], {"text.generate"})
    assert len(selected) == 1 and "Skill: hello-skill" in skill_docs.prompt_block(selected)
    with pytest.raises(ValueError, match="missing tools"):
        skill_docs.select(tmp_path, ["hello-skill"], {"other.tool"})


def test_an_agent_proposal_is_invisible_until_a_human_approves_it(tmp_path):
    (tmp_path / "skills" / "hello-skill").mkdir(parents=True)
    (tmp_path / "skills" / "hello-skill" / "SKILL.md").write_text(SAMPLE, encoding="utf-8")
    proposed = skill_docs.propose(tmp_path, {"name": "salutation-formelle", "description": "Saluer avec formalisme.", "tools": ["text.generate"], "instructions": "Utiliser « Madame, Monsieur »."})
    assert proposed.status == "proposed"
    assert [s["name"] for s in skill_docs.summaries(tmp_path)] == ["hello-skill"]
    assert [d.name for d in skill_docs.pending(tmp_path)] == ["salutation-formelle"]
    approved = skill_docs.approve(tmp_path, "salutation-formelle", by="the owner")
    assert approved.status == "approved" and approved.approved_by == "the owner"
    assert [s["name"] for s in skill_docs.summaries(tmp_path)] == ["hello-skill", "salutation-formelle"]
    assert skill_docs.pending(tmp_path) == []
    assert "Madame, Monsieur" in skill_docs.load(tmp_path, "salutation-formelle").instructions


def test_rejected_proposal_never_enters_the_library(tmp_path):
    skill_docs.propose(tmp_path, {"name": "mauvaise-idee", "description": "À refuser.", "instructions": "Ne rien faire."})
    skill_docs.reject(tmp_path, "mauvaise-idee", by="the owner", reason="hors périmètre")
    assert skill_docs.summaries(tmp_path) == []
    assert skill_docs.pending(tmp_path) == []
    with pytest.raises(KeyError):
        skill_docs.load(tmp_path, "mauvaise-idee")


def test_progressive_loading_measures_a_real_prompt_budget_saving(tmp_path):
    long_body = "Étape détaillée. " * 300
    for i in range(6):
        text = SAMPLE.replace("hello-skill", f"skill-{i}").replace("Écrire un court message de bienvenue.", long_body)
        folder = tmp_path / "skills" / f"skill-{i}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(text, encoding="utf-8")
    sizes = skill_docs.prompt_size(tmp_path, ["skill-2"])
    assert sizes["skills_in_bank"] == 6 and sizes["selected"] == 1
    assert sizes["full_chars"] > sizes["summary_chars"] * 20
    assert sizes["saved_chars"] > 0
    # only the selected skill's body is ever loaded
    assert "Étape détaillée" not in str(skill_docs.summaries(tmp_path))


def test_the_versioned_markdownkit_example_is_valid():
    root = Path(__file__).resolve().parents[1]
    doc = skill_docs.parse((root / "examples" / "skills" / "markdownkit-kit" / "SKILL.md").read_text(encoding="utf-8"))
    assert doc.name == "markdownkit-kit" and doc.status == "approved"
    assert "reference.tests" in doc.tools and "delivery/markdownkit-1.0.zip" in doc.artifacts


def _write_demo_skill(home: Path, name: str = "demo-skill", cap: str = "demo.skillcap") -> None:
    folder = home / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f'---\nname: {name}\ndescription: Résumé court visible du planificateur.\ntools: ["{cap}"]\n---\n# Instructions\n\nINSTRUCTIONS_SECRETES_À_NE_PAS_EXPOSER_AVANT_SÉLECTION\n',
        encoding="utf-8",
    )


def test_planner_sees_only_summaries_and_attaches_the_selected_skill(tmp_path, monkeypatch):
    from usine.builtins import planner

    _write_demo_skill(tmp_path)
    captured: list[str] = []

    def fake_ask(ctx, role, prompt, schema, system="", **kw):
        captured.append(prompt)
        return {"recipe": "", "title": "t", "spec": "s", "acceptance": [], "unknowns": [], "skills": ["demo-skill"],
                "tasks": [{"key": "a", "title": "Étape", "capability": "demo.skillcap", "depends_on": [], "inputs": {}, "params": {}}]}

    monkeypatch.setattr(planner, "ask_json", fake_ask)
    monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
    ctx = SimpleNamespace(
        inputs={"request": "fais le travail"}, params={}, settings=SimpleNamespace(home=tmp_path), task=SimpleNamespace(ticket_id="t"),
        catalogue={"demo.skillcap": {}}, artifacts=SimpleNamespace(store=SimpleNamespace(get=lambda *a: None, meta_get=lambda *a: None)),
    )
    res = planner.plan(ctx)
    assert captured and "Résumé court visible du planificateur." in captured[0]
    assert "INSTRUCTIONS_SECRETES" not in captured[0]  # only the summary is exposed to the planner
    assert res.outputs["skills"] == ["demo-skill"]
    assert res.new_tasks[0]["params"]["skills"] == ["demo-skill"]
    assert "skills loaded on demand: demo-skill" in res.log


def test_llm_step_loads_selected_skill_body_on_demand(tmp_path, monkeypatch):
    from usine.adapters.base import RunContext
    from usine.app import build
    from usine.builtins import llm
    from usine.config import load
    from usine.contracts import Task

    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        _write_demo_skill(tmp_path)
        ticket = u.engine.create_ticket("x")
        prompts: list[str] = []

        class Answer:
            text = "ok"
            log = {}

        def fake_call(url, model, prompt, **kw):
            prompts.append(prompt)
            return Answer()

        monkeypatch.setattr(llm.models, "call", fake_call)
        ctx = RunContext(task=Task(ticket_id=ticket.id, title="write", capability="x", params={"skills": ["demo-skill"]}), inputs={}, run_id="run_x", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)
        llm.ask_model(ctx, "writer", "demande")
        assert "SELECTED SKILLS" in prompts[0] and "INSTRUCTIONS_SECRETES" in prompts[0]
        ctx2 = RunContext(task=Task(ticket_id=ticket.id, title="write", capability="x"), inputs={}, run_id="run_x", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)
        llm.ask_model(ctx2, "writer", "demande")
        assert "INSTRUCTIONS_SECRETES" not in prompts[1]
    finally:
        u.close()


def test_a_successful_run_can_propose_a_skill_that_waits_for_human_approval(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load
    from usine.contracts import Task, TaskStatus, Ticket, TicketStatus

    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        ticket = u.engine.create_ticket("Rapport de ventes mensuel")
        u.engine.revise_ticket(ticket.id, spec="# Rapport de ventes\n\nProduire un rapport court à partir d'un CSV.", acceptance=["le rapport existe"])
        u.store.put(u.store.require(Ticket, ticket.id).model_copy(update={"status": TicketStatus.DONE}))
        u.store.put(Task(ticket_id=ticket.id, title="Lire le CSV", capability="data.profile", status=TaskStatus.SUCCEEDED))
        u.store.put(Task(ticket_id=ticket.id, title="Écrire le rapport", capability="text.generate", status=TaskStatus.SUCCEEDED))
        u.artifacts.put_bytes("result/rapport.md", b"# Rapport\n", ticket_id=ticket.id, filename="rapport.md")
        doc = skill_docs.propose_from_ticket(u.store, tmp_path, ticket.id)
        assert doc.status == "proposed" and doc.name == "rapport-de-ventes-mensuel"
        assert doc.tools == ["data.profile", "text.generate"] and doc.source_run == ticket.id
        assert "data.profile" in doc.instructions and "result/rapport.md" in doc.artifacts
        assert skill_docs.summaries(tmp_path) == []  # aucune réutilisation avant validation humaine
        approved = skill_docs.approve(tmp_path, doc.name, by="the owner")
        assert approved.status == "approved"
        assert [s["name"] for s in skill_docs.summaries(tmp_path)] == ["rapport-de-ventes-mensuel"]
    finally:
        u.close()


def test_a_failed_or_empty_run_cannot_teach_a_skill(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        ticket = u.engine.create_ticket("Run non livré")
        with pytest.raises(ValueError, match="delivered ticket"):
            skill_docs.propose_from_ticket(u.store, tmp_path, ticket.id)
        assert skill_docs.pending(tmp_path) == []
    finally:
        u.close()


def test_factory_validates_its_own_skill_only_on_evidence(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from usine import agent_profiles

    doc = skill_docs.propose(tmp_path, {"name": "s1", "description": "d", "tools": ["a.b"], "source_run": "t1", "instructions": "x"})
    host = SimpleNamespace()
    obs = {"ticket_status": "done", "criteria_all_satisfied": True, "review_blocks": [], "evidence_ids": ["e1"],
           "artifact_ids": [], "tasks": [{"capability": "a.b", "status": "succeeded"}]}
    monkeypatch.setattr(agent_profiles, "observe_ticket", lambda h, t: dict(obs))
    approved = skill_docs.auto_validate(host, tmp_path, doc)
    assert approved.status == "approved" and approved.approved_by == skill_docs.AUTO_APPROVER
    assert [s["name"] for s in skill_docs.summaries(tmp_path)] == ["s1"]
    doc2 = skill_docs.propose(tmp_path, {"name": "s2", "description": "d", "tools": ["a.b"], "source_run": "t2", "instructions": "x"})
    obs["review_blocks"] = ["bloc ouvert"]
    assert skill_docs.auto_validate(host, tmp_path, doc2) is None
    assert [d.name for d in skill_docs.pending(tmp_path)] == ["s2"]
    obs.update(review_blocks=[], evidence_ids=[], artifact_ids=[])
    assert skill_docs.auto_validate(host, tmp_path, doc2) is None
