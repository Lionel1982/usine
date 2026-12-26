"""A restart is pending when the code or the configuration is newer than the running process (23/12).

Generic on purpose: any .py file of the package or usine.toml modified after the factory started counts, whatever merged it.
The dashboard and the mini tray show the reason and what the restart is waiting for.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

STARTED = time.time()  # this module is imported when the factory starts
CODE = Path(__file__).resolve().parent
SLACK_S = 2.0
CACHE_S = 30.0
_cache: tuple[float, dict | None] = (0.0, None)


def scan(code: Path, home: Path, started: float) -> dict | None:
    newer = []
    for f in code.rglob("*.py"):
        try:
            if f.stat().st_mtime > started + SLACK_S:
                from . import hot_code

                if hot_code.is_applied(str(f)):
                    continue  # 26/12: ce module est rechargé à chaud, il n'attend pas de redémarrage
                newer.append((f.stat().st_mtime, f.name))
        except OSError:
            continue
    conf = home / "usine.toml"
    config_newer = conf.exists() and conf.stat().st_mtime > started + SLACK_S
    from . import hot

    hst = hot.state(home).settings
    if config_newer and hst.get("applied_mtime_ns") and conf.stat().st_mtime_ns <= hst["applied_mtime_ns"]:
        config_newer = False  # 25/12: usine.toml est rechargé à chaud ; seules les sections qui ne le sont pas attendent un redémarrage
    cold = hst.get("restart_needed") or []
    if not newer and not config_newer and not cold:
        return None
    newer.sort(reverse=True)
    reasons = []
    if newer:
        names = list(dict.fromkeys(n for _, n in newer))
        reasons.append("code modifié depuis le lancement : " + ", ".join(names[:4]) + (f" et {len(names) - 4} autre(s)" if len(names) > 4 else ""))
    if config_newer:
        reasons.append("usine.toml modifié depuis le lancement")
    if cold:
        reasons.append("usine.toml : " + ", ".join(cold) + " ne se rechargent pas à chaud")
    latest = max([m for m, _ in newer] + ([conf.stat().st_mtime] if config_newer or cold else []))
    return {"reasons": reasons, "since": datetime.fromtimestamp(latest, UTC).isoformat()}


def check(home: Path, running_title: str = "", started: float | None = None, now: float | None = None) -> dict | None:
    """None when nothing changed; else {reasons, since, waiting_for}. The scan is cached for 30 s (the dashboard polls often)."""
    global _cache
    t = time.time() if now is None else now
    if started is None and t - _cache[0] < CACHE_S:
        found = _cache[1]
    else:
        found = scan(CODE, home, STARTED if started is None else started)
        if started is None:
            _cache = (t, found)
    if not found:
        return None
    return found | {"waiting_for": running_title}
