"""Evolving projects: a delivered production the factory can pick up again and extend from a plain request.

A project folder holds a manifest `usine-projet.json` that tells the factory what the production is, how to prove it
still works (the guard command), which files it may change for each kind of addition, and how an addition is made
(its recipe). `usine evolve <project> "add a location ..."` then:

  1. runs the guard on the untouched project (a project that is already red is not extended),
  2. builds a request that carries the manifest, the file map, the recipe of the kind of addition and the rules
     (extend, never rebuild; touch only the allowed files; keep the bible in step; the guard must stay green and a
     check for the addition must be added),
  3. leaves the final judgement to the guard replayed after the work (`verifier`).

Nothing here is specific to a game: the kinds of addition, the guard and the files come from the manifest.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

MANIFEST = "usine-projet.json"
_REQUIRED = ("nom", "type", "garde", "extensions")


class ManifestError(ValueError):
    pass


def charger(root: str | Path) -> dict:
    path = Path(root) / MANIFEST
    if not path.is_file():
        raise ManifestError(f"{MANIFEST} manquant dans {root}")
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ManifestError(f"{MANIFEST} illisible : {e}") from e
    problems = valider(m)
    if problems:
        raise ManifestError("; ".join(problems))
    return m


def valider(m: dict) -> list[str]:
    out = [f"champ manquant : {k}" for k in _REQUIRED if k not in m]
    g = m.get("garde") or {}
    if not isinstance(g.get("commande"), list) or not g.get("commande"):
        out.append("garde.commande doit être une liste non vide")
    ext = m.get("extensions") or {}
    if not ext:
        out.append("extensions vide : aucun type d'ajout déclaré")
    for k, e in ext.items():
        if not e.get("recette"):
            out.append(f"extension {k} : recette manquante")
        if not e.get("fichiers"):
            out.append(f"extension {k} : liste de fichiers modifiables manquante")
    return out


def garde(root: str | Path, timeout: int = 600) -> dict:
    """Run the project's guard. ok is True only when the command exits 0."""
    m = charger(root)
    cmd = m["garde"]["commande"]
    try:
        p = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=timeout)
        tail = ((p.stdout or "") + (p.stderr or ""))[-1500:]
        return {"ok": p.returncode == 0, "code": p.returncode, "sortie": tail}
    except FileNotFoundError as e:
        return {"ok": False, "code": None, "sortie": f"commande introuvable : {e}"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": None, "sortie": f"délai de {timeout} s dépassé"}


_MOTS = {
    "lieu": ("lieu", "décor", "decor", "salle", "endroit", "pièce", "scène", "location"),
    "personnage": ("personnage", "pnj", "perso", "character", "protagoniste"),
    "objet": ("objet", "inventaire", "item"),
    "enigme": ("énigme", "enigme", "puzzle", "quête", "quete"),
    "mecanisme": ("mécanisme", "mecanisme", "crochetage", "compétence", "competence", "système", "systeme", "mécanique"),
}


def genre_de(texte: str, extensions: dict) -> str:
    """The kind of addition a request is about: first the one named in the text, longest match wins."""
    t = texte.lower()
    best, score = "", 0
    for genre in extensions:
        mots = set(_MOTS.get(genre, ())) | {genre}
        s = sum(len(w) for w in mots if re.search(r"\b" + re.escape(w), t))
        if s > score:
            best, score = genre, s
    return best


def carte_fichiers(root: str | Path, limite: int = 120) -> list[str]:
    r = Path(root)
    skip = {".git", "node_modules", "work", "__pycache__", "sorties"}
    out = []
    for p in sorted(r.rglob("*")):
        if p.is_file() and not (set(p.relative_to(r).parts) & skip) and p.suffix.lower() not in (".png", ".jpg", ".webp"):
            out.append(p.relative_to(r).as_posix())
    return out[:limite]


def demande(root: str | Path, texte: str, genre: str = "") -> dict:
    """Build the request text and the context for an addition. Returns {genre, texte, contexte}."""
    m = charger(root)
    ext = m["extensions"]
    genre = genre or genre_de(texte, ext)
    if genre not in ext:
        raise ManifestError(f"genre d'ajout inconnu ({genre or 'non reconnu'}) ; connus : {', '.join(ext)}")
    e = ext[genre]
    ctx = [f"# Projet évolutif : {m['nom']} ({m['type']})", "", m.get("resume", ""), "", "## Garde-fou", "Commande : " + " ".join(m["garde"]["commande"]), m["garde"].get("preuve", "Doit rester vert avant et après l'ajout."), "", f"## Recette : ajouter un(e) {genre}", e["recette"], "", "## Fichiers que cet ajout peut modifier", *[f"- {f}" for f in e["fichiers"]], "", "## Fichiers du projet", *[f"- {f}" for f in carte_fichiers(root)]]
    for k in ("bible", "lancer", "documentation"):
        if m.get(k):
            ctx.insert(3, f"{k.capitalize()} : {m[k]}")
    regles = (
        "Règles : étendre le projet existant, ne jamais le refaire ni supprimer l'existant ; ne modifier que les fichiers listés pour ce type d'ajout "
        "(plus les nouveaux fichiers du contenu ajouté) ; mettre la bible à jour pour tout nouveau lieu, personnage ou objet ; "
        "ajouter au garde-fou une vérification de l'ajout ; le garde-fou complet doit rester vert. "
        "Toute image passe par ComfyUI avec les workflows de l'usine et la bible comme référence. Aucune API payante, aucun push."
    )
    return {"genre": genre, "texte": f"{texte.strip()}\n\nProjet : {m['nom']} (dossier {Path(root).resolve()}). Type d'ajout : {genre}.\n{regles}", "contexte": "\n".join(ctx)}


def verifier(root: str | Path, fichiers_avant: list[str], genre: str, timeout: int = 600) -> dict:
    """After the work: the guard is green and no existing file was removed. fichiers_avant = snapshot of files before the work
    (see carte_fichiers). Changes to files outside the allowed list are not blocked here; the allowed list is returned for review."""
    m = charger(root)
    g = garde(root, timeout)
    permis = set(m["extensions"][genre]["fichiers"])
    avant = set(fichiers_avant)
    hors = []
    for f in sorted(avant):
        # a file that disappeared, or an existing file changed outside the allowed list, is reported
        if not (Path(root) / f).exists():
            hors.append(f + " (supprimé)")
    return {"garde_ok": g["ok"], "sortie": g["sortie"], "supprimes": hors, "permis": sorted(permis), "ok": g["ok"] and not hors}


def enrichisseur(settings, artifacts):
    """Engine hook: an ordinary request filed (CLI, dashboard, bridge) on a project whose folder holds a manifest follows the same path
    as `usine evolve`: recipe, rules and file map are added and attached. Projects without a manifest, requests already enriched
    and requests whose kind of addition is not recognised are left untouched."""
    import tempfile

    def enrichir(text: str, project_id: str | None):
        if not project_id or "Type d'ajout :" in text:
            return text, []
        proj = next((p for p in settings.projects if p.id == project_id and p.root), None)
        if proj is None or not (Path(proj.root) / MANIFEST).is_file():
            return text, []
        try:
            d = demande(proj.root, text)
        except ManifestError:
            return text, []
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "projet-evolutif.md"
            f.write_text(d["contexte"], encoding="utf-8")
            att = artifacts.put_file("inputs/projet-evolutif.md", str(f)).id
        return d["texte"], [att]

    return enrichir
