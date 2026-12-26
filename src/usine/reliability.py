"""reliability.py: what the factory has really proved it can do, by kind of work and by difficulty (24/12, the owner).

"The factory sticks to a complex task before it has shown it can do simple ones reliably." Measured on 56 finished requests
since 21/12: simple ones succeed 12 of 12, medium ones 5 of 8, complex ones 15 of 36. Three generic pieces, no list of cases:

  1. A record of each finished ticket: its kinds of work (image, 3d, video, audio, code...), its difficulty band (simple / medium /
     complex, from the tasks it really had) and whether its OUTCOME was a deliverable (outcome.LEARNABLE: produced, verified or
     succeeded; a failed or empty production is a failure, whatever the status said). Cached in the meta table.
  2. `unproven`: a complex ticket whose kinds of work have a success rate on simple or medium tickets under THRESHOLD (with at least
     MIN_SAMPLES of them) is put aside, without any question, with the reason visible. The factory then practises: it takes the
     simple tickets of that kind already queued, or replays an old simple request that succeeded (`practice`). The ticket passes as
     soon as the rate is back, or when nothing else can use the card. Time alone never lets it through.
  3. `cooldown`: a ticket whose last runs failed COOLDOWN_AFTER times for the same reason gives the card back to the others for a
     while (doubling at each further series), instead of keeping it.

`python -m usine.reliability status|replay|force <ticket>` shows the table, replays the rule on past tickets, or lets a person force
a ticket through (the rule never blocks a person who insists).
"""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

THRESHOLD = 0.7  # success rate of simple/medium tickets under which a complex one waits
MIN_SAMPLES = 3  # fewer finished tickets than that and the rate says nothing: the ticket is not held back
WINDOW = 10  # the last N finished tickets of a kind
COOLDOWN_AFTER = 3  # failures in a row for the same reason
COOLDOWN_BASE_S = 7200
PRACTICE_GAP_S = 3600  # at most one practice ticket per kind per hour...
PRACTICE_PER_DAY = 6  # ...and six a day
CACHE_KEY = "reliability.cache"
SIMILAR = 0.3  # a finished ticket this close to a request (shared words) tells how hard the request is
NEIGHBOURS = 3  # ...the closest few, and at least two of them must agree
FORCED_KEY = "reliability.forced"
PRACTICE_KEY = "reliability.practice"

_NOT_WORK = ("plan.", "review.", "deliver.")
SIMPLE, MEDIUM, COMPLEX = "simple", "moyen", "complexe"


# ------------------------------------------------------------------ what a ticket is made of


def family(capability: str) -> str:
    c = str(capability or "")
    if "video" in c:
        return "video"
    if "3d" in c or c.startswith(("render.", "scene.")):
        return "3d"
    if "image" in c or c.startswith("photo."):
        return "image"
    if c.startswith("audio."):
        return "audio"
    if c.startswith("software."):
        return "code"
    return "other"


def work_capabilities(capabilities: list[str]) -> list[str]:
    return [c for c in capabilities if not str(c).startswith(_NOT_WORK)]


def kinds_of(capabilities: list[str]) -> list[str]:
    found = sorted({family(c) for c in work_capabilities(capabilities)} - {"other"})
    return found or ["other"]


def band_of(capabilities: list[str]) -> str:
    work = work_capabilities(capabilities)
    heavy = sum(1 for c in work if family(c) in ("video", "3d", "image", "audio"))
    if len(work) <= 3 and heavy <= 1:
        return SIMPLE
    return MEDIUM if len(work) <= 8 else COMPLEX


# ------------------------------------------------------------------ pure rules (tested without a store)


def rate(records: list[dict[str, Any]], kind: str, bands: tuple[str, ...] = (SIMPLE, MEDIUM), window: int = WINDOW) -> tuple[float | None, int]:
    """(success rate, number of tickets) of the last `window` finished tickets of this kind in these bands. `records` are
    oldest first."""
    mine = [r for r in records if kind in r["kinds"] and r["band"] in bands][-window:]
    if not mine:
        return None, 0
    return sum(1 for r in mine if r["ok"]) / len(mine), len(mine)


def unproven(records: list[dict[str, Any]], kinds: list[str], band: str) -> tuple[str, float, int] | None:
    """(kind, rate, n) of the first kind of a COMPLEX ticket that has not shown it can do simpler work, else None."""
    if band != COMPLEX:
        return None
    for kind in kinds:
        r, n = rate(records, kind)
        if r is not None and n >= MIN_SAMPLES and r < THRESHOLD:
            return kind, r, n
    return None


def signature(error: str) -> str:
    """Two failures with the same signature have the same reason (ids, numbers and paths do not count)."""
    text = re.sub(r"(tkt|tsk|run|art|dec)_[0-9a-z]+", "#", str(error or "").lower())
    text = re.sub(r"[a-z]:[\\/][^\s'\"]+|/[\w./-]+", "<path>", text)
    text = re.sub(r"\d+", "N", text)
    return " ".join(text.split())[:90]


def cooldown_until(failures: list[tuple[datetime, str]]) -> tuple[datetime, str, int] | None:
    """`failures`: (end time, error) of the ticket's failed runs, oldest first, a success having cut the list. The ticket rests
    once the LAST COOLDOWN_AFTER ended the same way; the rest doubles at each further series of COOLDOWN_AFTER."""
    if len(failures) < COOLDOWN_AFTER:
        return None
    last_sig = signature(failures[-1][1])
    streak = 0
    for _, error in reversed(failures):
        if signature(error) != last_sig:
            break
        streak += 1
    if streak < COOLDOWN_AFTER:
        return None
    level = streak // COOLDOWN_AFTER - 1
    return failures[-1][0] + timedelta(seconds=COOLDOWN_BASE_S * (2 ** level)), last_sig, streak


def reason_unproven(kind: str, r: float, n: int) -> str:
    return (f"attend d'avoir fait ses preuves sur du simple : {kind} réussi à {round(r * 100)} % sur les {n} dernières demandes "
            f"simples ou moyennes (seuil {round(THRESHOLD * 100)} %) ; la fabrique s'exerce d'abord, sans question")


def reason_cooldown(until: datetime, why: str, streak: int) -> str:
    local = until.astimezone().strftime("%d/%m %H:%M")
    return f"rend la carte aux autres jusqu'à {local} : {streak} échecs de suite pour la même raison ({why[:60]})"


# ------------------------------------------------------------------ the record, read from the store


def _now() -> datetime:
    return datetime.now(UTC)


def _utc(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return _now()


def _capabilities(store: Any, ticket_id: str) -> list[str]:
    from .contracts import Task, TaskStatus

    # 25/12: a step replaced by a new plan or cancelled by hand is not work of the ticket: counting it made a one-model figurine
    # "complex" (9 tasks of which 4 cancelled), held back for lack of proof while its review waited 50 minutes.
    return [t.capability for t in store.find(Task, ticket_id=ticket_id) if t.status != TaskStatus.CANCELLED]


def record_of(store: Any, ticket: Any, cache: dict[str, Any]) -> dict[str, Any] | None:
    """One finished ticket as a record, or None when it had no real work (a parent that was split, a bare planning). The
    outcome, kinds and band of a finished ticket never change: they are cached (ok, verified, kinds, band; "-" = no work)."""
    from . import outcome

    known = cache.get(ticket.id)
    if known is None or len(known) < 4:
        caps = _capabilities(store, ticket.id)
        if not work_capabilities(caps):
            cache[ticket.id] = [0, 0, [], "-"]
            return None
        try:
            result = outcome.for_ticket(store, ticket.id)
            ok = result.get("outcome") in outcome.LEARNABLE
            strict = result.get("outcome") in (outcome.VERIFIED, outcome.SUCCEEDED)
        except Exception:  # noqa: BLE001 - an outcome that cannot be read says nothing, it must not hold a ticket back
            return None
        known = cache[ticket.id] = [int(ok), int(strict), kinds_of(caps), band_of(caps)]
    if known[3] == "-":
        return None
    return {"id": ticket.id, "kinds": list(known[2]), "band": known[3], "ok": bool(known[0]), "verified": bool(known[1]),
            "at": _utc(ticket.updated_at)}


def records(store: Any, limit: int = 400) -> list[dict[str, Any]]:
    """The finished tickets (done or failed), oldest first. The outcome of a finished ticket never changes: it is cached."""
    from .contracts import Ticket

    cache = store.meta_get(CACHE_KEY, {}) or {}
    size = len(cache)
    done = [t for t in store.find(Ticket, status=("done", "failed"), order="id")][-limit:]
    out = [r for t in done if (r := record_of(store, t, cache)) is not None]
    if len(cache) != size:
        store.meta_set(CACHE_KEY, cache)
    return out


_WORDS: dict[str, frozenset[str]] = {}


def _words(store: Any, ticket_id: str) -> frozenset[str]:
    """The words of a ticket's request (title, goal and the request text), kept for the life of the process."""
    from . import plan_memory
    from .contracts import Request, Ticket

    known = _WORDS.get(ticket_id)
    if known is None:
        ticket = store.get(Ticket, ticket_id)
        req = store.get(Request, ticket.request_id) if ticket and ticket.request_id else None
        text = " ".join([ticket.title, ticket.goal] if ticket else []) + " " + (req.text if req else "")
        known = _WORDS[ticket_id] = plan_memory.tokens(text)
    return known


def estimate(store: Any, ticket_id: str, recs: list[dict[str, Any]]) -> tuple[list[str], str] | None:
    """(kinds, band) of a ticket that is not planned yet, read from the finished tickets whose request looks like it (shared
    words, no list of subjects): the closest NEIGHBOURS, at least two of them similar enough. Only a COMPLEX verdict is given:
    a guess never holds back a ticket that may be simple."""
    from . import plan_memory

    mine = _words(store, ticket_id)
    if not mine:
        return None
    close = sorted(((plan_memory.similarity(mine, _words(store, r["id"])), r) for r in recs if r["id"] != ticket_id), key=lambda x: -x[0])
    near = [r for sim, r in close[:NEIGHBOURS] if sim >= SIMILAR]
    if len(near) < 2:
        return None
    hard = [r for r in near if r["band"] == COMPLEX]
    if len(hard) * 2 <= len(near):
        return None
    return sorted({k for r in hard for k in r["kinds"]}), COMPLEX


def unproven_for(store: Any, ticket_id: str, recs: list[dict[str, Any]] | None = None) -> tuple[str, float, int] | None:
    """(kind, rate, n) when this ticket should wait for lack of proof, else None. Forced tickets, tickets that are not complex and
    tickets not planned yet (nothing is known about their difficulty) never wait."""
    if ticket_id in (store.meta_get(FORCED_KEY, []) or []):
        return None
    recs = recs if recs is not None else records(store)
    caps = _capabilities(store, ticket_id)
    if not work_capabilities(caps):
        guess = estimate(store, ticket_id, recs)  # not planned yet: judged by the finished requests that look like it
        return unproven(recs, guess[0], guess[1]) if guess else None
    return unproven(recs, kinds_of(caps), band_of(caps))


def verdict_for(store: Any, ticket_id: str, recs: list[dict[str, Any]] | None = None) -> str | None:
    found = unproven_for(store, ticket_id, recs)
    return reason_unproven(*found) if found else None


def cooldown_for(store: Any, ticket_id: str, now: datetime | None = None) -> str | None:
    from .contracts import Run, RunStatus

    now = now or _now()
    runs = sorted(store.find(Run, ticket_id=ticket_id), key=lambda r: r.started_at)
    failures: list[tuple[datetime, str]] = []
    for r in runs:
        if r.status == RunStatus.FAILED:
            failures.append((_utc(r.ended_at or r.started_at), r.error))
        elif r.status == RunStatus.SUCCEEDED:
            failures = []  # a success cuts the series
    found = cooldown_until(failures)
    if found and found[0] > now:
        return reason_cooldown(*found)
    return None


def force(store: Any, ticket_id: str) -> None:
    forced = list(store.meta_get(FORCED_KEY, []) or [])
    if ticket_id not in forced:
        store.meta_set(FORCED_KEY, [*forced, ticket_id])


# ------------------------------------------------------------------ practice


def practice(engine: Any, kind: str, now: datetime | None = None) -> tuple[str, str] | None:
    """Replay an old SIMPLE request of this kind that succeeded, as a background ticket of the factory itself. At most one an
    hour and PRACTICE_PER_DAY a day per kind, and never while one is still open. Returns ("created", ticket id), ("open", ticket id)
    when a practice ticket of this kind is already under way, else None (nothing to replay, or the limits are reached)."""
    from .contracts import Request, Ticket

    store, now = engine.store, now or _now()
    log = dict(store.meta_get(PRACTICE_KEY, {}) or {})
    entries = [e for e in log.get(kind, []) if _utc(datetime.fromisoformat(e["at"])) > now - timedelta(days=1)]
    for e in entries:
        t = store.get(Ticket, e["ticket"])
        if t is not None and str(getattr(t.status, "value", t.status)) in ("draft", "active", "waiting_decision", "paused"):
            return "open", t.id  # one at a time
    if len(entries) >= PRACTICE_PER_DAY:
        return None
    if entries and _utc(datetime.fromisoformat(entries[-1]["at"])) > now - timedelta(seconds=PRACTICE_GAP_S):
        return None
    past = [r for r in records(store) if r["ok"] and r["band"] == SIMPLE and kind in r["kinds"]]
    for r in reversed(past):
        ticket = store.get(Ticket, r["id"])
        req = store.get(Request, ticket.request_id) if ticket and ticket.request_id else None
        if req is None or str(req.author or "").lower().startswith(("usine", "banc", "bench")):
            continue  # a person's request, not an earlier practice
        made = engine.create_request_and_intake(req.text, project_id=req.project_id, source="api", author="usine (auto)",
                                                attachments=list(req.attachments or []), force=True)
        new = made.get("ticket")
        if new is None:
            return None
        log[kind] = [*entries, {"at": now.isoformat(), "ticket": new.id, "from": r["id"]}]
        store.meta_set(PRACTICE_KEY, log)
        return "created", new.id
    return None


def is_practice(store: Any, ticket_id: str) -> bool:
    return any(e.get("ticket") == ticket_id for entries in (store.meta_get(PRACTICE_KEY, {}) or {}).values() for e in entries)


# ------------------------------------------------------------------ report and replay


def table(recs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for kind in sorted({k for r in recs for k in r["kinds"]}):
        row: dict[str, Any] = {}
        for band in (SIMPLE, MEDIUM, COMPLEX):
            r, n = rate(recs, kind, (band,))
            row[band] = {"rate": None if r is None else round(r, 2), "n": n}
        out[kind] = row
    return out


def replay(recs: list[dict[str, Any]]) -> dict[str, Any]:
    """The rule applied to the past: for each COMPLEX ticket, what it would have said knowing only the tickets finished before."""
    held, passed = [], []
    for i, r in enumerate(recs):
        if r["band"] != COMPLEX:
            continue
        before = [x for x in recs[:i] if x["at"] <= r["at"]]
        (held if unproven(before, r["kinds"], COMPLEX) else passed).append(r)
    ok = lambda rows: sum(1 for r in rows if r["ok"])  # noqa: E731
    return {"complex": len(held) + len(passed), "would_wait": len(held), "would_wait_failed": len(held) - ok(held),
            "would_pass": len(passed), "would_pass_failed": len(passed) - ok(passed)}


def main(argv: list[str] | None = None) -> int:
    import os
    from pathlib import Path

    from .app import build
    from .config import load

    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in ("status", "replay", "force"):
        print("usage: python -m usine.reliability status | replay | force <ticket>")
        return 2
    os.environ.setdefault("USINE_HOME", str(Path(__file__).resolve().parents[2] / ".home"))
    u = build(load())
    try:
        if args[0] == "force":
            force(u.store, args[1])
            print(f"{args[1]} passes the reliability rule from now on")
            return 0
        recs = records(u.store)
        print(json.dumps(table(recs) if args[0] == "status" else replay(recs), ensure_ascii=False, indent=1))
        return 0
    finally:
        u.close()


if __name__ == "__main__":
    raise SystemExit(main())
