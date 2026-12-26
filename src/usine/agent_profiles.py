"""Versioned, evidence-based agent profiles (EPIC-L, first usable slice).

This is deliberately not a second skill registry and not a new agent runtime. A profile is a
small document stored under ``<home>/agent_profiles/<agent_id>/vNNNN.json``. It links a
profession and its required capabilities to methods, evidence references and gaps.

Only deterministic rules in this module may promote a method from hypothesis to experimented,
validated or reusable. A model may propose a method; a proposal can only enter as a hypothesis.
Every revision is immutable and a rollback creates a new revision.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .contracts import Run, Task, Ticket, TicketStatus

SCHEMA = "usine.agent_profile@1"
STATUSES = ("hypothesis", "experimented", "validated", "reusable", "contested", "rejected", "retire")
TRUSTED = ("validated", "reusable")
MIN_VALIDATION_MISSIONS = 2
IDENTITY_ORIGIN = "deterministe_depuis_agent_id"
# Prénoms sobres et neutres : aucun mot de métier, aucun rôle. L'identité est un
# prénom stable dérivé de l'agent_id, jamais une seconde fiche ni une réécriture.
_IDENTITY_NAMES = (
    "Adrien", "Alban", "Alexandre", "Alice", "Amélie", "Anatole", "André", "Antoine",
    "Armand", "Arthur", "Augustin", "Aurélien", "Bastien", "Benjamin", "Bernard", "Bertrand",
    "Blanche", "Camille", "Céleste", "Céline", "Charles", "Chloé", "Clara", "Claude",
    "Clément", "Colette", "Constance", "Corentin", "Damien", "Daniel", "David", "Denise",
    "Denis", "Diane", "Didier", "Dominique", "Édouard", "Élise", "Éléonore", "Émile",
    "Emma", "Emmanuel", "Étienne", "Eugène", "Éva", "Fabien", "Fanny", "Félix",
    "Ferdinand", "Florence", "François", "Frank", "Gabriel", "Gaël", "Geneviève", "Georges",
    "Gérard", "Gilbert", "Gilles", "Grégoire", "Guillaume", "Henri", "Hélène", "Hugo",
    "Inès", "Irène", "Isabelle", "Jacques", "Jeanne", "Jean", "Jérôme", "Joël",
    "Joseph", "Jules", "Julien", "Justine", "Karine", "Laurent", "Léa", "Léon",
    "Léonie", "Louis", "Louise", "Luc", "Lucas", "Lucie", "Lucien", "Madeleine",
    "Manon", "Marc", "Marcel", "Marguerite", "Marie", "Marion", "Martin", "Mathieu",
    "Mathilde", "Maurice", "Maxime", "Michel", "Mireille", "Monique", "Nadine", "Nathalie",
    "Nicolas", "Noël", "Noémie", "Olivier", "Pascal", "Patricia", "Paul", "Pauline",
    "Philippe", "Pierre", "Quentin", "Rachel", "Raymond", "Régine", "Rémi", "Renée",
    "Abel", "Achille", "Adeline", "Agathe", "Albert", "Alex", "Alfred", "Alphonse",
    "Amaury", "Ambroise", "Anne", "Annick", "Annie", "Antonin", "Ariane", "Arnaud",
    "Aubin", "Audrey", "Aurore", "Axel", "Baptiste", "Barbara", "Blaise", "Brigitte",
    "Bruno", "Catherine", "Charlotte", "Christian", "Christophe", "Claire", "Claudine", "Coralie",
    "Corinne", "Cyprien", "Delphine", "Dimitri", "Doriane", "Dylan", "Edgar", "Edmond",
    "Edwige", "Elisa", "Enzo", "Eric", "Ernest", "Esther", "Ewen", "Fabrice",
    "Faustine", "Fernand", "Flavie", "Fleur", "Florent", "Florian", "Gaston", "Geoffroy",
    "Ghislaine", "Gladys", "Gwendoline", "Hector", "Hippolyte", "Honorine", "Hubert", "Hugues",
    "Igor", "Isaac", "Isidore", "Ivan", "Jacky", "Jacqueline", "Janine", "Jasmine",
    "Jeanine", "Jocelyn", "Jodie", "Jordan", "Josette", "Josiane", "Julie", "Juliette",
    "Justin", "Kelly", "Kevin", "Killian", "Kim", "Laurence", "Laurine", "Lazare",
    "Lena", "Leslie", "Lila", "Lilian", "Lise", "Lola", "Lorraine", "Lydie",
    "Lysandre", "Maeva", "Magalie", "Malo", "Marceau", "Margot", "Marina", "Marthe",
    "Martine", "Maryse", "Mateo", "Mathis", "Maud", "Mila", "Milena", "Morgan",
    "Morgane", "Muriel", "Myriam", "Naomi", "Nathan", "Nell", "Nelly", "Nina",
    "Noah", "Nolwenn", "Norbert", "Nour", "Octave", "Odette", "Odile", "Olivia",
    "Ondine", "Orane", "Oscar", "Pamela", "Patrice", "Paule", "Peggy", "Perrine",
    "Pierrick", "Priscille", "Prosper", "Prune", "Raoul", "Rebecca", "Renaud", "Richard",
    "Robert", "Rodrigue", "Roland", "Romain", "Romane", "Rosalie", "Rose", "Roxane",
    "Rudy", "Ruth", "Sabine", "Sabrina", "Samuel", "Sandrine", "Saskia", "Serge",
    "Sibylle", "Simon", "Simone", "Solange", "Sonia", "Sophie", "Suzanne", "Sylvain",
    "Sylvie", "Tania", "Tatiana", "Teddy", "Tanguy", "Thibault", "Thierry", "Thomas",
    "Tiphaine", "Titouan", "Tony", "Tristan", "Ulysse", "Urbain", "Ursule", "Valentin",
    "Vanessa", "Victor", "Victoire", "Vincent", "Virginie", "Viviane", "Vivien", "Vladimir",
    "Wanda", "Wilfried", "William", "Willy", "Yann", "Yannick", "Yves", "Yvette",
    "Yvonne", "Yoann", "Zacharie",
)

_IDENTITY_MAP_CACHE: dict[tuple[str, tuple[tuple[str, str, int], ...]], dict[str, str]] = {}


def _identity_name(agent_id: Any) -> str:
    value = str(agent_id or "")
    if not value:
        return ""
    digest = hashlib.sha1(value.encode("utf-8")).hexdigest()
    return _IDENTITY_NAMES[int(digest, 16) % len(_IDENTITY_NAMES)]


def _identity_candidate(agent_id: str, k: int) -> str:
    digest = hashlib.sha1(f"{agent_id}:{k}".encode()).hexdigest()
    return _IDENTITY_NAMES[int(digest, 16) % len(_IDENTITY_NAMES)]


def _first_free_identity_name(agent_id: str, taken: set[str]) -> str:
    k = 0
    while True:
        name = _identity_candidate(agent_id, k)
        if name not in taken:
            return name
        k += 1


def _profile_identity_name(profile: dict[str, Any]) -> str:
    identity = profile.get("identity") if isinstance(profile.get("identity"), dict) else {}
    return str(identity.get("name") or "").strip()


def identity_map(home: str | Path) -> dict[str, str]:
    """Nom unique de chaque fiche du home, résolu sans collision.

    Les fiches sont parcourues par (created_at, agent_id). Un ``identity.name`` stocké
    prime et réserve son nom ; sinon la fiche reçoit le premier prénom libre de sa
    séquence sha1(agent_id + ":k"). Le cache est invalidé dès que la liste des fiches
    (ou une révision) change. Lecture seule : aucune écriture.
    """
    key_home = str(Path(home))
    signature: list[tuple[str, str, int]] = []
    root = Path(home) / "agent_profiles"
    if root.is_dir():
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            try:
                versions = _versions(home, folder.name)
            except ValueError:
                continue
            if not versions:
                continue
            latest = versions[-1]
            try:
                stamp = latest.stat().st_mtime_ns
            except OSError:
                stamp = 0
            signature.append((folder.name, latest.name, stamp))
    cache_key = (key_home, tuple(signature))
    cached = _IDENTITY_MAP_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)
    profiles = [p for p in list_profiles(home) if str(p.get("agent_id") or "")]
    profiles.sort(key=lambda p: (str(p.get("created_at") or ""), str(p.get("agent_id") or "")))
    taken: set[str] = set()
    stored_names: dict[str, str] = {}
    for profile in profiles:
        agent_id = str(profile.get("agent_id") or "")
        stored = _profile_identity_name(profile)
        if stored:
            stored_names[agent_id] = stored
            taken.add(stored)
    names: dict[str, str] = {}
    for profile in profiles:
        agent_id = str(profile.get("agent_id") or "")
        if agent_id in names:
            continue
        if agent_id in stored_names:
            names[agent_id] = stored_names[agent_id]
            continue
        name = _first_free_identity_name(agent_id, taken)
        names[agent_id] = name
        taken.add(name)
    if len(_IDENTITY_MAP_CACHE) >= 64:
        _IDENTITY_MAP_CACHE.clear()
    _IDENTITY_MAP_CACHE[cache_key] = dict(names)
    return names


def agent_identity(profile_or_agent_id: Any, home: str | Path | None = None) -> dict[str, str]:
    """Identité lisible et stable d'un agent : prénom déterministe + rôle de la fiche.

    Fonction pure : aucune écriture. Une fiche qui stocke ``identity.name`` le prime ;
    avec ``home``, le nom vient de ``identity_map`` (sans collision entre fiches) ;
    sans ``home``, une ancienne fiche reçoit le nom du hash simple de son ``agent_id``.
    """
    if isinstance(profile_or_agent_id, dict):
        profile: dict[str, Any] = profile_or_agent_id
        agent_id = str(profile.get("agent_id") or "")
        profession = profile.get("profession") if isinstance(profile.get("profession"), dict) else {}
        role = str(profession.get("title") or "").strip() or agent_id
        stored_name = _profile_identity_name(profile)
    else:
        agent_id = str(profile_or_agent_id or "")
        role = ""
        stored_name = ""
    if stored_name:
        name = stored_name
    elif not agent_id:
        name = ""
    elif home is not None:
        mapping = identity_map(home)
        name = mapping.get(agent_id) or _first_free_identity_name(agent_id, set(mapping.values()))
    else:
        name = _identity_name(agent_id)
    return {"name": name, "role": role}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _slug(value: Any, fallback: str = "item") -> str:
    plain = unicodedata.normalize("NFKD", str(value or "").lower()).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:48].strip("-") or fallback


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if str(x).strip()]
    return []


def _check_agent_id(agent_id: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,63}", agent_id or ""):
        raise ValueError("agent_id must use lowercase letters, digits, '-' or '_' and be 2-64 characters long")
    return agent_id


def _dir(home: str | Path, agent_id: str) -> Path:
    return Path(home) / "agent_profiles" / _check_agent_id(agent_id)


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _versions(home: str | Path, agent_id: str) -> list[Path]:
    folder = _dir(home, agent_id)
    if not folder.is_dir():
        return []
    return sorted(folder.glob("v[0-9][0-9][0-9][0-9].json"))


def history(home: str | Path, agent_id: str) -> list[dict[str, Any]]:
    """All immutable revisions, oldest first."""
    return [_read(p) for p in _versions(home, agent_id)]


def load_profile(home: str | Path, agent_id: str) -> dict[str, Any]:
    versions = _versions(home, agent_id)
    if not versions:
        raise KeyError(agent_id)
    return _read(versions[-1])


def list_profiles(home: str | Path) -> list[dict[str, Any]]:
    root = Path(home) / "agent_profiles"
    if not root.is_dir():
        return []
    out = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        try:
            out.append(load_profile(home, folder.name))
        except (KeyError, ValueError, json.JSONDecodeError):
            continue
    return out


def recommend_agent(
    home: str | Path, request: str, limit: int = 3, store: Any = None,
) -> list[dict[str, Any]]:
    """PLAN-002: rank declared professions/specialties against a request (no model call).

    Le score lexical (mots du métier + statut de confiance) reçoit un terme borné (±1 au plus,
    jamais seul) tiré de la fiabilité qualitative et du niveau, avec son motif dans ``why``.
    Sans preuve suffisante, le score et le motif restent inchangés.
    """
    plain = unicodedata.normalize("NFKD", (request or "").lower()).encode("ascii", "ignore").decode("ascii")
    wanted = {w for w in re.split(r"[^a-z0-9]+", plain) if len(w) > 2}
    signals: dict[str, dict[str, Any]] = {}
    selection: dict[str, Any] = {}
    opened_store = None
    if store is None:
        try:
            from .config import load
            from .store import Store

            db_path = load(home).db_path
            if Path(db_path).is_file():
                opened_store = Store(db_path)
                store = opened_store
        except Exception:
            store = None
    try:
        if store is not None:
            try:
                from . import team_selection

                # en observation (défaut) aucun ajustement n'est appliqué : pas de calcul non plus
                if team_selection.selection_mode(home) != "active":
                    raise LookupError("selection not active")
                signals = team_selection.agent_signals(home, store)
                selection = team_selection.selection_rules(home)
            except Exception:
                signals = {}
                selection = {}
        rows: list[dict[str, Any]] = []
        for profile in list_profiles(home):
            text = " ".join([str((profile.get("profession") or {}).get("title") or ""),
                             str((profile.get("profession") or {}).get("mandate") or ""),
                             " ".join(profile.get("specialties") or [])])
            norm = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode("ascii")
            words = {w for w in re.split(r"[^a-z0-9]+", norm) if len(w) > 2}
            overlap = sorted(wanted & words)
            base_score = len(overlap) + (1 if profile.get("status") in TRUSTED else 0)
            score: int | float = base_score
            why = "mots du métier : " + ", ".join(overlap[:6]) if overlap else "aucune correspondance textuelle"
            agent_id = str(profile.get("agent_id") or "")
            signal = signals.get(agent_id)
            if base_score > 0 and signal is not None and signal.get("reliability") is not None:
                from . import team_selection

                adjustment, motif = team_selection.recommendation_adjustment(signal, selection)
                if adjustment:
                    score = round(base_score + adjustment, 3)
                    why += f" ; {motif} (ajustement borné {adjustment:+.2f})"
            rows.append({"agent_id": profile.get("agent_id"), "score": score,
                         "why": why,
                         "profession": (profile.get("profession") or {}).get("title", ""), "status": profile.get("status")})
        rows.sort(key=lambda r: (-float(r["score"]), str(r["agent_id"])))
        return rows[:limit]
    finally:
        if opened_store is not None:
            opened_store.close()


def progression(home: str | Path, agent_id: str) -> dict[str, Any]:
    """AGENT-001: compare the immutable initial sheet with the current revision."""
    revisions = history(home, agent_id)
    if not revisions:
        return {}
    first, current = revisions[0], revisions[-1]
    first_methods = {str(m.get("claim_id") or m.get("title") or ""): m for m in first.get("methods") or []}
    current_methods = {str(m.get("claim_id") or m.get("title") or ""): m for m in current.get("methods") or []}
    added = [current_methods[k] for k in current_methods if k not in first_methods]
    first_gaps, gaps = set(first.get("gaps") or []), set(current.get("gaps") or [])
    missions = current.get("missions") or []
    return {
        "from_revision": first.get("revision"), "to_revision": current.get("revision"),
        "initial_status": first.get("status"), "current_status": current.get("status"),
        "initial_method_count": len(first_methods), "current_method_count": len(current_methods),
        "added_methods": [{"claim_id": str(m.get("claim_id") or ""), "title": str(m.get("title") or m.get("claim") or m.get("claim_id") or ""),
                           "status": str(m.get("status") or "")} for m in added],
        "initial_missions": len(first.get("missions") or []), "current_missions": len(missions),
        "successful_missions": sum(1 for m in missions if m.get("success")),
        "gaps_initial": len(first_gaps), "gaps_current": len(gaps),
        "gaps_closed": sorted(first_gaps - gaps), "gaps_open": sorted(gaps),
    }


def _rollup_status(methods: list[dict[str, Any]]) -> str:
    states = [m.get("status") for m in methods]
    if "reusable" in states:
        return "reusable"
    if "validated" in states:
        return "validated"
    if "experimented" in states:
        return "experimented"
    if "contested" in states and not any(s in states for s in TRUSTED):
        return "contested"
    if states and all(s == "rejected" for s in states):
        return "rejected"
    return "hypothesis"


def _next_revision(
    home: str | Path, agent_id: str, profile: dict[str, Any], change: dict[str, Any], *,
    status: str | None = None,
) -> dict[str, Any]:
    versions = _versions(home, agent_id)
    revision = len(versions) + 1
    new = copy.deepcopy(profile)
    previous = versions[-1].stem[1:] if versions else ""
    new["revision"] = revision
    new["previous_revision"] = int(previous) if previous.isdigit() else None
    new["updated_at"] = _now()
    # An administrative status ("retire") is kept across ordinary revisions until
    # the owner/rule explicitly reactivates the profile. Ordinary profiles keep
    # the existing evidence rollup unchanged.
    new["status"] = status or ("retire" if str(profile.get("status") or "") == "retire" else _rollup_status(new.get("methods") or []))
    new["change"] = change
    _write(_dir(home, agent_id) / f"v{revision:04d}.json", new)
    return new


def create_initial(
    home: str | Path,
    agent_id: str,
    *,
    profession_id: str,
    title: str,
    mandate: str,
    specialties: list[str] | None = None,
    required_capabilities: list[str] | None = None,
    gaps: list[str] | None = None,
    expert_domain: str = "",
) -> dict[str, Any]:
    """Create revision 1. A profession and available capabilities are not mastery claims."""
    _check_agent_id(agent_id)
    if _versions(home, agent_id):
        raise ValueError(f"agent profile {agent_id!r} already exists")
    if not str(title).strip() or not str(mandate).strip():
        raise ValueError("a profession needs a title and a mandate")
    stamp = _now()
    taken = set(identity_map(home).values())
    profile = {
        "schema": SCHEMA, "agent_id": agent_id, "revision": 1,
        "created_at": stamp, "updated_at": stamp, "previous_revision": None,
        "identity": {"name": _first_free_identity_name(agent_id, taken), "origin": IDENTITY_ORIGIN},
        "profession": {"id": _slug(profession_id or title), "title": str(title).strip(), "mandate": str(mandate).strip()},
        "specialties": _strings(specialties), "required_capabilities": _strings(required_capabilities),
        "gaps": _strings(gaps), "methods": [], "missions": [],
        "status": "hypothesis",
        "evidence_policy": {
            "min_successful_missions_for_validation": MIN_VALIDATION_MISSIONS,
            "success_requires": "ticket done, all required criteria shown satisfied, no open review block",
            "model_can_set_status": False,
        },
        "change": {
            "kind": "initial", "summary": "Fiche professionnelle initiale : aucune maîtrise déclarée.",
            "proposed_by": "profession_template", "decided_by": "factory_rule",
        },
    }
    if str(expert_domain or "").strip():
        profile["expert_domain"] = str(expert_domain).strip()
    _write(_dir(home, agent_id) / "v0001.json", profile)
    return profile


def specialize(
    home: str | Path, agent_id: str, *, title: str | None = None, mandate: str | None = None,
    specialties: list[str] | None = None, required_capabilities: list[str] | None = None,
    by: str = "owner", reason: str = "",
) -> dict[str, Any]:
    """AGENT-002: evolve specialties/capabilities as a new immutable revision, never as mastery."""
    current = load_profile(home, agent_id)
    new = copy.deepcopy(current)
    profession = dict(new.get("profession") or {})
    changed: list[str] = []
    if title is not None and str(title).strip() and str(title).strip() != profession.get("title"):
        profession["title"] = str(title).strip()
        changed.append("title")
    if mandate is not None and str(mandate).strip() and str(mandate).strip() != profession.get("mandate"):
        profession["mandate"] = str(mandate).strip()
        changed.append("mandate")
    new["profession"] = profession
    if specialties is not None:
        values = _strings(specialties)
        if values != _strings(current.get("specialties")):
            new["specialties"] = values
            changed.append("specialties")
    if required_capabilities is not None:
        values = _strings(required_capabilities)
        if values != _strings(current.get("required_capabilities")):
            new["required_capabilities"] = values
            changed.append("required_capabilities")
    if not changed:
        return current
    return _next_revision(home, agent_id, new, {
        "kind": "specialized", "summary": "Spécialisation de l'agent : " + ", ".join(changed) + ".",
        "changed": changed, "proposed_by": str(by or "owner"), "decided_by": "owner", "reason": str(reason or ""),
    })


def add_aliases(
    home: str | Path, agent_id: str, aliases: list[str] | tuple[str, ...],
    *, by: str = "owner", reason: str = "",
) -> dict[str, Any]:
    """Ajoute des alias historisés à une fiche dans une nouvelle révision ``alias_added``.

    Les anciennes révisions ne sont jamais réécrites ; ``rollback`` permet de revenir
    à une révision sans alias (nouvelle révision, historique conservé).
    """
    current = load_profile(home, agent_id)
    existing = _strings(current.get("aliases"))
    added = [alias for alias in _strings(aliases) if alias not in existing]
    if not added:
        return current
    new = copy.deepcopy(current)
    new["aliases"] = existing + added
    change = {
        "kind": "alias_added",
        "summary": "Alias ajoutés : " + ", ".join(added) + ".",
        "aliases_added": added,
        "proposed_by": str(by or "owner"),
        "decided_by": "owner",
        "reason": str(reason or ""),
    }
    return _next_revision(home, agent_id, new, change)


def set_title(
    home: str | Path, agent_id: str, title: str,
    *, by: str = "owner", reason: str = "",
) -> dict[str, Any]:
    """Change le titre (rôle affiché) dans une nouvelle révision ``title_changed``.

    L'ancien titre est conservé dans les alias ; l'identifiant, la clé de domaine et
    tout l'historique restent intacts (``rollback`` revient à l'ancien titre).
    """
    current = load_profile(home, agent_id)
    profession = dict(current.get("profession") or {})
    old_title = " ".join(str(profession.get("title") or "").split())
    new_title = " ".join(str(title or "").split())
    if not new_title or new_title == old_title:
        return current
    new = copy.deepcopy(current)
    profession["title"] = new_title
    new["profession"] = profession
    aliases = _strings(current.get("aliases"))
    if old_title and old_title not in aliases:
        aliases.append(old_title)
    new["aliases"] = [alias for alias in aliases if alias != new_title]
    change = {
        "kind": "title_changed",
        "summary": f"Titre : « {old_title} » → « {new_title} » (ancien titre gardé en alias).",
        "title_before": old_title,
        "title_after": new_title,
        "proposed_by": str(by or "owner"),
        "decided_by": "owner",
        "reason": str(reason or ""),
    }
    return _next_revision(home, agent_id, new, change)


def _new_method(item: dict[str, Any], source_ticket_id: str, proposed_by: str, stamp: str) -> dict[str, Any] | None:
    title = str(item.get("title") or "").strip()
    summary = str(item.get("summary") or "").strip()
    conditions = _strings(item.get("conditions") or item.get("when"))
    if not title or not summary:
        raise ValueError("a proposed method needs a title and a summary")
    if not conditions:
        raise ValueError("a proposed method needs at least one explicit condition of application")
    method_id = _slug(item.get("method_id") or item.get("key") or title, "method")
    return {
        "claim_id": "method:" + method_id, "kind": "method", "method_id": method_id,
        "title": title, "summary": summary, "skill_doc": str(item.get("skill_doc") or "").strip(),
        "conditions": conditions, "status": "hypothesis", "evidence": [],
        "source_ticket_id": source_ticket_id, "proposed_by": proposed_by, "created_at": stamp,
        "last_used_at": None,
    }


def propose_methods(
    home: str | Path, agent_id: str, methods: list[dict[str, Any]], *, source_ticket_id: str = "",
    proposed_by: str = "model",
) -> dict[str, Any]:
    """Record model-proposed methods as hypotheses only. Input status/evidence claims are ignored."""
    current = load_profile(home, agent_id)
    known = {m.get("claim_id") for m in current.get("methods") or []}
    stamp = _now()
    added: list[dict[str, Any]] = []
    for item in methods or []:
        if not isinstance(item, dict):
            raise ValueError("a method proposal must be an object")
        candidate = _new_method(item, str(source_ticket_id), str(proposed_by or "model"), stamp)
        if candidate and candidate["claim_id"] not in known:
            added.append(candidate)
            known.add(candidate["claim_id"])
    if not added:
        return current
    new = copy.deepcopy(current)
    new.setdefault("methods", []).extend(added)
    change = {
        "kind": "method_proposal", "summary": f"{len(added)} méthode(s) proposée(s) comme hypothèse(s).",
        "proposed_by": str(proposed_by or "model"), "decided_by": "factory_rule:hypothesis_only",
        "source_ticket_id": str(source_ticket_id), "method_ids": [m["method_id"] for m in added],
    }
    return _next_revision(home, agent_id, new, change)


def _task_methods(task: dict[str, Any]) -> list[str]:
    params = task.get("params") if isinstance(task.get("params"), dict) else {}
    values = params.get("agent_methods") or params.get("agent_method") or []
    if isinstance(values, str):
        values = [values]
    return _strings(values)


def _task_skills(task: dict[str, Any]) -> list[str]:
    params = task.get("params") if isinstance(task.get("params"), dict) else {}
    return _strings(params.get("skills") or task.get("skills") or [])


def _method_used(task: dict[str, Any], method: dict[str, Any]) -> bool:
    if method.get("method_id") in _task_methods(task):
        return True
    skill_doc = str(method.get("skill_doc") or "").strip()
    return bool(skill_doc) and skill_doc in _task_skills(task)


def _observation_success(obs: dict[str, Any]) -> bool:
    status = str(obs.get("ticket_status") or "").lower()
    if status in ("done", "succeeded") and obs.get("owner_accepted"):
        return True  # the owner accepted it (with reserve): a success for the agents who worked on it
    return (
        status in ("done", "succeeded")
        and bool(obs.get("criteria_all_satisfied"))
        and not (obs.get("review_blocks") or [])
    )


def _evidence_ref(obs: dict[str, Any], success: bool, stamp: str) -> dict[str, Any]:
    return {
        "ticket_id": str(obs.get("ticket_id") or ""), "recorded_at": stamp, "success": success,
        "request_id": str(obs.get("request_id") or ""), "parent_id": str(obs.get("parent_id") or ""),
        "independence_key": str(obs.get("request_id") or obs.get("ticket_id") or ""),
        "criteria_satisfied": [c.get("id") for c in obs.get("criteria") or [] if c.get("status") == "satisfied"],
        "criteria_total": len(obs.get("criteria") or []), "evidence_ids": _strings(obs.get("evidence_ids"))[:60],
        "artifact_ids": _strings(obs.get("artifact_ids"))[:60],
    }


def _mission_ref(obs: dict[str, Any], success: bool, used: list[str], stamp: str) -> dict[str, Any]:
    return {
        "ticket_id": str(obs.get("ticket_id") or ""), "title": str(obs.get("title") or "")[:200],
        "success": success, "recorded_at": stamp, "method_ids_used": used[:30],
        "criteria_satisfied": sum(1 for c in obs.get("criteria") or [] if c.get("status") == "satisfied"),
        "criteria_total": len(obs.get("criteria") or []),
        "review_blocks": len(obs.get("review_blocks") or []),
        "attribution": str(obs.get("_attribution") or ""),
    }


def record_mission(home: str | Path, agent_id: str, observation: dict[str, Any]) -> dict[str, Any]:
    """Record facts from one mission; only methods actually used can move up the evidence ladder.

    Returns a result object with the new profile, promoted claims and whether a revision was
    written. The same ticket is idempotent and cannot double-count its evidence.
    """
    ticket_id = str(observation.get("ticket_id") or "")
    if not ticket_id:
        raise ValueError("an observation needs a ticket_id")
    current = load_profile(home, agent_id)
    if any(str(m.get("ticket_id")) == ticket_id for m in current.get("missions") or []):
        return {"profile": current, "changed": False, "promoted": [], "used_methods": [], "previous_revision": current["revision"]}
    success = _observation_success(observation)
    stamp = _now()
    new = copy.deepcopy(current)
    tasks = [t for t in observation.get("tasks") or [] if isinstance(t, dict)]
    assigned = [t for t in tasks if str((t.get("params") or {}).get("agent_id") or t.get("agent_id") or "") == agent_id]
    other_agents = sorted({
        str((t.get("params") or {}).get("agent_id") or t.get("agent_id") or "")
        for t in tasks
    } - {"", agent_id})
    attribution = "shared" if other_agents else ("exclusive" if assigned else "unattributed")
    observation = {**observation, "_attribution": attribution}
    used_ids: list[str] = []
    promoted: list[dict[str, str]] = []
    for method in new.get("methods") or []:
        if method.get("withdrawn"):
            continue  # entrée retirée par le propriétaire : ni utilisée, ni créditée, ni promue
        method_id = method.get("method_id")
        used_any = any(_method_used(t, method) for t in assigned)
        if not used_any:
            continue
        used_success = any(_method_used(t, method) and str(t.get("status")) == "succeeded" for t in assigned)
        used_ids.append(str(method_id))
        if any(str(e.get("ticket_id")) == ticket_id for e in method.get("evidence") or []):
            continue
        old = str(method.get("status") or "hypothesis")
        evidence = method.setdefault("evidence", [])
        key = str(observation.get("request_id") or ticket_id)
        prior_keys = {str(e.get("independence_key") or e.get("ticket_id") or "") for e in evidence}
        credited = bool(success and used_success and attribution == "exclusive")
        ref = _evidence_ref(observation, success, stamp)
        ref.update({"credited": credited, "attribution": attribution})
        evidence.append(ref)
        method["last_used_at"] = stamp
        new_status = old
        if credited:
            successes = [e for e in evidence if e.get("credited", e.get("success")) and e.get("success")]
            success_keys = {str(e.get("independence_key") or e.get("ticket_id") or "") for e in successes}
            if old == "hypothesis":
                new_status = "experimented"
            elif old == "experimented" and len(success_keys) >= MIN_VALIDATION_MISSIONS:
                new_status = "validated"
            elif old == "validated" and key not in prior_keys:
                new_status = "reusable"
            # reusable and contested stay as they are on a new success: a contradiction needs an owner decision
        elif attribution == "exclusive" and used_any and not success and old in TRUSTED:
            new_status = "contested"
        if new_status != old:
            method["status"] = new_status
            promoted.append({"claim_id": str(method.get("claim_id") or method_id), "from": old, "to": new_status})
    new.setdefault("missions", []).append(_mission_ref(observation, success, used_ids, stamp))
    gaps = _strings(observation.get("gaps") or [])
    if gaps:
        new["gaps"] = sorted(set(_strings(new.get("gaps")) + gaps))
    change = {
        "kind": "mission_recorded", "summary": f"Mission {ticket_id} : {'réussie' if success else 'échec ou incomplète'}.",
        "ticket_id": ticket_id, "success": success, "used_methods": used_ids,
        "promoted": promoted, "proposed_by": "factory_rule", "decided_by": "factory_rule:evidence",
    }
    result = _next_revision(home, agent_id, new, change)
    return {"profile": result, "changed": True, "promoted": promoted, "used_methods": used_ids, "previous_revision": current["revision"]}


def refresh_mission(home: str | Path, agent_id: str, observation: dict[str, Any]) -> dict[str, Any] | None:
    """Correct the factual record of an already observed mission after its ledger was reconciled.

    It never adds a second mission or promotes a method: it replaces the stored counts/evidence
    of the same ticket with a fresh deterministic observation and keeps the old record in the
    revision change. This is the missing bridge after a ledger correction (PRIO-EPIC-L-001).
    """
    ticket_id = str(observation.get("ticket_id") or "")
    current = load_profile(home, agent_id)
    old = next((m for m in current.get("missions") or [] if str(m.get("ticket_id")) == ticket_id), None)
    if old is None:
        return None
    success = _observation_success(observation)
    new = copy.deepcopy(current)
    used = [str(x) for x in old.get("method_ids_used") or []]
    ref = _mission_ref({**observation, "_attribution": old.get("attribution") or "unattributed"}, success, used, _now())
    ref["evidence_refreshed"] = True
    new["missions"] = [ref if str(m.get("ticket_id")) == ticket_id else m for m in new.get("missions") or []]
    new["gaps"] = _strings(observation.get("gaps") or [])
    change = {
        "kind": "mission_evidence_refreshed", "summary": "Preuves de la mission " + ticket_id + " relues après réconciliation du ledger.",
        "ticket_id": ticket_id, "success": success, "previous": old,
        "criteria_satisfied": ref.get("criteria_satisfied"), "criteria_total": ref.get("criteria_total"),
        "review_blocks": ref.get("review_blocks"), "proposed_by": "factory_rule", "decided_by": "observation",
    }
    return _next_revision(home, agent_id, new, change)


def set_method_withdrawn(
    home: str | Path, agent_id: str, method_id: str, withdrawn: bool, *, by: str = "the owner", reason: str = "",
) -> dict[str, Any]:
    """Retire (ou rétablit) une entrée de la fiche sans rien effacer : nouvelle révision historisée.

    L'entrée garde son statut, ses preuves et sa place dans l'historique ; marquée ``withdrawn`` elle n'est plus
    injectée dans le contexte de l'agent (méthodes, précautions) et ne reçoit plus de crédit ni de promotion.
    Rétablir est l'opération inverse, aussi historisée.
    """
    current = load_profile(home, agent_id)
    new = copy.deepcopy(current)
    method = next((m for m in new.get("methods") or [] if str(m.get("method_id") or m.get("claim_id") or "") == str(method_id)), None)
    if method is None:
        raise KeyError(method_id)
    title = str(method.get("title") or method_id)
    if withdrawn:
        if method.get("withdrawn"):
            return current
        method["withdrawn"] = {"by": str(by or "the owner"), "at": _now(), "reason": str(reason or "")}
        kind, summary = "method_withdrawn", f"Entrée « {title} » retirée par {by or 'the owner'}."
    else:
        if not method.get("withdrawn"):
            return current
        method.pop("withdrawn", None)
        kind, summary = "method_restored", f"Entrée « {title} » rétablie par {by or 'the owner'}."
    change = {
        "kind": kind, "summary": summary, "method_id": str(method_id), "proposed_by": str(by or "the owner"),
        "decided_by": "owner", "reason": str(reason or ""),
    }
    return _next_revision(home, agent_id, new, change)


def rollback(home: str | Path, agent_id: str, to_revision: int, *, by: str = "owner", reason: str = "") -> dict[str, Any]:
    """Restore an earlier revision as a new revision; never delete the intervening history."""
    versions = _versions(home, agent_id)
    if not versions:
        raise KeyError(agent_id)
    target_path = _dir(home, agent_id) / f"v{int(to_revision):04d}.json"
    if not target_path.is_file():
        raise KeyError(f"revision {to_revision}")
    target = _read(target_path)
    new = copy.deepcopy(target)
    change = {
        "kind": "rollback", "summary": f"Retour à la révision {int(to_revision)}.", "target_revision": int(to_revision),
        "proposed_by": str(by or "owner"), "decided_by": "owner", "reason": str(reason or ""),
    }
    return _next_revision(home, agent_id, new, change)


def _method_line(method: dict[str, Any], with_status: bool) -> str:
    prefix = f"- {method.get('method_id')}"
    if with_status:
        prefix += f" [{method.get('status')}]"
    return (
        f"{prefix} — {method.get('title', '')}. {method.get('summary', '')} "
        f"Conditions: {'; '.join(_strings(method.get('conditions')))}"
    )


def profile_brief(profile: dict[str, Any], *, include_experimental: bool = False, limit: int = 3200) -> str:
    """Compact planner text. Hypotheses/experimented methods are excluded unless explicit training."""
    methods = [m for m in profile.get("methods") or [] if not m.get("withdrawn") and (m.get("status") in TRUSTED or (
        include_experimental and m.get("status") in ("hypothesis", "experimented", "contested")
    ))]
    lines = [
        "AGENT PROFILE (versioned, evidence-based; do not invent mastery):",
        f"- agent {profile.get('agent_id')} | revision {profile.get('revision')} | status {profile.get('status')}",
        f"- profession: {profile.get('profession', {}).get('title', '')} — {profile.get('profession', {}).get('mandate', '')}",
    ]
    if profile.get("required_capabilities"):
        lines.append("- required capabilities: " + ", ".join(_strings(profile.get("required_capabilities"))))
    if methods:
        lines.append("Methods with evidence (use only under their stated conditions):")
        lines.extend(_method_line(m, include_experimental) for m in methods[:20])
    else:
        lines.append("No method currently has validated or reusable evidence for this agent.")
    if profile.get("gaps"):
        lines.append("- known gaps: " + ", ".join(_strings(profile.get("gaps"))[:12]))
    lines.append(
        "If you rely on one of these listed methods, put its method_id in params.agent_methods on the task(s) "
        "that implement it. This records usage for later evidence. A proposed method is never mastery by itself."
    )
    return "\n".join(lines)[:limit]


def planner_lessons(home: str | Path, agent_id: str, limit: int = 6) -> str:
    """MEM-004: failure-derived hypotheses are offered as cautions, never as validated mastery."""
    try:
        profile = load_profile(home, agent_id)
    except Exception:
        return ""
    rows = [m for m in profile.get("methods") or []
            if str(m.get("method_id") or "").startswith("lesson-") and str(m.get("status")) != "rejected"
            and not m.get("withdrawn")]
    return "\n".join(f"- [{m.get('status', 'hypothesis')}] {m.get('title', '')}: {str(m.get('summary') or '')[:500]}" for m in rows[:limit])


def planner_block(home: str | Path, agent_id: str, *, include_experimental: bool = False, limit: int = 3200) -> str:
    try:
        profile = load_profile(home, agent_id)
    except (KeyError, ValueError, json.JSONDecodeError):
        return ""
    return profile_brief(profile, include_experimental=include_experimental, limit=limit)


def assign_ticket(home: str | Path, store: Any, ticket_id: str, agent_id: str, *, training: bool = False) -> list[str]:
    """Attach an existing ticket to an agent profile without rewriting its production history.

    Tasks are only annotated (params.agent_id / params.agent_training). A later Learner tick
    attributes the finished mission to this agent; a running plan is not replayed or modified.
    """
    _check_agent_id(agent_id)
    load_profile(home, agent_id)  # refuse an unknown profile before changing any task
    tasks = list(store.find(Task, ticket_id=ticket_id))
    if not tasks:
        raise KeyError(f"ticket {ticket_id!r} has no task to attach")
    for task in tasks:
        params = dict(task.params or {})
        params["agent_id"] = agent_id
        params["agent_training"] = bool(training)
        task.params = params
        store.put(task)
    return [task.id for task in tasks]


def resolve_agent(home: str | Path, *, agent_id: str = "", profession_id: str = "") -> str:
    """Resolve an explicit agent or a profession's single profile; ambiguity is an error."""
    if agent_id:
        return agent_id
    if not profession_id:
        return ""
    wanted = _slug(profession_id)
    matches = [p["agent_id"] for p in list_profiles(home) if p.get("profession", {}).get("id") == wanted]
    if len(matches) > 1:
        raise ValueError(f"several agent profiles practice profession {profession_id!r}: choose agent_id")
    return matches[0] if matches else ""


def propose_from_observation(
    home: str | Path, agent_id: str, observation: dict[str, Any], *,
    proposed_by: str = "factory_rule:observed_success",
) -> dict[str, Any] | None:
    """Derive one hypothesis method from a successful mission trace.

    This is deterministic extraction, not a claim of generalisable mastery: the candidate is
    named after the observed sequence, carries the profession as its condition and stays a
    hypothesis until later successful missions use it. Failures do not invent a method.
    """
    if not _observation_success(observation):
        return None
    current = load_profile(home, agent_id)
    tasks = [t for t in observation.get("tasks") or [] if isinstance(t, dict) and str(t.get("status")) == "succeeded"]
    steps = [t for t in tasks if str(t.get("title") or "").strip() and str(t.get("capability") or "").strip()]
    if not steps:
        return None
    signature = "|".join(f"{t.get('capability')}:{t.get('title')}" for t in steps)
    method_id = "observed-" + hashlib.sha256(signature.encode("utf-8")).hexdigest()[:10]
    if any(m.get("method_id") == method_id for m in current.get("methods") or []):
        return current
    profession = current.get("profession") or {}
    domain = str(profession.get("id") or "—")
    title = "Séquence observée : " + " → ".join(str(t.get("capability")) for t in steps[:5])
    summary = "Trace réussie du ticket " + str(observation.get("ticket_id") or "") + " : " + " ; ".join(
        f"{i}. {t.get('title')} ({t.get('capability')})" for i, t in enumerate(steps[:12], 1)
    )
    conditions = [f"demande relevant du métier {domain}"] + _strings(current.get("specialties"))
    return propose_methods(home, agent_id, [{
        "method_id": method_id, "title": title[:240], "summary": summary[:1600], "conditions": conditions,
    }], source_ticket_id=str(observation.get("ticket_id") or ""), proposed_by=proposed_by)


def propose_from_failure(
    home: str | Path, agent_id: str, observation: dict[str, Any], *,
    proposed_by: str = "factory_rule:observed_failure",
) -> dict[str, Any] | None:
    """AGENT-003: turn an observed failure into a traceable precaution hypothesis.

    It is never a mastery claim and never auto-used: it starts as a hypothesis, points back to
    the failed ticket/criteria/blocks and still needs independent successes before it can be
    trusted. The proposal is deterministic (no model, no invented cause).
    """
    if _observation_success(observation):
        return None
    current = load_profile(home, agent_id)
    blocks = [str(b.get("text") if isinstance(b, dict) else b).strip() for b in observation.get("review_blocks") or []]
    blocks = [b for b in blocks if b]
    unsatisfied = [str(c.get("text") or "").strip() for c in observation.get("criteria") or []
                   if c.get("required", True) and str(c.get("status")) != "satisfied"]
    failed = [f"{t.get('capability')}: {t.get('title')}" for t in observation.get("tasks") or []
              if str(t.get("status")) in ("failed", "blocked") and (t.get("title") or t.get("capability"))]
    facts = blocks[:4] or unsatisfied[:4] or failed[:4]
    if not facts:
        return None
    signature = "|".join(facts)
    method_id = "lesson-" + hashlib.sha256(signature.encode("utf-8")).hexdigest()[:10]
    if any(m.get("method_id") == method_id for m in current.get("methods") or []):
        return current
    domain = str((current.get("profession") or {}).get("id") or "—")
    title = "Précaution observée : " + facts[0][:120]
    summary = "Échec observé du ticket " + str(observation.get("ticket_id") or "") + ". Avant de conclure, vérifier : " + " ; ".join(facts[:8])
    conditions = [f"demande relevant du métier {domain}", "le résultat présente un critère non satisfait ou un blocage de revue"]
    return propose_methods(home, agent_id, [{
        "method_id": method_id, "title": title[:240], "summary": summary[:1600], "conditions": conditions,
    }], source_ticket_id=str(observation.get("ticket_id") or ""), proposed_by=proposed_by)


def observe_ticket(host: Any, ticket_id: str) -> dict[str, Any]:
    """Read existing ticket facts into an observation shape accepted by record_mission.

    Read-only: it does not evaluate the meta-planner, call a model, write events or change ticket
    status. If no stored progress exists, deterministic meta.observe() is used to read it.
    """
    from . import meta

    store = host.engine.store
    ticket = store.require(Ticket, ticket_id)
    summary = meta.summary(store, ticket_id) or {}
    ledger = summary.get("ledger") or meta.load_goal(store, ticket_id)
    progress = summary.get("progress")
    if progress is None and ledger:
        try:
            progress = meta.observe(host, ticket_id, ledger)
        except Exception:
            progress = None
    progress = progress or {}
    tasks = list(store.find(Task, ticket_id=ticket_id))
    task_rows = []
    for task in tasks:
        runs = list(store.find(Run, task_id=task.id))
        params = task.params or {}
        task_rows.append({
            "id": task.id, "title": task.title, "capability": task.capability,
            "status": getattr(task.status, "value", str(task.status)),
            "params": params, "skills": _strings(params.get("skills") or []),
            "agent_methods": _task_methods({"params": params}),
            "run_ids": [r.id for r in runs], "component_ids": sorted({r.component_id for r in runs}),
            "artifact_ids": list(task.artifact_ids or []),
        })
    criteria = progress.get("criteria") or []
    if not criteria and ledger:
        criteria = [
            {"id": c.get("id"), "text": c.get("text"), "status": c.get("status", "unsatisfied"),
             "required": c.get("required", True), "evidence_ids": c.get("evidence_ids") or [],
             "blueprint_criterion_id": c.get("blueprint_criterion_id")}
            for c in ledger.get("success_criteria") or []
        ]
    review = progress.get("review") or {}
    blocks = [str(b.get("text") or b.get("key") or "")[:500] for b in review.get("blocks") or []]
    evidence_ids = sorted({str(e) for c in criteria for e in c.get("evidence_ids") or [] if e})
    artifact_ids = sorted({str(i) for c in progress.get("artifacts", {}).get("items") or [] for i in [c.get("id")] if i})
    gaps = [str(g.get("text") or g.get("key") or "")[:300] for g in progress.get("gaps") or []]
    return {
        "ticket_id": ticket_id, "title": ticket.title,
        "request_id": str(getattr(ticket, "request_id", "") or ""),
        "parent_id": str(getattr(ticket, "parent_id", "") or ""),
        "ticket_status": getattr(ticket.status, "value", str(ticket.status)),
        "criteria": [
            {"id": c.get("id"), "text": c.get("text"), "status": c.get("status"), "required": c.get("required", True),
             "evidence_ids": c.get("evidence_ids") or [], "blueprint_criterion_id": c.get("blueprint_criterion_id")}
            for c in criteria
        ],
        "criteria_all_satisfied": bool(progress.get("criteria_all_satisfied", False)),
        "owner_accepted": bool(_owner_accepted(host, ticket_id)),
        "review_blocks": blocks, "evidence_ids": evidence_ids, "artifact_ids": artifact_ids,
        "tasks": task_rows, "gaps": gaps,
    }


def _owner_accepted(host: Any, ticket_id: str) -> Any:
    try:
        from . import owner_acceptance

        store = getattr(getattr(host, "engine", None), "store", None) or getattr(host, "store", None)
        return owner_acceptance.get(store, ticket_id)
    except Exception:
        return None


def collect_finished(host: Any) -> list[dict[str, Any]]:
    """Record observed missions for profiles explicitly selected by ``params.agent_id``.

    Opt-in: tickets without an agent_id are never touched. Idempotent by ticket. Called from
    the orchestrator's existing meta tick; no model or new loop is involved.
    """
    home = getattr(host, "home", None) or getattr(getattr(host, "settings", None), "home", None)
    if not home:
        return []
    store = getattr(getattr(host, "engine", None), "store", None) or getattr(host, "store", None)
    if store is None:
        return []
    pending: dict[tuple[str, str], None] = {}
    ticket_agents: dict[str, set[str]] = {}
    for status in (TicketStatus.DONE, TicketStatus.FAILED):
        for ticket in store.find(Ticket, status=status):
            for task in store.find(Task, ticket_id=ticket.id):
                agent_id = str((task.params or {}).get("agent_id") or "")
                if agent_id:
                    pending[(agent_id, ticket.id)] = None
                    ticket_agents.setdefault(ticket.id, set()).add(agent_id)
    out: list[dict[str, Any]] = []
    for agent_id, ticket_id in pending:
        try:
            if not _versions(home, agent_id):
                continue
            observation = observe_ticket(host, ticket_id)
            if len(ticket_agents.get(ticket_id, set())) > 1:
                observation = {
                    **observation,
                    "tasks": [
                        row for row in observation.get("tasks") or []
                        if isinstance(row, dict)
                        and str((row.get("params") or {}).get("agent_id") or row.get("agent_id") or "") == agent_id
                    ],
                }
            result = record_mission(home, agent_id, observation)
            if result.get("changed") and not result.get("used_methods"):
                if _observation_success(observation):
                    proposed = propose_from_observation(home, agent_id, observation)
                else:
                    proposed = propose_from_failure(home, agent_id, observation)
                if proposed is not None:
                    result = {**result, "profile": proposed}
        except (KeyError, ValueError):
            continue
        if result.get("changed"):
            out.append({"agent_id": agent_id, "ticket_id": ticket_id, **result})
    return out
