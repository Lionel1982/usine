"""Directive 6 brick: cumulative memory — remember a delivered run, recall similar runs and reusable skills."""

from __future__ import annotations

from usine import memory, patterns
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, Ticket, TicketStatus


def _delivered(u, title, goal, caps, artifacts=()):
    t = u.engine.create_ticket(title)
    u.engine.revise_ticket(t.id, spec=title, acceptance=[])
    u.store.put(u.store.require(Ticket, t.id).model_copy(update={"status": TicketStatus.DONE, "goal": goal}))
    for i, cap in enumerate(caps):
        u.store.put(Task(ticket_id=t.id, title=f"Étape {i}", capability=cap, status=TaskStatus.SUCCEEDED))
    for name in artifacts:
        u.artifacts.put_bytes(name, b"x", ticket_id=t.id)
    return t


def test_remember_and_recall_rank_the_similar_run_first(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        sales = _delivered(u, "Rapport de ventes mensuel", "Créer un rapport de ventes à partir d'un CSV", ["data.profile", "text.generate"], ["result/rapport.md"])
        other = _delivered(u, "Image de dragon", "Générer une illustration de dragon médiéval", ["media.image"], ["result/image_1.png"])
        patterns.record(u.store, sales.id, "plan_execute", "défaut")
        e = memory.remember(u.store, tmp_path, sales.id)
        assert e and e["pattern"] == "plan_execute" and e["capabilities"] == ["data.profile", "text.generate"]
        assert memory.remember(u.store, tmp_path, sales.id) == e  # idempotent
        found = memory.recall(tmp_path, "Fais un rapport de ventes depuis un fichier CSV")
        assert found and found[0]["ticket_id"] == sales.id and found[0]["score"] > 0.3
        assert all(m["ticket_id"] != other.id for m in found)
        summary = memory.reuse_summary(tmp_path, "rapport de ventes CSV")
        assert summary["matched_runs"] == 1 and "data.profile" in summary["reused_skills"] and "result/rapport.md" in summary["reused_artifacts"]
        assert memory.recall(tmp_path, "recette de cuisine au chocolat") == []
        assert len((tmp_path / "memory" / "experiences.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    finally:
        u.close()


def test_an_unfinished_ticket_is_not_remembered(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        t = u.engine.create_ticket("Brouillon")
        assert memory.remember(u.store, tmp_path, t.id) is None
        assert memory.load(tmp_path) == []
        raw = tmp_path / "memory" / "experiences.jsonl"
        assert not raw.exists()
    finally:
        u.close()


def test_similarity_is_a_normalised_lexical_vector():
    a = memory.vector("rapport de ventes mensuel CSV")
    b = memory.vector("ventes mensuelles à partir d'un CSV")
    assert 0 < memory.cosine(a, b) <= 1.0
    assert memory.cosine(a, memory.vector("dragon médiéval")) == 0.0
