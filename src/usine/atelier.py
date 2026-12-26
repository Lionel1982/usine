"""Subjects in trouble and what the user decided about them (16/12, the owner).

For a failed request: « Analyse IA » and « Corriger IA » are written in a file the workshop (Claude) reads, no paid API;
« Reprendre maintenant » retries at once; « Remettre au backlog » takes it off the trouble list until it is resumed.
Each project also has a relaunch mode: « auto » (default) gives every failed or blocked subject one new try when the
factory's code has changed, « manuel » waits for a click."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

AUTO, MANUAL = "auto", "manuel"
NO_PROJECT = "demandes"  # mode key of the requests that belong to no project
RETRY_EVERY_S = 6 * 3600  # an automatic new try of one subject at most that often, whatever the number of commits
SAME_CODE_EVERY_S = 3 * 3600  # a model that failed may succeed the next time: same code, a new try that often...
SAME_CODE_TRIES = 2  # ...but only this many times, then the subject waits for a change of the code or for a click
_lock = threading.RLock()


def _file(home: str | Path) -> Path:
    return Path(home) / "atelier.json"


def requests_file(home: str | Path) -> Path:
    return Path(home) / "atelier" / "demandes.jsonl"


def load(home: str | Path) -> dict[str, Any]:
    try:
        d = json.loads(_file(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    for k in ("subjects", "modes", "tries"):
        d.setdefault(k, {})
    return d


def _save(home: str | Path, d: dict[str, Any]) -> None:
    p = _file(home)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def subject(home: str | Path, sid: str) -> dict[str, Any]:
    return load(home)["subjects"].get(sid, {})


def update(home: str | Path, sid: str, **values: Any) -> dict[str, Any]:
    """Sets the given values of one subject (None removes the key)."""
    with _lock:
        d = load(home)
        s = d["subjects"].get(sid, {})
        for k, v in values.items():
            if v is None:
                s.pop(k, None)
            else:
                s[k] = v
        d["subjects"][sid] = s
        _save(home, d)
    return s


def ask(home: str | Path, sid: str, kind: str, title: str) -> dict[str, Any]:
    """Writes the request the workshop reads. kind: "analyse" or "corriger"."""
    f = requests_file(home)
    f.parent.mkdir(parents=True, exist_ok=True)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    with _lock, open(f, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": now, "sujet": sid, "demande": kind, "titre": title}, ensure_ascii=False) + "\n")
    if kind == "analyse":
        return update(home, sid, analyse="demandee", verdict=None, demande_le=now)
    return update(home, sid, correction="demandee", demande_le=now)


def modes(home: str | Path) -> dict[str, str]:
    return load(home)["modes"]


def mode(home: str | Path, project: str | None) -> str:
    return modes(home).get(project or NO_PROJECT, AUTO)


def set_mode(home: str | Path, project: str | None, value: str) -> str:
    if value not in (AUTO, MANUAL):
        raise ValueError("mode inconnu : auto ou manuel")
    with _lock:
        d = load(home)
        d["modes"][project or NO_PROJECT] = value
        _save(home, d)
    return value


def why_waiting(home: str | Path, sid: str, now: float | None = None) -> str:
    """What the screen says about a failed subject: when the factory will try it again by itself, in plain words."""
    now = time.time() if now is None else now
    last = load(home)["tries"].get(sid, {})
    if last.get("same", 0) >= SAME_CODE_TRIES:
        return "Relance auto : les essais avec ce code sont épuisés, elle attend un changement du code de l'usine (ou « Reprendre maintenant »)."
    if not last:
        return "Relance auto : prévue dans la demi-heure."
    wait = max(0, (last.get("t", 0) + (SAME_CODE_EVERY_S if last.get("same") is not None else RETRY_EVERY_S)) - now)
    return f"Relance auto : prochain essai dans {int(wait // 3600)} h {int(wait % 3600 // 60):02d} min si le code n'a pas changé (essai {last.get('same', 0) + 1}/{SAME_CODE_TRIES + 1})."


def code_version() -> str:
    """The commit of the factory's own code: what « the factory has evolved » means."""
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent, capture_output=True, text=True, timeout=20)
        return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def may_try(home: str | Path, sid: str, project: str | None, version: str, now: float | None = None) -> bool:
    """One automatic new try, and notes it: project in auto, not set aside, no analysis or correction waiting, the code
    changed since the last try and the last try is old enough."""
    now = time.time() if now is None else now
    if not version or mode(home, project) != AUTO:
        return False
    with _lock:
        d = load(home)
        s = d["subjects"].get(sid, {})
        if s.get("backlog") or s.get("analyse") == "demandee" or s.get("correction") == "demandee":
            return False
        last = d["tries"].get(sid, {})
        if last.get("version") == version:  # same code: the model's luck may turn, a few times
            if last.get("same", 0) >= SAME_CODE_TRIES or now - last.get("t", 0) < SAME_CODE_EVERY_S:
                return False
            d["tries"][sid] = {**last, "t": now, "same": last.get("same", 0) + 1}
            _save(home, d)
            return True
        if now - last.get("t", 0) < RETRY_EVERY_S:
            return False
        d["tries"][sid] = {"version": version, "t": now, "same": 0}
        _save(home, d)
    return True
