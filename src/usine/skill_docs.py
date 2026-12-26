"""SKILL.md — versioned, progressively loaded know-how (Directive 4 / first brick).

A skill is a folder ``<home>/skills/<name>/SKILL.md``: a small metadata header (name, description,
triggers, required tools, expected artifacts) followed by Markdown instructions and examples.
The planner only reads ``summaries()`` (name + description); the body is read with ``select()``
only for the skills that were actually chosen for a task.

Self-evolution is gated: an agent can only write a *proposal* under ``<home>/skill_proposals``;
a human must call ``approve()`` before it appears in the approved library.
"""

from __future__ import annotations

import json
import re
import shutil
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class SkillDoc(BaseModel):
    name: str
    description: str
    version: int = 1
    triggers: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)  # capabilities / tools the skill needs
    artifacts: list[str] = Field(default_factory=list)  # expected result names
    status: str = "approved"
    approved_by: str = ""
    approved_at: str = ""
    source_run: str = ""
    instructions: str = ""
    examples: str = ""

    def metadata(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "version": self.version, "triggers": self.triggers, "tools": self.tools, "artifacts": self.artifacts, "status": self.status, "approved_by": self.approved_by, "approved_at": self.approved_at, "source_run": self.source_run}


_ARTIFACT_DOMAINS = {  # what a skill produces tells which kind of work it belongs to; documents, images and zips are for everyone
    "3d": {".glb", ".gltf", ".stl", ".obj", ".fbx", ".3mf", ".ply", ".blend"},
    "audio": {".wav", ".mp3", ".flac", ".ogg", ".mid", ".midi"},
    "video": {".mp4", ".webm", ".mov", ".mkv", ".avi"},
}


def bound_domains(doc: SkillDoc) -> set[str]:
    """The domains a skill is bound to: 3d / audio / video when it produces such files or uses a 3d.* tool, empty (= transversal) otherwise."""
    out: set[str] = set()
    for name in doc.artifacts:
        suffix = Path(str(name)).suffix.lower()
        out |= {dom for dom, exts in _ARTIFACT_DOMAINS.items() if suffix in exts}
    if any(str(t).startswith("3d.") for t in doc.tools):
        out.add("3d")
    return out


def _parse_scalar(raw: str) -> Any:
    raw = raw.strip()
    if raw.startswith("[") or raw.startswith("{"):
        try:
            return json.loads(raw)
        except ValueError:
            return [x.strip().strip("\"'") for x in raw.strip("[]").split(",") if x.strip()]
    if raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def parse(text: str) -> SkillDoc:
    """Parse a SKILL.md: optional front matter between --- lines, then Markdown instructions."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    meta: dict[str, Any] = {}
    body_start = 0
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is None:
            raise ValueError("SKILL.md: front matter opened with --- but never closed")
        for line in lines[1:end]:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if ":" not in line:
                raise ValueError(f"SKILL.md: invalid front matter line: {line!r}")
            key, value = line.split(":", 1)
            meta[key.strip()] = _parse_scalar(value)
        body_start = end + 1
    body = "\n".join(lines[body_start:]).strip()
    instructions, _, examples = body.partition("## Examples")
    doc = SkillDoc.model_validate({**meta, "instructions": instructions.strip(), "examples": examples.strip()})
    if not NAME_RE.match(doc.name):
        raise ValueError(f"SKILL.md: invalid skill name {doc.name!r} (lowercase letters, digits, hyphens)")
    if not doc.description.strip():
        raise ValueError("SKILL.md: a skill needs a description")
    return doc


def render(doc: SkillDoc) -> str:
    def val(v: Any) -> str:
        return json.dumps(v, ensure_ascii=False)

    lines = ["---"]
    for key in ("name", "description", "version", "triggers", "tools", "artifacts", "status", "approved_by", "approved_at", "source_run"):
        value = getattr(doc, key)
        if value not in ("", [], None):
            lines.append(f"{key}: {val(value)}")
    lines += ["---", "", doc.instructions.strip()]
    if doc.examples.strip():
        lines += ["", "## Examples", "", doc.examples.strip()]
    return "\n".join(lines) + "\n"


def library(home: str | Path) -> Path:
    return Path(home) / "skills"


def proposals(home: str | Path) -> Path:
    return Path(home) / "skill_proposals"


def history_dir(home: str | Path, name: str) -> Path:
    return Path(home) / "skill_history" / name


def _archive_current(home: str | Path, name: str, doc: SkillDoc) -> None:
    folder = history_dir(home, name)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"v{int(doc.version):04d}.md"
    if not path.exists():
        path.write_text(render(doc), encoding="utf-8")


def versions(home: str | Path, name: str) -> list[SkillDoc]:
    folder = history_dir(home, name)
    out: list[SkillDoc] = []
    if folder.is_dir():
        for path in sorted(folder.glob("v*.md")):
            try:
                out.append(_read(path))
            except (OSError, ValueError):
                continue
    current = library(home) / name / "SKILL.md"
    if current.is_file():
        try:
            out.append(_read(current))
        except (OSError, ValueError):
            pass
    return sorted(out, key=lambda d: int(d.version))


def compare_versions(home: str | Path, name: str, old: int, new: int) -> dict[str, Any]:
    by_version = {int(d.version): d for d in versions(home, name)}
    if old not in by_version or new not in by_version:
        raise KeyError(f"version {old} or {new}")
    fields = ("name", "description", "triggers", "tools", "artifacts", "instructions", "examples")
    return {"name": name, "from": old, "to": new,
            "changes": {f: {"before": getattr(by_version[old], f), "after": getattr(by_version[new], f)}
                        for f in fields if getattr(by_version[old], f) != getattr(by_version[new], f)}}


def rollback(home: str | Path, name: str, version: int, by: str) -> SkillDoc:
    """Restore an archived version as a new approved version; previous versions stay archived."""
    if not by.strip():
        raise ValueError("approver name required")
    old = next((d for d in versions(home, name) if int(d.version) == int(version)), None)
    if old is None:
        raise KeyError(f"version {version}")
    current_path = library(home) / name / "SKILL.md"
    current = _read(current_path) if current_path.is_file() else None
    if current is not None:
        _archive_current(home, name, current)
    highest = max([int(d.version) for d in versions(home, name)] or [0])
    now = datetime.now(UTC).isoformat()
    restored = old.model_copy(update={"version": highest + 1, "status": "approved", "approved_by": by.strip(), "approved_at": now})
    dest = library(home) / name / "SKILL.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(render(restored), encoding="utf-8")
    return restored


def _read(path: Path) -> SkillDoc:
    return parse(path.read_text(encoding="utf-8"))


def _from_parts(fields: dict[str, Any] | None, text: str | None) -> SkillDoc:
    if text is not None:
        return parse(text)
    if fields is None:
        raise ValueError("SKILL.md content or fields required")
    if "instructions" not in fields and "examples" not in fields and "name" not in fields:
        raise ValueError("fields must include at least name and description")
    return parse(render(SkillDoc.model_validate(fields)))


def list_all(home: str | Path) -> list[SkillDoc]:
    folder = library(home)
    out = []
    if folder.is_dir():
        for path in sorted(folder.glob("*/SKILL.md")):
            try:
                out.append(_read(path))
            except (OSError, ValueError):
                continue
    return out


def summaries(home: str | Path) -> list[dict[str, Any]]:
    """What the planner may see: name + description only, never the full instructions."""
    return [{"name": s.name, "description": s.description} for s in list_all(home) if s.status == "approved"]


def _words(text: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode("ascii")
    return {w for w in re.split(r"[^a-z0-9]+", plain) if len(w) > 2}


def rank(home: str | Path, request: str = "", *, agent_id: str = "") -> list[dict[str, Any]]:
    """SKILL-006: order approved skills by request/triggers and the selected agent's profession."""
    req = _words(request)
    profile = None
    if agent_id:
        try:
            from . import agent_profiles

            profile = agent_profiles.load_profile(home, agent_id)
        except Exception:
            profile = None
    required = set(profile.get("required_capabilities") or []) if profile else set()
    specialties = _words(" ".join(profile.get("specialties") or [])) if profile else set()
    out: list[dict[str, Any]] = []
    for doc in list_all(home):
        if doc.status != "approved":
            continue
        triggers = _words(" ".join(doc.triggers))
        body = _words(" ".join([doc.name, doc.description, " ".join(doc.triggers)]))
        score = 0.0
        why: list[str] = []
        overlap = sorted(req & triggers)
        if overlap:
            score += 4 * len(overlap)
            why.append("déclencheur : " + ", ".join(overlap[:4]))
        common = sorted(req & body)
        if common:
            score += min(2.0, 0.25 * len(common))
            why.append("demande : " + ", ".join(common[:4]))
        if required and set(doc.tools) & required:
            score += 2.0
            why.append("outils du métier : " + ", ".join(sorted(set(doc.tools) & required)))
        if specialties and (specialties & (triggers | body)):
            score += 1.0
            why.append("spécialité de l'agent")
        out.append({"name": doc.name, "description": doc.description, "score": round(score, 3), "why": "; ".join(why)})
    out.sort(key=lambda d: (-d["score"], d["name"]))
    return out


def agent_gaps(home: str | Path, agent_id: str) -> dict[str, Any]:
    """SKILL-002: which capabilities required by an agent are not covered by an approved skill."""
    from . import agent_profiles

    profile = agent_profiles.load_profile(home, agent_id)
    required = [str(x) for x in profile.get("required_capabilities") or []]
    docs = list_all(home)
    by_cap = {cap: [d.name for d in docs if cap in (d.tools or [])] for cap in required}
    missing = [cap for cap in required if not by_cap[cap]]
    return {"agent_id": agent_id, "required": required, "missing": missing,
            "covered_by": {c: by_cap[c] for c in required if by_cap[c]},
            "complete": bool(required) and not missing}


def load(home: str | Path, name: str) -> SkillDoc:
    path = library(home) / name / "SKILL.md"
    if not path.is_file():
        raise KeyError(name)
    doc = _read(path)
    if doc.status != "approved":
        raise KeyError(name)
    return doc


def select(home: str | Path, names: list[str], available_tools: set[str] | None = None) -> list[SkillDoc]:
    """Load full skill bodies only for the chosen names; refuse a skill whose required tool is absent."""
    out: list[SkillDoc] = []
    for name in names:
        doc = load(home, name)
        if available_tools is not None:
            missing = sorted(set(doc.tools) - set(available_tools))
            if missing:
                raise ValueError(f"skill {name!r} requires missing tools: {', '.join(missing)}")
        out.append(doc)
    return out


def prompt_block(docs: list[SkillDoc]) -> str:
    """Full instructions block for the selected skills only (loaded on demand)."""
    return "\n\n".join(f"## Skill: {d.name} (v{d.version})\n{d.instructions.strip()}" + (f"\n\n### Examples\n{d.examples.strip()}" if d.examples.strip() else "") for d in docs)


def propose(home: str | Path, fields: dict[str, Any] | None = None, text: str | None = None) -> SkillDoc:
    """An agent writes a *proposal*; it is never used automatically before human approval."""
    doc = _from_parts(fields, text)
    doc = doc.model_copy(update={"status": "proposed", "approved_by": "", "approved_at": ""})
    folder = proposals(home) / doc.name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(render(doc), encoding="utf-8")
    return doc


def pending(home: str | Path) -> list[SkillDoc]:
    folder = proposals(home)
    return [_read(p) for p in sorted(folder.glob("*/SKILL.md"))] if folder.is_dir() else []


def approve(home: str | Path, name: str, by: str) -> SkillDoc:
    """Human validation: move a proposal into the approved library (it becomes visible to summaries)."""
    if not by.strip():
        raise ValueError("approver name required")
    src = proposals(home) / name / "SKILL.md"
    if not src.is_file():
        raise KeyError(name)
    dest = library(home) / name / "SKILL.md"
    previous = _read(dest) if dest.is_file() else None
    if previous is not None:
        _archive_current(home, name, previous)
    doc = _read(src)
    version = (int(previous.version) + 1) if previous is not None else int(doc.version)
    doc = doc.model_copy(update={"status": "approved", "version": version, "approved_by": by.strip(),
                                 "approved_at": datetime.now(UTC).isoformat()})
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(render(doc), encoding="utf-8")
    shutil.rmtree(src.parent, ignore_errors=True)
    return doc


def reject(home: str | Path, name: str, by: str, reason: str = "") -> None:
    if not by.strip():
        raise ValueError("reviewer name required")
    src = proposals(home) / name
    if not (src / "SKILL.md").is_file():
        raise KeyError(name)
    shutil.rmtree(src, ignore_errors=True)


def prompt_size(home: str | Path, names: list[str]) -> dict[str, int]:
    """Exact character counts to compare summary-only exposure with loading the chosen skill bodies."""
    bank = summaries(home)
    summary_chars = sum(len(x["name"]) + len(x["description"]) + 4 for x in bank)
    full_chars = sum(len(render(d)) for d in select(home, names))
    return {"skills_in_bank": len(bank), "summary_chars": summary_chars, "full_chars": full_chars, "selected": len(names), "saved_chars": max(0, full_chars - summary_chars)}


def _slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:48].strip("-") or "run-skill"


def propose_from_ticket(store: Any, home: str | Path, ticket_id: str) -> SkillDoc:
    """Self-evolution after a successful run: an agent drafts a SKILL.md *proposal* from the ticket's experience.

    It never enters the approved library automatically: a human still has to call approve().
    """
    from .contracts import Artifact, Task, Ticket, TicketStatus

    ticket = store.require(Ticket, ticket_id)
    if str(ticket.status) != str(TicketStatus.DONE):
        raise ValueError("only a delivered ticket (done) can teach a skill")
    from . import outcome

    if not outcome.teaches(store, ticket_id):  # 23/12: done is not success (failed or empty productions teach nothing)
        raise ValueError("a failed or undelivered production cannot teach a skill")
    tasks = [t for t in store.find(Task, ticket_id=ticket_id) if str(t.status) == "succeeded"]
    caps = list(dict.fromkeys(t.capability for t in tasks if t.capability != "plan.request"))
    if not caps:
        raise ValueError("a successful ticket needs at least one succeeded production step to teach a skill")
    artifacts = sorted({a.name for a in store.find(Artifact, ticket_id=ticket_id) if not (a.metadata or {}).get("deleted")})
    base = _slug(re.sub(r"^v\d+\s*:\s*", "", ticket.title))
    name, n = base, 2
    while (library(home) / name / "SKILL.md").exists() or (proposals(home) / name / "SKILL.md").exists():
        name = f"{base[:45]}-{n}"
        n += 1
    first_line = next((ln.strip("# ").strip() for ln in (ticket.spec or ticket.goal or ticket.title).splitlines() if ln.strip()), ticket.title)
    steps = "\n".join(f"{i}. {t.title} (`{t.capability}`)" for i, t in enumerate(tasks, 1))
    fields = {
        "name": name,
        "description": first_line[:220],
        "version": 1,
        "triggers": [ticket.title.strip()[:80]],
        "tools": caps,
        "artifacts": artifacts[:30],
        "source_run": ticket_id,
        "instructions": f"Compétence proposée après le run réussi du ticket « {ticket.title} ».\n\nÉtapes qui ont fonctionné :\n{steps}\n",
        "examples": f"Demande : {(ticket.goal or ticket.title).strip()[:700]}\n\nArtefacts livrés : {', '.join(artifacts[:20]) or 'aucun'}",
    }
    return propose(home, fields)


def collect_finished(host: Any) -> list[SkillDoc]:
    """SKILL-004: draft a pending SKILL.md after each delivered ticket, auto-validate it only on deterministic evidence."""
    store = getattr(getattr(host, "engine", None), "store", None)
    home = getattr(host, "home", None) or getattr(getattr(host, "settings", None), "home", None)
    if store is None or not home:
        return []
    from .contracts import Ticket, TicketStatus

    try:
        seen = {d.source_run for d in pending(home)} | {d.source_run for d in list_all(home)}
    except Exception:
        seen = set()
    out: list[SkillDoc] = []
    for ticket in store.find(Ticket, status=TicketStatus.DONE):
        if ticket.id in seen:
            continue
        try:
            doc = propose_from_ticket(store, home, ticket.id)
        except (ValueError, KeyError, OSError):
            continue
        try:
            doc = auto_validate(host, home, doc) or doc
        except Exception:
            pass
        out.append(doc)
    return out


AUTO_APPROVER = "usine:evidence"


def evidence_verdict(host: Any, doc: SkillDoc) -> tuple[bool, str]:
    """Deterministic proof that a proposed skill comes from a really delivered ticket (no model, no human)."""
    from . import agent_profiles

    if not doc.source_run:
        return False, "aucun ticket source"
    obs = agent_profiles.observe_ticket(host, doc.source_run)
    if not agent_profiles._observation_success(obs):
        return False, "ticket source non livré avec critères satisfaits et revue sans blocage"
    done = {str(t.get("capability")) for t in obs.get("tasks") or [] if str(t.get("status")) == "succeeded"}
    if not doc.tools or not set(doc.tools) <= done:
        return False, "outils de la fiche non tous exercés avec succès"
    if not obs.get("evidence_ids") and not obs.get("artifact_ids"):
        return False, "aucune preuve ni artefact rattaché"
    return True, "ticket livré, critères satisfaits, outils exercés, preuves présentes"


def auto_validate(host: Any, home: str | Path, doc: SkillDoc) -> SkillDoc | None:
    """The factory validates its own proposal when the evidence holds; otherwise it stays proposed (never blocks).

    The approved version stays reversible through rollback(); the approver is recorded as the evidence rule.
    """
    ok, _reason = evidence_verdict(host, doc)
    if not ok or doc.name in {d.name for d in list_all(home)}:
        return None
    return approve(home, doc.name, AUTO_APPROVER)
