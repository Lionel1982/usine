"""Creative continuity: the production memory of a project (23/12, mission « fiabilisation et évolution », phase 3).

What already existed: `structure.py` holds the project's rubriques in words, `builtins/artdir.py` holds one fiche (style, palette,
characters, places) and ONE reference picture per project or request, kept as soon as the first shot looks good. Missing: a
reference that was VALIDATED, one reference per character/object/place, the history of their versions, rules of coherence,
and a guarantee that two projects never borrow from each other.

This module adds exactly that, as files (hand-editable, no schema change):

    <home>/continuity/<project>/continuity.json     entities, rules, productions
    <home>/continuity/<project>/refs/<kind>-<name>-v<N>.<ext>   validated reference pictures

  * an ENTITY has a kind (character, object, place, style), a name, a description with versions, and validated references;
  * a reference is accepted only if the owner validated it, or if the production it comes from reached the outcome `verified`
    or `succeeded` (outcome.py) and the file is not empty. A picture from a failed or merely produced run is refused: it would
    spread its defects to every later production;
  * references are PER PROJECT. A project with no id has no memory (nothing is shared by default), and `foreign_names` lists
    the entities of OTHER projects that a prompt names, so that a caller can refuse the mix;
  * every change keeps the previous version (nothing is deleted), and each production is logged with the entity versions it used.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import threading
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("usine.continuity")

KINDS = ("character", "object", "place", "style")
ACCEPTED_OUTCOMES = ("verified", "succeeded")
VALIDATORS = ("owner", "review")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
_lock = threading.RLock()


class Refused(ValueError):
    """A reference or an entity that the memory will not keep (reason in the message)."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def norm(text: str) -> str:
    plain = unicodedata.normalize("NFKD", str(text or "").lower()).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def safe(text: str) -> str:
    return re.sub(r"[^\w.-]+", "_", str(text or "")).strip("._")[:60]


def _names_in(text: str, name: str) -> bool:
    n = norm(name)
    return bool(n) and f" {n} " in f" {norm(text)} "


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Memory:
    """The creative memory of ONE project."""

    def __init__(self, home: str | Path, project_id: str) -> None:
        if not str(project_id or "").strip():
            raise Refused("no project id: a request without a project has no shared memory")
        self.home = Path(home)
        self.project_id = str(project_id)
        self.dir = self.home / "continuity" / safe(project_id)
        self.file = self.dir / "continuity.json"

    # ------------------------------------------------------------------ storage
    def load(self) -> dict[str, Any]:
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d.setdefault("project", self.project_id)
        d.setdefault("entities", [])
        d.setdefault("rules", [])
        d.setdefault("productions", [])
        return d

    def _save(self, d: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.file)

    @staticmethod
    def _find(d: dict[str, Any], kind: str, name: str) -> dict[str, Any] | None:
        return next((e for e in d["entities"] if e["kind"] == kind and norm(e["name"]) == norm(name)), None)

    # ------------------------------------------------------------------ entities
    def remember(self, kind: str, name: str, description: str, *, source: str = "owner", ticket_id: str = "") -> dict[str, Any]:
        """Create an entity or give it a new description version (the old one stays in `versions`)."""
        if kind not in KINDS:
            raise Refused(f"unknown kind {kind!r} (expected one of {KINDS})")
        name, description = " ".join(str(name).split()), " ".join(str(description).split())
        if not name or not description:
            raise Refused("an entity needs a name and a description")
        with _lock:
            d = self.load()
            e = self._find(d, kind, name)
            if e is None:
                e = {"kind": kind, "name": name, "versions": [], "references": []}
                d["entities"].append(e)
            cur = e["versions"][-1] if e["versions"] else None
            if cur is None or cur["description"] != description:
                e["versions"].append({"v": len(e["versions"]) + 1, "description": description, "source": source,
                                      "ticket": ticket_id, "at": _now()})
            self._save(d)
            return e

    def validate_reference(self, kind: str, name: str, image: str | Path, *, validator: str, ticket_id: str = "",
                           outcome: str = "", note: str = "") -> dict[str, Any]:
        """Keep `image` as the validated reference of an entity. Refused unless the owner validated it, or the production it
        comes from is `verified`/`succeeded`. The entity must exist (remember it first): a picture never names an entity."""
        if validator not in VALIDATORS:
            raise Refused(f"validator must be one of {VALIDATORS}")
        if validator == "review" and outcome not in ACCEPTED_OUTCOMES:
            raise Refused(f"production outcome {outcome or 'unknown'!r} is not verified: its picture cannot become a reference")
        src = Path(image)
        if src.suffix.lower() not in IMAGE_EXT or not src.is_file() or src.stat().st_size <= 0:
            raise Refused(f"{src.name}: not a non-empty picture")
        with _lock:
            d = self.load()
            e = self._find(d, kind, name)
            if e is None:
                raise Refused(f"unknown entity {kind}/{name}: remember it first")
            digest = _sha(src)
            active = next((r for r in e["references"] if r["status"] == "active"), None)
            if active and active["sha256"] == digest:
                return active
            for r in e["references"]:
                if r["status"] == "active":
                    r["status"] = "superseded"
            n = len(e["references"]) + 1
            self.dir.joinpath("refs").mkdir(parents=True, exist_ok=True)
            rel = f"refs/{kind}-{safe(name)}-v{n}{src.suffix.lower()}"
            shutil.copyfile(src, self.dir / rel)
            ref = {"v": n, "file": rel, "sha256": digest, "validator": validator, "ticket": ticket_id, "outcome": outcome,
                   "note": note, "status": "active", "at": _now(), "description_version": e["versions"][-1]["v"] if e["versions"] else 0}
            e["references"].append(ref)
            self._save(d)
            return ref

    def retire_reference(self, kind: str, name: str, reason: str) -> bool:
        """The owner or a later production found the active reference wrong: it stops being used, the file stays."""
        with _lock:
            d = self.load()
            e = self._find(d, kind, name)
            ref = next((r for r in (e or {}).get("references", []) if r["status"] == "active"), None)
            if ref is None:
                return False
            ref["status"], ref["retired_reason"] = "retired", reason
            self._save(d)
            return True

    # ------------------------------------------------------------------ rules
    def add_rule(self, text: str, *, source: str = "owner", entity: str = "") -> dict[str, Any]:
        text = " ".join(str(text).split())
        if not text:
            raise Refused("empty rule")
        with _lock:
            d = self.load()
            for r in d["rules"]:
                if norm(r["text"]) == norm(text):
                    return r
            r = {"text": text, "entity": entity, "source": source, "at": _now()}
            d["rules"].append(r)
            self._save(d)
            return r

    # ------------------------------------------------------------------ use
    def entities_in(self, text: str) -> list[dict[str, Any]]:
        d = self.load()
        return [e for e in d["entities"] if _names_in(text, e["name"])]

    def references_for(self, text: str) -> list[dict[str, Any]]:
        """What a new production must reuse: the entities its request names, with their current description and validated picture."""
        out = []
        for e in self.entities_in(text):
            ref = next((r for r in e["references"] if r["status"] == "active"), None)
            cur = e["versions"][-1] if e["versions"] else {"v": 0, "description": ""}
            out.append({"kind": e["kind"], "name": e["name"], "description": cur["description"], "description_version": cur["v"],
                        "reference": str(self.dir / ref["file"]) if ref else "", "reference_version": ref["v"] if ref else 0})
        return out

    def prompt_block(self, text: str, cap: int = 1200) -> str:
        """Words for a model prompt: the named entities as they are fixed, plus the rules of coherence."""
        lines = [f"{r['name']} ({r['kind']}) : {r['description']}" for r in self.references_for(text) if r["description"]]
        rules = [r["text"] for r in self.load()["rules"]]
        if not lines and not rules:
            return ""
        block = "Continuité du projet — à respecter tel quel : " + " ; ".join(lines)
        if rules:
            block += (" ; " if lines else "") + "règles : " + " ; ".join(rules)
        return block[:cap]

    # ------------------------------------------------------------------ history
    def record_production(self, ticket_id: str, outcome: str, text: str = "", summary: str = "", score: float | None = None) -> dict[str, Any]:
        with _lock:
            d = self.load()
            row = {"ticket": ticket_id, "outcome": outcome, "summary": " ".join(summary.split())[:240], "score": score,
                   "uses": [{"entity": r["name"], "kind": r["kind"], "description_v": r["description_version"], "reference_v": r["reference_version"]}
                            for r in self.references_for(text)], "at": _now()}
            d["productions"] = [p for p in d["productions"] if p["ticket"] != ticket_id] + [row]
            self._save(d)
            return row

    def history(self, entity: str = "") -> list[dict[str, Any]]:
        prods = self.load()["productions"]
        if entity:
            prods = [p for p in prods if any(norm(u["entity"]) == norm(entity) for u in p["uses"])]
        return prods

    def stable(self, entity: str) -> dict[str, Any]:
        """Is the identity of a recurring entity stable? True when every production that used it saw the same description and
        reference version, i.e. nobody redrew it from words in between."""
        uses = [u for p in self.history(entity) for u in p["uses"] if norm(u["entity"]) == norm(entity)]
        versions = {(u["description_v"], u["reference_v"]) for u in uses}
        return {"productions": len(uses), "stable": len(uses) >= 2 and len(versions) == 1 and next(iter(versions))[1] > 0}


def foreign_names(home: str | Path, project_id: str, text: str) -> list[dict[str, str]]:
    """Entities of OTHER projects that `text` names: a prompt that carries them mixes the elements of distinct projects."""
    root = Path(home) / "continuity"
    out: list[dict[str, str]] = []
    if not root.is_dir():
        return out
    mine = {norm(e["name"]) for e in (Memory(home, project_id).load()["entities"] if str(project_id or "").strip() else [])}
    for d in sorted(p for p in root.iterdir() if p.is_dir() and p.name != safe(project_id)):
        try:
            data = json.loads((d / "continuity.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for e in data.get("entities", []):
            if norm(e["name"]) not in mine and _names_in(text, e["name"]):
                out.append({"project": data.get("project", d.name), "kind": e["kind"], "name": e["name"]})
    return out


def for_prompt(home: str | Path, project_id: str, text: str, cap: int = 900) -> tuple[str, list[dict[str, str]]]:
    """(block to add to a prompt, entities of other projects the request names). Never raises: a memory that cannot be read
    simply adds nothing."""
    if not str(project_id or "").strip():
        return "", []
    try:
        return Memory(home, project_id).prompt_block(text, cap), foreign_names(home, project_id, text)
    except Exception:  # noqa: BLE001
        log.exception("continuity prompt")
        return "", []


def reference_files(home: str | Path, project_id: str, text: str, limit: int = 3) -> list[Path]:
    """Validated reference pictures a new production of this project must be given: those of the entities its request names, then the
    style reference. Only this project's, only files that still exist. Never raises."""
    if not str(project_id or "").strip():
        return []
    try:
        mem = Memory(home, project_id)
        named = [r["reference"] for r in mem.references_for(text) if r["reference"] and r["kind"] != "style"]
        style = [r["reference"] for r in mem.references_for("direction artistique") if r["reference"]]
        out = [Path(p) for p in dict.fromkeys(named + style) if Path(p).is_file()]
        return out[:limit]
    except Exception:  # noqa: BLE001
        log.exception("continuity references")
        return []


def as_bible(home: str | Path, project_id: str) -> dict[str, Any]:
    """The project's entities in the shape of a video fiche (characters, places, style): what a video must start from. Empty when the
    project has no memory."""
    if not str(project_id or "").strip():
        return {}
    d = Memory(home, project_id).load()

    def named(kind: str) -> list[dict[str, str]]:
        return [{"name": e["name"], "description": e["versions"][-1]["description"]} for e in d["entities"] if e["kind"] == kind and e["versions"]]

    style = next((e["versions"][-1]["description"] for e in d["entities"] if e["kind"] == "style" and e["versions"]), "")
    out = {"style": style, "characters": named("character"), "places": named("place")}
    return out if (style or out["characters"] or out["places"]) else {}


# ---------------------------------------------------------------------------- feeding it from the factory


def harvest_ticket(store: Any, home: str | Path, ticket_id: str) -> dict[str, Any] | None:
    """A ticket finished. Its production is logged in its project's memory; if it is verified/succeeded, the fiche it was made with
    (characters, places, style: `art/<project>/bible.json`) and its reference sheet become validated entities. Nothing else is trusted."""
    from . import outcome
    from .builtins import artdir
    from .contracts import Ticket

    t = store.get(Ticket, ticket_id)
    if t is None or not t.project_id or t.parent_id:
        return None
    mem = Memory(home, str(t.project_id))
    res = outcome.for_ticket(store, ticket_id)
    text = " ".join(x for x in (t.title, t.goal, t.spec) if x)
    row = mem.record_production(ticket_id, res["outcome"], text, summary=t.title or "")
    if res["outcome"] not in ACCEPTED_OUTCOMES:
        return row
    scope = Path(home) / "art" / artdir.safe_key(str(t.project_id))
    bible = artdir._read(scope / "bible.json")
    if not bible:
        return row
    for kind, field in (("character", "characters"), ("place", "places")):
        for x in bible[field]:
            mem.remember(kind, x["name"], x["description"], source="production", ticket_id=ticket_id)
    if bible["style"]:
        mem.remember("style", "direction artistique", f"{bible['style']} {bible['palette']}".strip(), source="production", ticket_id=ticket_id)
        sheet = scope / "reference.png"
        if sheet.is_file() and sheet.stat().st_size > 0:
            mem.validate_reference("style", "direction artistique", sheet, validator="review", ticket_id=ticket_id,
                                   outcome=res["outcome"], note="feuille de référence de la fiche")
    return row


def subscribe(u: Any) -> Any:
    """Event bus subscriber: a finished ticket feeds the memory of its project. Fast, local, no model."""

    def on_event(ev: Any) -> None:
        if ev.type == "ticket.status" and str(ev.data.get("to")) in ("done", "failed") and ev.ticket_id:
            try:
                harvest_ticket(u.store, u.settings.home, ev.ticket_id)
            except Exception:
                log.exception("continuity harvest %s", ev.ticket_id)

    return u.bus.subscribe(on_event, "ticket.status")
