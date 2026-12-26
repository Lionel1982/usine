"""Git view and the actions that unblock a validation."""

import json
import subprocess

import pytest

from usine import code_board as CB
from usine import git_board as GB


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@t")
    git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("1\n2\n3\n")
    (root / "c.txt").write_text("c\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "base")
    git(root, "checkout", "-qb", "usine/integration")
    (root / "a.txt").write_text("1\n2\n3\n4\n")
    git(root, "commit", "-qam", "U1 ajoute 4")
    git(root, "checkout", "-q", "main")
    home = tmp_path / "home"
    (home / "tickets").mkdir(parents=True)
    (home / "tickets" / "U1.json").write_text(json.dumps({"id": "U1", "titre": "x", "statut": "a_valider", "integre": True}))
    return str(root), home


def test_overview_flags_files_that_block_the_validation(repo):
    root, _ = repo
    (open(f"{root}/a.txt", "w")).write("0\n1\n2\n3\n")
    (open(f"{root}/nouveau fichier é.txt", "w")).write("n\n")
    g = GB.overview(root, {})
    by = {f["chemin"]: f for f in g["travail"]}
    assert by["a.txt"]["touche_validation"] and by["a.txt"]["etat"] == "modifié"
    assert by["nouveau fichier é.txt"]["etat"] == "nouveau" and not by["nouveau fichier é.txt"]["touche_validation"]
    assert [c["message"] for c in g["apporte_validation"]] == ["U1 ajoute 4"]
    integ = next(b for b in g["branches_cles"] if b["nom"] == "usine/integration")
    assert integ["en_avance"] == 1 and integ["en_retard"] == 0
    assert "+0" in GB.diff(root, "a.txt")["diff"]
    assert "(nouveau fichier)" in GB.diff(root, "nouveau fichier é.txt")["diff"]
    with pytest.raises(ValueError):
        GB.diff(root, "../x")


def test_commit_then_validate_merges_when_main_moved(repo):
    root, home = repo
    (open(f"{root}/a.txt", "w")).write("0\n1\n2\n3\n")  # the owner's change at the top, the factory's at the bottom
    (open(f"{root}/c.txt", "w")).write("autre travail\n")
    with pytest.raises(CB.Refus) as e:
        CB.validate(home, "U1", root, {})
    assert e.value.cause == "non_commite" and e.value.fichiers == ["a.txt"]
    rec = CB.detail(home, "U1")["validation_tableau"]
    assert rec["fichiers"] == ["a.txt"] and rec["cause"] == "non_commite"
    GB.commit(root, ["a.txt"], "Travail de the owner")
    assert "c.txt" in git(root, "status", "--porcelain")  # only the chosen file was committed
    r = CB.validate(home, "U1", root, {})
    assert r["valides"] == ["U1"]
    assert open(f"{root}/a.txt").read() == "0\n1\n2\n3\n4\n"


def test_conflict_is_aborted_cleanly(repo):
    root, home = repo
    (open(f"{root}/a.txt", "w")).write("1\n2\n3\nautre\n")
    GB.commit(root, ["a.txt"], "conflit")
    with pytest.raises(CB.Refus) as e:
        CB.validate(home, "U1", root, {})
    assert e.value.cause == "conflit" and e.value.fichiers == ["a.txt"]
    assert git(root, "status", "--porcelain") == "" and open(f"{root}/a.txt").read() == "1\n2\n3\nautre\n"


def test_stash_then_validate_and_reapply(repo):
    root, home = repo
    (open(f"{root}/a.txt", "w")).write("0\n1\n2\n3\n")
    GB.stash(root, ["a.txt"], "avant validation")
    assert CB.validate(home, "U1", root, {})["valides"] == ["U1"]
    (st,) = GB.overview(root, {})["stashes"]
    assert "avant validation" in st["message"]
    GB.unstash(root, st["ref"])
    assert open(f"{root}/a.txt").read() == "0\n1\n2\n3\n4\n"
    with pytest.raises(ValueError):
        GB.unstash(root, "HEAD; rm")


def test_preview_shows_conflicts_and_keep_mine_validates(repo):
    root, home = repo
    (open(f"{root}/a.txt", "w")).write("1\n2\n3\nautre\n")
    assert GB.commit(root, ["a.txt"], "conflit")["commit"]
    assert GB.commit(root, ["a.txt"], "encore")["deja"]  # a second click is not an error
    pv = GB.merge_preview(root, {})
    assert pv["ok"] is False and pv["conflits"][0]["fichier"] == "a.txt" and "<<<<<<<" in pv["conflits"][0]["extraits"][0]
    assert git(root, "status", "--porcelain") == ""  # the preview touched nothing
    r = CB.validate(home, "U1", root, {}, garder="mienne")
    assert r["valides"] == ["U1"] and open(f"{root}/a.txt").read() == "1\n2\n3\nautre\n"
    assert GB.merge_preview(root, {})["ok"] is True


def test_keep_factory_version(repo):
    root, home = repo
    (open(f"{root}/a.txt", "w")).write("1\n2\n3\nautre\n")
    GB.commit(root, ["a.txt"], "conflit")
    CB.validate(home, "U1", root, {}, garder="usine")
    assert open(f"{root}/a.txt").read() == "1\n2\n3\n4\n"


def test_commit_of_many_files_does_not_overflow_the_command_line(repo):
    root, _ = repo
    names = [f"dossier/fichier_numero_{i:04d}_avec_un_nom_assez_long_pour_depasser_la_limite.txt" for i in range(700)]
    import os

    os.makedirs(f"{root}/dossier")
    for n in names:
        open(f"{root}/{n}", "w").write("x\n")
    r = GB.commit(root, names, "")  # empty message: a default one, never an error
    assert r["commit"] and git(root, "status", "--porcelain") == ""
    assert len(git(root, "show", "--name-only", "--format=", "HEAD").split()) == 700
    assert "Travail de the owner" in git(root, "log", "-1", "--format=%s")
