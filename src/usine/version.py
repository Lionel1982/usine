"""Version de l'usine lisible par the owner (24/12).

Une version = une entrée du journal `src/usine/versions/*.md` (un fichier par correctif ou changement, nommé
`AAAAMMJJ-HHMM-court-titre.md`). Numéro de version d'un correctif = son horodatage `vAA.MM.JJ-HHMM`, écrit dans le
nom du fichier : stable, unique (test), jamais renumérotée quand plusieurs fusions arrivent en même temps. La version de
l'usine affichée = celle de l'entrée la plus récente. Ajouter un fichier, jamais en modifier un autre.

La version CHARGÉE est figée au démarrage du processus ; la version SUR DISQUE est relue (cache 30 s). Un
correctif fusionné n'est actif qu'après redémarrage : tant que les deux diffèrent, l'entête l'indique.

Format d'une entrée :  première ligne `# Titre court`, puis `Clé: valeur` (date, thread, fichiers), puis le détail.
"""

from __future__ import annotations

import time
from pathlib import Path

DIR = Path(__file__).resolve().parent / "versions"
_cache: tuple[float, dict] = (0.0, {})


def read_entries(directory: Path = DIR) -> list[dict]:
    """Entrées triées de la plus ancienne à la plus récente (l'ordre du nom de fichier)."""
    out = []
    for f in sorted(directory.glob("*.md")) if directory.exists() else []:
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        title = next((ln[2:].strip() for ln in lines if ln.startswith("# ")), f.stem)
        meta = {}
        for ln in lines:
            k, sep, v = ln.partition(":")
            if sep and k.strip().lower() in ("date", "thread", "fichiers") and k.strip().lower() not in meta:
                meta[k.strip().lower()] = v.strip()
        out.append({"id": f.stem, "version": stamp_label(f.stem), "title": title, **meta})
    return out


def stamp_label(stem: str) -> str:
    """`20261224-1135-titre` -> `v26.12.24-1135` (stable : ne dépend que du nom du fichier)."""
    d, _, rest = stem.partition("-")
    hm = rest[:4]
    if len(d) == 8 and d.isdigit() and hm.isdigit():
        return f"v{d[2:4]}.{d[4:6]}.{d[6:8]}-{hm}"
    return "v" + stem


def label(entries: list[dict]) -> str:
    return entries[-1]["version"] if entries else "v0"


def snapshot(directory: Path = DIR) -> dict:
    entries = read_entries(directory)
    return {"n": len(entries), "label": label(entries), "last": entries[-8:][::-1], "ids": [e["id"] for e in entries]}


LOADED = snapshot()  # figé à l'import : ce que ce processus exécute réellement


def current() -> dict:
    """Pour /api/chrome : version chargée, version sur disque, correctifs en attente de redémarrage."""
    global _cache
    now = time.time()
    if now - _cache[0] > 30.0:
        _cache = (now, snapshot())
    disk = _cache[1]
    pending = [e for e in disk["last"] if e["id"] not in set(LOADED["ids"])] if disk["n"] != LOADED["n"] else []
    return {"loaded": LOADED["label"], "disk": disk["label"], "pending": pending,
            "last": [{k: v for k, v in e.items()} | {"active": e["id"] in set(LOADED["ids"])} for e in disk["last"]]}
