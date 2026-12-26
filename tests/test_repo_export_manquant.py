"""22/12: indice_export_manquant detects missing exports when typeof m.X fails with 'undefined'."""

from usine.repo import guards as G


def _write(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


SORTIE_ERREUR = """\
AssertionError [ERR_ASSERTION]: suggestionsTags est exportée
    at file:///{test_path}:5:8 {{
  generatedMessage: false,
  code: 'ERR_ASSERTION',
  actual: 'undefined',
  expected: 'function',
  operator: 'strictEqual'
}}"""

TEST_CONTENT = """\
import assert from 'node:assert/strict';
import {{ importerJsx, rendre }} from './outils_jsx.mjs';

const m = await import('../src/espaces/bibliotheque_logique.js');
assert.equal(typeof m.suggestionsTags, 'function', 'suggestionsTags est exportée');
"""


def test_export_manquant_fichier_absent(tmp_path):
    _write(tmp_path, "tests/ui_test.mjs", TEST_CONTENT)
    sortie = SORTIE_ERREUR.format(test_path=(tmp_path / "tests/ui_test.mjs").as_posix())
    result = G.indice_export_manquant(sortie, str(tmp_path))
    assert "EXPORT" in result
    assert "suggestionsTags" in result
    assert "n'existe pas" in result


def test_export_manquant_fonction_sans_export(tmp_path):
    _write(tmp_path, "tests/ui_test.mjs", TEST_CONTENT)
    _write(tmp_path, "src/espaces/bibliotheque_logique.js",
           "function suggestionsTags(tags, saisie) { return []; }\n")
    sortie = SORTIE_ERREUR.format(test_path=(tmp_path / "tests/ui_test.mjs").as_posix())
    result = G.indice_export_manquant(sortie, str(tmp_path))
    assert "EXPORT" in result
    assert "suggestionsTags" in result
    assert "sans « export »" in result


def test_export_present_pas_dindice(tmp_path):
    _write(tmp_path, "tests/ui_test.mjs", TEST_CONTENT)
    _write(tmp_path, "src/espaces/bibliotheque_logique.js",
           "export function suggestionsTags(tags, saisie) { return []; }\n")
    sortie = SORTIE_ERREUR.format(test_path=(tmp_path / "tests/ui_test.mjs").as_posix())
    result = G.indice_export_manquant(sortie, str(tmp_path))
    assert result == ""


def test_pas_de_typeof_dans_sortie(tmp_path):
    result = G.indice_export_manquant("some other error", str(tmp_path))
    assert result == ""
