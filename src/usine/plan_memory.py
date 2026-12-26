"""Memory of the plans that worked (24/12, the owner: "l'usine doit apprendre que ce plan a fonctionne et donc le reutiliser;
le plan changera si le resultat n'est plus bon", "ce n'est pas du script").

A plan the planner model made and the factory accepted is kept with the shape of the request it answered. A later SIMILAR request
(same words once subjects are set aside) is given that plan again, without a planner call (minutes on the local model). The
factory learns from what follows: when the ticket ends, the plan it came from is scored (done = it worked, failed = it did not).
A plan is reused only while its record is good (at least one success, success rate >= 60 %, not two failures in a row); a plan
that stops working is no longer offered, the model plans again, and its new plan starts a record of its own. Nothing here names a
subject or a recipe: similarity and results decide.

Stored in the factory's meta table, like plan_ledger.
"""

from __future__ import annotations

import copy
import re
import time
from typing import Any

KEY = "plan.memory"
USED = "plan.memory.used."  # + ticket id -> entry id
KEEP = 60
MIN_SIMILARITY = 0.6
MIN_RATE = 0.6
MIN_TOKENS = 6
_STOP = {"le", "la", "les", "un", "une", "des", "de", "du", "et", "en", "au", "aux", "the", "a", "an", "of", "and", "to", "for", "in", "with", "sur", "avec", "pour", "dans"}


def tokens(request: str) -> frozenset[str]:
    words = re.findall(r"[a-z\u00e0-\u00ff]{3,}", str(request or "").lower())
    return frozenset(w for w in words if w not in _STOP)


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _swap(value: Any, request: str, rt: frozenset[str]) -> Any:
    """A long text of a task that is made of the request's own words becomes the placeholder {request}: the plan keeps the
    steps, not the subject."""
    if isinstance(value, str):
        vt = tokens(value)
        if value.strip() == request.strip() or (len(value) >= 40 and vt and len(vt & rt) / len(vt) >= 0.5):
            return "{request}"
        return value
    if isinstance(value, dict):
        return {k: _swap(v, request, rt) for k, v in value.items()}
    if isinstance(value, list):
        return [_swap(v, request, rt) for v in value]
    return value


def generalise(ans: dict[str, Any], request: str) -> dict[str, Any]:
    """What is kept of an accepted plan: its recipe, skills and steps (capability, order, parameters), with the subject
    removed. Title, specification, criteria, subgoals and blueprint belong to the first request and are not kept."""
    rt = tokens(request)
    out = {k: copy.deepcopy(ans[k]) for k in ("recipe", "skills", "staffing") if k in ans}
    out["tasks"] = [
        {**t, "inputs": _swap(t.get("inputs") or {}, request, rt), "params": _swap(t.get("params") or {}, request, rt)}
        for t in copy.deepcopy(ans.get("tasks") or [])
    ]
    return out


def adapt(stored: dict[str, Any], request: str) -> dict[str, Any]:
    """A stored plan made ready for the new request: its own title and specification, nothing else of the old one."""
    first = next((ln.strip() for ln in str(request).splitlines() if ln.strip()), "request")
    return {**copy.deepcopy(stored), "title": first[:90], "spec": str(request)[:1500], "acceptance": [], "unknowns": [], "subgoals": []}


def _load(store: Any) -> list[dict[str, Any]]:
    d = store.meta_get(KEY, None)
    return d if isinstance(d, list) else []


def _trusted(e: dict[str, Any]) -> bool:
    ok, bad = int(e.get("ok", 0)), int(e.get("bad", 0))
    last = list(e.get("last") or [])[-2:]
    return ok >= 1 and ok / (ok + bad) >= MIN_RATE and last != [False, False]


def find(store: Any, request: str, n_attach: int = 0) -> dict[str, Any] | None:
    """The best trusted plan for a similar request, or None (then the model plans)."""
    try:
        t = tokens(request)
        if len(t) < MIN_TOKENS:
            return None
        best, score = None, MIN_SIMILARITY
        for e in _load(store):
            s = similarity(t, frozenset(e.get("tokens") or []))
            if s >= score and _trusted(e) and int(e.get("attach", 0)) == n_attach:
                best, score = e, s
        return copy.deepcopy(best) if best else None
    except Exception:  # noqa: BLE001
        return None


def remember(store: Any, request: str, ans: dict[str, Any], ticket_id: str, reused: str | None = None, n_attach: int = 0) -> str | None:
    """An accepted plan: a new record, or one more use of the plan that was reused. Never raises."""
    try:
        rows = _load(store)
        if reused:
            for e in rows:
                if e["id"] == reused:
                    e["uses"] = int(e.get("uses", 0)) + 1
                    break
            store.meta_set(KEY, rows)
            store.meta_set(USED + ticket_id, reused)
            return reused
        t = tokens(request)
        if len(t) < MIN_TOKENS or ans.get("question"):
            return None
        eid = f"pm_{int(time.time() * 1000)}"
        rows.append({"id": eid, "t": time.time(), "tokens": sorted(t), "ans": generalise(ans, request), "attach": n_attach, "ok": 0, "bad": 0, "last": [], "uses": 1})
        store.meta_set(KEY, rows[-KEEP:])
        store.meta_set(USED + ticket_id, eid)
        return eid
    except Exception:  # noqa: BLE001
        return None


def outcome(store: Any, ticket_id: str, ok: bool) -> str | None:
    """The ticket ended: score the plan it ran on. Returns the entry id."""
    try:
        eid = store.meta_get(USED + ticket_id, None)
        if not eid:
            return None
        rows = _load(store)
        for e in rows:
            if e["id"] == eid:
                e["ok" if ok else "bad"] = int(e.get("ok" if ok else "bad", 0)) + 1
                e["last"] = [*(e.get("last") or []), bool(ok)][-6:]
        store.meta_set(KEY, rows)
        store.meta_set(USED + ticket_id, None)  # scored once
        return eid
    except Exception:  # noqa: BLE001
        return None


def rejected(store: Any, entry_id: str) -> None:
    """A reused plan the factory refused: counts as a failure at once."""
    try:
        rows = _load(store)
        for e in rows:
            if e["id"] == entry_id:
                e["bad"] = int(e.get("bad", 0)) + 1
                e["last"] = [*(e.get("last") or []), False][-6:]
        store.meta_set(KEY, rows)
    except Exception:  # noqa: BLE001
        pass


def subscribe(u: Any) -> Any:
    def on_event(ev: Any) -> None:
        to = str(ev.data.get("to"))
        if ev.type == "ticket.status" and to in ("done", "failed") and ev.ticket_id:
            # 'done' is not proof: the outcome the factory measured decides (verified/succeeded = it worked)
            try:
                from . import outcome as outcomes

                res = outcomes.for_ticket(u.store, ev.ticket_id).get("outcome")
            except Exception:  # noqa: BLE001
                res = None
            if res in ("verified", "succeeded"):
                outcome(u.store, ev.ticket_id, True)
            elif res in ("failed", "produced", "executed", "empty") or to == "failed":
                outcome(u.store, ev.ticket_id, False)

    return u.bus.subscribe(on_event, "ticket.status")


def stats(store: Any) -> dict[str, Any]:
    rows = _load(store)
    return {"plans": len(rows), "trusted": sum(1 for e in rows if _trusted(e)), "uses": sum(int(e.get("uses", 0)) for e in rows)}
