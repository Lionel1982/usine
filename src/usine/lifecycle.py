"""One life cycle for every artifact, with explicit, recorded and testable transitions.

The state lives in ``artifact.metadata["control_state"]`` (existing field, so no migration). Meanings:

    planned     the artifact is expected (no file yet)            producing  its production is running
    produced    a file exists; nobody looked at it                (legacy name: "uninspected")
    inspected   a control looked at THIS file; it did not accept  validated  a control accepted THIS file
    accepted    the quality review accepted it                    rejected   a defect was found (reason kept)
    packaged    it is part of an assembled delivery               delivered  the delivery reached the person

Rules enforced here:
- an inspection is never a validation (inspected and validated are different states);
- a verdict applies only to the artifacts it examined, and only to their latest version;
- a verdict is bound to the sha256 of the file it examined: a file modified afterwards is no longer
  validated (``effective_state`` demotes it to produced);
- every transition is appended to ``metadata["lifecycle"]`` (state, by, run, sha256, reason).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PLANNED, PRODUCING, PRODUCED, INSPECTED, VALIDATED, ACCEPTED, REJECTED, PACKAGED, DELIVERED = (
    "planned", "producing", "produced", "inspected", "validated", "accepted", "rejected", "packaged", "delivered",
)
STATES = (PLANNED, PRODUCING, PRODUCED, INSPECTED, VALIDATED, ACCEPTED, REJECTED, PACKAGED, DELIVERED)
LEGACY = {"uninspected": PRODUCED, "": PRODUCED, None: PRODUCED}

# a state that vouches for a precise file content
BOUND_STATES = (INSPECTED, VALIDATED, ACCEPTED, PACKAGED, DELIVERED)

ALLOWED: dict[str, tuple[str, ...]] = {
    PLANNED: (PRODUCING, PRODUCED, REJECTED),
    PRODUCING: (PRODUCED, REJECTED),
    PRODUCED: (INSPECTED, VALIDATED, REJECTED),
    INSPECTED: (INSPECTED, VALIDATED, REJECTED, PRODUCED),
    VALIDATED: (VALIDATED, ACCEPTED, REJECTED, PACKAGED, PRODUCED),
    ACCEPTED: (ACCEPTED, REJECTED, PACKAGED, PRODUCED),
    REJECTED: (PRODUCED,),
    PACKAGED: (DELIVERED, REJECTED, PRODUCED),
    DELIVERED: (PRODUCED,),
}


class TransitionError(ValueError):
    pass


def normalize(state: Any) -> str:
    s = LEGACY[state] if state in LEGACY else state
    return s if s in STATES else PRODUCED


def state_of(metadata: dict[str, Any] | None) -> str:
    return normalize((metadata or {}).get("control_state"))


def file_sha256(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def effective_state(metadata: dict[str, Any] | None, recorded_sha: str, current_sha: str | None) -> str:
    """The state that still holds. A verdict bound to a sha256 that no longer matches the file is void: the
    artifact is back to produced and needs a new control (a modified artifact is never still validated)."""
    state = state_of(metadata)
    if state in BOUND_STATES:
        bound = (metadata or {}).get("control_sha256") or recorded_sha
        if bound and current_sha is not None and bound != current_sha:
            return PRODUCED
    return state


def transition(metadata: dict[str, Any] | None, new: str, *, sha256: str = "", by: str = "", run: str = "",
               reason: str = "") -> dict[str, Any]:
    """Return a copy of ``metadata`` moved to ``new``; raise TransitionError if the move is not allowed."""
    if new not in STATES:
        raise TransitionError(f"unknown state {new!r}")
    md = dict(metadata or {})
    old = state_of(md)
    if new != old and new not in ALLOWED.get(old, ()):
        raise TransitionError(f"{old} -> {new} is not allowed")
    if new in BOUND_STATES and not sha256 and not md.get("control_sha256"):
        raise TransitionError(f"{new} must be bound to the sha256 of the examined file")
    if new == old and new in BOUND_STATES and (not sha256 or sha256 == md.get("control_sha256")):
        return md  # the same verdict on the same file again (a run replayed after a crash): nothing to record, nothing counted twice
    md["control_state"] = new
    if new in BOUND_STATES and sha256:
        md["control_sha256"] = sha256
    if new == REJECTED:
        md["rejected_reason"] = reason
    if by:
        md["controlled_by"] = by
    if run:
        md["control_run"] = run
    history = list(md.get("lifecycle") or [])
    history.append({"from": old, "to": new, "by": by, "run": run, "sha256": sha256 or md.get("control_sha256", ""),
                    "reason": reason, "at": datetime.now(UTC).isoformat()})
    md["lifecycle"] = history[-50:]
    return md


def latest_versions(artifacts: Iterable[Any]) -> list[Any]:
    """One artifact per logical name: the highest version. Older versions are history, never re-judged."""
    best: dict[tuple[Any, str], Any] = {}
    for a in artifacts:
        key = (getattr(a, "ticket_id", None), a.name)
        if key not in best or a.version > best[key].version:
            best[key] = a
    return list(best.values())


def scope_of_verdict(artifacts: Iterable[Any], reviewed: Iterable[str] | None = None) -> list[Any]:
    """The artifacts a verdict may touch: the latest version of each name; and, when the inspector says
    which artifacts it examined (ids or names), only those."""
    latest = latest_versions(artifacts)
    if reviewed is None:
        return latest
    wanted = set(reviewed)
    return [a for a in latest if a.id in wanted or a.name in wanted]
