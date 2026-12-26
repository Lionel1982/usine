"""Outcome of a production: execution, deliverable, verification and success are four different facts.

A ticket in the `done` state only means that the factory ran every step it planned. It says nothing about
whether a deliverable exists, was checked, or answers the brief (case B10M04, 23/12: `done` with 5 criteria
out of 31 satisfied and a video unrelated to the request). This module derives, from facts already stored
(ticket state, artifacts, Progress Ledger, review verdict), one explicit outcome per ticket. Nothing is
written to the database and no ticket state changes, so every existing ticket gets an outcome at once.

    in_progress  the ticket is not finished (draft, active, paused, waiting for a decision)
    executed     execution finished, but no deliverable file was produced
    produced     a deliverable exists, nothing proves it is right
    verified     the deliverable was inspected or validated, but the brief is not demonstrated
    succeeded    the deliverable is verified, every required criterion is satisfied with evidence and the
                 review accepted it without upheld blocks: the only outcome that may be called a success
    failed       the ticket failed, or it finished with an empty deliverable, a refused review or a result
                 that satisfies less than half of the required criteria (off brief)
    cancelled    stopped by a person
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

IN_PROGRESS, EXECUTED, PRODUCED, VERIFIED, SUCCEEDED, FAILED, CANCELLED = (
    "in_progress", "executed", "produced", "verified", "succeeded", "failed", "cancelled",
)
OUTCOMES = (IN_PROGRESS, EXECUTED, PRODUCED, VERIFIED, SUCCEEDED, FAILED, CANCELLED)

LABELS_FR = {
    IN_PROGRESS: "en cours", EXECUTED: "exécution terminée", PRODUCED: "livrable produit",
    VERIFIED: "livrable vérifié", SUCCEEDED: "production réussie", FAILED: "production échouée", CANCELLED: "annulé",
}

# A finished ticket whose required criteria are satisfied below this share is off brief, not "almost there".
OFF_BRIEF_RATIO = 0.5
INSPECTED_STATES = ("inspected", "validated", "accepted")

# Files the factory writes about a production; they are not what the person asked for.
_INTERNAL_PREFIXES = ("product/", "goal/", "progress/", "planning_", "non_conforme/")


def is_deliverable(name: str) -> bool:
    n = str(name or "")
    return bool(n) and not n.startswith(_INTERNAL_PREFIXES)


def deliverable_facts(artifacts: Iterable[Any]) -> dict[str, int]:
    """Count the real files of a ticket: non-empty, empty, and those a control inspected or validated."""
    produced = empty = verified = invalid = 0
    for a in artifacts:
        if not is_deliverable(getattr(a, "name", "")):
            continue
        if str((getattr(a, "metadata", None) or {}).get("control_state") or "") == "rejected":
            invalid += 1  # not the format its extension announces: never a produced deliverable
            continue
        if int(getattr(a, "size_bytes", 0) or 0) <= 0:
            empty += 1
            continue
        produced += 1
        if str((getattr(a, "metadata", None) or {}).get("control_state") or "") in INSPECTED_STATES:
            verified += 1
    facts = {"produced": produced, "empty": empty, "verified": verified}
    if invalid:
        facts["invalid"] = invalid
    return facts


def classify(
    status: str, *, deliverables: dict[str, int], criteria_evaluable: bool = False, required_total: int = 0,
    required_satisfied: int = 0, criteria_met: bool = False, review_decision: str | None = None,
    upheld_blocks: int = 0,
    owner_accepted: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pure decision. Returns {"outcome", "label", "reason", "success"}; success is True only for `succeeded`."""
    status = str(getattr(status, "value", status))

    def out(code: str, reason: str) -> dict[str, Any]:
        return {"outcome": code, "label": LABELS_FR[code], "reason": reason, "success": code == SUCCEEDED}

    if status == "cancelled":
        return out(CANCELLED, "annulé par une personne")
    if status == "failed":
        return out(FAILED, _GENERIC_FAILED)
    if status == "interrupted":
        return out(IN_PROGRESS, "interrompu : une personne a annulé une étape, rien n'a échoué ; reprendre l'étape ou continuer")
    if status != "done":
        return out(IN_PROGRESS, f"statut {status}")
    produced, empty = deliverables.get("produced", 0), deliverables.get("empty", 0)
    if deliverables.get("invalid", 0):
        return out(FAILED, f"fichiers invalides : {deliverables['invalid']} fichier(s) livrable(s) dont le contenu n'est pas celui de l'extension")
    if produced == 0 and empty:
        return out(FAILED, f"livrable vide ({empty} fichier(s) de 0 octet)")
    if owner_accepted and produced > 0:
        # the owner's recorded decision (owner_acceptance.py): a success that carries its reserves, never a silent one
        res = out(SUCCEEDED, "accept\u00e9 par le propri\u00e9taire avec r\u00e9serve" + (f" : {len(owner_accepted.get('reserves') or [])} r\u00e9serve(s) not\u00e9e(s)" if owner_accepted.get("reserves") else ""))
        res["with_reserve"] = True
        return res
    if review_decision in ("rejected", "redo"):
        return out(FAILED, "la revue refuse le livrable")
    if criteria_evaluable and required_total and required_satisfied / required_total < OFF_BRIEF_RATIO:
        return out(FAILED, f"hors brief : {required_satisfied} critère(s) requis sur {required_total} satisfaits")
    if produced == 0:
        return out(EXECUTED, "terminé sans aucun fichier livrable")
    review_accepted = review_decision == "accepted" and not upheld_blocks
    if deliverables.get("verified", 0) and criteria_met and review_accepted:
        return out(SUCCEEDED, f"tous les critères requis sont prouvés ({required_satisfied}/{required_total}) et la revue accepte")
    if deliverables.get("verified", 0):
        if not criteria_evaluable:
            why = "critères non évaluables (pas de Progress Ledger)"
        elif not criteria_met:
            why = f"brief non démontré : {required_satisfied}/{required_total} critères requis satisfaits"
        else:
            why = f"revue qualité non acceptée ({upheld_blocks} blocage(s) retenu(s))" if upheld_blocks else "revue qualité non acceptée"
        return out(VERIFIED, why)
    return out(PRODUCED, "aucun contrôle n'a inspecté le livrable")


_RANK = {FAILED: 0, IN_PROGRESS: 1, EXECUTED: 2, PRODUCED: 3, VERIFIED: 4, SUCCEEDED: 5}


def combine(children: list[dict[str, Any]], own: dict[str, Any]) -> dict[str, Any]:
    """A split request is as successful as its weakest finished child; the parent's own `done` proves nothing."""
    live = [c for c in children if c.get("outcome") != CANCELLED]
    if not live:
        return own
    if own.get("outcome") in (IN_PROGRESS, CANCELLED, FAILED):
        return own
    weakest = min(live, key=lambda c: _RANK.get(c.get("outcome"), 1))
    code = weakest["outcome"]
    done = sum(1 for c in live if c.get("outcome") == SUCCEEDED)
    return {"outcome": code, "label": LABELS_FR[code], "success": code == SUCCEEDED,
            "reason": f"{done}/{len(live)} sous-tickets réussis ; le plus faible : {weakest.get('reason') or LABELS_FR[code]}"}


_GENERIC_FAILED = "une étape ne peut plus avancer"


def _failure_reason(store: Any, ticket_id: str) -> str:
    """The reason carried by the last `ticket.status -> failed` event of the ticket ('' when there is none)."""
    try:
        events = store.events(ticket_id=ticket_id, limit=100000, type="ticket.status")
    except Exception:
        return ""
    for e in reversed(events):
        data = e.data or {}
        if e.type == "ticket.status" and str(getattr(data.get("to"), "value", data.get("to"))) == "failed":
            return str(data.get("reason") or "").strip()[:300]
    return ""


def _owner(store: Any, ticket_id: str) -> dict[str, Any] | None:
    try:
        from . import owner_acceptance

        return owner_acceptance.get(store, ticket_id)
    except Exception:
        return None


def for_ticket(store: Any, ticket_id: str, _seen: frozenset[str] = frozenset()) -> dict[str, Any]:
    """Light, read-only outcome of one ticket (and of its children when the request was split)."""
    from . import meta, review
    from .contracts import Artifact, Ticket

    ticket = store.get(Ticket, ticket_id)
    if ticket is None:
        return {"outcome": IN_PROGRESS, "label": LABELS_FR[IN_PROGRESS], "reason": "ticket inconnu", "success": False}
    status = str(getattr(ticket.status, "value", ticket.status))
    progress = meta.load_progress(store, ticket_id)
    rows = [c for c in ((progress or {}).get("criteria") or []) if isinstance(c, dict) and c.get("required", True)]
    satisfied = [c for c in rows if c.get("status") == "satisfied"]
    met = bool(progress and rows and len(satisfied) == len(rows) and progress.get("criteria_all_satisfied")
               and all(c.get("evidence_ids") for c in satisfied))
    try:
        state = review.view(store, ticket_id) or {}
    except Exception:
        state = {}
    verdicts = [v for v in state.get("verdicts") or [] if isinstance(v, dict) and v.get("status") == "succeeded"]
    last = max(verdicts, key=lambda v: int(v.get("round") or 0)) if verdicts else {}
    result = classify(
        status, deliverables=deliverable_facts(store.find(Artifact, ticket_id=ticket_id)),
        criteria_evaluable=progress is not None, required_total=len(rows), required_satisfied=len(satisfied),
        criteria_met=met, review_decision=last.get("decision"), upheld_blocks=len(last.get("upheld") or []),
        owner_accepted=_owner(store, ticket_id),
    )
    if result.get("outcome") == FAILED and result.get("reason") == _GENERIC_FAILED:
        why = _failure_reason(store, ticket_id)  # 23/12: the page must say WHY (the last ticket.status -> failed reason)
        if why:
            result = {**result, "reason": why}
    if ticket_id not in _seen:
        kids = store.find(Ticket, parent_id=ticket_id)
        if kids:
            result = combine([for_ticket(store, k.id, _seen | {ticket_id}) for k in kids], result)
    return result


# What a production may teach (23/12, Opus 5.6 analysis): memory and skills used to learn from every `done` ticket, so a
# failed or merely executed production (an earlier production, an earlier production, the jellyfish loop...) was kept as a precedent to reuse.
LEARNABLE = (PRODUCED, VERIFIED, SUCCEEDED)


def teaches(store: Any, ticket_id: str) -> bool:
    """True when the factory may learn from this ticket: its outcome is a deliverable at least (produced, verified or
    succeeded). A failed, empty or merely executed production teaches nothing. If the outcome cannot be computed the
    old behaviour is kept (learning is never broken by a measuring error)."""
    try:
        return for_ticket(store, ticket_id).get("outcome") in LEARNABLE
    except Exception:  # noqa: BLE001
        return True
