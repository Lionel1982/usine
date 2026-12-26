"""Ledger of the plans the factory rejected (23/12, Opus 5.6 analysis; the owner: "les mêmes erreurs reviennent").

Every plan that the planner proposes and the factory refuses (an attachment that does not exist, a check with no command, a step
that reads a file nobody makes, a split that is not valid...) used to be told to the model once, for the attempt in course, and
forgotten. The same mistakes then came back the next day (plans refused: 1, 3, then 9 on 21, 22 and 23/12), each costing a full
planner call (about 6 minutes on the local model).

Here each rejection is kept, by normalised reason, with the day; `known_block` gives the reasons most seen in the last days to the
first attempt of the next plan ("these were refused, avoid them"). `stats` gives the figure that shows whether it works: the share
of plans accepted at the first attempt.

Stored in the factory's meta table (no new file, no migration).
"""

from __future__ import annotations

import re
import time
from typing import Any

KEY = "plan.ledger"
KEEP = 400  # rejections kept
DAYS = 3  # the block shows the last three days
TOP = 5


def normalize(feedback: str) -> tuple[str, str]:
    """(key, sample): the key is the reason with names, numbers and ids removed so that two rejections for the same cause
    meet; the sample is a readable version of the first one."""
    text = re.sub(r"\s+", " ", str(feedback or "")).strip()
    text = re.sub(r"^Your plan was rejected( by the [^:]+)?:?\s*", "", text, flags=re.I)
    sample = text[:260]
    key = re.sub(r"(['\"`]).{0,80}?\1", "<x>", text)
    key = re.sub(r"\{[^}]{0,60}\}", "<ref>", key)
    key = re.sub(r"\[[^\]]{0,100}\]", "<list>", key)
    key = re.sub(r"[0-9]+", "N", key)
    key = re.sub(r"\b(tsk|tkt|art|req|run)_[0-9a-z]+", r"\1", key)
    return key[:120].lower().strip(" .:;"), sample


def _load(store: Any) -> dict[str, Any]:
    d = store.meta_get(KEY, None)
    return d if isinstance(d, dict) else {"rejections": [], "plans": 0, "first_try": 0, "second_try": 0, "failed": 0}


def record_rejection(store: Any, feedback: str, ticket_id: str | None = None, now: float | None = None) -> None:
    """One refused plan. Never raises: the ledger must not stop a plan."""
    try:
        if not str(feedback or "").strip():
            return
        key, sample = normalize(feedback)
        if not key:
            return
        d = _load(store)
        d["rejections"] = [*d["rejections"], {"t": now or time.time(), "key": key, "sample": sample, "ticket": ticket_id}][-KEEP:]
        store.meta_set(KEY, d)
    except Exception:  # noqa: BLE001
        pass


def record_result(store: Any, attempt: int | None, kind: str = "") -> None:
    """The outcome of a planning call: accepted at attempt 0 (first), 1 (second) or later, or None (refused for good; `kind` tells
    whether it was the model, the contract of the plan or the execution that failed)."""
    try:
        d = _load(store)
        d["plans"] += 1
        if attempt is None:
            d["failed"] += 1
            if kind:
                d.setdefault("failed_by", {})
                d["failed_by"][kind] = int(d["failed_by"].get(kind, 0)) + 1
        elif attempt == 0:
            d["first_try"] += 1
        else:
            d["second_try"] += 1
        store.meta_set(KEY, d)
    except Exception:  # noqa: BLE001
        pass


def top_reasons(store: Any, days: float = DAYS, top: int = TOP, now: float | None = None) -> list[tuple[int, str]]:
    now = now or time.time()
    seen: dict[str, list[Any]] = {}
    for r in _load(store)["rejections"]:
        if now - float(r.get("t") or 0) <= days * 86400:
            row = seen.setdefault(r["key"], [0, r["sample"]])
            row[0] += 1
            row[1] = r["sample"]  # the latest wording
    return sorted(((n, s) for n, s in seen.values()), key=lambda x: -x[0])[:top]


def known_block(store: Any, now: float | None = None) -> str:
    """The text added to the first attempt of a plan; empty when nothing was refused recently."""
    rows = top_reasons(store, now=now)
    if not rows:
        return ""
    lines = "\n".join(f"- (refused {n}x) {s}" for n, s in rows)
    return (
        "\nPLANS REFUSED IN THE LAST DAYS (the same mistakes keep coming back; check your plan against each before answering):\n"
        + lines
        + "\n"
    )


def stats(store: Any) -> dict[str, Any]:
    d = _load(store)
    n = d["plans"]
    return {"plans": n, "first_try": d["first_try"], "second_try": d["second_try"], "failed": d["failed"],
            "first_try_rate": (d["first_try"] / n) if n else None, "rejections": len(d["rejections"]),
            "failed_by": dict(d.get("failed_by") or {})}
