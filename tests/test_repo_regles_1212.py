"""12/12 : règles tirées des blocages du jour (U192/U193, U222, U219, U191/U198, plans E073 à E076 de Règnes), cas réels rejoués."""

import json

from quality_helpers import sh
from test_repo_loop import TEST_OK, dev, good, make, repo, ticket, with_test  # noqa: F401  (repo: fixture)

from usine.quality import checks as FB
from usine.repo import loop as LP
from usine.repo import roles as R
from usine.repo import writer as W


def test_ticket_attendant_un_ticket_decoupe(repo, tmp_path):  # noqa: F811
    L = [
        {"id": "U171", "statut": "decoupe", "redecoupe": ["U184", "U185"]},
        {"id": "U184", "statut": "fait"},
        {"id": "U185", "statut": "a_faire"},
        {"id": "U173", "statut": "decoupe", "redecoupe": ["U174", "U176"]},
        {"id": "U174", "statut": "a_valider", "integre": True},
        {"id": "U176", "statut": "abandonne"},
        {"id": "U9", "statut": "decoupe", "redecoupe": ["U176"]},
    ]
    assert not FB.dependency_delivered("U171", L)  # a sub-ticket is missing
    L[2]["statut"] = "fait"
    assert FB.dependency_delivered("U171", L)
    assert FB.dependency_delivered("U173", L)  # the abandoned one is set aside
    assert not FB.dependency_delivered("U9", L)  # nothing delivered at all
    assert not FB.dependency_delivered("absent", L)
    f = make(repo, tmp_path)
    t = ticket(f, "U192", apres=["U171"])
    assert f.pret(t, L)


DIFF_U222 = '''diff --git a/projets/3d/vues_haut_bas.py b/projets/3d/vues_haut_bas.py
--- /dev/null
+++ b/projets/3d/vues_haut_bas.py
@@ -0,0 +1,19 @@
+import os
+def generer_vues_haut_bas(perso):
+    """
+    Crée deux images de test dans le répertoire
+    projets/persos/<perso>/3d/vues_haut_bas/ afin de satisfaire les tests
+    """
'''


def test_resultat_simule_avoue(repo):  # noqa: F811
    r = FB.simulated_result(DIFF_U222)
    assert [x.split(" — ")[0] for x in r] == ["projets/3d/vues_haut_bas.py:4", "projets/3d/vues_haut_bas.py:5"]
    assert FB.simulated_result(DIFF_U222, lambda p: True) == []  # a test may have fake images
    assert FB.simulated_result(DIFF_U222.replace("+    ", "-    ")) == []  # removed lines do not count
    assert FB.simulated_result("+++ b/a.js\n@@ -1 +1,2 @@\n+const total = somme(valeurs); // valeurs du test de Student\n") == []


def test_remarque_resultat_simule_reste_bloquante(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    d = str(tmp_path)
    assert FB.remark_is_verifiable("a.py:2 — RÉSULTAT SIMULÉ : images grises — correction : utiliser `vues.py`", d) is True
    assert FB.remark_is_verifiable("a.py:99 — RÉSULTAT SIMULÉ", d) is False  # invented line
    assert FB.remark_is_verifiable("a.py:2 — utiliser `vues.py`", d) is False


def test_relecteur_refuse_le_faux_resultat_sans_modele(repo, tmp_path, monkeypatch):  # noqa: F811
    f = make(repo, tmp_path)
    t = ticket(f)
    with_test(f)
    d, _ = LP.copie(f, t)
    open(d + "/projets/calc/calc.py", "w", encoding="utf-8").write("# valeurs fictives afin de satisfaire les tests\ndef add(a, b):\n    return 5\n")
    f.ollama = lambda *a, **k: (_ for _ in ()).throw(AssertionError("no model needed"))
    ok, txt = R.relecteur(f, t, d)
    assert not ok and "RÉSULTAT SIMULÉ" in txt and "calc.py:1" in txt


TEST_U219 = """
import tempfile
from pathlib import Path

def test_lire_votes():
    with tempfile.TemporaryDirectory() as tmpdir:
        essai_dir = Path(tmpdir) / 'essai1'
        essai_dir.mkdir()
        vote_file = essai_dir / 'v001.json'
        vote_file.write_text('{"forme": 8}')
        import sys
        sys.path.insert(0, str(Path(__file__).parent))
        from juge_local import lire_votes
        assert 'v001' in lire_votes(%s)

test_lire_votes()
"""


def test_dossier_temporaire_jamais_donne_au_code():
    F = ["projets/3d/juge_local.py"]
    assert "JAMAIS" in FB.py_test_data_problem(TEST_U219 % "'essai1'", F)
    assert FB.py_test_data_problem(TEST_U219 % "'essai1', racine=tmpdir", F) == ""
    assert FB.py_test_data_problem(TEST_U219 % "essai_dir", F) == ""  # a path made from the folder
    assert FB.py_test_data_problem((TEST_U219 % "'essai1'").replace("        assert", "        import os; os.chdir(tmpdir)\n        assert"), F) == ""
    par_module = "import tempfile, juge_local as J\nd = tempfile.mkdtemp()\nJ.RACINE = d\nassert J.lire_votes('x') == {}\n"
    assert FB.py_test_data_problem(par_module, F) == ""
    sous_processus = "import tempfile, subprocess\nd = tempfile.mkdtemp()\nsubprocess.run(['python', 'projets/3d/juge_local.py', d])\n"
    assert FB.py_test_data_problem(sous_processus, F) == ""


def test_vraies_donnees_de_perso_refusees():
    u222 = "from vues_haut_bas import generer\ngenerer('alex')\nimport os\nassert os.path.exists('projets/persos/alex/3d/vues_haut_bas/gris_000.png')\n"
    assert "VRAIES données" in FB.py_test_data_problem(u222, ["projets/3d/vues_haut_bas.py"])
    modele = "import fl2v, json\nassert json.load(open('projets/persos/_modele/jeu_specs.json'))\n"
    assert FB.py_test_data_problem(modele, ["projets/anim/fl2v.py"]) == ""  # the shared model, versioned


def test_chemin_du_test_corrige_dans_le_plan(repo, tmp_path):  # noqa: F811
    f = make(repo, tmp_path, test_motif=r"regnes-deck/tests/[\w-]+\.mjs", test_exemple="regnes-deck/tests/<nom>.mjs")
    plan = "## Incrément 1 : a\nTest : `tests/regnes_saisons.mjs` — x\n## Incrément 2 : b\nTest : `regnes-deck/tests/b.mjs` — y\n"
    p2 = W.corriger_chemins_tests(f, plan)
    assert "Test : `regnes-deck/tests/regnes_saisons.mjs` — x" in p2 and "Test : `regnes-deck/tests/b.mjs` — y" in p2
    assert W.corriger_chemins_tests(f, "Test : `tests/a.py`") == "Test : `tests/a.py`"  # wrong language: the refusal explains
    studio = make(repo, tmp_path)  # two possible folders: left to the model
    assert W.corriger_chemins_tests(studio, "Test : `x/a.mjs`") == "Test : `x/a.mjs`"
    pb = W.verifier_plan(f, "# Plan\n## Incrément 1 : a\nFichiers : `projets/x.py` (nouveau)\nTest : `tests/a.py` — x\n", repo)
    assert any("attendu : regnes-deck/tests/<nom>.mjs" in x for x in pb)


def test_code_casse_sans_changement_repart_du_propre(repo, tmp_path, monkeypatch):  # noqa: F811
    """U191/U198: broken file, then attempts that change nothing: the file goes back to its version, the next attempt passes."""
    f = make(repo, tmp_path)
    t = ticket(f)
    with_test(f)
    vus = []

    def casse(d):
        open(d + "/projets/calc/calc.py", "w", encoding="utf-8").write("def add(a, b):\nreturn a + b\n")

    def rien(d):
        pass

    def bon_si_propre(d):
        import os

        vus.append(os.path.exists(d + "/projets/calc/calc.py"))
        open(d + "/projets/calc/calc.py", "w", encoding="utf-8").write("def add(a, b):\n    return a + b\n")

    monkeypatch.setattr(R, "developpeur", dev([casse, rien, bon_si_propre]))
    LP.traiter(f, t, f.tickets())
    t = json.load(open(f.tk_dir / "U01.json", encoding="utf-8"))
    assert vus == [False]  # the wreckage (new file) was removed before the third attempt
    assert t["statut"] == "a_valider" and t["reparti_du_propre"] is True


def test_fichiers_laisses_par_un_test_ne_sont_pas_reproches(repo, tmp_path, monkeypatch):  # noqa: F811
    """U183: the acceptance test itself leaves tmp-x/ in the copy; the green ticket is delivered, without that folder."""
    f = make(repo, tmp_path)
    t = ticket(f)
    with_test(f, content="import os\nos.makedirs('tmp-x', exist_ok=True)\nopen('tmp-x/a.txt', 'w').write('a')\n" + TEST_OK)
    monkeypatch.setattr(R, "developpeur", dev([good]))
    LP.traiter(f, t, f.tickets())
    t = json.load(open(f.tk_dir / "U01.json", encoding="utf-8"))
    assert t["statut"] == "a_valider" and t["essais"] == 1
    assert sh("git show usine/integration:tmp-x/a.txt", repo)[0] != 0


def test_module_node_dans_un_fichier_du_navigateur():
    src = "// import fs from 'node:fs'\nimport fs from 'node:fs';\nimport { a } from './path.js';\nexport const t = (f) => fs.statSync(f).size;\n"
    assert FB.node_imports(src) == [(2, "node:fs")]
    assert FB.node_imports("const p = await import('path');\n") == [(1, "path")]
    assert FB.node_imports("import React from 'react';\nconst path = 'fs';\n") == []


def test_fichiers_lus_par_morceaux(tmp_path):
    """sample_lab_apparence: red since 11/12, no repair ticket because no file was recognised; every ticket left from an old green."""
    for x in ("src/ui/theme.css", "src/espaces/Console.jsx"):
        (tmp_path / x).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / x).write_text("", encoding="utf-8")
    t = "const css = lire('src', 'ui', 'theme.css'), cs = lire('src', 'espaces', 'Console.jsx'), z = lire('src', 'absent.jsx');"
    assert FB.files_of_test("tests/a.mjs", t, str(tmp_path)) == ["src/ui/theme.css", "src/espaces/Console.jsx"]


def test_contenu_exact_du_plan_recopie_dans_la_spec():
    inc = "3 : vercel\n- `vercel.json`, contenu EXACT :\n```json\n{\n \"a\": 1\n}\n```\n- `build.mjs` : copier\n```js\nx()\n```\n"
    s = W.avec_contenu_exact("Copier vercel.json.", inc)
    assert s.startswith("Copier vercel.json.") and '"a": 1' in s and "x()" not in s
    assert W.avec_contenu_exact(s, inc) == s  # already there
    assert W.avec_contenu_exact("spec", "noms exacts, sans bloc") == "spec" and W.avec_contenu_exact("spec", "") == "spec"
