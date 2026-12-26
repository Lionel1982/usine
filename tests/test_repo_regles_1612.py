"""Rules added by the supervision of 16/12. The cases are the real ones of the night (U263, U264, U266, U269, U270)."""

from usine.quality import checks as C


def diff(path: str, line: str) -> str:
    return f"--- a/{path}\n+++ b/{path}\n@@ -0,0 +1 @@\n+{line}\n"


def test_fake_results_of_the_night_are_refused():
    for path, line in (
        ("projets/3d/vues_grises.py", "        # Créer un fichier vide pour simuler l'image"),
        ("projets/3d/vues_grises.py", "    Crée des fichiers PNG fictifs et un fichier vues.json."),
        ("src/espaces/OngletHistorique.jsx", "const mockParties = ["),
        ("src/espaces/OngletHistorique.jsx", "    // Pas de filtrage réel pour le test"),
        ("projets/comfy/cache_workflow.py", '        return "975048752607e8d77f0032282111111111111111111111111111111111111111"'),
    ):
        assert C.simulated_result(diff(path, line)), line


def test_ordinary_code_is_kept():
    for line in ("    return hashlib.sha256(data).hexdigest()", "    # Simulation physique du tissu", "const mockup = charger();"):
        assert C.simulated_result(diff("src/x.js", line)) == [], line


def test_assert_true_checks_nothing():
    assert C.hollow_py_test("import m\nassert True\nprint('OK')\n")
    assert C.hollow_py_test("import m\nassert m.f(1) == 2\n") == ""


def test_invented_hash_in_a_test():
    t = 'import cache_workflow as C\nassert C.sha_workflow({"a": 1}) == "975048752607e8d77f0032282111111111111111111111111111111111111111"\n'
    assert "INVENTÉE" in C.py_test_data_problem(t, ["cache_workflow.py"])
    assert C.py_test_data_problem('assert f("") == "' + "0" * 64 + '"\n', ["x.py"]) == ""


def test_an_old_ticket_copy_takes_the_new_gitignore(tmp_path):
    import subprocess

    from usine.repo import workspace as W

    def sh(cmd, cwd, **kw):
        r = subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    class F:
        conf = {"branche_prefixe": "usine/"}

    F.sh = staticmethod(sh)
    d = str(tmp_path)
    ign = tmp_path / ".gitignore"
    sh("git init -q -b main && git config user.email a@b && git config user.name t", d)
    ign.write_text("projets/*\n")
    sh("git add . && git commit -qm a && git branch usine/U1 && git checkout -qb usine/integration", d)
    ign.write_text("projets/*\n!projets/diagnostic/\n")
    sh("git commit -qam b && git checkout -q usine/U1", d)
    assert W.maj_gitignore(F, d)
    assert "!projets/diagnostic/" in ign.read_text()
    assert not W.maj_gitignore(F, d)


def test_a_copy_made_on_an_old_branch_takes_the_new_gitignore(tmp_path, monkeypatch):
    """U245, U246: the copy folder did not exist but the branch (created for the test) did: the old .gitignore stayed."""
    import subprocess

    from usine.repo import workspace as W

    def sh(cmd, cwd, **kw):
        r = subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    root = tmp_path / "depot"
    root.mkdir()
    d = str(root)
    sh("git init -q -b main && git config user.email a@b && git config user.name t", d)
    (root / ".gitignore").write_text("projets/*\n")
    sh("git add . && git commit -qm a && git branch usine/U1 && git checkout -qb usine/integration", d)
    (root / ".gitignore").write_text("projets/*\n!projets/diagnostic/\n")
    sh("git commit -qam b", d)

    class F:
        conf = {"branche_prefixe": "usine/", "branche_principale": "main"}

    F.sh, F.root, F.work_dir = staticmethod(sh), d, tmp_path / "copies"
    monkeypatch.setattr(W, "integration", lambda f: "")
    monkeypatch.setattr(W, "link_node_modules", lambda f, d: None)
    copie_, br = W.copie(F, {"id": "U1"})
    assert br == "usine/U1"
    assert "!projets/diagnostic/" in (tmp_path / "copies" / "U1" / ".gitignore").read_text()


def test_a_placeholder_text_is_refused_in_a_test():
    """U260: the test looked for the words « message d'erreur »."""
    assert C.placeholder_literal_test("if (!html.includes('message d\\'erreur')) ko.push('x');")
    assert C.placeholder_literal_test('if (!editeur.includes("message d\'erreur")) ko.push("x");')
    assert not C.placeholder_literal_test("if (!html.includes('Aucun modèle 3D pour ce personnage')) ko.push('message d\\'erreur manquant');")
