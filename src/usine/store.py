"""SQLite persistence.

One table per contract, each row = the JSON document + a few indexed columns used for queries.
Events live in an append-only table with a monotonic id, so any reader (web, Discord) can resume
from the last id it has seen. Only the standard library is used.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from .contracts import (
    Artifact,
    ComponentStats,
    Decision,
    Event,
    Project,
    Request,
    Run,
    Task,
    Ticket,
    now,
)

M = TypeVar("M", bound=BaseModel)

# table name -> (model, indexed columns taken from the document)
TABLES: dict[str, tuple[type[BaseModel], tuple[str, ...]]] = {
    "requests": (Request, ("status", "project_id")),
    "tickets": (Ticket, ("status", "request_id", "project_id", "origin", "parent_id")),
    "tasks": (Task, ("status", "ticket_id")),
    "runs": (Run, ("status", "task_id", "ticket_id", "component_id")),
    "artifacts": (Artifact, ("ticket_id", "task_id", "name")),
    "decisions": (Decision, ("status", "ticket_id", "task_id")),
    "projects": (Project, ()),
}
_TABLE_OF = {model: name for name, (model, _) in TABLES.items()}

SCHEMA_VERSION = 2  # 2: tickets.parent_id (ticket hierarchy)


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._cx = sqlite3.connect(self.path, check_same_thread=False, timeout=30, isolation_level=None)
        self._cx.row_factory = sqlite3.Row
        self._cx.execute("PRAGMA journal_mode=WAL")
        self._cx.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    # ------------------------------------------------------------------ schema

    def _migrate(self) -> None:
        with self._lock:
            c = self._cx
            c.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            for name, (_, cols) in TABLES.items():
                extra = "".join(f", {col} TEXT" for col in cols)
                c.execute(f"CREATE TABLE IF NOT EXISTS {name} (id TEXT PRIMARY KEY{extra}, doc TEXT NOT NULL, updated_at TEXT NOT NULL)")
                # databases created before a column became indexed: add it and fill it from the documents
                present = {r["name"] for r in c.execute(f"PRAGMA table_info({name})").fetchall()}
                for col in cols:
                    if col not in present:
                        c.execute(f"ALTER TABLE {name} ADD COLUMN {col} TEXT")
                        c.execute(f"UPDATE {name} SET {col} = json_extract(doc, '$.{col}')")
                for col in cols:
                    c.execute(f"CREATE INDEX IF NOT EXISTS ix_{name}_{col} ON {name}({col})")
            c.execute(
                "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, type TEXT NOT NULL,"
                " ticket_id TEXT, task_id TEXT, doc TEXT NOT NULL)"
            )
            c.execute("CREATE INDEX IF NOT EXISTS ix_events_ticket ON events(ticket_id, id)")
            c.execute(
                "CREATE TABLE IF NOT EXISTS component_stats (component_id TEXT, capability TEXT, doc TEXT NOT NULL,"
                " PRIMARY KEY (component_id, capability))"
            )
            c.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            # record the upgrade of an older database (never downgrade a newer one)
            row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            try:
                current = int(row["value"]) if row and row["value"] not in (None, "") else 0
            except ValueError:
                current = 0
            if current < SCHEMA_VERSION:
                c.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))

    def close(self) -> None:
        with self._lock:
            self._cx.close()

    def transaction(self):
        """Context manager grouping several writes atomically (re-entrant within one thread)."""
        return _Tx(self)

    # ------------------------------------------------------------------ documents

    def put(self, obj: BaseModel) -> None:
        name = _TABLE_OF[type(obj)]
        cols = TABLES[name][1]
        if hasattr(obj, "updated_at"):
            object.__setattr__(obj, "updated_at", now())
        doc = obj.model_dump_json()
        values = [obj.id] + [_col(getattr(obj, col)) for col in cols] + [doc, now().isoformat()]
        names = ", ".join(("id", *cols, "doc", "updated_at"))
        marks = ", ".join("?" * len(values))
        with self._lock:
            self._cx.execute(f"INSERT OR REPLACE INTO {name} ({names}) VALUES ({marks})", values)

    def get(self, model: type[M], id_: str) -> M | None:
        name = _TABLE_OF[model]
        with self._lock:
            row = self._cx.execute(f"SELECT doc FROM {name} WHERE id=?", (id_,)).fetchone()
        return model.model_validate_json(row["doc"]) if row else None

    def require(self, model: type[M], id_: str) -> M:
        obj = self.get(model, id_)
        if obj is None:
            raise KeyError(f"{model.__name__} {id_} not found")
        return obj

    def find(self, model: type[M], order: str = "id", limit: int | None = None, since: str | None = None, **where: Any) -> list[M]:
        """Equality filters on indexed columns; a list/tuple/set value means IN (...).
        `since` (ISO date, UTC): only the documents written at or after it (updated_at column)."""
        name = _TABLE_OF[model]
        allowed = set(TABLES[name][1]) | {"id"}
        clauses, args = [], []
        if since:
            clauses.append("updated_at>=?")
            args.append(since)
        for col, val in where.items():
            if col not in allowed:
                raise ValueError(f"{col} is not an indexed column of {name}")
            if isinstance(val, (list, tuple, set, frozenset)):
                vals = [_col(v) for v in val]
                if not vals:
                    return []
                clauses.append(f"{col} IN ({', '.join('?' * len(vals))})")
                args.extend(vals)
            elif val is None:
                clauses.append(f"{col} IS NULL")
            else:
                clauses.append(f"{col}=?")
                args.append(_col(val))
        sql = f"SELECT doc FROM {name}" + (f" WHERE {' AND '.join(clauses)}" if clauses else "")
        sql += f" ORDER BY {order}" + (f" LIMIT {int(limit)}" if limit else "")
        with self._lock:
            rows = self._cx.execute(sql, args).fetchall()
        return [model.model_validate_json(r["doc"]) for r in rows]

    def delete(self, model: type[M], id_: str) -> None:
        with self._lock:
            self._cx.execute(f"DELETE FROM {_TABLE_OF[model]} WHERE id=?", (id_,))

    def delete_events(self, ticket_id: str) -> None:
        with self._lock:
            self._cx.execute("DELETE FROM events WHERE ticket_id=?", (ticket_id,))

    def put_many(self, objs: Iterable[BaseModel]) -> None:
        with self.transaction():
            for o in objs:
                self.put(o)

    # ------------------------------------------------------------------ events

    def append_event(self, ev: Event) -> Event:
        with self._lock:
            import hashlib

            prev = self._cx.execute("SELECT doc FROM events ORDER BY id DESC LIMIT 1").fetchone()
            prev_hash = (json.loads(prev["doc"]).get("hash", "") if prev else "") or ""
            ev = ev.model_copy(update={"prev_hash": prev_hash})
            ev = ev.model_copy(update={"hash": hashlib.sha256(ev.model_dump_json(exclude={"id", "hash"}).encode("utf-8")).hexdigest()})
            cur = self._cx.execute(
                "INSERT INTO events (ts, type, ticket_id, task_id, doc) VALUES (?,?,?,?,?)",
                (ev.ts.isoformat(), ev.type, ev.ticket_id, ev.task_id, ev.model_dump_json(exclude={"id"})),
            )
            return ev.model_copy(update={"id": cur.lastrowid})

    def events(self, after: int = 0, ticket_id: str | None = None, limit: int = 500, type: str | None = None) -> list[Event]:
        """`type`: only the events of this type (filtered in SQL, so a reader of one kind does not parse them all)."""
        sql, args = "SELECT id, doc FROM events WHERE id>?", [after]
        if ticket_id:
            sql += " AND ticket_id=?"
            args.append(ticket_id)
        if type:
            sql += " AND type=?"
            args.append(type)
        sql += " ORDER BY id LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._cx.execute(sql, args).fetchall()
        return [Event.model_validate({**json.loads(r["doc"]), "id": r["id"]}) for r in rows]

    def last_event_id(self) -> int:
        with self._lock:
            row = self._cx.execute("SELECT COALESCE(MAX(id), 0) AS m FROM events").fetchone()
        return int(row["m"])

    # ------------------------------------------------------------------ small key/value settings

    def meta_get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._cx.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row and row["value"] not in (None, "") and key != "schema_version" else default

    def meta_set(self, key: str, value: Any) -> None:
        with self._lock:
            self._cx.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(value)))

    # ------------------------------------------------------------------ component stats

    def get_stats(self, component_id: str, capability: str) -> ComponentStats:
        with self._lock:
            row = self._cx.execute(
                "SELECT doc FROM component_stats WHERE component_id=? AND capability=?", (component_id, capability)
            ).fetchone()
        if row:
            return ComponentStats.model_validate_json(row["doc"])
        return ComponentStats(component_id=component_id, capability=capability)

    def put_stats(self, s: ComponentStats) -> None:
        with self._lock:
            self._cx.execute("INSERT OR REPLACE INTO component_stats VALUES (?,?,?)", (s.component_id, s.capability, s.model_dump_json()))

    def all_stats(self) -> list[ComponentStats]:
        with self._lock:
            rows = self._cx.execute("SELECT doc FROM component_stats ORDER BY component_id, capability").fetchall()
        return [ComponentStats.model_validate_json(r["doc"]) for r in rows]


class _Tx:
    def __init__(self, store: Store):
        self.store = store
        self.outer = False

    def __enter__(self):
        self.store._lock.acquire()
        self.outer = not self.store._cx.in_transaction
        if self.outer:
            self.store._cx.execute("BEGIN IMMEDIATE")
        return self.store

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.outer:
                self.store._cx.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.store._lock.release()
        return False


def _col(v: Any) -> str | None:
    if v is None:
        return None
    return str(v.value if hasattr(v, "value") else v)
