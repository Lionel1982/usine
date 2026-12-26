"""Manual pause of a project's ticket loop (18/12, the owner: « je devrais pouvoir mettre en pause facilement un pipeline
complet pour éviter qu'il prenne la main quand je suis sur un projet en journée »).

A file PAUSE_MAIN in the project's home (.home/repos/<project>/) holds {"since", "until", "by"}. It is separate from the
PAUSE file of the model bench, which pauses every project and is removed by the bench itself.

What the loop does with it: the current attempt is finished (never cut: nothing is lost or corrupted), the ticket stays
"a_faire" and resumes at the same attempt, no other ticket is taken, the writer / planner / relaunch do not run, the
graphics card is released. This is not a failure: nothing counts as a stall, a retry or a trip of a breaker.
"until" gives the automatic resume time (None = manual resume only)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

NAME = "PAUSE_MAIN"
GLOBAL_NAME = "PAUSE_GLOBALE"  # 19/12: in the factory home (.home/), not in a project: the WHOLE factory, nothing may load the card
_FMT = "%Y-%m-%d %H:%M:%S"


def _path(home: str | Path) -> Path:
    return Path(home) / NAME


def _load(path: Path | None, lift_it, now: float | None) -> dict | None:
    """The pause file at `path`, or None. A pause whose resume time has passed is lifted here (the loop and the dashboard both
    call it, so the resume happens even if one of them is down). An unreadable file is still a pause (safer than running)."""
    try:
        d = json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, AttributeError):
        return None
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    if d.get("until"):
        try:
            if datetime.strptime(d["until"], _FMT).timestamp() <= (time.time() if now is None else now):
                lift_it()
                return None
        except ValueError:
            d["until"] = None
    return d


def read(home: str | Path, now: float | None = None) -> dict | None:
    """The manual pause of this project, or None. 19/12: the global pause is a pause of every project, whatever its own file says."""
    return _global_for_project(home) or _load(_path(home), lambda: lift(home), now)


def lift(home: str | Path) -> bool:
    try:
        _path(home).unlink()
        return True
    except FileNotFoundError:
        return False


def parse_until(spec, now: datetime | None = None) -> str | None:
    """'' / None / 'manuel' -> None; 'HH:MM' -> next occurrence; '+90' or 90 -> minutes from now; a full date also works."""
    if spec in (None, "", "manuel", 0, "0"):
        return None
    now = now or datetime.now()
    if isinstance(spec, (int, float)) or re.fullmatch(r"\+?\d+", str(spec).strip()):
        minutes = int(str(spec).strip().lstrip("+"))
        if not 1 <= minutes <= 7 * 24 * 60:
            raise ValueError("durée de pause invalide (1 minute à 7 jours)")
        return (now + timedelta(minutes=minutes)).strftime(_FMT)
    s = str(spec).strip()
    m = re.fullmatch(r"(\d{1,2})[:h](\d{2})?", s)
    if m:
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if h > 23 or mi > 59:
            raise ValueError("heure de reprise invalide")
        t = now.replace(hour=h, minute=mi, second=0, microsecond=0)
        if t <= now:
            t += timedelta(days=1)
        return t.strftime(_FMT)
    for f in (_FMT, "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            t = datetime.strptime(s, f)
        except ValueError:
            continue
        if t <= now:
            raise ValueError("l'heure de reprise est déjà passée")
        return t.strftime(_FMT)
    raise ValueError(f"heure de reprise illisible : {spec!r}")


def _write(p: Path, until, by: str) -> dict:
    d = {"since": datetime.now().strftime(_FMT), "until": parse_until(until), "by": by}
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)  # atomic: the loop never reads half a file
    return d


def request(home: str | Path, until=None, by: str = "the owner") -> dict:
    """Pause this project (again: the resume time is replaced)."""
    return _write(_path(home), until, by)


def _view(d: dict | None) -> dict | None:
    """For the dashboard: who paused, since when (HH:MM), until when (HH:MM, with the day if it is not today)."""
    if d is None:
        return None
    hm = lambda s: s[11:16] if s else None  # noqa: E731
    until = d.get("until")
    until_txt = None
    if until:
        until_txt = hm(until) if until[:10] == datetime.now().strftime("%Y-%m-%d") else f"{until[8:10]}/{until[5:7]} {hm(until)}"
    return {"since": hm(d.get("since")) or "?", "until": until, "until_txt": until_txt, "by": d.get("by") or "the owner"}


def info(home: str | Path) -> dict | None:
    v = _view(read(home))
    return v and {**v, "manual": True}


# ------------------------------------------------------------------ GLOBAL PAUSE (19/12, the owner: « un gros bouton pause sur l'usine, comme ça si je veux
# jouer je peux la couper complètement et être sûr qu'elle ne charge rien en CG »)
#
# One file PAUSE_GLOBALE in the factory home: {"since", "until", "by"}. While it exists NOTHING of the factory
# loads a model on the graphics card: every project's loop (read() above falls back on it), the platform orchestrator, the GPU gate
# (every Ollama call of the factory goes through gate.hold -> enter), every direct Ollama call, ComfyUI (start, send a graph) and the
# model benches call guard() / active() first. What it cannot control: a program outside the factory (the Studio, a browser tab on
# ComfyUI, Ollama used by hand).

_home: Path | None = None
_lock = threading.Lock()


class PauseGlobale(RuntimeError):
    """Raised by guard(): the whole factory is paused, nothing may load the graphics card."""


def _cardbusy():
    from .adapters.base import CardBusy

    return CardBusy


def set_global_home(home: str | Path | None) -> None:
    """The factory home this process obeys (serve and the code loops call it at start; USINE_HOME is the fallback)."""
    global _home
    _home = Path(home) if home else None


def global_home() -> Path | None:
    if _home is not None:
        return _home
    env = os.environ.get("USINE_HOME")
    return Path(env).expanduser() if env else None


def _gpath(home: str | Path | None = None) -> Path | None:
    h = Path(home) if home else global_home()
    return (h / GLOBAL_NAME) if h else None


def global_for(project_home: str | Path) -> dict | None:
    return _global_for_project(project_home)


def _global_for_project(project_home: str | Path) -> dict | None:
    """A code project lives in <home>/repos/<project>: its pause is the global one when that exists."""
    p = Path(project_home)
    if p.parent.name != "repos":
        return None
    d = global_read(p.parent.parent)
    return None if d is None else {**d, "global": True}


def global_read(home: str | Path | None = None, now: float | None = None) -> dict | None:
    """The global pause, or None. Same rules as read()."""
    return _load(_gpath(home), lambda: global_lift(home), now)


def active() -> bool:
    """True while the whole factory is paused (the cheap test of every place that is about to load a model)."""
    return global_read() is not None


def guard(what: str = "") -> None:
    """Call before anything that loads a model on the card. Raises PauseGlobale (a CardBusy: the step goes back in the queue and no
    attempt is counted) while the global pause lasts."""
    if active():
        raise _guard_error()(f"pause globale : {what or 'la carte graphique'} reste libre tant que la pause dure")


def _guard_error():
    cb = _cardbusy()

    class _PG(PauseGlobale, cb):  # both: callers catch CardBusy (orchestrator, video), the API catches PauseGlobale
        pass

    return _PG


def global_request(home: str | Path, until=None, by: str = "the owner") -> dict:
    with _lock:
        return _write(_gpath(home), until, by)


def global_lift(home: str | Path | None = None) -> bool:
    p = _gpath(home)
    try:
        p.unlink()
        return True
    except (FileNotFoundError, AttributeError):
        return False


def global_info(home: str | Path | None = None) -> dict | None:
    """For the dashboard: since when (HH:MM), until when, who, which mode."""
    return _view(global_read(home))
