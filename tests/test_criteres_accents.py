"""24/12: the model wrote `crit_pulsation_dérive` for the blueprint's `crit_pulsation_derive`: the plan was refused twice.
Criterion ids are compared without accents/case, always rewritten to the blueprint's canonical id."""

from __future__ import annotations

from copy import deepcopy

from usine import planning, product


def _bp(*ids):
    return product.normalise_blueprint({
        "intent": "Une méduse animée",
        "success_criteria": ["ok"],
        "criteria": [{"criterion_id": i, "text": f"Critère {i}", "kind": "functional", "verification": "capture"} for i in ids],
    }, "anim", "tkt_test")


def _answer(ids, sg_ids=None):
    return {
        "title": "Méduse", "spec": "s", "acceptance": ["a"], "unknowns": [], "recipe": "",
        "subgoals": [{"subgoal_id": "sg_1", "title": "Animer", "objective": "o", "justification": "j", "criterion_ids": list(sg_ids or ids),
                      "success_criteria": ["x"], "expected_outputs": ["gif"], "evidence": ["capture"]}],
        "tasks": [{"key": "t1", "title": "Écrire la page animée de la méduse", "capability": "software.generate", "subgoal_id": "sg_1",
                   "justification": "porte l'animation", "criterion_ids": list(ids), "success_criteria": ["boucle"],
                   "expected_outputs": ["page"], "evidence": ["capture"]}],
    }


CAT = {"software.generate": {}}


def test_the_real_case_accented_ids_are_accepted_and_rewritten_to_the_canonical_ones():
    bp = _bp("crit_pulsation_derive", "crit_fluidite_24fps")
    answer = _answer(["crit_pulsation_dérive", "crit_fluidité_24fps"])
    hierarchy, errors, _ = planning.quality_gate(deepcopy(answer), bp, CAT, "m")
    assert errors == []
    assert hierarchy["subgoals"][0]["criterion_ids"] == ["crit_pulsation_derive", "crit_fluidite_24fps"]
    assert hierarchy["coverage"]["uncovered"] == []
    a2 = deepcopy(answer)
    planning.quality_gate(a2, bp, CAT, "m")
    assert a2["tasks"][0]["criterion_ids"] == ["crit_pulsation_derive", "crit_fluidite_24fps"]  # the chain sees canonical ids


def test_case_is_ignored_too():
    _, errors, _ = planning.quality_gate(_answer(["CRIT_Pulsation_Derive"]), _bp("crit_pulsation_derive"), CAT, "m")
    assert errors == []


def test_a_really_unknown_id_is_still_refused():
    _, errors, _ = planning.quality_gate(_answer(["crit_pulsation_derive", "crit_inventé"]), _bp("crit_pulsation_derive"), CAT, "m")
    assert any("critères inconnus" in e and "crit_inventé" in e for e in errors)


def test_an_uncovered_criterion_is_still_refused_never_dropped_silently():
    _, errors, _ = planning.quality_gate(_answer(["crit_pulsation_dérive"]), _bp("crit_pulsation_derive", "crit_autre"), CAT, "m")
    assert any("non couvert" in e and "crit_autre" in e for e in errors)


def test_two_blueprint_ids_that_collide_once_accents_are_removed_are_never_merged(caplog):
    bp = {"blueprint_id": "bp", "criteria": [{"criterion_id": "crit_dérive", "required": True}, {"criterion_id": "crit_derive", "required": True}]}
    with caplog.at_level("WARNING", logger="usine.planning"):
        resolve = planning._criterion_resolver({"crit_dérive", "crit_derive"})
    assert resolve("crit_dérive") == "crit_dérive" and resolve("crit_derive") == "crit_derive"  # exact match still works
    assert resolve("crit_DERIVE") is None  # ambiguous: refused, not guessed
    assert "collide" in caplog.text
    _, errors, _ = planning.quality_gate(_answer(["crit_Dérive"]), bp, CAT, "m")
    assert any("critères inconnus" in e for e in errors)


def test_le_refus_nomme_les_identifiants_connus():
    from usine.planning import _known_ids_hint

    assert 'crit_01, crit_02' in _known_ids_hint({'crit_02', 'crit_01'})
    assert 'aucun critere' in _known_ids_hint(set()).replace('è', 'e')

