"""deliver.package: assemble the usable result of a ticket into one versioned delivery.

The delivery holds the latest version of every artifact under the given prefixes (default: the
project and the verified results), a manifest describing where each file comes from, and is exported
to <deliveries_dir>/<ticket-slug>/v<N>/ so the user finds it outside the platform.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path

from ..adapters.base import AdapterError, Result, RunContext
from ..contracts import Artifact, Ticket

ACCEPTED_STATES = {"validated", "accepted"}


def latest_under(store, ticket_id: str, prefixes) -> dict[str, Artifact]:
    """Latest version of every artifact of the ticket that sits under one of the prefixes."""
    latest: dict[str, Artifact] = {}
    for a in store.find(Artifact, ticket_id=ticket_id):
        if any(a.name == p or a.name.startswith(p + "/") for p in prefixes) and (
            a.name not in latest or a.version > latest[a.name].version
        ):
            latest[a.name] = a
    return latest


def uncontrolled(artifacts) -> list[tuple[str, str]]:
    """(name, control_state) of the artifacts that no accepted inspection covers yet."""
    return [
        (a.name, str(a.metadata.get("control_state") or "uninspected"))
        for a in artifacts
        if str(a.metadata.get("control_state") or "uninspected") not in ACCEPTED_STATES
    ]


def package(ctx: RunContext) -> Result:
    prefixes = ctx.params.get("include", ["app", "result"])
    store = ctx.artifacts.store
    ticket = store.get(Ticket, ctx.task.ticket_id)
    latest = latest_under(store, ctx.task.ticket_id, prefixes)
    if not latest:
        raise AdapterError(f"nothing to deliver under {prefixes}")
    from ..filetype import invalid_artifact_reason

    bad = [why for a in latest.values() if (why := invalid_artifact_reason(ctx.artifacts, a))]
    if bad:
        raise AdapterError("delivery blocked: fichiers invalides : " + " ; ".join(bad[:5]) + " (un fichier dont le contenu n'est pas celui de son extension n'est jamais livré)")
    pending = uncontrolled(latest.values())
    if pending:
        details = ", ".join(f"{name}={state}" for name, state in pending)
        bad = [f"{a.name}: {a.metadata.get('rejected_reason')}" for a in latest.values() if a.metadata.get("rejected_reason")]
        if bad:
            details += " (fichiers invalides : " + " ; ".join(bad[:3]) + ")"
        inspected = any(state == "inspected" for _, state in pending)
        advice = (
            "Inspection already ran but did not accept these artifacts: fix the defects reported by the review, then retry."
            if inspected else
            "Run the applicable technical/functional/visual inspection first."
        )
        raise AdapterError(
            "delivery blocked: relevant artifacts lack an accepted quality control: "
            f"{details}. {advice}"
        )
    buf = io.BytesIO()
    manifest = {"ticket": ticket.title if ticket else ctx.task.ticket_id, "ticket_id": ctx.task.ticket_id, "files": []}
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, a in sorted(latest.items()):
            z.write(ctx.artifacts.path(a), name)
            manifest["files"].append({"path": name, "version": a.version, "sha256": a.sha256, "artifact": a.id})
        z.writestr("DELIVERY.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    slug = re.sub(r"[^\w-]+", "-", (ticket.title if ticket else ctx.task.ticket_id).lower()).strip("-")[:60] or "delivery"
    art = ctx.save_bytes("delivery.zip", buf.getvalue(), filename=f"{slug}.zip", kind="file", mime="application/zip")
    out = {"artifact": art.id, "version": art.version, "files": len(latest)}
    deliveries = getattr(ctx.settings, "deliveries_dir", None)
    if deliveries:
        dest = Path(deliveries) / slug / f"v{art.version}"
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as z:
            z.extractall(dest)
        out["folder"] = str(dest)
    return Result(outputs=out)
