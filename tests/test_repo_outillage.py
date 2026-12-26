"""Material built by code for the agents: the existing functions and the test skeleton (16/12)."""

from usine.repo import outillage as OU


def _write(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_inventory_lists_the_ticket_files_then_their_imports_and_neighbours(tmp_path):
    _write(tmp_path, "src/a.mjs", "import { b } from '../lib/b.mjs';\nexport function lire(x, y) {}\nconst plier = (v) => v;\n")
    _write(tmp_path, "lib/b.mjs", "export const b = 1;\nexport async function charger(nom) {}\n")
    _write(tmp_path, "src/c.py", "class Carte:\n    pass\n\ndef tirer(paquet, n=1):\n    pass\n")
    out = OU.inventaire(str(tmp_path), ["src/a.mjs"]).splitlines()
    assert out[0] == "- src/a.mjs : lire(x, y), plier(v)"
    assert "charger(nom)" in out[1] and "b" in out[1]
    assert out[2] == "- src/c.py : class Carte, tirer(paquet, n)"
    assert OU.inventaire(str(tmp_path), ["src/absent.mjs"], limite=10) == ""


def test_skeleton_follows_the_language_and_the_project_helpers(tmp_path):
    assert "unittest" in OU.modele_test(str(tmp_path), "tests/test_x.py")
    assert "node:assert" in OU.modele_test(str(tmp_path), "tests/x.mjs")
    _write(tmp_path, "tests/_outils_test.mjs", "export async function test(nom, f) {}\nexport function fin(nom) {}\n")
    out = OU.modele_test(str(tmp_path), "tests/x.mjs")
    assert "from './_outils_test.mjs'" in out and "- ./_outils_test.mjs : test(nom, f), fin(nom)" in out
    _write(tmp_path, "tests/_modele.mjs", "// modele du projet\n")
    assert OU.modele_test(str(tmp_path), "tests/x.mjs").startswith("// modele du projet")
    assert OU.modele_test(str(tmp_path), "tests/x.rb") == ""


def test_the_developer_prompt_lists_what_exists(tmp_path):
    from types import SimpleNamespace

    from usine.repo import roles as R

    _write(tmp_path, "src/a.py", "def deja(x):\n    pass\n")
    f = SimpleNamespace(conf={})
    assert "deja(x)" in R.deja_la(f, {"fichiers": ["src/a.py"]}, str(tmp_path))
    f.conf["inventaire"] = False
    assert R.deja_la(f, {"fichiers": ["src/a.py"]}, str(tmp_path)) == ""
