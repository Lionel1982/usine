"""15/12 supervision: what blocked tickets for no reason of their own.
- U192: the developer was refused the card while the factory made a video in ComfyUI (« aider : GPU réservé »); the attempt
  counted, the tree « did not change », the helpers were refused too, and the ticket was blocked as a stagnation.
- R34: the work was already done by the previous sub-ticket; green tests, nothing to change, refused « AUCUN CHANGEMENT » 3 times.
- a code change must not restart the factory (and cut the video) while it makes a media."""

import json

import pytest
from quality_helpers import sh
from test_repo_loop import TEST_OK, dev, good, make, repo, ticket, with_test  # noqa: F401

from usine import host
from usine.repo import guards as G
from usine.repo import loop as LP
from usine.repo import roles as R


def journal(f):
    return [json.loads(x) for x in open(f.journal_path, encoding="utf-8")]


def test_gpu_refusal_is_a_wait_not_an_attempt(repo, tmp_path, monkeypatch):  # noqa: F811
    f = make(repo, tmp_path)
    ticket(f)
    with_test(f)
    waits = []
    monkeypatch.setattr(f, "attendre_studio", lambda: waits.append(1))
    monkeypatch.setattr(LP.time, "sleep", lambda s: None)
    refus = "[modèle gpt-oss:20b]\naider : GPU réservé : l'usine fabrique une vidéo dans ComfyUI (wombat : plan 8 sur 24)"
    monkeypatch.setattr(R, "developpeur", dev([lambda d: (1, refus), lambda d: (1, refus), good]))
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["statut"] == "a_valider" and t["essais"] == 1  # the two refusals used no attempt
    assert [x["fois"] for x in journal(f) if x.get("etape") == "attente_gpu"] == [1, 2]
    assert len(waits) >= 2


def test_gpu_refusal_is_recognised_even_with_work_in_the_copy(tmp_path):
    class F:
        def sh(self, *a, **k):
            raise AssertionError("git is not even needed: Aider never ran")

    assert G.echec_mecanique(F(), 1, "[modèle x]\naider : GPU réservé : file ComfyUI occupée", str(tmp_path)) == "gpu"


def test_ticket_already_satisfied_is_closed_as_done(repo, tmp_path, monkeypatch):  # noqa: F811
    from usine.repo.workspace import integration

    f = make(repo, tmp_path)
    di = integration(f)
    good(di)  # the previous sub-ticket already delivered add()
    sh("git add -A", di)
    sh('git commit -q -m "R33"', di)
    ticket(f, tid="U02", titre="Vérifier l'export de add")
    with_test(f, tid="U02")
    monkeypatch.setattr(R, "developpeur", dev([lambda d: (0, "Aucun changement requis")]))
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["statut"] == "fait" and t["etat_final"] == "DEJA_FAIT" and t["essais"] == 1
    assert any(x.get("etape") == "deja_fait" for x in journal(f))
    # its test is not in the integration: it leaves the regression suite instead of being reported missing on every ticket
    assert all(isinstance(c, dict) and c.get("hors_suite") for c in t["controles"])


def test_real_work_with_no_change_is_still_refused(repo, tmp_path, monkeypatch):  # noqa: F811
    """the rule only closes a ticket whose files already match the integration; a copy that differs keeps the old path"""
    f = make(repo, tmp_path, ameliorer_regles=False, revue_plan=False)
    ticket(f)
    with_test(f)
    monkeypatch.setattr(R, "developpeur", dev([lambda d: (0, "rien")] * 2 + [good]))
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["statut"] == "a_valider" and t.get("etat_final") != "DEJA_FAIT"


def test_factory_media_keeps_the_code_loop_waiting(repo, tmp_path, monkeypatch):  # noqa: F811
    f = make(repo, tmp_path)

    class Gate:
        comfy = "http://127.0.0.1:1"

        def comfy_busy(self):
            return False  # between two shots the queue is empty

    f.gate = Gate()
    media = {"ticket_id": "tkt_1", "titre": "Vidéo du wombat", "sorte": "video", "total": 24, "fait": 7, "etape": "plan 8"}
    monkeypatch.setattr(host, "_factory_media", lambda: media)
    assert f.studio_occupe()
    monkeypatch.setattr(host, "_factory_media", lambda: None)
    assert not f.studio_occupe()


def test_no_code_restart_while_the_factory_makes_a_media(repo, tmp_path, monkeypatch):  # noqa: F811
    f = make(repo, tmp_path)
    f.gate = object()
    p = next(iter(f._code))
    f._code[p] = 0  # « the code changed »
    monkeypatch.setattr(host, "_factory_media", lambda: {"ticket_id": "tkt_1", "sorte": "video"})
    f.recharger()  # no SystemExit: the video goes on
    f.recharger()
    assert [x["etape"] for x in journal(f) if x.get("etape", "").startswith("redemarrage")] == ["redemarrage_differe"]
    monkeypatch.setattr(host, "_factory_media", lambda: None)
    with pytest.raises(SystemExit):
        f.recharger()
