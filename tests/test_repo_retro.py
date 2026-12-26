"""Lot G: test_retro.py translated (remedy -> trial -> judgement -> undo, on a throw-away home, no Ollama nor bench call),
plus the findings, the measures, the learning curve and the reload between two tickets."""

import json
import os
import time

import pytest

from usine.repo import courbe as CB
from usine.repo import retro as R
from usine.repo.factory import Factory

M = "gpt-oss:20b"


@pytest.fixture
def f(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    fa = Factory(root, tmp_path / "home", {"dev_modeles": [M]})
    fa.notes = []
    fa._notify = fa.notes.append
    return fa


def ia(f, n_ok, n_coupe, il_y_a_h):
    with open(f.log_calls, "a") as fh:
        for i in range(n_ok + n_coupe):
            fh.write(json.dumps({"t": time.time() - il_y_a_h * 3600 + i, "qui": "usine:x", "modele": M, "coupee": i >= n_ok}) + "\n")


def conf(f):
    return json.load(open(f.home / "reglages.json"))


def C0():
    return {
        "id": "c1",
        "type": "reponses_vides",
        "titre": "vides",
        "fois": 4,
        "remede": {"cle": f"jetons_min.{M}", "valeur": 8000, "metrique": "taux_vides_coupees", "verif": "sonde"},
    }


def test_retro_remedy_trial_judgement_undo(f, monkeypatch):
    ia(f, 6, 4, 30)  # before: 4 cut out of 10 = 0.4
    monkeypatch.setattr(R, "SONDE", lambda f_, m, n: (True, f"sonde factice {m} {n}"))
    ES = []
    rem = R.remedier(f, [C0()], [], [], ES, False, True)
    # 1. applied
    assert conf(f)["jetons_min"][M] == 8000 and ES[0]["statut"] == "en_essai" and ES[0]["ref"] == 0.4 and not rem
    assert f.conf["jetons_min"][M] == 8000  # the running factory uses it at once
    assert "essai du réglage" in open(R.F(f, "historique.jsonl"), encoding="utf-8").read()
    # 2. not better afterwards -> undone
    ES[0]["debut"] = R.il_y_a(25)
    ia(f, 5, 5, 10)
    notes = R.juger_essais(f, [], [], ES, False)
    assert ES[0]["statut"] == "annule" and not conf(f).get("jetons_min", {}).get(M) and "annulé" in notes[0]
    assert "retour arrière" in open(R.F(f, "historique.jsonl"), encoding="utf-8").read().splitlines()[-1]
    # 3. the same setting, undone this week -> reported, not retried
    rem = R.remedier(f, [C0()], [], [], ES, False, True)
    assert len(rem) == 1 and len(ES) == 1 and "annulé cette semaine" in rem[0]["note"]
    # 4. a setting that improves -> kept
    open(f.log_calls, "w").close()
    ia(f, 6, 4, 30)
    ES2 = []
    c = C0()
    c["remede"]["valeur"] = 6000
    R.remedier(f, [c], [], [], ES2, False, True)
    ES2[0]["debut"] = R.il_y_a(25)
    ia(f, 12, 0, 10)
    R.juger_essais(f, [], [], ES2, False)
    assert ES2[0]["statut"] == "adopte" and conf(f)["jetons_min"][M] == 6000
    # 5. check refused -> nothing changed, reported
    monkeypatch.setattr(R, "SONDE", lambda f_, m, n: (False, "sonde factice : 0/2"))
    c = {
        "id": "c2",
        "type": "reponses_vides",
        "titre": "vides",
        "fois": 4,
        "remede": {"cle": "jetons_min.autre", "valeur": 5000, "metrique": "taux_vides_coupees", "verif": "sonde"},
    }
    rem = R.remedier(f, [c], [], [], [], False, True)
    assert "refusé" in rem[0]["note"] and "autre" not in conf(f).get("jetons_min", {})
    # 6. settings file changed by someone else -> not touched
    open(f.home / "reglages.json", "a").write("\n")
    monkeypatch.setattr(R, "SONDE", lambda f_, m, n: (True, "ok"))
    c = {
        "id": "c3",
        "type": "reponses_vides",
        "titre": "vides",
        "fois": 4,
        "remede": {"cle": "jetons_min.x", "valeur": 5000, "metrique": "taux_vides_coupees", "verif": "sonde"},
    }
    rem = R.remedier(f, [c], [], [], [], False, True)
    assert "non commitées" in rem[0]["note"]
    # 7. setting outside the closed list -> refused
    c = {"id": "c4", "type": "x", "titre": "x", "fois": 3, "remede": {"cle": "max_essais", "valeur": 50, "metrique": "x", "verif": "sonde"}}
    rem = R.remedier(f, [c], [], [], [], False, True)
    assert "liste fermée" in rem[0]["note"]
    # bench check refused -> reported, nothing changed
    monkeypatch.setattr(R, "BANC", lambda f_, conf: (False, "banc gpt-oss-20b en diff : 0/2 tickets réussis"))
    c = {
        "id": "c5",
        "type": "essais_longs",
        "titre": "x",
        "fois": 3,
        "remede": {"cle": "whole_max_lignes", "valeur": 200, "metrique": "duree_dev_moyenne_s", "verif": "banc"},
    }
    rem = R.remedier(f, [c], [], [], [], False, False)
    assert "banc" in rem[0]["note"]


def test_retro_report_to_supervision_comes_back(f):
    # 8. a handled finding does not come back, unless it reappears afterwards
    S = {"c9c9c9c9": {"premier": "2026-12-01 00:00:00", "dernier": "2026-12-10 10:00:00"}}
    open(R.F(f, "traites.txt"), "w").write("c9c9c9c9 | 2026-12-10 12:00 | règle ajoutée\n")
    assert R.ecrire_remontee(f, [{"id": "c9c9c9c9", "type": "t", "titre": "t", "fois": 3}], S, True) == []
    S["c9c9c9c9"]["dernier"] = "2026-12-11 01:30:00"
    g = R.ecrire_remontee(f, [{"id": "c9c9c9c9", "type": "t", "titre": "t", "fois": 3}], S, True)
    assert g and "REVIENT" in g[0]["revient"]
    assert "REVIENT" in open(R.F(f, "a_remonter.md"), encoding="utf-8").read()


def _journal(f, lines):
    with open(f.journal_path, "a", encoding="utf-8") as fh:
        for ln in lines:
            fh.write(json.dumps(ln, ensure_ascii=False) + "\n")


def test_retro_measures_and_findings(f):
    now = time.time()

    def t(m):
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - (60 - m) * 60))

    f.new_ticket({"id": "U05", "titre": "x", "statut": "bloque", "fichiers": ["projets/a/b.py"], "controles": ["node tests/b.mjs"]})
    L = []
    for k in range(3):  # same signature 3 times, a .mjs test on Python files
        L += [
            {"t": t(k * 15), "ticket": "U05", "essai": k + 1, "etape": "dev", "s": 1000, "format": "whole", "lignes_max": 250, "modele": M},
            {"t": t(k * 15 + 1), "ticket": "U05", "essai": k + 1, "etape": "controles", "ok": False},
        ]
    L += [
        {"t": t(50), "ticket": "U05", "statut": "bloque", "raison": "meme_erreur"},
        {"t": t(51), "ticket": "U06", "statut": "bloque", "raison": "meme_erreur"},
    ]
    L += [{"t": t(52), "etape": "redacteur_refus", "item": f"E{k}", "problemes": "1 à 4 fichiers, pas plus"} for k in range(3)]
    _journal(f, L)
    os.makedirs(f.mem_dir / "U05", exist_ok=True)
    with open(f.mem_dir / "U05" / "tentatives.jsonl", "w", encoding="utf-8") as fh:
        for k in range(3):
            fh.write(
                json.dumps({"t": t(k * 15 + 1)[11:], "essai": str(k + 1), "echec": "controles", "sig": "abc", "extrait": "Error"}) + "\n"
            )
    with open(f.log_calls, "a") as fh:
        for _ in range(3):
            fh.write(json.dumps({"t": int(now - 600), "qui": "usine:dev", "modele": M, "etape": "ia_json_vide", "sortie": 3000}) + "\n")
    E = R.journal_complet(f)
    ess = R.mesurer(f, E, R.il_y_a(24))
    assert len(ess) == 3 and ess[0]["dev_s"] == 1000 and ess[0]["resultat"] == "controles" and ess[0]["sig"] == "abc"
    C = R.constater(f, E, ess, {t_["id"]: t_ for t_ in f.tickets()}, f.conf, 24, 7)
    types = {c["type"]: c for c in C}
    assert types["essais_longs"]["remede"] == {"cle": "whole_max_lignes", "valeur": 249, "metrique": "duree_dev_moyenne_s", "verif": "banc"}
    assert "JavaScript" in types["test_mal_cible"]["preuves"][0]
    assert types["reponses_vides"]["remede"]["valeur"] == 6000
    assert types["refus_repete"]["fois"] == 3
    assert types["blocages"]["tickets"] == ["U05", "U06"]
    L2 = R.run(f, sans_ia=True, sans_banc=True)
    assert any("Rétrospective" in x for x in L2) and any("Rétrospective de nuit" in n for n in f.notes)
    assert os.path.exists(R.F(f, "a_remonter.md")) and os.path.exists(R.F(f, "mesures.jsonl"))


def test_learning_curve(f):
    for tid, st, extra in [
        ("U01", "fait", {"essais": 1}),
        ("U02", "a_valider", {"integre": True, "essais": 3}),
        ("U03", "fait", {"auteur_final": "Opus (superviseur)"}),
        ("U04", "abandonne", {}),
        ("U05", "a_valider", {"integre": False}),
    ]:
        f.new_ticket({"id": tid, "titre": "x", "statut": st, **extra})
    _journal(f, [{"t": "2026-12-11 10:00:00", "ticket": "U02", "etape": "controles", "ok": False}])
    out, txt = CB.run(f)
    assert [x["fini_par"] for x in out["tickets"]] == ["usine", "usine", "opus"]
    assert out["tickets"][0]["premier_essai"] and out["tickets"][1]["raisons"] == {"tests rouges": 1}
    assert out["taux_usine_global"] == 67 and "67 %" in txt[-1]
    assert (f.mem_dir / "courbe.json").exists()


def test_settings_overlay_and_reload(f, tmp_path):
    (f.home / "reglages.json").write_text(json.dumps({"whole_max_lignes": 120}), encoding="utf-8")
    f2 = Factory(f.root, f.home, {"whole_max_lignes": 300})
    assert f2.conf["whole_max_lignes"] == 120  # the retrospective's settings win over the project's
    f2.conf_loader = lambda: {"max_essais": 9}
    f2.recharger()
    assert f2.conf["max_essais"] == 9 and f2.conf["whole_max_lignes"] == 120
    # code changed and valid -> clean stop (the launcher restarts with the new code)
    p = next(iter(f2._code))
    f2._code[p] = 0
    with pytest.raises(SystemExit):
        f2.recharger()


def test_a_missed_nightly_retrospective_is_caught_up_in_the_day(f, monkeypatch):
    """14/12: the Windows task runs at 01:30, the PC was off every night from 12/12 on: no finding reached the supervision any more."""
    calls = []
    monkeypatch.setattr(R, "run", lambda f_, **k: calls.append(k))
    assert R.rattraper(f) is False  # this project has never had a retrospective: nothing to catch up
    p = R.F(f, "constats.json")
    R.ecrire_json(p, {})
    assert R.rattraper(f) is False and not calls  # the one of the night did run
    old = time.time() - 24 * 3600
    os.utime(p, (old, old))
    assert R.rattraper(f) is True
    assert calls == [{"sans_ia": True, "sans_banc": True}]  # a ticket is using the GPU


def test_a_failing_catch_up_is_noted_and_never_stops_the_watcher(f, monkeypatch):
    def boom(f_, **k):
        raise RuntimeError("cassé")

    monkeypatch.setattr(R, "run", boom)
    p = R.F(f, "constats.json")
    R.ecrire_json(p, {})
    old = time.time() - 24 * 3600
    os.utime(p, (old, old))
    assert R.rattraper(f) is True
    assert "retrospective_erreur" in open(f.journal_path, encoding="utf-8").read()


def test_retro_dernier_is_the_last_occurrence(f):
    """17/12: a handled refusal must not "come back" only because its old lines are still in the 7-day window."""
    quand = R.il_y_a(20)
    _journal(f, [{"etape": "planificateur_refus", "item": f"E00{n}", "problemes": "un refus bien long", "t": quand} for n in range(1, 4)])
    R.run(f, sans_ia=True, sans_banc=True)
    ident = R.cid("refus_repete", "planificateur_refus:un refus bien long")
    assert R.lire_json(R.F(f, "constats.json"), {})[ident]["dernier"] == quand
    open(R.F(f, "traites.txt"), "w").write(f"{ident} | {R.il_y_a(10)[:16]} | corrigé\\n")
    R.run(f, sans_ia=True, sans_banc=True)
    assert "REVIENT" not in open(R.F(f, "a_remonter.md"), encoding="utf-8").read()
