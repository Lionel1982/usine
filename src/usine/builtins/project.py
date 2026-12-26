"""Bring an existing project into a ticket, and put the result back.

project.import : copy chosen files of a configured project into the ticket's artifacts
                 ("<prefix>/<relative path>"), so every later change is versioned and reviewable.
project.apply  : write the latest versions back into the project folder, after zipping the files it
                 replaces. Declared with a red permission: it only runs after a human says yes.
Project folders come from usine.toml ([[projects]] root = ...), never from code.
"""

from __future__ import annotations

import fnmatch
import io
import time
import zipfile
from pathlib import Path, PurePosixPath

from ..adapters.base import AdapterError, Result, RunContext
from ..contracts import Project, Ticket
from .software import _check_path, load_project


def _project(ctx: RunContext) -> Project:
    pid = ctx.params.get("project_id") or ctx.inputs.get("project_id")
    if not pid:
        t = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
        pid = t.project_id if t else None
    if not pid:
        raise AdapterError("no project attached to this ticket")
    p = ctx.artifacts.store.get(Project, pid)
    if p is not None and not p.root:
        # A project created on screen (e.g. banc-05-video-montage) has no folder yet: give it a default one under the
        # factory home instead of failing every attempt with the same configuration error (3 identical failures, 23/12).
        default = ctx.artifacts.root.parent / "workspaces" / "projects" / pid
        default.mkdir(parents=True, exist_ok=True)
        p = p.model_copy(update={"root": str(default)})
        ctx.artifacts.store.put(p)
    if p is None:
        raise AdapterError(f"project {pid} is not configured with a root folder in usine.toml")
    root = Path(p.root)
    if not root.is_dir():
        raise AdapterError(f"project folder not found: {root}")
    return p


def import_files(ctx: RunContext) -> Result:
    p = _project(ctx)
    root = Path(p.root)
    prefix = ctx.params.get("prefix", p.id)
    patterns = ctx.params.get("files") or p.settings.get("code_files") or []
    if not patterns and not any(root.iterdir()):
        return Result(outputs={"project": prefix, "root": str(root), "files": []})
    if not patterns:
        raise AdapterError("no files to import: set params.files or project settings.code_files")
    picked = []
    for f in sorted(root.rglob("*")):
        rel = f.relative_to(root).as_posix()
        if f.is_file() and "node_modules" not in f.parts and any(fnmatch.fnmatch(rel, pat) for pat in patterns):
            if f.stat().st_size > 400_000:
                continue
            ctx.save_text(f"{prefix}/{rel}", f.read_text(encoding="utf-8", errors="replace"), filename=f.name)
            picked.append(rel)
    if not picked and not any(root.iterdir()):
        return Result(outputs={"project": prefix, "root": str(root), "files": []})  # new empty project: nothing to import yet
    if not picked:
        raise AdapterError(f"no file matched {patterns} in {root}")
    return Result(outputs={"project": prefix, "root": str(root), "files": picked})


def apply_files(ctx: RunContext) -> Result:
    p = _project(ctx)
    root = Path(p.root)
    prefix = ctx.params.get("prefix", p.id)
    files = load_project(ctx, prefix)
    only = ctx.params.get("only")
    if only:
        files = {k: v for k, v in files.items() if any(fnmatch.fnmatch(k, pat) for pat in only)}
    changed = {k: v for k, v in files.items() if not (root / k).exists() or (root / k).read_text(encoding="utf-8", errors="replace") != v}
    if not changed:
        return Result(outputs={"changed": [], "note": "project already up to date"})
    backup = io.BytesIO()
    with zipfile.ZipFile(backup, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in changed:
            src = root / _check_path(rel)
            if src.exists():
                z.write(src, rel)
    ctx.save_bytes(
        "backup-before-apply.zip",
        backup.getvalue(),
        filename=f"{p.id}-backup-{time.strftime('%Y%m%d-%H%M%S')}.zip",
        kind="file",
        mime="application/zip",
    )
    for rel, content in changed.items():
        dest = root / _check_path(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8", newline="\n" if PurePosixPath(rel).suffix in (".js", ".mjs", ".py", ".md") else None)
    return Result(outputs={"changed": sorted(changed), "root": str(root)})
