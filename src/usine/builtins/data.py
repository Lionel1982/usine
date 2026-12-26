"""Data capabilities that need no model."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from ..adapters.base import AdapterError, RunContext


def _resolve_file(ctx: RunContext, ref: Any) -> Path:
    """A file input may be an artifact id, an artifact dict, or a path on this machine."""
    from ..contracts import Artifact

    if isinstance(ref, dict) and ref.get("id"):
        ref = ref["id"]
    if isinstance(ref, str) and ref.startswith("art_"):
        art = ctx.artifacts.store.get(Artifact, ref)
        if art is None:
            raise AdapterError(f"artifact {ref} not found")
        return ctx.artifacts.path(art)
    p = Path(str(ref))
    if not p.exists():
        raise AdapterError(f"file not found: {ref}")
    return p


def _kind(values: list[str]) -> str:
    vals = [v.strip() for v in values if v and v.strip()]
    if not vals:
        return "empty"

    def all_(fn) -> bool:
        try:
            return all(fn(v) is not None for v in vals)
        except ValueError:
            return False

    if all_(lambda v: int(v.replace(" ", ""))):
        return "integer"
    if all_(lambda v: float(v.replace(" ", "").replace(",", "."))):
        return "number"
    from datetime import date

    if all_(lambda v: date.fromisoformat(v[:10])):
        return "date"
    return "text"


def profile_csv(ctx: RunContext) -> dict[str, Any]:
    """capability data.profile: columns, types, delimiter, row count, sample rows of a CSV file."""
    path = _resolve_file(ctx, ctx.inputs.get("file"))
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:20000], delimiters=",;\t|")
        delim = dialect.delimiter
    except csv.Error:
        delim = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    if len(rows) < 2:
        raise AdapterError("the file has fewer than two lines: no header + data")
    header, data = rows[0], rows[1:]
    cols = []
    for i, name in enumerate(header):
        values = [r[i] for r in data if i < len(r)]
        cols.append(
            {
                "name": name.strip(),
                "type": _kind(values[:2000]),
                "distinct": len(set(values)),
                "example": next((v for v in values if v.strip()), ""),
            }
        )
    profile = {
        "file_name": path.name,
        "encoding": enc,
        "delimiter": delim,
        "rows": len(data),
        "columns": cols,
        "sample": [dict(zip(header, r, strict=False)) for r in data[:5]],
    }
    ctx.save_json("data-profile.json", profile)
    return profile


def profile_check(manifest, settings=None) -> tuple[bool, str]:
    return True, "stdlib"


__all__ = ["profile_csv", "profile_check", "json"]
