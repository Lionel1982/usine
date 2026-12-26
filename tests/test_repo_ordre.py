"""14/12: the owner's order of the queue (dashboard) is the order the loop takes the tickets in."""

from __future__ import annotations

import json
from pathlib import Path

from usine import code_board
from usine.repo import ordre as ORD


def _t(tid, prio=1, apres=(), statut="a_faire", **k):
    return {"id": tid, "titre": tid, "priorite": prio, "apres": list(apres), "statut": statut, **k}


def test_sans_ordre_priorite_puis_numero():
    L = [_t("U100"), _t("U99"), _t("U5", prio=2), _t("U7", prio=0)]
    assert [t["id"] for t in sorted(L, key=ORD.cle(L, []))] == ["U7", "U99", "U100", "U5"]


def test_ordre_du_proprietaire_respecte_mais_reparations_d_abord():
    L = [_t("U1"), _t("U2"), _t("U3", prio=2), _t("U9", prio=0)]
    assert [t["id"] for t in sorted(L, key=ORD.cle(L, ["U3", "U2"]))] == ["U9", "U3", "U2", "U1"]


def test_un_ticket_place_entraine_ce_qu_il_attend():
    L = [_t("U1"), _t("U10"), _t("U11", apres=["U10"]), _t("U4", statut="decoupe", redecoupe=["U12"]), _t("U12")]
    ids = [t["id"] for t in sorted(L, key=ORD.cle(L, ["U11", "U4"]))]
    assert ids[:2] == ["U10", "U11"]  # U10 inherits U11's place and comes first by number
    assert ids.index("U12") < ids.index("U1")  # sub-ticket of the split U4 inherits its place


def test_fichier_lu_et_ecrit(tmp_path: Path):
    assert ORD.lire(tmp_path) == []
    ORD.ecrire(tmp_path, ["U2", "U1", "U2", "../x", 3])
    assert ORD.lire(tmp_path) == ["U2", "U1"]
    (tmp_path / ORD.FICHIER).write_text("pas du json", encoding="utf-8")
    assert ORD.lire(tmp_path) == []


def test_tableau_de_bord_montre_la_file(tmp_path: Path):
    (tmp_path / "tickets").mkdir()
    for t in [_t("U1"), _t("U2"), _t("U3", apres=["U2"]), _t("U0", statut="fait")]:
        (tmp_path / "tickets" / f"{t['id']}.json").write_text(json.dumps(t), encoding="utf-8")
    code_board.set_order(tmp_path, ["U3", "U1", "inconnu"])
    assert ORD.lire(tmp_path) == ["U3", "U1"]
    S = {t["id"]: t for t in code_board.tickets(tmp_path)}
    assert (S["U2"]["file"], S["U3"]["file"], S["U1"]["file"]) == (1, 2, 3)
    assert S["U3"]["rang"] == 1 and S["U2"]["rang"] is None
    assert S["U3"]["attend"] == ["U2"] and S["U0"]["file"] is None
    code_board.set_order(tmp_path, [])
    assert [t["id"] for t in sorted(code_board.tickets(tmp_path), key=lambda t: t["file"] or 99)][:3] == ["U1", "U2", "U3"]


def test_priorite_depuis_la_liste(tmp_path: Path):
    (tmp_path / "tickets").mkdir()
    (tmp_path / "tickets" / "U1.json").write_text(json.dumps(_t("U1", prio=3)), encoding="utf-8")
    assert code_board.set_priority(tmp_path, "U1", 0)["priorite"] == 0
    assert json.loads((tmp_path / "tickets" / "U1.json").read_text(encoding="utf-8"))["priorite"] == 0
    assert code_board.set_priority(tmp_path, "U1", 42)["priorite"] == 9
