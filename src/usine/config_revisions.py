"""ORCH-010: durable, inspectable revisions of usine.toml (models, connectors, budgets)."""

from __future__ import annotations

import difflib
import hashlib
import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _folder(config_path: Path) -> Path:
    return config_path.parent / "config_revisions"


def _paths(config_path: Path) -> list[Path]:
    folder = _folder(config_path)
    return sorted(folder.glob("r*.json")) if folder.is_dir() else []


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _meta(path: Path) -> dict[str, Any]:
    row = _load(path)
    return {k: v for k, v in row.items() if k != "text"}


def history(config_path: str | Path) -> list[dict[str, Any]]:
    return [_meta(p) for p in _paths(Path(config_path))]


def record(config_path: str | Path, *, reason: str = "", by: str = "factory") -> dict[str, Any] | None:
    config_path = Path(config_path)
    if not config_path.is_file():
        return None
    text = config_path.read_text(encoding="utf-8")
    paths = _paths(config_path)
    if paths:
        last = _load(paths[-1])
        if last.get("sha256") == hashlib.sha256(text.encode("utf-8")).hexdigest():
            return None
    folder = _folder(config_path)
    folder.mkdir(parents=True, exist_ok=True)
    n = (int(paths[-1].stem[1:]) if paths else 0) + 1
    row = {
        "id": f"cfg_{n:04d}", "at": datetime.now(UTC).isoformat(), "by": by, "reason": reason,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "text": text,
    }
    path = folder / f"r{n:04d}.json"
    path.write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")
    return {k: v for k, v in row.items() if k != "text"}


def _entry(config_path: Path, revision: str) -> dict[str, Any]:
    for p in _paths(config_path):
        row = _load(p)
        if row.get("id") == revision:
            return row
    raise KeyError(revision)


def compare(config_path: str | Path, revision: str) -> dict[str, Any]:
    config_path = Path(config_path)
    row = _entry(config_path, revision)
    current = config_path.read_text(encoding="utf-8")
    diff = "\n".join(difflib.unified_diff(row.get("text", "").splitlines(), current.splitlines(),
                                           fromfile=revision, tofile="current", lineterm=""))
    return {"revision": revision, "current_changed": row.get("text", "") != current, "diff": diff}


def restore(config_path: str | Path, revision: str, *, by: str = "owner") -> dict[str, Any]:
    config_path = Path(config_path)
    row = _entry(config_path, revision)
    tomllib.loads(row.get("text", ""))  # refuse a corrupt archived configuration before touching the live file
    record(config_path, reason=f"avant restauration de {revision}", by=by)
    config_path.write_text(row.get("text", ""), encoding="utf-8")
    restored = record(config_path, reason=f"restauration de {revision}", by=by)
    return {"restored": revision, "revision": restored}
