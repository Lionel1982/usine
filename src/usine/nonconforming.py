"""A production that ran out of corrections is "non conforme": the best result stays visible and recoverable with its
defects written down, and it never counts as a delivery (no delivery.zip, the ticket is failed, never done).

Nothing here weakens a control: the files are NOT validated, they are kept in ``non_conforme/best-result.zip`` (a name no
package or delivery proof reads) next to ``DEFECTS.md``.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from typing import Any

from . import lifecycle as LC
from .contracts import Artifact, Task, TaskStatus

BUNDLE = "non_conforme/best-result.zip"
QUEUE_KEY = "nonconforme.queue"


def scope_fingerprint(artifacts: list[Artifact]) -> str:
    """What a retry could change: the latest version of each file and its control state."""
    rows = sorted((a.name, a.version, LC.state_of(a.metadata)) for a in LC.latest_versions(artifacts))
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:16]


def last_verdict(tasks: list[Task]) -> Task | None:
    done = [x for x in tasks if x.capability == "review.verdict" and x.status == TaskStatus.SUCCEEDED]
    return max(done, key=lambda x: (int((x.outputs or {}).get("round") or 0), x.updated_at)) if done else None


def defects_of(tasks: list[Task]) -> list[str]:
    v = last_verdict(tasks)
    out = (v.outputs or {}) if v else {}
    lines = []
    for d in out.get("upheld") or []:
        lines.append(str(d.get("text") or d.get("reason") or d) if isinstance(d, dict) else str(d))
    return [x[:400] for x in lines if x][:12]


def reason_text(tasks: list[Task]) -> str:
    v = last_verdict(tasks)
    decision = (v.outputs or {}).get("decision") if v else None
    defects = defects_of(tasks)
    base = "non conforme : packaging toujours refusé après contrôle qualité, budget de corrections épuisé, meilleur résultat conservé (non_conforme/best-result.zip)"
    if decision:
        base += f", verdict {decision}"
    return base + (" ; défauts : " + " | ".join(defects[:3]) if defects else "")


def best_versions(artifacts: list[Artifact], prefixes: list[str]) -> list[Artifact]:
    """Per file: the latest validated version when there is one, else the latest version."""
    by_name: dict[str, list[Artifact]] = {}
    for a in artifacts:
        if a.metadata.get("deleted") or a.name == "delivery.zip" or a.name.startswith("non_conforme/"):
            continue
        if any(a.name == p or a.name.startswith(p + "/") for p in prefixes):
            by_name.setdefault(a.name, []).append(a)
    best = []
    for versions in by_name.values():
        versions.sort(key=lambda a: a.version)
        ok = [a for a in versions if LC.state_of(a.metadata) in (LC.VALIDATED, LC.ACCEPTED)]
        best.append((ok or versions)[-1])
    return sorted(best, key=lambda a: a.name)


def build_bundle(artifact_store: Any, ticket_title: str, artifacts: list[Artifact], tasks: list[Task], prefixes: list[str]) -> tuple[bytes, dict[str, Any]]:
    chosen = best_versions(artifacts, prefixes)
    files = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for a in chosen:
            path = artifact_store.path(a)
            if path.is_file():
                z.write(path, a.name)
            files.append({"path": a.name, "version": a.version, "state": LC.state_of(a.metadata), "sha256": a.sha256,
                          "present": path.is_file()})
        defects = defects_of(tasks)
        md = [f"# Résultat NON CONFORME : {ticket_title}", "",
              "Ce n'est PAS une livraison : le contrôle qualité ne l'a pas accepté et le budget de corrections est épuisé.",
              "Les fichiers sont le meilleur résultat obtenu, conservés pour être regardés ou repris à la main.", "",
              "## Défauts retenus par le dernier verdict", *([f"- {d}" for d in defects] or ["- (aucun défaut détaillé enregistré)"]), "",
              "## Fichiers", *[f"- {f['path']} (v{f['version']}, état : {f['state']})" for f in files]]
        z.writestr("DEFECTS.md", "\n".join(md))
        z.writestr("MANIFEST.json", json.dumps({"conforme": False, "files": files, "defects": defects}, ensure_ascii=False, indent=2))
    return buf.getvalue(), {"files": len(files), "defects": len(defects)}
