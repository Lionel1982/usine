"""Read-only evidence dossier for one ticket: verification, artifacts, attempts, cost and limits."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any


def ticket_proof(store: Any, ticket_id: str, home: str | None = None) -> dict[str, Any]:
    from . import explain
    from . import production_metrics as PM
    from .contracts import Artifact

    explanation = explain.ticket_explanation(store, ticket_id, home)
    report = PM.collect(store, home=home)
    row = next((r for r in report["tickets"] if r["ticket_id"] == ticket_id), None)
    artifacts = sorted(store.find(Artifact, ticket_id=ticket_id), key=lambda a: (a.name, a.version))
    out: dict[str, Any] = {
        "schema": "usine.ticket_proof@1",
        "ticket_id": ticket_id, "title": explanation.get("title"), "status": explanation.get("status"),
        "verification": {key: row.get(key) for key in (
            "verified_done", "outcome", "outcome_label", "outcome_reason", "success", "criteria_required_total", "criteria_required_satisfied",
            "criteria_satisfied_without_evidence", "criteria_satisfied_with_unlinked_evidence",
            "review_decision", "upheld_blocks",
            "artifacts_total", "missing_artifact_references", "orphan_artifacts",
        )} if row else {},
        "warnings": row.get("warnings", []) if row else [],
        "unknowns": explanation.get("unknowns", []), "acceptance": explanation.get("acceptance", []),
        "pattern": explanation.get("pattern", {}), "planning": explanation.get("planning", {}),
        "agents": explanation.get("agents", []), "steps": explanation.get("steps", []),
        "criteria": explanation.get("criteria", []), "improvements": explanation.get("improvements", {}),
        "artifacts": [{"id": a.id, "name": a.name, "version": a.version, "task_id": a.task_id,
                       "sha256": a.sha256, "size_bytes": a.size_bytes} for a in artifacts],
        "delivery": None,
    }
    deliveries = [a for a in artifacts if a.name == "delivery.zip"]
    if deliveries:
        latest = max(deliveries, key=lambda a: a.version)
        delivery: dict[str, Any] = {"artifact_id": latest.id, "version": latest.version,
                                    "readable": False, "files": 0, "entries": []}
        out["delivery"] = delivery
        manifest = None
        if home:
            try:
                with zipfile.ZipFile(Path(home) / "artifacts" / latest.path) as archive:
                    manifest = json.loads(archive.read("DELIVERY.json"))
            except Exception as exc:  # an old or damaged archive is visible, never silently trusted
                delivery["error"] = str(exc)[:300]
        else:
            delivery["error"] = "home unavailable: delivery manifest not read"
        if isinstance(manifest, dict):
            files = [f for f in (manifest.get("files") or []) if isinstance(f, dict)]
            artifact_ids = {str(f.get("artifact") or "") for f in files}
            paths = {str(f.get("path") or "") for f in files}
            delivery.update({"readable": True, "files": len(files), "entries": files})
            for art in out["artifacts"]:
                art["in_delivery"] = art["id"] in artifact_ids
            missing_for_criteria = []
            for criterion in out["criteria"]:
                names = list(criterion.get("artifacts") or [])
                criterion["delivered_artifacts"] = [name for name in names if name in paths]
                criterion["artifacts_not_delivered"] = [name for name in names if name not in paths]
                missing_for_criteria.extend(criterion["artifacts_not_delivered"])
            if missing_for_criteria:
                out["warnings"] = list(dict.fromkeys([*(out.get("warnings") or []), "criterion_artifact_not_delivered"]))
    return out
