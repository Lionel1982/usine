"""Code tickets on the dashboard: list, detail, validate (fast-forward merge), abandon, analysis, relaunch."""

import json
import subprocess
import sys

import pytest

from usine import code_board as CB


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def factory(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@t")
    git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("a\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "base")
    git(root, "checkout", "-qb", "usine/integration")
    (root / "b.txt").write_text("b\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "U1 Ajoute b (usine locale, essai 1)")
    git(root, "checkout", "-q", "main")
    home = tmp_path / "home"
    (home / "tickets").mkdir(parents=True)
    (home / "memoire" / "U1").mkdir(parents=True)
    work = tmp_path / "work"
    (work / "_integration").mkdir(parents=True)

    def tk(**t):
        (home / "tickets" / f"{t['id']}.json").write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")

    py = sys.executable.replace("\\", "/")
    tk(
        id="U1",
        titre="Ajoute b",
        statut="a_valider",
        integre=True,
        essais=1,
        spec="écrire b",
        origine="E1",
        increment=2,
        fichiers=["b.txt"],
        controles=[f'"{py}" -c "print(1)"'],
        capture={"page": "nouveau/creer", "textes": ["Retoucher"]},
    )
    tk(id="U2", titre="Bloqué", statut="bloque", essais=5, dernier_retour="raté")
    tk(id="U3", titre="Abandonné", statut="abandonne")
    tk(id="U4", titre="Réparation", statut="fait", essais=0, origine="reparation")
    tk(id="U5", titre="Main", statut="fait", essais=0, validation={"par": "Claude", "t": "08/12", "note": "travail à la main"})
    tk(id="U6", titre="Gros", statut="decoupe", redecoupe=["U7"])
    tk(id="U7", titre="Petit", statut="a_faire", parent="U6")
    (home / "memoire" / "U1" / "tentatives.jsonl").write_text('{"t": "10:00", "essai": 1, "echec": null}\n', encoding="utf-8")
    (home / "memoire" / "U1" / "capture-essai-1.png").write_bytes(b"\x89PNG")
    (home / "plans").mkdir()
    (home / "plans" / "E1.md").write_text(
        "# E1\nintro\n\n## Incrément 1 : un\nx\n\n## Incrément 2 : deux\nFichiers : b.txt\n", encoding="utf-8"
    )
    (home / "journal.jsonl").write_text(
        json.dumps({"ticket": "U1", "essai": 1, "etape": "controles", "ok": True, "t": "2026-12-11 10:00:00"})
        + "\n"
        + json.dumps({"ticket": "U6", "statut": "decoupe", "sous_tickets": ["U7"], "t": "2026-12-11 09:00:00"})
        + "\n",
        encoding="utf-8",
    )
    return root, home, {"travail": str(work)}


def test_list_explains_who_finished(factory):
    _, home, _ = factory
    by = {t["id"]: t for t in CB.tickets(home)}
    assert "redevenu vert" in by["U4"]["fait_par"]
    assert "validé par Claude" in by["U5"]["fait_par"] and "travail à la main" in by["U5"]["fait_par"]
    assert "en attente de ta validation" in by["U1"]["fait_par"]
    assert "U7" in by["U6"]["fait_par"]
    assert by["U4"]["origine_test"] is True
    assert by["U1"]["origine_test"] is False


def test_detail_has_plan_commits_captures_and_how_to_check(factory):
    root, home, conf = factory
    d = CB.detail(home, "U1", str(root), conf)
    assert "Incrément 2" in d["plan"] and "Incrément 1" not in d["plan"]
    assert d["commits"] and d["commits"][0]["message"].startswith("U1 ") and not d["commits"][0]["dans_main"]
    assert d["captures"] == ["capture-essai-1.png"]
    assert any("nouveau/creer" in x and "Retoucher" in x for x in d["comment_verifier"])
    assert [x["id"] for x in d["lot_a_valider"]] == ["U1"]
    assert d["journal"][0]["etape"] == "controles"
    d7 = CB.detail(home, "U7")
    assert d7["parent"]["id"] == "U6"
    d6 = CB.detail(home, "U6")
    assert [x["id"] for x in d6["sous_tickets"]] == ["U7"] and d6["journal"]


def test_run_controls_in_the_integration_copy(factory):
    root, home, conf = factory
    r = CB.run_controls(home, "U1", str(root), conf)
    assert r["ok"] and r["resultats"][0]["code"] == 0
    assert CB.detail(home, "U1")["controles_relances"]["ok"]


def test_validate_fast_forwards_main_and_marks_done(factory):
    root, home, conf = factory
    r = CB.validate(home, "U1", str(root), conf)
    assert r["valides"] == ["U1"]
    assert (root / "b.txt").exists()
    t = json.loads((home / "tickets" / "U1.json").read_text(encoding="utf-8"))
    assert t["statut"] == "fait" and "tableau de bord" in t["validation"]["par"]
    assert CB.detail(home, "U1")["validation_tableau"]["ok"] is True
    with pytest.raises(ValueError):
        CB.validate(home, "U1", str(root), conf)


def test_validate_refuses_to_overwrite_uncommitted_work(factory):
    root, home, conf = factory
    (root / "b.txt").write_text("travail de the owner\n")  # untracked file the merge would overwrite
    with pytest.raises(ValueError, match="non commitées|rien n'a changé"):
        CB.validate(home, "U1", str(root), conf)
    assert (root / "b.txt").read_text() == "travail de the owner\n"
    assert json.loads((home / "tickets" / "U1.json").read_text(encoding="utf-8"))["statut"] == "a_valider"
    v = CB.detail(home, "U1")["validation_tableau"]
    assert v["ok"] is False and v["fichiers"] == ["b.txt"] and v["cause"] == "non_commite"


def test_abandon_analysis_relaunch(factory):
    _, home, _ = factory
    CB.confirm_abandon(home, "U3")
    assert not (home / "tickets" / "U3.json").exists() and (home / "tickets" / "_archives" / "U3.json").exists()
    assert "U3" not in {t["id"] for t in CB.tickets(home)}
    with pytest.raises(ValueError):
        CB.confirm_abandon(home, "U2")
    CB.request_analysis(home, "U2", note="regarde le test")
    line = json.loads((home / "a_analyser.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert line["ticket"] == "U2" and line["note"] == "regarde le test"
    (home / "memoire" / "U2").mkdir()
    (home / "memoire" / "U2" / "tentatives.jsonl").write_text("{}\n")
    (home / "etat.json").write_text(json.dumps({"ticket": "U2"}))
    with pytest.raises(ValueError, match="travaille"):
        CB.relaunch(home, "U2")
    (home / "etat.json").write_text(json.dumps({"ticket": None}))
    t = json.loads((home / "tickets" / "U2.json").read_text(encoding="utf-8"))
    t["jetons"] = 1_300_000
    (home / "tickets" / "U2.json").write_text(json.dumps(t), encoding="utf-8")
    CB.relaunch(home, "U2")
    t = json.loads((home / "tickets" / "U2.json").read_text(encoding="utf-8"))
    assert t["statut"] == "a_faire" and t["essais"] == 0 and "dernier_retour" not in t
    assert t["jetons"] == 0 and t["jetons_avant_relance"] == 1_300_000  # else a budget-blocked ticket blocks again at once
    assert not (home / "memoire" / "U2" / "tentatives.jsonl").exists()


def test_bad_ids_are_refused(factory):
    _, home, _ = factory
    with pytest.raises(ValueError):
        CB.detail(home, "../x")
    with pytest.raises(ValueError):
        CB.capture(home, "U1", "../../etat.json")
