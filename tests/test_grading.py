"""Notes en pourcentage et paliers S à D (26/12) : évaluateurs, juge, pastille des miniatures."""

from __future__ import annotations

import pytest

from usine import grading
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus
from usine.web import Api


@pytest.mark.parametrize("score,expected", [(100, "S"), (98, "S"), (97, "A"), (90, "A"), (89, "B"), (80, "B"), (79, "C"), (70, "C"), (69, "D"), (0, "D")])
def test_paliers(score, expected):
    assert grading.tier(score) == expected
    assert grading.tier(None) == ""


def test_evaluateur_sans_chiffre_est_estime_et_un_blocage_plafonne():
    pct, est = grading.expert_score(None, [{"kind": "block"}, {"kind": "suggest"}])
    assert est and pct == 78
    pct, est = grading.expert_score(99, [{"kind": "block"}])
    assert not est and pct == 89
    assert grading.expert_score(None, []) == (94, True)  # pas de chiffre et pas de remarque : jamais S


def test_cent_pour_cent_exige_des_preuves_et_des_gros_plans():
    seen = ["visage de profil net", "t-shirt propre", "mains à 5 doigts"]
    assert grading.expert_score(100, [], seen=seen, needs_closeups=True, closeups=2) == (100, False)
    assert grading.expert_score(100, [])[0] == 97  # aucune observation citée
    assert grading.expert_score(100, [], seen=seen, needs_closeups=True, closeups=0)[0] == 94  # figure jamais vue en gros plans
    assert grading.expert_score(100, [], parts=[97, 82], seen=seen)[0] == 82  # peinture ratée tire la note vers le bas


def test_sans_aucun_chiffre_pas_de_note_globale():
    g = grading.global_score([], 0)
    assert g["score"] is None and g["tier"] == ""


def test_note_globale_penalise_les_blocages_retenus():
    assert grading.global_score([100, 100], 0)["tier"] == "S"
    g = grading.global_score([95, 85], 0)  # 0,5*85 + 0,5*90 = 87,5 -> 88
    assert g["score"] == 88 and g["tier"] == "B"
    g = grading.global_score([95, 95], 1)
    assert g["score"] <= 89 and g["tier"] in ("B", "C")


def _task(u, ticket_id, capability, outputs):
    t = Task(ticket_id=ticket_id, title=capability, capability=capability, status=TaskStatus.SUCCEEDED, outputs=outputs)
    u.store.put(t)
    return t


def test_pastille_dans_les_derniers_produits_et_oeil(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    t1, t2 = u.engine.create_ticket("Noté"), u.engine.create_ticket("Pas noté")
    for t in (t1, t2):
        u.artifacts.put_bytes("result/a.png", b"x", ticket_id=t.id, kind="image", mime="image/png")
    _task(u, t1.id, "review.verdict", {"score": 96, "tier": "A", "decision": "accepted", "calibrated": True})
    t3 = u.engine.create_ticket("Ancien 100")
    _task(u, t3.id, "review.verdict", {"score": 100, "tier": "S", "decision": "accepted"})  # avant le calibrage
    assert grading.ticket_grade(u.store, t3.id) == {"score": 97, "tier": "A", "estimated": True}
    api = Api(u)
    api.hidden_set({"id": t2.id, "hidden": True})
    media = {m["ticket_id"]: m for m in api.recent_products()["media"]}
    assert (media[t1.id]["score"], media[t1.id]["tier"], media[t1.id]["hidden"]) == (96, "A", False)
    assert (media[t2.id]["score"], media[t2.id]["tier"], media[t2.id]["hidden"]) == (None, "", True)
