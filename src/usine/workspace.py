"""Copies récupérables des productions logicielles.

Un ticket livré ne vivait jusqu'ici que sous forme d'artefacts versionnés dans la
base. Ce module en extrait une copie de travail autonome (fichiers réels, archive
ZIP, point d'entrée et mode de lancement), sans écraser les versions précédentes.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import threading
import unicodedata
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from .contracts import Artifact, Ticket

ARCHIVE_NAME = "project.zip"
DEFAULT_PREFIX = "app"
SCHEMA = 2
ENTRY_CANDIDATES = ("index.html", "main.py", "app.py", "run.py")
_LOCK = threading.Lock()


def _slug(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", folded.casefold()).strip("-")
    return slug[:60] or "projet"


def _safe_relative(raw: str) -> str:
    value = raw.replace("\\", "/")
    parsed = PurePosixPath(value)
    if not value or parsed.is_absolute() or ".." in parsed.parts or re.match(r"^[A-Za-z]:", value):
        raise ValueError(f"chemin de projet refusé : {raw!r}")
    return parsed.as_posix()


def _latest_archive(store: Any, ticket_id: str) -> Artifact | None:
    found = [a for a in store.find(Artifact, ticket_id=ticket_id) if a.name == ARCHIVE_NAME]
    return max(found, key=lambda a: a.version) if found else None


def _source_artifacts(store: Any, ticket_id: str, prefix: str) -> list[Artifact]:
    """Dernières versions utiles : le projet, son rapport de test et ses preuves visuelles.

    Les copies techniques ``discovered/``, ``delivery.zip`` et ``project.zip`` ne
    sont jamais prises pour des sources : ce sont des vues ou des exports.
    """
    latest: dict[str, Artifact] = {}
    for art in store.find(Artifact, ticket_id=ticket_id):
        if art.metadata.get("deleted"):
            continue
        name = art.name
        if not (name.startswith(prefix + "/") or name == "test-report.txt" or name.startswith("result/")):
            continue
        cur = latest.get(name)
        if cur is None or art.version > cur.version:
            latest[name] = art
    return [latest[name] for name in sorted(latest)]


def _signature(items: list[Artifact]) -> str:
    payload = "\n".join(f"{a.name}\t{a.version}\t{a.sha256}" for a in items)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _entry_point(project_paths: list[str]) -> str | None:
    for candidate in ENTRY_CANDIDATES:
        if candidate in project_paths:
            return candidate
    for path in sorted(project_paths):
        if path.lower().endswith((".html", ".py")):
            return path
    return None


def _history(store: Any, ticket: Ticket) -> list[dict[str, Any]]:
    try:
        from . import followup

        versions = followup.versions(store, ticket.id)
    except Exception:
        versions = []
    if not versions:
        versions = [{"version": 1, "ticket_id": ticket.id, "title": ticket.title, "status": str(ticket.status)}]
    return [
        {"version": v["version"], "ticket_id": v["ticket_id"], "title": v["title"], "status": v["status"]}
        for v in versions
    ]


def _info(
    store: Any,
    artifacts: Any,
    home: Path,
    ticket: Ticket,
    archive: Artifact,
    sources: list[Artifact],
    prefix: str,
) -> dict[str, Any]:
    meta = archive.metadata or {}
    workspace_rel = meta["workspace_relative"]
    workspace = home / workspace_rel
    entry = meta.get("entry_point")
    tid = ticket.id
    project_files = [f for f in meta.get("files", []) if f.get("kind") == "project"]
    base_url = f"/workspace/{quote(tid, safe='')}/"
    files = [
        {
            **f,
            "url": base_url + quote(f["path"], safe="/"),
        }
        for f in project_files
    ]
    report = next((a for a in sources if a.name == "test-report.txt"), None)
    result_files = [a for a in sources if a.name.startswith("result/")]
    archive_name = artifacts.path(archive).name
    return {
        "available": True,
        "ticket_id": tid,
        "title": ticket.title,
        "status": str(ticket.status),
        "prefix": prefix,
        "version": archive.version,
        "created_at": (archive.metadata or {}).get("created_at") or archive.created_at.isoformat(),
        "entry_point": entry,
        "entry_url": base_url + quote(entry, safe="/") if entry else None,
        "files": files,
        "preuves": [
            {"name": a.name, "artifact_id": a.id, "version": a.version, "url": f"/artifacts/{a.id}", "sha256": a.sha256}
            for a in [*([report] if report else []), *result_files]
        ],
        "tests": {
            "report": {
                "artifact_id": report.id,
                "version": report.version,
                "url": f"/artifacts/{report.id}",
                "sha256": report.sha256,
            }
            if report
            else None
        },
        "archive": {
            "artifact_id": archive.id,
            "version": archive.version,
            "filename": archive_name,
            "url": f"/artifacts/{archive.id}",
            "sha256": archive.sha256,
            "size_bytes": archive.size_bytes,
        },
        "workspace": {
            "path": str(workspace),
            "relative_path": workspace_rel,
            "project_json": "PROJECT.json",
            "readme": "LISEZ-MOI.txt",
        },
        "history": _history(store, ticket),
        "resume_action": "followup" if str(ticket.status) == "done" else "restart",
        "resume_prompt_example": f"Reprends le projet « {ticket.title} » et améliore ses graphismes sans modifier son gameplay.",
        "instructions": [
            "Téléchargez et décompressez l'archive du projet.",
            "Ouvrez index.html (ou le point d'entrée indiqué) dans un navigateur récent.",
            "Les sources sont modifiables ; les tests se lancent avec `node --test tests/logic.test.js`.",
            "Pour reprendre dans l'Usine, utilisez le champ de reprise ci-dessus : une nouvelle version est créée depuis ce projet, sans génération complète.",
        ],
    }


def ensure(
    store: Any,
    artifacts: Any,
    home: str | Path,
    ticket_id: str,
    prefix: str = DEFAULT_PREFIX,
) -> dict[str, Any]:
    """Retourne le projet récupérable, en créant sa copie de travail et son ZIP au besoin.

    Idempotent tant que les dernières versions des artefacts n'ont pas changé : une
    copie déjà créée (et éventuellement éditée par l'utilisateur) n'est pas écrasée.
    Un changement d'artefact crée une nouvelle version ``vN`` et conserve les précédentes.
    """
    ticket = store.require(Ticket, ticket_id)
    home = Path(home)
    sources = _source_artifacts(store, ticket_id, prefix)
    project_sources = [a for a in sources if a.name.startswith(prefix + "/")]
    if not project_sources:
        return {"available": False, "ticket_id": ticket_id, "reason": f"aucun fichier de projet sous {prefix}/"}
    signature = _signature(sources)
    latest = _latest_archive(store, ticket_id)
    if (
        latest is not None
        and (latest.metadata or {}).get("source_signature") == signature
        and (latest.metadata or {}).get("schema") == SCHEMA
    ):
        workspace = home / latest.metadata["workspace_relative"]
        if workspace.is_dir() and (workspace / "PROJECT.json").is_file() and all(
            (workspace / f["path"]).is_file() for f in latest.metadata.get("files", []) if f.get("kind") == "project"
        ):
            return _info(store, artifacts, home, ticket, latest, sources, prefix)
    with _LOCK:
        # Re-vérifier sous le verrou : deux onglets peuvent ouvrir le même ticket ensemble.
        latest = _latest_archive(store, ticket_id)
        sources = _source_artifacts(store, ticket_id, prefix)
        project_sources = [a for a in sources if a.name.startswith(prefix + "/")]
        signature = _signature(sources)
        if (
            latest is not None
            and (latest.metadata or {}).get("source_signature") == signature
            and (latest.metadata or {}).get("schema") == SCHEMA
        ):
            workspace = home / latest.metadata["workspace_relative"]
            if workspace.is_dir() and (workspace / "PROJECT.json").is_file() and all(
                (workspace / f["path"]).is_file() for f in latest.metadata.get("files", []) if f.get("kind") == "project"
            ):
                return _info(store, artifacts, home, ticket, latest, sources, prefix)

        version = (latest.version + 1) if latest is not None else 1
        workspace_rel = Path("workspaces") / ticket_id / f"v{version}"
        workspace = home / workspace_rel
        if workspace.exists():
            shutil.rmtree(workspace)
        workspace.mkdir(parents=True)

        project_paths = [a.name[len(prefix) + 1 :] for a in project_sources]
        entry = _entry_point([_safe_relative(p) for p in project_paths])
        files_meta: list[dict[str, Any]] = []
        for a in sources:
            if a.name.startswith(prefix + "/"):
                rel = _safe_relative(a.name[len(prefix) + 1 :])
                dest = workspace / rel
                kind = "project"
            elif a.name == "test-report.txt":
                rel = "preuves/test-report.txt"
                dest = workspace / rel
                kind = "report"
            elif a.name.startswith("result/"):
                rel = "preuves/result/" + _safe_relative(a.name[len("result/") :])
                dest = workspace / rel
                kind = "result"
            else:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(artifacts.path(a).read_bytes())
            files_meta.append(
                {
                    "path": rel,
                    "name": a.name,
                    "kind": kind,
                    "artifact_id": a.id,
                    "version": a.version,
                    "sha256": a.sha256,
                    "size_bytes": a.size_bytes,
                }
            )

        ticket_history = _history(store, ticket)
        artifact_history = [
            {
                "name": a.name,
                "version": a.version,
                "artifact_id": a.id,
                "sha256": a.sha256,
                "task_id": a.task_id,
                "created_at": a.created_at.isoformat(),
            }
            for a in sorted(store.find(Artifact, ticket_id=ticket_id), key=lambda x: (x.name, x.version))
        ]
        created_at = datetime.now(UTC).isoformat()
        project = {
            "project": {
                "ticket_id": ticket_id,
                "title": ticket.title,
                "status": str(ticket.status),
                "version": version,
                "prefix": prefix,
                "entry_point": entry,
                "created_at": created_at,
            },
            "launch": {
                "open": entry or "index.html",
                "instructions": "Ouvrez le point d'entrée dans un navigateur récent ; aucune installation n'est nécessaire pour ce jeu.",
                "tests": "node --test tests/logic.test.js" if "tests/logic.test.js" in project_paths else "",
                "browser_verification": "node verification/parcours_navigateur.cjs" if "verification/parcours_navigateur.cjs" in project_paths else "",
            },
            "resume": {
                "prompt_example": f"Reprends le projet « {ticket.title} » et améliore ses graphismes sans modifier son gameplay.",
                "how": "Dans l'Usine, ouvrez le ticket puis utilisez le champ de reprise du projet récupérable ; le projet existant est copié dans la nouvelle version.",
            },
            "history": ticket_history,
            "artifact_history": artifact_history,
            "source_signature": signature,
            "source_artifacts": files_meta,
        }
        (workspace / "PROJECT.json").write_text(json.dumps(project, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (workspace / "LISEZ-MOI.txt").write_text(
            "\n".join(
                [
                    "PROJET RÉCUPÉRABLE — copie de travail autonome",
                    "",
                    f"Ticket source : {ticket_id}",
                    f"Version de la copie : v{version}",
                    f"Point d'entrée : {entry or 'non détecté'}",
                    "",
                    "1. Ouvrez le point d'entrée ci-dessus dans un navigateur récent (double-clic sur index.html pour ce jeu).",
                    "2. Les sources, ressources et tests sont dans ce dossier ; le détail et les empreintes sont dans PROJECT.json.",
                    "3. Vérification logique : node --test tests/logic.test.js (si ce fichier existe).",
                    "4. Pour reprendre dans l'Usine, ouvrez le ticket source et utilisez le champ « Reprendre le développement ».",
                    "",
                    "Cette copie est indépendante du run initial ; les versions précédentes restent dans les dossiers v1, v2…",
                    "",
                ]
            ),
            encoding="utf-8",
        )

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for path in sorted(p for p in workspace.rglob("*") if p.is_file()):
                rel = path.relative_to(workspace).as_posix()
                z.write(path, rel)
        archive_name = f"{_slug(ticket.title)}-projet-v{version}.zip"
        archive = artifacts.put_bytes(
            ARCHIVE_NAME,
            buf.getvalue(),
            filename=archive_name,
            ticket_id=ticket_id,
            kind="file",
            mime="application/zip",
            metadata={
                "schema": SCHEMA,
                "source_signature": signature,
                "workspace_relative": workspace_rel.as_posix(),
                "created_at": created_at,
                "entry_point": entry,
                "files": files_meta,
                "source_ticket_id": ticket_id,
                "prefix": prefix,
            },
        )
        return _info(store, artifacts, home, ticket, archive, sources, prefix)


def path_for_workspace(store: Any, home: str | Path, ticket_id: str, relative: str) -> Path:
    """Fichier de la dernière copie de travail ; refuse toute sortie du dossier."""
    archive = _latest_archive(store, ticket_id)
    if archive is None:
        raise KeyError(ticket_id)
    rel = _safe_relative(relative)
    root = (Path(home) / archive.metadata["workspace_relative"]).resolve()
    candidate = (root / rel).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        raise KeyError(rel)
    return candidate
