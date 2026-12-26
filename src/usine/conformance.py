"""PLAN-005 / FIAB-001 — conformité par critère et par domaine, adossée à des preuves réelles.

A criterion is never satisfied because a model says so, nor because the ticket is ``done``.
For a criterion that comes from the Product Blueprint it is satisfied only when:

* the global delivery gate passes (ticket done, delivery archive validated, review accepted, no
  upheld block);
* at least one task of the plan is explicitly linked to the criterion
  (the blueprint criterion id is in ``task.criterion_ids``);
* no linked task failed;
* at least one linked succeeded task produced a real artefact that still exists on disk and that
  has been inspected, validated or accepted.

Every refusal carries a precise reason. A criterion that is not backed by such a proof stays
``unsatisfied``: the absence of proof is never turned into a success.

Historical criteria that are not attached to a blueprint criterion (ticket acceptance from an
older ledger, fallback criterion) keep the former global rule: the delivery gate is the only
judge available for them. They are reported with ``evidence_rule = "global"`` so a reader can
tell them apart.
"""

from __future__ import annotations

import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

SCHEMA = "usine.conformance@1"

# The requirement domains the Planner is asked to use. A interactive game is the reference
# case of PLAN-005 (scenes, transitions, movement, interaction, inventory, dialogue, puzzle,
# progression, resolution). Other productions use the generic domains.
DOMAINS = (
    "functional", "content", "interface", "visual", "audio", "quality", "performance",
    "security", "accessibility", "acceptance", "assets_validated",
    # game / interactive production
    "scene", "transition", "movement", "interaction", "inventory", "dialogue", "puzzle",
    "progression", "resolution",
    # anything else the model legitimately names
    "other",
)

_ALIASES = {
    # generic
    "fonctionnel": "functional", "fonctionnelle": "functional", "functional": "functional",
    "functionnel": "functional", "feature": "functional", "fonctionnalite": "functional",
    "contenu": "content", "content": "content", "texte": "content", "text": "content",
    "interface": "interface", "ui": "interface", "ux": "interface", "ergonomie": "interface",
    "visuel": "visual", "visual": "visual", "visuelle": "visual", "graphique": "visual",
    "audio": "audio", "son": "audio", "sonore": "audio", "voice": "audio", "voix": "audio",
    "qualite": "quality", "quality": "quality", "artistique": "quality", "artistic": "quality",
    "performance": "performance", "perf": "performance", "ressources": "performance",
    "securite": "security", "security": "security", "sureté": "security",
    "accessibilite": "accessibility", "accessibility": "accessibility",
    "acceptation": "acceptance", "acceptance": "acceptance", "acceptancecriteria": "acceptance",
    "assets_validated": "assets_validated", "assets": "assets_validated", "asset": "assets_validated",
    "ressource": "assets_validated", "ressources_requises": "assets_validated",
    # game / interactive production — the PLAN-005 reference walkthrough
    "scene": "scene", "scenes": "scene", "scene_interactive": "scene",
    "transition": "transition", "transitions": "transition", "enchainement": "transition",
    "deplacement": "movement", "movement": "movement", "mouvement": "movement", "navigation": "movement",
    "interaction": "interaction", "interactions": "interaction", "action": "interaction",
    "inventaire": "inventory", "inventory": "inventory", "objets": "inventory",
    "dialogue": "dialogue", "dialogues": "dialogue", "conversation": "dialogue",
    "enigme": "puzzle", "enigmes": "puzzle", "puzzle": "puzzle", "puzzles": "puzzle",
    "progression": "progression", "avancement": "progression",
    "resolution": "resolution", "resolution_finale": "resolution", "fin": "resolution", "ending": "resolution",
    "autre": "other", "other": "other", "divers": "other", "misc": "other",
}


def fold(value: Any) -> str:
    """Lower-case ASCII form used to compare domain names."""
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")
    return text.strip().lower()


def normalise_domain(value: Any, fallback: Any = "") -> str:
    """Canonical requirement domain.

    A known name (in French or English) is mapped to the vocabulary above. An unknown but
    non-empty name is kept as a cleaned slug rather than silently forced into a bucket: the
    report must show what the Planner really wrote. Empty input falls back to the criterion
    kind, then to ``other``.
    """
    raw = fold(value)
    if not raw:
        raw = fold(fallback)
    raw = "_".join(part for part in "".join(ch if ch.isalnum() else " " for ch in raw).split())
    if not raw:
        return "other"
    if raw in _ALIASES:
        return _ALIASES[raw]
    compact = raw.replace("_", "")
    if compact in _ALIASES:
        return _ALIASES[compact]
    return raw


# Pure orchestration capabilities never count as a proof of a content criterion, even when the
# Planner attached the criterion id to them: packaging a zip or asking for a plan does not prove
# anything about the requested product.
_PROOF_EXCLUDED = {"plan.request", "plan.decompose", "deliver.package"}
_PROOF_STATES = {"inspected", "validated", "accepted"}


def _status(task: Any) -> str:
    status = getattr(task, "status", "")
    return str(getattr(status, "value", status))


def _capability(task: Any) -> str:
    return str(getattr(task, "capability", "") or "")


def _task_id(task: Any) -> str:
    return str(getattr(task, "id", "") or "")


def assess(
    criteria: Iterable[dict[str, Any]],
    tasks: Iterable[Any],
    artifact_states: Iterable[dict[str, Any]],
    *,
    general_ok: bool,
    general_reason: str = "",
    general_evidence: Iterable[str] | None = None,
    preset: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assess every success criterion and summarise conformity by requirement domain.

    ``artifact_states`` contains the ticket artefacts as plain dictionaries with at least
    ``id``, ``task_id``, ``exists`` and ``control_state``. Only the artefacts that are real on
    disk and inspected (or better) can serve as proof.
    """
    criteria = [dict(c) for c in (criteria or []) if isinstance(c, dict)]
    tasks = list(tasks or [])
    artifacts = [dict(a) for a in (artifact_states or []) if isinstance(a, dict)]
    preset = preset or {}
    general_evidence = [str(x) for x in (general_evidence or []) if x]
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for art in artifacts:
        if art.get("task_id"):
            by_task[str(art["task_id"])].append(art)

    assessed: list[dict[str, Any]] = []
    for criterion in criteria:
        row = dict(criterion)
        cid = str(criterion.get("id") or "")
        kind = str(criterion.get("type") or criterion.get("kind") or "")
        row["domain"] = normalise_domain(criterion.get("domain"), kind or "other")

        if cid in preset:
            verdict = dict(preset[cid])
            row.update(verdict)
            assessed.append(row)
            continue

        bp_id = str(criterion.get("blueprint_criterion_id") or "")
        if not bp_id:
            # Historical / ticket-level criterion: the global delivery gate is the only judge.
            row["evidence_rule"] = "global"
            row["proof_task_ids"] = []
            if general_ok:
                row.update({"status": "satisfied", "reason": general_reason or "porte de livraison acceptée",
                            "evidence_ids": general_evidence})
            else:
                row.update({"status": "unsatisfied",
                            "reason": general_reason or "preuves insuffisantes pour déclarer le critère satisfait",
                            "evidence_ids": []})
            assessed.append(row)
            continue

        linked = [t for t in tasks if bp_id in (getattr(t, "criterion_ids", None) or [])]
        linked_ids = [_task_id(t) for t in linked]
        succeeded = [t for t in linked if _status(t) == "succeeded"]
        failed = [t for t in linked if _status(t) == "failed"]
        usable = [t for t in succeeded if _capability(t) not in _PROOF_EXCLUDED and not _capability(t).startswith("plan.")]
        proof_artifacts: list[dict[str, Any]] = []
        for task in usable:
            proof_artifacts.extend(a for a in by_task.get(_task_id(task), []) if a.get("exists") and a.get("control_state") in _PROOF_STATES)
        evidence_ids = [str(a["id"]) for a in proof_artifacts if a.get("id")]
        declared_missing = [
            str(a["id"]) for task in usable for a in by_task.get(_task_id(task), [])
            if a.get("id") and not a.get("exists")
        ]
        row["evidence_rule"] = "criterion"
        row["proof_task_ids"] = linked_ids
        row["evidence_ids"] = []

        if not general_ok:
            reason = general_reason or "la porte de livraison n'est pas acceptée"
        elif failed:
            reason = "tâche liée en échec : " + ", ".join(f"{_task_id(t)} ({_capability(t)})" for t in failed[:4])
        elif not linked:
            reason = "aucune tâche du plan ne référence ce critère (criterion_ids)"
        elif not succeeded:
            reason = "aucune tâche liée n'a réussi"
        elif not usable:
            reason = "seules des tâches d'orchestration sont liées à ce critère ; aucune preuve de contenu"
        elif declared_missing and not proof_artifacts:
            reason = "preuve introuvable sur disque : " + ", ".join(declared_missing[:6])
        elif not proof_artifacts:
            reason = "aucune preuve inspectée produite par une tâche liée (artefact absent, non inspecté ou non validé)"
        else:
            reason = "preuve réelle produite par une tâche liée et inspectée : " + ", ".join(
                f"{a.get('name') or a.get('id')} (v{a.get('version', 1)} {a.get('control_state')})" for a in proof_artifacts[:6]
            )

        satisfied = general_ok and not failed and bool(usable) and bool(proof_artifacts)
        row["status"] = "satisfied" if satisfied else "unsatisfied"
        row["reason"] = reason
        row["evidence_ids"] = evidence_ids if satisfied else []
        assessed.append(row)

    by_domain: dict[str, dict[str, Any]] = {}
    unproven: list[dict[str, Any]] = []
    for row in assessed:
        if not row.get("required", True):
            continue
        domain = row["domain"]
        bucket = by_domain.setdefault(domain, {"domain": domain, "required": 0, "satisfied": 0, "unsatisfied": 0})
        bucket["required"] += 1
        if row.get("status") == "satisfied":
            bucket["satisfied"] += 1
        else:
            bucket["unsatisfied"] += 1
            unproven.append({
                "criterion_id": row.get("id", ""), "blueprint_criterion_id": row.get("blueprint_criterion_id", ""),
                "domain": domain, "text": row.get("text", ""), "reason": row.get("reason", ""),
                "evidence_rule": row.get("evidence_rule", ""),
            })
    domains = []
    for bucket in sorted(by_domain.values(), key=lambda b: (-b["required"], b["domain"])):
        bucket["rate"] = round(bucket["satisfied"] / bucket["required"], 4) if bucket["required"] else 0.0
        domains.append(bucket)
    required_total = sum(b["required"] for b in by_domain.values())
    satisfied_total = sum(b["satisfied"] for b in by_domain.values())
    return {
        "schema": SCHEMA,
        "criteria": assessed,
        "summary": {
            "schema": SCHEMA,
            "required": required_total,
            "satisfied": satisfied_total,
            "rate": round(satisfied_total / required_total, 4) if required_total else 0.0,
            "by_domain": domains,
            "unproven": unproven,
            "global_gate_ok": bool(general_ok),
            "global_gate_reason": general_reason,
        },
    }


def render_markdown(report: dict[str, Any]) -> str:
    """Readable rendering of a criterion assessment (for a CLI or a ticket view)."""
    summary = report.get("summary") or report
    lines = ["# Conformité aux exigences", "",
             f"- Critères obligatoires satisfaits : {summary.get('satisfied', 0)} / {summary.get('required', 0)}",
             f"- Taux : {float(summary.get('rate') or 0) * 100:.1f} %",
             f"- Porte de livraison : {'acceptée' if summary.get('global_gate_ok') else 'refusée'} — {summary.get('global_gate_reason', '')}", ""]
    domains = summary.get("by_domain") or []
    if domains:
        lines += ["| Domaine | Requis | Satisfaits | Taux |", "|---|---:|---:|---:|"]
        for d in domains:
            lines.append(f"| {d['domain']} | {d['required']} | {d['satisfied']} | {float(d.get('rate') or 0) * 100:.1f} % |")
        lines.append("")
    unproven = summary.get("unproven") or []
    if unproven:
        lines += ["## Critères non prouvés", ""]
        for item in unproven:
            lines.append(f"- **{item.get('criterion_id', '')}** [{item.get('domain', '')}] {item.get('text', '')} — {item.get('reason', '')}")
    else:
        lines += ["Aucun critère obligatoire non prouvé."]
    return "\n".join(lines) + "\n"
