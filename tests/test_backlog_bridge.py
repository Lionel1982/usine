"""Target tests for the backlog bridge (docs/spec-backlog-bridge.md) and for the language guard.

Expected to FAIL until `usine.backlog_map` and `usine.backlog_bridge` exist. The backlog file is a temporary copy: the
real one (<WORKDIR>/backlog.json) is never touched.
"""

import json
import re
from pathlib import Path

import pytest

from usine.backlog_bridge import import_items
from usine.backlog_map import BacklogItem, read_backlog

BOM = "\ufeff"


def item(id_, **kw):
    base = {
        "id": id_,
        "app": "regnes",
        "statut": "valide",
        "priorite": "haute",
        "titre": f"Title {id_}",
        "resume": f"Summary of {id_}",
        "type": "evolution",
        "origine": "the owner",
        "_emb": [0.1, 0.2, 0.3],
    }
    return {**base, **kw}


@pytest.fixture
def backlog(tmp_path):
    path = tmp_path / "backlog.json"
    data = {"items": [item("E130"), item("E131", apres=["E130"]), item("E071"), item("E138", resume="Create expansions: A, B, C, D."), item("T9", app="other")]}
    path.write_text(BOM + json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def u(tmp_path):
    from usine.app import build
    from usine.config import load
    from usine.contracts import Project

    app = build(load(tmp_path / "home"))
    app.store.put(Project(id="regnes", name="Regnes"))
    yield app
    app.close()


def raw(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))["items"]


# ------------------------------------------------------------------ mapping layer


def test_mapping_layer_returns_english_structure(backlog):
    items = {i.id: i for i in read_backlog(backlog)}
    e = items["E130"]
    assert isinstance(e, BacklogItem)
    assert (e.status, e.priority, e.title, e.summary, e.circuit) == ("approved", "high", "Title E130", "Summary of E130", "legacy")
    assert items["E131"].after == ["E130"]


def test_unknown_status_is_kept_visibly(backlog):
    data = {"items": [item("X1", statut="mystere")]}
    backlog.write_text(json.dumps(data), encoding="utf-8")
    assert read_backlog(backlog)[0].status == "other:mystere"


def test_bom_file_reads_and_embedding_field_survives_a_write(u, backlog):
    before = {i["id"]: i.get("_emb") for i in raw(backlog)}
    import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    after = {i["id"]: i.get("_emb") for i in raw(backlog)}
    assert before == after


# ------------------------------------------------------------------ import behaviour


def test_dry_run_writes_nothing(u, backlog):
    before = backlog.read_bytes()
    out = import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=True)
    assert out["created"] == [] and out["would_create"][0]["item"] == "E130"
    assert backlog.read_bytes() == before


def test_real_import_creates_request_ticket_and_marks_circuit(u, backlog):
    out = import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    created = out["created"][0]
    row = {i["id"]: i for i in raw(backlog)}["E130"]
    assert row["circuit"] == "platform" and row["platform_ticket"] == created["ticket"]
    assert row["titre"] == "Title E130" and row["statut"] == "valide"  # nothing else changed
    ticket = u.store.require(type(u.store.find(__import__("usine.contracts", fromlist=["Ticket"]).Ticket)[0]), created["ticket"])
    assert ticket.origin == "E130" and "Summary of E130" in ticket.goal


def test_second_import_is_idempotent(u, backlog):
    import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    again = import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    assert again["created"] == [] and again["skipped"][0]["reason"] == "already on platform"


def test_dependency_not_done_is_skipped_with_reason(u, backlog):
    out = import_items(u, backlog, app="regnes", select={"ids": ["E131"]}, dry_run=False)
    assert out["created"] == [] and "E130" in out["skipped"][0]["reason"]


def test_excluded_item_is_skipped(u, backlog):
    out = import_items(u, backlog, app="regnes", select={"ids": ["E071"]}, dry_run=False, excluded=["E071"])
    assert out["created"] == [] and out["skipped"][0]["reason"] == "excluded"


def test_other_applications_are_never_imported(u, backlog):
    out = import_items(u, backlog, app="regnes", select={"ids": ["T9"]}, dry_run=False)
    assert out["created"] == []


def test_all_approved_requires_a_limit(u, backlog):
    with pytest.raises(ValueError, match="max_items"):
        import_items(u, backlog, app="regnes", select="all_approved", dry_run=False)


def test_max_items_caps_the_import(u, backlog):
    out = import_items(u, backlog, app="regnes", select="next", dry_run=False, max_items=1)
    assert len(out["created"]) == 1


def test_project_not_connected_is_skipped_with_first_failed_check(u, backlog):
    from usine.contracts import Project, ProjectContract

    u.store.put(Project(id="regnes", name="Regnes", mcp_servers=["mcp.absent"], contract=ProjectContract(kind="card-game")))
    out = import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    assert out["created"] == [] and "component.installed" in out["skipped"][0]["reason"]


# ------------------------------------------------------------------ safety of the file


def test_failed_write_leaves_the_file_intact_and_cancels_the_ticket(u, backlog, monkeypatch):
    before = backlog.read_bytes()
    monkeypatch.setattr("usine.backlog_bridge._atomic_write", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    assert backlog.read_bytes() == before
    from usine.contracts import Ticket, TicketStatus

    assert all(t.status == TicketStatus.CANCELLED for t in u.store.find(Ticket))


def test_backup_is_kept(u, backlog):
    import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    assert Path(str(backlog) + ".bak").exists()


def test_crash_after_ticket_creation_does_not_duplicate_on_rerun(u, backlog, monkeypatch):
    from usine.contracts import Ticket

    monkeypatch.setattr("usine.backlog_bridge._atomic_write", lambda *a, **k: (_ for _ in ()).throw(OSError("crash")))
    with pytest.raises(OSError):
        import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    monkeypatch.undo()
    import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    live = [t for t in u.store.find(Ticket) if t.origin == "E130" and t.status.value != "cancelled"]
    assert len(live) == 1


def test_legacy_writer_skips_platform_items():
    from usine.repo import writer

    class F:
        conf = {"app": "regnes", "exclus": []}

    assert writer._eligible(F(), {"id": "E1", "app": "regnes", "statut": "valide", "circuit": "platform"}) is False
    assert writer._eligible(F(), {"id": "E1", "app": "regnes", "statut": "valide"}) is True


# ------------------------------------------------------------------ status flowing back


def test_root_done_marks_the_item_delivered_and_failure_opens_a_decision(u, backlog):
    from usine.backlog_bridge import sync_status
    from usine.contracts import Decision, DecisionStatus, Task, Ticket

    import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    t = u.store.find(Ticket)[0]
    task = Task(ticket_id=t.id, title="w", capability="text.generate")
    u.engine.add_tasks(t.id, [task])
    u.engine.complete_run(u.engine.start_run(task.id, "x").id)
    sync_status(u, backlog)
    row = {i["id"]: i for i in raw(backlog)}["E130"]
    assert row["statut"] == "fait" and row["platform_status"] == "done"

    import_items(u, backlog, app="regnes", select={"ids": ["E138"]}, dry_run=False)
    t2 = [x for x in u.store.find(Ticket) if x.origin == "E138"][0]
    task2 = Task(ticket_id=t2.id, title="w", capability="text.generate", max_attempts=1)
    u.engine.add_tasks(t2.id, [task2])
    u.engine.fail_run(u.engine.start_run(task2.id, "x").id, "boom")
    sync_status(u, backlog)
    row2 = {i["id"]: i for i in raw(backlog)}["E138"]
    assert row2["circuit"] == "platform"  # never handed back automatically
    assert any(d.status == DecisionStatus.OPEN for d in u.store.find(Decision, ticket_id=t2.id))


# ------------------------------------------------------------------ language guard (shared by all three specs)

FRENCH = re.compile(
    r"\b(le|la|les|des|une|est|sont|avec|pour|dans|erreur|essai|essais|bloque|fichier|fichiers|planificateur|redacteur|"
    r"developpeur|ticket_fait|usine_fr|reponse|demande|piege|pieges|consigne|verifie|termine|echec)\b",
    re.I,
)
NEW_MODULES = [
    "connection.py",
    "backlog_map.py",
    "backlog_bridge.py",
    "builtins/decompose.py",
]
# legacy backlog keys are allowed in the mapping layer only
ALLOW = {"backlog_map.py": {"statut", "priorite", "titre", "resume", "apres", "origine", "cree", "detail", "valide", "exclus", "essai", "--essais"}}


def _code_text(path):
    """Identifiers, comments, strings of a module, one token per line, without the allow-listed legacy keys."""
    import io
    import tokenize

    out = []
    for tok in tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline):
        if tok.type in (tokenize.NAME, tokenize.COMMENT, tokenize.STRING):
            out.append(tok.string)
    return out


@pytest.mark.parametrize("rel", NEW_MODULES)
def test_new_modules_contain_no_french(rel):
    path = Path(__file__).resolve().parents[1] / "src" / "usine" / rel
    assert path.exists(), f"{rel} does not exist yet"
    allowed = ALLOW.get(Path(rel).name, set())
    bad = [t for t in _code_text(path) if FRENCH.search(t) and not any(a in t for a in allowed)]
    assert bad == [], f"French found in {rel}: {bad[:5]}"
