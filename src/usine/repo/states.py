"""Persistent states and resume points (P0, the owner's spec of 11/12). Port of the old etats.py.

transitions : every phase or status change of a ticket (timestamped, with details)
essais      : every developer attempt (start, end, result, commit of the copy at the start = resume point)
At start-up, resume() finds the attempts started and never finished (PC rebooted, factory crashed or stopped): they are
marked "interrompu" and not counted in the ticket budget; the uncommitted work of the copy is kept (resync keeps it),
the factory restarts from there instead of starting over. Any SQLite error is swallowed (the JSON journal stays).

Old names: dernier_etat -> last_state, debut_essai -> attempt_start, fin_essai -> attempt_end, reprendre -> resume,
historique -> history. Table and column names are unchanged so an old usine.db can be read.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS transitions (id INTEGER PRIMARY KEY AUTOINCREMENT, t TEXT NOT NULL, ticket TEXT, essai INTEGER, etat TEXT NOT NULL, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_tr_ticket ON transitions(ticket, id);
CREATE TABLE IF NOT EXISTS essais (ticket TEXT NOT NULL, essai INTEGER NOT NULL, debut TEXT NOT NULL, fin TEXT, resultat TEXT,
                                   commit_depart TEXT, modele TEXT, PRIMARY KEY (ticket, essai, debut));
"""


def _cx(db: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db) or ".", exist_ok=True)
    c = sqlite3.connect(db, timeout=10)
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    return c


def _t() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def transition(ticket, attempt, state, db: str, **detail) -> bool:
    try:
        with _cx(db) as c:
            c.execute(
                "INSERT INTO transitions (t, ticket, essai, etat, detail) VALUES (?,?,?,?,?)",
                (
                    _t(),
                    ticket,
                    int(attempt) if str(attempt).isdigit() else None,
                    str(state),
                    json.dumps(detail, ensure_ascii=False) if detail else None,
                ),
            )
        return True
    except Exception:
        return False


def last_state(ticket, prefix: str = "", db: str = "") -> str | None:
    try:
        with _cx(db) as c:
            r = c.execute(
                "SELECT etat FROM transitions WHERE ticket=? AND etat LIKE ? ORDER BY id DESC LIMIT 1", (ticket, prefix + "%")
            ).fetchone()
        return r[0] if r else None
    except Exception:
        return None


def attempt_start(ticket, attempt, start_commit: str = "", model: str = "", db: str = "") -> bool:
    """A new attempt starts: the previous still-open attempt of this ticket ended normally (the loop went on)."""
    try:
        with _cx(db) as c:
            c.execute("UPDATE essais SET fin=?, resultat=COALESCE(resultat,'termine') WHERE ticket=? AND fin IS NULL", (_t(), ticket))
            c.execute(
                "INSERT OR IGNORE INTO essais (ticket, essai, debut, commit_depart, modele) VALUES (?,?,?,?,?)",
                (ticket, int(attempt), _t(), start_commit, model),
            )
        transition(ticket, attempt, "essai_debut", db=db, commit=start_commit)
        return True
    except Exception:
        return False


def attempt_end(ticket, result, db: str = "") -> int:
    """Closes the open attempt of the ticket (final status, end of processing)."""
    try:
        with _cx(db) as c:
            return c.execute("UPDATE essais SET fin=?, resultat=? WHERE ticket=? AND fin IS NULL", (_t(), str(result), ticket)).rowcount
    except Exception:
        return 0


def resume(db: str = "") -> list[dict]:
    """Attempts started and never finished -> marked "interrompu"; returns [{ticket, essai, debut, commit_depart}]."""
    try:
        with _cx(db) as c:
            rows = [
                dict(zip(("ticket", "essai", "debut", "commit_depart"), r, strict=True))
                for r in c.execute("SELECT ticket, essai, debut, commit_depart FROM essais WHERE fin IS NULL ORDER BY debut").fetchall()
            ]
            c.execute("UPDATE essais SET fin=?, resultat='interrompu' WHERE fin IS NULL", (_t(),))
        for x in rows:
            transition(x["ticket"], x["essai"], "reprise", db=db, debut=x["debut"])
        return rows
    except Exception:
        return []


def history(ticket, n: int = 30, db: str = "") -> list[dict]:
    try:
        with _cx(db) as c:
            return [
                dict(zip(("t", "essai", "etat", "detail"), r, strict=True))
                for r in c.execute(
                    "SELECT t, essai, etat, detail FROM transitions WHERE ticket=? ORDER BY id DESC LIMIT ?", (ticket, n)
                ).fetchall()
            ][::-1]
    except Exception:
        return []
