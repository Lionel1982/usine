import json
import sys

import pytest

from usine import evolutif


def _projet(tmp_path, cmd=None, ext=None):
    m = {
        "nom": "Jeu test",
        "type": "jeu-pointclick",
        "garde": {"commande": cmd or [sys.executable, "-c", "print('ok')"]},
        "extensions": ext or {"lieu": {"recette": "ajouter un lieu", "fichiers": ["data.json"]}, "mecanisme": {"recette": "ajouter un mécanisme", "fichiers": ["core.js"]}},
    }
    (tmp_path / evolutif.MANIFEST).write_text(json.dumps(m), encoding="utf-8")
    (tmp_path / "data.json").write_text("{}", encoding="utf-8")
    return tmp_path


def test_manifest_invalide(tmp_path):
    (tmp_path / evolutif.MANIFEST).write_text(json.dumps({"nom": "x"}), encoding="utf-8")
    with pytest.raises(evolutif.ManifestError):
        evolutif.charger(tmp_path)


def test_garde_vert_et_rouge(tmp_path):
    assert evolutif.garde(_projet(tmp_path))["ok"]
    rouge = _projet(tmp_path, cmd=[sys.executable, "-c", "raise SystemExit(3)"])
    g = evolutif.garde(rouge)
    assert not g["ok"] and g["code"] == 3


def test_genre_devine(tmp_path):
    m = evolutif.charger(_projet(tmp_path))
    assert evolutif.genre_de("ajoute un nouveau lieu : le port", m["extensions"]) == "lieu"
    assert evolutif.genre_de("ajoute un mécanisme de crochetage", m["extensions"]) == "mecanisme"


def test_demande_porte_recette_regles_et_fichiers(tmp_path):
    d = evolutif.demande(_projet(tmp_path), "ajoute un lieu : le port")
    assert d["genre"] == "lieu"
    assert "ne jamais le refaire" in d["texte"] and "garde-fou" in d["texte"]
    assert "ajouter un lieu" in d["contexte"] and "data.json" in d["contexte"]


def test_genre_inconnu_refuse(tmp_path):
    with pytest.raises(evolutif.ManifestError):
        evolutif.demande(_projet(tmp_path), "fais quelque chose")


def test_verifier_signale_un_fichier_supprime(tmp_path):
    root = _projet(tmp_path)
    avant = ["data.json", "core.js"]
    r = evolutif.verifier(root, avant, "lieu")
    assert not r["ok"] and any("core.js" in s for s in r["supprimes"])


def test_enrichisseur_suit_le_meme_chemin_que_evolve(tmp_path):
    from types import SimpleNamespace as NS

    root = _projet(tmp_path)
    settings = NS(projects=[NS(id="jeu", root=str(root)), NS(id="autre", root="")])
    ajoutes = []
    artifacts = NS(put_file=lambda name, path: ajoutes.append(name) or NS(id="art_1"))
    enrichir = evolutif.enrichisseur(settings, artifacts)
    texte, att = enrichir("ajoute un lieu : le port", "jeu")
    assert "Type d'ajout : lieu" in texte and att == ["art_1"]
    assert enrichir(texte, "jeu") == (texte, [])  # already enriched
    assert enrichir("ajoute un lieu", "autre") == ("ajoute un lieu", [])  # no folder
    assert enrichir("bonjour", "jeu") == ("bonjour", [])  # kind not recognised: untouched
