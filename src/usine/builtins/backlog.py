"""backlog.import: preview or import approved items of the shared backlog file as platform tickets.

Thin wrapper around `usine.backlog_bridge.import_items` that adds the rule the bridge leaves to its caller:
a real import (dry_run false) needs a human Decision, unless the project setting `backlog.auto_import` is true.

inputs (or task params): app (defaults to project_id), path (defaults to project settings backlog.path),
select ("next" | "all_approved" | {"ids": [...]} | list of ids, default "next"), dry_run (default true),
max_items (default 5), excluded (list of item ids).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from ..adapters.base import AdapterError, Question, Result, RunContext
from ..contracts import Project, Ticket

APPROVE = "Import these items now"
CANCEL = "Do not import"
DEFAULT_MAX_ITEMS = 5


def _backlog_settings(project: Project | None) -> dict[str, Any]:
    s = (project.settings if project is not None else None) or {}
    sec = s.get("backlog")
    out = dict(sec) if isinstance(sec, dict) else {}
    for key in ("auto_import", "path"):
        flat = s.get(f"backlog.{key}")
        if flat is not None and key not in out:
            out[key] = flat
    return out


def auto_import_enabled(project: Project | None) -> bool:
    return _backlog_settings(project).get("auto_import") is True


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "")
    return bool(value)


def run_import(
    u: Any,
    path: str,
    app: str,
    select: Any = "next",
    dry_run: bool = True,
    max_items: int | None = DEFAULT_MAX_ITEMS,
    excluded: list[str] | None = None,
    approved: bool = False,
) -> Result:
    """Direct entry point (also used by the component). `approved=True` means a human answered the Decision."""
    from ..backlog_bridge import import_items

    project = u.store.get(Project, app)
    preview = import_items(u, path, app, select=select, dry_run=True, max_items=max_items, excluded=excluded)
    if dry_run:
        return Result(outputs={"dry_run": True, **preview}, log=f"dry run: {len(preview['would_create'])} item(s) would be imported")
    if not preview["would_create"]:
        return Result(outputs={"dry_run": False, **preview}, log="nothing to import")
    if not approved and not auto_import_enabled(project):
        lines = [f"Import {len(preview['would_create'])} backlog item(s) of {app} as platform tickets?"]
        lines += [f"- {w['item']}: {w['title']}" for w in preview["would_create"]]
        if preview["skipped"]:
            lines.append("Skipped: " + "; ".join(f"{s['item']} ({s['reason']})" for s in preview["skipped"]))
        return Result(
            outputs={"dry_run": True, "waiting_decision": True, **preview},
            question=Question(text="\n".join(lines)[:4000], options=[APPROVE, CANCEL], recommended=0),
            log="real import waiting for a decision (backlog.auto_import is not true)",
        )
    out = import_items(u, path, app, select=select, dry_run=False, max_items=max_items, excluded=excluded)
    return Result(outputs={"dry_run": False, **out}, log=f"imported {len(out['created'])} backlog item(s)")


def _answer(ctx: RunContext) -> dict[str, Any] | None:
    decisions = ctx.params.get("decisions") or []
    return decisions[-1] if decisions else None


def import_backlog(ctx: RunContext) -> Result:
    """backlog.import component (python adapter callable)."""
    from ..engine import Engine

    args = {**(ctx.params or {}), **(ctx.inputs or {})}
    store = ctx.artifacts.store
    app = args.get("app") or args.get("project_id")
    if not app and ctx.task.ticket_id:
        t = store.get(Ticket, ctx.task.ticket_id)
        app = t.project_id if t else None
    if not app:
        raise AdapterError("backlog.import needs an application (input app or a ticket project)")
    project = store.get(Project, app)
    path = args.get("path") or _backlog_settings(project).get("path")
    if not path:
        raise AdapterError(f"no backlog file for {app}: set input path or project setting backlog.path")
    answer = _answer(ctx)
    if answer and answer.get("label") == CANCEL:
        return Result(outputs={"dry_run": True, "cancelled": True, "created": [], "skipped": [], "would_create": []}, log="import refused by a human")
    max_items = args.get("max_items", DEFAULT_MAX_ITEMS)
    engine = Engine(store)
    u = SimpleNamespace(store=store, engine=engine, bus=engine.bus)
    try:
        return run_import(
            u,
            str(path),
            str(app),
            select=args.get("select", "next"),
            dry_run=_as_bool(args.get("dry_run"), True),
            max_items=int(max_items) if max_items is not None else None,
            excluded=[str(x) for x in args.get("excluded") or []],
            approved=bool(answer and answer.get("label") == APPROVE),
        )
    except ValueError as exc:
        raise AdapterError(str(exc)) from exc
