"""Language guard: the modules added or changed by the platform work are English only
(docs/spec-application-contract.md test 17, docs/spec-workflow-roles-and-lineage.md).

Every word of identifiers, comments and string literals of NEW_MODULES is checked against a fixed list of
French words. The only exception is backlog_map.py, the single place where the legacy key names of the shared
backlog and of the old factory's journals are spelled (LEGACY_ALLOWED). Do not add other exceptions: rename.
"""

import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "usine"

NEW_MODULES = [
    "connection.py",
    "backlog_map.py",
    "backlog_bridge.py",
    "builtins/decompose.py",
    "lineage.py",
    "templates.py",
    "evidence/*.py",
    "model_switch.py",
    "bench_runner.py",
    "flows.py",
    "preempt.py", "tracking.py", "skills.py",
]

# unambiguous French words (none of them is an English word)
FRENCH_WORDS = frozenset(
    """
    le la les des du une est pour avec sans dans sur pas mais donc et qui que quoi ou aussi
    fichier fichiers dossier dossiers tache taches projet projets demande demandes besoin besoins etat statut
    erreur erreurs echec echecs valeur valeurs nom noms titre titres enfant enfants modele modeles essai essais
    delai heures jours banc courbe lancer verifier verifie resultat resultats sortie entree regle regles
    carte cartes niveau niveaux jeu livrer livraison prioritaire priorite fait faire termine ouvert ferme bloque
    attente annule echoue reussi chemin racine depuis vers avant apres toujours jamais aucun aucune chaque tout
    tous ligne lignes texte mot mots cle cles alors sinon ici ceci cela voir selon exemple retourne renvoie liste
    nouveau nouvelle ancien ancienne premiere dernier derniere suivant travail etape etapes
    origine cree exclus valide cours haute moyenne basse appels relecteur relecture developpeur consignes
    """.split()
)

# backlog_map.py only: legacy key names of the shared backlog file and of the old factory's journals
LEGACY_ALLOWED = {
    "backlog_map.py": frozenset(
        "statut priorite titre apres origine cree exclus valide en cours fait haute moyenne basse modele ia appels banc resultats modeles essais essai entree sortie lignes relecteur".split()
    )
}

_ACCENTS = str.maketrans("àâäéèêëîïôöùûüçÀÂÄÉÈÊËÎÏÔÖÙÛÜÇ", "aaaeeeeiioouuucAAAEEEEIIOOUUUC")


def module_files() -> list[Path]:
    out: list[Path] = []
    for pattern in NEW_MODULES:
        out.extend(sorted(SRC.glob(pattern)) if "*" in pattern else [SRC / pattern])
    return out


def words(line: str) -> list[str]:
    """Words of a line: identifiers split on snake_case and camelCase, accents folded, lower case."""
    out = []
    for token in re.findall(r"[^\W\d_]+", line.translate(_ACCENTS)):
        out.extend(p.lower() for p in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", token))
    return out


def french_words(path: Path) -> list[tuple[int, str]]:
    allowed = LEGACY_ALLOWED.get(path.name if path.parent == SRC else "", frozenset())
    hits = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        for w in words(line):
            if w in FRENCH_WORDS and w not in allowed:
                hits.append((n, w))
    return hits


def test_every_listed_module_exists():
    missing = [p for p in NEW_MODULES if "*" not in p and not (SRC / p).is_file()]
    assert not missing, missing
    assert any(p.parent.name == "evidence" for p in module_files())


@pytest.mark.parametrize("path", module_files(), ids=lambda p: str(p.relative_to(SRC)).replace("\\", "/"))
def test_no_french_in_new_modules(path):
    assert french_words(path) == []


def test_guard_detects_french():
    assert "fichier" in words("nom_fichier = 'le texte'")
    assert {"nom", "fichier", "le", "texte"} <= set(words("nomFichier = 'le texte'"))
    assert "echec" in words("# échec du lancement")
