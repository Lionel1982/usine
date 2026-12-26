"""A factual README.md for a production whose request names one (figurines FIG09, FIG17, FIG18: no step wrote it, so review and
delivery refused the ticket).

The README is written by the factory from facts it holds, never by a model: the request as it was asked, the steps that ran, the
files with their version and hash, and the controls already rendered. It states that it is not a quality verdict. It is written
before the judge looks (review.panel), so the judge, then the packaging, see it like any other file. It never turns a failed or
non-conforming production into a success: it only reports.
"""

from __future__ import annotations

import re
from typing import Any

from . import lifecycle as LC
from .contracts import Artifact, Request, Task, TaskStatus, Ticket

README_NAME = "result/README.md"
_ASKS_README = re.compile(r"(?<![\w/.-])README\.md\b", re.I)
_SKIP = ("product/", "inputs/", "discovered/", "non_conforme/", "preuves/", "attempts/", "goal/", "progress/")


def requested(store: Any, ticket_id: str) -> bool:
    """The request (goal, spec, title or the owner's words) names a README."""
    t = store.get(Ticket, ticket_id)
    if t is None:
        return False
    req = store.get(Request, t.request_id) if t.request_id else None
    text = " ".join(str(x or "") for x in (t.goal, t.spec, t.title, getattr(req, "text", "")))
    return bool(_ASKS_README.search(text))


def _latest_files(store: Any, ticket_id: str) -> list[Artifact]:
    found = [a for a in store.find(Artifact, ticket_id=ticket_id)
             if not a.metadata.get("deleted") and not a.name.startswith(_SKIP) and a.name != "delivery.zip"
             and not a.name.lower().rsplit("/", 1)[-1].startswith("readme")]
    return sorted(LC.latest_versions(found), key=lambda a: a.name)


def build(store: Any, ticket_id: str) -> str:
    t = store.require(Ticket, ticket_id)
    req = store.get(Request, t.request_id) if t.request_id else None
    asked = (getattr(req, "text", "") or t.goal or t.spec or t.title or "").strip()
    tasks = sorted((x for x in store.find(Task, ticket_id=ticket_id)), key=lambda x: x.created_at)
    steps = [x for x in tasks if x.status == TaskStatus.SUCCEEDED and not x.capability.startswith(("review.", "plan.", "deliver."))]
    verdicts = sorted((x for x in tasks if x.capability == "review.verdict" and x.status == TaskStatus.SUCCEEDED),
                      key=lambda x: int((x.outputs or {}).get("round") or 0))
    files = _latest_files(store, ticket_id)
    out = [f"# {t.title}", "", "Ce fichier est écrit par l'usine à partir de faits mesurés. Ce n'est pas un verdict de qualité.", "",
           "## Demande", "", asked[:3000] or "(demande non enregistrée)", "", "## Étapes exécutées", ""]
    out += [f"- {x.title} ({x.capability})" for x in steps] or ["- aucune étape de fabrication terminée"]
    out += ["", "## Fichiers produits", ""]
    out += [f"- {a.name} : version {a.version}, {a.size_bytes} octets, sha256 {a.sha256[:12]}" for a in files] or ["- aucun fichier"]
    out += ["", "## Contrôles déjà rendus", ""]
    for v in verdicts:
        o = v.outputs or {}
        upheld = [str(d.get("text") or d)[:160] for d in (o.get("upheld") or []) if isinstance(d, (dict, str))]
        out.append(f"- tour {o.get('round', '?')} : décision « {o.get('decision', '?')} »"
                   + (f", défauts retenus : {' ; '.join(upheld[:5])}" if upheld else ", aucun défaut retenu"))
    if not verdicts:
        out.append("- aucun verdict rendu avant la rédaction de ce fichier")
    out += ["", "## États de contrôle des fichiers", ""]
    out += [f"- {a.name} : {LC.state_of(a.metadata)}" for a in files] or ["- aucun fichier"]
    return "\n".join(out) + "\n"


def ensure(artifacts: Any, ticket_id: str) -> Artifact | None:
    """Write result/README.md when the request names one and none exists, or when the facts changed. Idempotent: the same facts
    never create a new version."""
    store = artifacts.store
    if not requested(store, ticket_id):
        return None
    for a in store.find(Artifact, ticket_id=ticket_id):
        low = a.name.lower()
        if low.rsplit("/", 1)[-1].startswith("readme") and a.name != README_NAME and not a.metadata.get("deleted"):
            return None  # a README was produced by a step: never overwritten
    text = build(store, ticket_id)
    have = artifacts.latest(ticket_id, README_NAME)
    if have is not None:
        try:
            if artifacts.read_text(have) == text:
                return have
        except OSError:
            pass
    return artifacts.put_text(README_NAME, text, filename="README.md", ticket_id=ticket_id, kind="text", mime="text/markdown",
                              metadata={"written_by": "usine", "factual": True})
