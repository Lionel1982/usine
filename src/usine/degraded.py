"""Secondary features that failed, said out loud (26/12, external review point B).

An integration that is not essential (Capability Engine binding, skill tracking, evidence cards...) must never stop the production,
but an error swallowed by `except Exception: pass` makes a feature look active when its wiring failed. This module is the explicit
state of such features: every failure is logged with its traceback (the first time, then every REPEAT_LOG-th time), counted, kept
in a table the dashboard shows (/api/chrome, version.degraded), and a feature that works again clears itself. A feature can also
register a retry that the orchestrator calls from time to time.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

log = logging.getLogger("usine.degraded")
REPEAT_LOG = 50  # a hot path that keeps failing is logged once, then every 50th time
RETRY_EVERY_S = 300

_lock = threading.RLock()
_state: dict[str, dict[str, Any]] = {}
_retries: dict[str, Callable[[], Any]] = {}


def failed(feature: str, exc: BaseException | None = None, detail: str = "") -> None:
    """Record that `feature` failed. Never raises."""
    try:
        with _lock:
            now = time.time()
            s = _state.get(feature)
            if s is None:
                s = _state[feature] = {"feature": feature, "since": now, "count": 0, "last": now, "error": "", "retried": 0.0}
            s["count"] += 1
            s["last"] = now
            s["error"] = (f"{type(exc).__name__}: {exc}" if exc is not None else detail)[:300]
            if detail and exc is not None:
                s["detail"] = detail[:200]
            first = s["count"] == 1 or s["count"] % REPEAT_LOG == 0
            count = s["count"]
        if first:
            log.warning("degraded feature %s (failure #%d): %s", feature, count, s["error"], exc_info=exc is not None and (exc.__traceback__ is not None))
    except Exception:  # the reporter itself must not break the caller
        logging.getLogger(__name__).exception("degraded.failed could not record %s", feature)


def recovered(feature: str) -> None:
    """The feature worked: forget its degraded state (and say so once)."""
    with _lock:
        s = _state.pop(feature, None)
    if s is not None:
        log.info("feature %s works again after %d failure(s)", feature, s["count"])


def register_retry(feature: str, fn: Callable[[], Any]) -> None:
    """`fn` re-attempts the wiring of `feature`; call retry_due() regularly."""
    with _lock:
        _retries[feature] = fn


def retry_due(now: float | None = None) -> list[str]:
    """Run the registered retry of every degraded feature whose last attempt is older than RETRY_EVERY_S. Returns the features retried."""
    now = time.time() if now is None else now
    todo: list[tuple[str, Callable[[], Any]]] = []
    with _lock:
        for feature, s in _state.items():
            fn = _retries.get(feature)
            if fn is not None and now - max(float(s.get("retried") or 0), float(s.get("since") or 0)) >= RETRY_EVERY_S:
                s["retried"] = now
                todo.append((feature, fn))
    done = []
    for feature, fn in todo:
        try:
            fn()
            recovered(feature)
        except Exception as e:  # still degraded: keep the state, count the failure
            failed(feature, e, "retry failed")
        done.append(feature)
    return done


def snapshot() -> list[dict[str, Any]]:
    """What the dashboard shows: one row per degraded feature, oldest first."""
    with _lock:
        rows = [dict(s) for s in _state.values()]
    return sorted(rows, key=lambda r: r["since"])


def reset() -> None:
    with _lock:
        _state.clear()
        _retries.clear()
