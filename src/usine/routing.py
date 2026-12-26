"""Routing models by task category (ported from the old factory's routage.py, P2 11/12).

The nightly retrospective fills model_performance (category, model, attempts, successes, mean duration)
from measured attempts; the factory then prefers, for a task, the model that best succeeds in ITS
category, only if the gap is clear (margin) and measured on enough attempts. Otherwise nothing changes.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterable
from pathlib import Path

SUCCESS = ("succeeded", "a_valider", "fait")


def category(files: Iterable[str] | None) -> str:
    """ui (React screens), js (server / JS logic), py (Python), other."""
    fs = [str(f).lower() for f in files or []]
    if any(f.endswith((".jsx", ".tsx", ".css")) or "src/espaces/" in f or "src/ui/" in f for f in fs):
        return "ui"
    if any(f.endswith((".js", ".mjs", ".cjs", ".ts")) for f in fs):
        return "js"
    if any(f.endswith(".py") for f in fs):
        return "py"
    return "other"


def _cx(db: str | Path) -> sqlite3.Connection:
    """Open the database; the table is created with English columns only when it does not exist (an old French one is left as it is)."""
    cx = sqlite3.connect(str(db), timeout=30)
    cx.execute(
        "CREATE TABLE IF NOT EXISTS model_performance (category TEXT, model TEXT, attempts INTEGER, successes INTEGER, "
        "rate REAL, mean_s INTEGER, since TEXT, updated TEXT, PRIMARY KEY (category, model))"
    )
    return cx


def compute(attempts: Iterable[dict], category_of: Callable[[str], str]) -> dict[tuple[str, str], list[int]]:
    """attempts: [{ticket, model, outcome, seconds}] -> {(category, model): [n, ok, total_seconds]}.
    Attempts without a model or still running are ignored."""
    out: dict[tuple[str, str], list[int]] = {}
    for e in attempts:
        if not e.get("model") or e.get("outcome") in (None, "", "running", "en_cours"):
            continue
        a = out.setdefault((category_of(e["ticket"]), e["model"]), [0, 0, 0])
        a[0] += 1
        a[1] += e["outcome"] in SUCCESS
        a[2] += int(e.get("seconds") or 0)
    return out


def record(stats: dict[tuple[str, str], list[int]], since: str, db: str | Path) -> None:
    cx = _cx(db)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    with cx:
        cx.execute("DELETE FROM model_performance")
        for (c, m), (n, ok, s) in stats.items():
            cx.execute("INSERT INTO model_performance VALUES (?,?,?,?,?,?,?,?)", (c, m, n, ok, round(ok / n, 3), s // n, since, now))
    cx.close()


def table(db: str | Path) -> list[tuple]:
    """Rows (category, model, attempts, successes, rate, mean_s) of model_performance, whichever way the table was created.
    The old factory made it with French column names and the platform with English ones; both have the same eight columns in
    the same order, and record() writes by position, so reading by position works on either. 13/12: the Studio's table was
    French, every read raised "no such column: category", choose() swallowed it and routing never replaced a model."""
    if not Path(db).exists():
        return []
    cx = _cx(db)
    try:
        rows = cx.execute("SELECT * FROM model_performance").fetchall()
    finally:
        cx.close()
    out = [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows if len(r) >= 6]
    return sorted(out, key=lambda r: (str(r[0]), -(r[4] or 0)))


def choose(cat: str, models: list[str], default: str, db: str | Path, min_attempts: int = 8, margin: float = 0.15) -> str | None:
    """The model to prefer for this category, or None (not enough measures, or gap too small)."""
    try:
        stats = {m: (n, rate) for c, m, n, ok, rate, s in table(db) if c == cat and m in models}
    except Exception:
        return None
    if default not in stats or stats[default][0] < min_attempts:
        return None
    best = max((m for m in stats if stats[m][0] >= min_attempts), key=lambda m: stats[m][1], default=None)
    if best and best != default and stats[best][1] - stats[default][1] >= margin:
        return best
    return None
