"""Mapping layer between the shared backlog file and the platform.

The backlog file (one JSON document {"items": [...]}, shared by several applications) uses legacy key names. This module
is the ONLY place where those names appear: everything else reads `BacklogItem` and calls the helpers below.

Reading follows the convention of the old tools: JSON decoded with `utf-8-sig` (a BOM is accepted), unknown keys
(for example the `_emb` embedding) are kept untouched in `raw` so a rewrite preserves them.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import readcache

# legacy key names, in one place
K_STATUS = "statut"
K_PRIORITY = "priorite"
K_TITLE = "titre"
K_SUMMARY = "resume"
K_AFTER = "apres"
K_ORIGIN = "origine"
K_CREATED = "cree"
K_DETAIL = "detail"
K_EXCLUDED = "exclus"  # key of the legacy repository settings listing excluded item ids
# legacy names of the old factory's journals, read by usine.evidence (kept here so no other module spells them)
K_BENCH_MODEL = "modele"  # model key of a bench journal row
K_BENCH_ATTEMPT = "essai"  # attempt number of a bench row
K_BENCH_SECONDS = "duree_s"  # duration of a bench row
K_BENCH_TOKENS_IN = "jetons_entree"  # prompt tokens of a bench row
K_BENCH_TOKENS_OUT = "jetons_sortie"  # generated tokens of a bench row
K_BENCH_ADDED = "lignes_ajoutees"  # lines added by the model in a bench row
K_BENCH_REMOVED = "lignes_supprimees"  # lines removed by the model in a bench row
K_BENCH_OUT_OF_SCOPE = "hors_perimetre"  # files touched outside the ticket's scope in a bench row
K_BENCH_GPU_TEMP = "gpu_temp_pic_c"  # GPU peak temperature of a bench row
K_BENCH_VRAM = "vram_pic_mo"  # VRAM peak (MB) of a bench row
K_BENCH_SPEED = "jetons_s"  # tokens per second of a bench row
LEGACY_CALL_JOURNAL = "ia_appels.jsonl"  # file name of the old call journal
K_CALL_MODEL = "modele"  # model key of a call journal row
K_CALL_LOAD = "chargement_s"  # seconds Ollama took to load the model for that call
LEGACY_SEQUENCE_KEY = "sequence_dev"  # key of the loop's developer sequence: [[model, attempts], ...]; read BEFORE dev_modeles
LEGACY_ROLE_KEYS = {  # one key per role the loop reads (15/12: reviewer, screen tester and test judge added, they were used but not shown)
    "planner": "planificateur_modele",
    "writer": "redacteur_modele",
    "architect": "architecte_modele",
    "reviewer": "relecteur_modele",
    "ui_tester": "designer_modele",
    "judge": "juge_test_modele",
}
LEGACY_LOOP_DEFAULTS = {  # what the loop calls when a project sets nothing (repo/factory.py DEFAULT_CONF)
    "planner": "qwen3-coder:30b",
    "writer": "qwen3-coder:30b",
    "architect": "qwen3-coder:30b",
    "reviewer": "qwen2.5-coder:14b",
    "ui_tester": "qwen3-vl:8b-instruct",
    "judge": "qwen3-coder:30b",
}
LEGACY_DEV_MODELS_KEY = "dev_modeles"  # key of the legacy repository settings listing the developer's models
LEGACY_BENCH_COMMAND = ("repo", "banc")  # sub-command of the old factory that runs the bench
LEGACY_BENCH_MODEL_OPTION = "--modeles"  # bench option: model to measure
LEGACY_BENCH_TRIALS_OPTION = "--essais"  # bench option: number of trials per ticket
LEGACY_BENCH_DIR = ("memoire", "_banc")  # folder of a project's bench results under the platform's repos/<project>/ (same names as the old factory)
LEGACY_BENCH_RESULT_NAME = "resultats.jsonl"  # name of the bench's result file
LEGACY_BENCH_LOG_PREFIX = "[banc] "  # prefix of the lines the bench prints for each finished trial
LEGACY_BENCH_RESULTS = "agents/usine/memoire/_banc/resultats.jsonl"  # the old bench's result file, relative to the repository it ran in

# keys written by the bridge (English, new)
K_CIRCUIT = "circuit"
K_PLATFORM_TICKET = "platform_ticket"
K_PLATFORM_STATUS = "platform_status"
K_PLATFORM_SYNCED_AT = "platform_synced_at"
K_PLATFORM_FLAGGED = "platform_flagged"

STATUS_READ = {
    "propose": "proposed",
    "valide": "approved",
    "en_cours": "in_progress",
    "fait": "done",
    "refuse": "rejected",
}
STATUS_WRITE = {v: k for k, v in STATUS_READ.items()}
PRIORITY_READ = {"haute": "high", "moyenne": "medium", "basse": "low"}

LEGACY = "legacy"
PLATFORM = "platform"


def _mapped(table: dict[str, str], value: Any) -> str:
    if value is None or value == "":
        return ""
    return table.get(str(value), f"other:{value}")


@dataclass(frozen=True)
class BacklogItem:
    id: str
    app: str
    status: str  # approved, in_progress, done, proposed, rejected, other:<legacy value>
    priority: str  # high, medium, low, other:<legacy value>, "" when absent
    title: str
    summary: str
    after: list[str]
    origin: str
    kind: str
    circuit: str  # "legacy" (default when absent) or "platform"
    platform_ticket: str | None
    detail: str = ""
    platform_status: str = ""
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)


def to_item(row: dict[str, Any]) -> BacklogItem:
    after = row.get(K_AFTER) or []
    if isinstance(after, str):
        after = [after]
    detail = row.get(K_DETAIL) or ""
    if not isinstance(detail, str):
        detail = json.dumps(detail, ensure_ascii=False)
    return BacklogItem(
        id=str(row.get("id", "")),
        app=str(row.get("app", "") or ""),
        status=_mapped(STATUS_READ, row.get(K_STATUS)),
        priority=_mapped(PRIORITY_READ, row.get(K_PRIORITY)),
        title=str(row.get(K_TITLE, "") or ""),
        summary=str(row.get(K_SUMMARY, "") or ""),
        after=[str(x) for x in after],
        origin=str(row.get(K_ORIGIN, "") or ""),
        kind=str(row.get("type", "") or ""),
        circuit=str(row.get(K_CIRCUIT) or LEGACY),
        platform_ticket=row.get(K_PLATFORM_TICKET) or None,
        detail=detail,
        platform_status=str(row.get(K_PLATFORM_STATUS, "") or ""),
        raw=row,
    )


def load_document(path: str | Path) -> dict[str, Any]:
    """The whole backlog document. Missing file -> empty backlog; unreadable file -> error (never silently empty,
    otherwise the next write would erase the backlog)."""
    if not os.path.exists(path):
        return {"items": []}
    with open(path, encoding="utf-8-sig") as fh:
        doc = json.load(fh)
    if isinstance(doc, list):  # very old layout: a bare list
        doc = {"items": doc}
    doc.setdefault("items", [])
    return doc


def load_document_shared(path: str | Path) -> dict[str, Any]:
    """Same content as `load_document`, kept in memory while the file does not change: READ ONLY
    (the dashboard rereads it on every request; to write, use `load_document`)."""
    if not os.path.exists(path):
        return {"items": []}
    doc = readcache.load_json(path)
    if isinstance(doc, list):
        return {"items": doc}
    return doc if "items" in doc else {**doc, "items": []}


def read_backlog(path: str | Path) -> list[BacklogItem]:
    return [to_item(r) for r in load_document(path)["items"] if isinstance(r, dict)]


def rows_by_id(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(r.get("id")): r for r in doc["items"] if isinstance(r, dict)}


def new_item(item_id: str, app: str, title: str, detail: str, kind: str, priority: str) -> dict[str, Any]:
    """A row for an item an application sends: approved at once, so the factory picks it up in the background."""
    wanted = {v: k for k, v in PRIORITY_READ.items()}
    return {
        "id": item_id,
        "app": app,
        "type": kind,
        K_TITLE: title,
        K_SUMMARY: detail[:600] or title,
        K_DETAIL: detail,
        K_STATUS: STATUS_WRITE["approved"],
        K_PRIORITY: wanted.get(priority or ("high" if kind == "bug" else "medium"), wanted["medium"]),
        "source": "application",
        K_CREATED: datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


def call_load(row: dict[str, Any]) -> tuple[str, float]:
    """(model, load seconds) of a call journal row."""
    return str(row.get(K_CALL_MODEL) or ""), float(row.get(K_CALL_LOAD) or 0)


def is_open(row: dict[str, Any], app: str) -> bool:
    """Approved or in progress, for this application."""
    return isinstance(row, dict) and row.get("app") == app and _mapped(STATUS_READ, row.get(K_STATUS)) in ("approved", "in_progress")


# ------------------------------------------------------------------ writes on a raw row (in memory)


def mark_platform(row: dict[str, Any], ticket_id: str) -> None:
    row[K_CIRCUIT] = PLATFORM
    row[K_PLATFORM_TICKET] = ticket_id


def set_platform_status(row: dict[str, Any], status: str, at: str) -> None:
    row[K_PLATFORM_STATUS] = status
    row[K_PLATFORM_SYNCED_AT] = at


def mark_delivered(row: dict[str, Any]) -> None:
    """Legacy status "done", so every existing tool treats the item as delivered."""
    row[K_STATUS] = STATUS_WRITE["done"]


def excluded_ids(settings: dict[str, Any] | None) -> list[str]:
    """Excluded item ids from project or legacy repository settings (`excluded` or the legacy key)."""
    s = settings or {}
    out = list(s.get("excluded") or []) + list(s.get(K_EXCLUDED) or [])
    backlog = s.get("backlog")
    if isinstance(backlog, dict):
        out += list(backlog.get("excluded") or [])
    return [str(x) for x in out]
