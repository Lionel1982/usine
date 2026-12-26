"""Product-first planning data: blueprint, entities, asset requirements and manifest.

The planner used to jump from a request straight to executable tasks. This module keeps the
product representation it must design first: the entities that make the product (one character
remains one character even with several sprites), the resources each one needs and the manifest
that follows them from planning to inspection and integration.

Nothing here launches a model or a generation. The planner passes its structured `blueprint`
through the existing PLAN_SCHEMA; deterministic helpers normalize it, bind tasks to asset ids,
save the two JSON documents as ordinary artifacts and audit coherence later.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import conformance
from .contracts import Artifact, Run, Task

BLUEPRINT_NAME = "product/blueprint.json"
MANIFEST_NAME = "product/asset_manifest.json"
AUDIT_NAME = "product/coherence_report.json"
BLUEPRINT_SCHEMA_ID = "usine.product/blueprint@1"
MANIFEST_SCHEMA_ID = "usine.product/asset_manifest@1"

PRODUCER_CAPABILITIES = (
    "media.image",
    "media.video",
    "media.workflow",
    "media.audio",
    "media.music",
    "render.multiview",
)
CODE_CAPABILITIES = ("software.generate", "software.change")


def blueprint_schema() -> dict[str, Any]:
    """The optional `blueprint` property inserted in PLAN_SCHEMA. Kept permissive on auxiliary
    fields so small local models describe the product instead of fighting JSON schema details."""
    string_list = {"type": "array", "items": {"type": "string"}}
    return {
        "type": "object",
        "properties": {
            "intent": {"type": "string"},
            "description": {"type": "string"},
            "domain": {"type": "string"},
            "functional_scope": string_list,
            "composition": string_list,
            "user_scenarios": string_list,
            "success_criteria": string_list,
            "criteria": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["criterion_id", "text"],
                    "properties": {
                        "criterion_id": {"type": "string"},
                        "text": {"type": "string"},
                        "kind": {"type": "string"},
                        "domain": {"type": "string"},
                        "required": {"type": "boolean"},
                        "verification": {"type": "string"},
                    },
                },
            },
            "constraints": string_list,
            "art_direction": {"type": "object"},
            "entities": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["entity_id", "category", "name", "description", "role"],
                    "properties": {
                        "entity_id": {"type": "string"},
                        "category": {"type": "string"},
                        "name": {"type": "string"},
                        "description": {"type": "string"},
                        "role": {"type": "string"},
                        "properties": {"type": "object"},
                        "relations": {"type": "array"},
                    },
                },
            },
            "assets": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["asset_id", "entity_id", "name", "type", "description"],
                    "properties": {
                        "asset_id": {"type": "string"},
                        "entity_id": {"type": "string"},
                        "name": {"type": "string"},
                        "type": {"type": "string"},
                        "description": {"type": "string"},
                        "required": {"type": "boolean"},
                        "format": {"type": "string"},
                        "dimensions": {"type": "string"},
                        "orientation": {"type": "string"},
                        "transparency": {"type": "string"},
                        "style": {"type": "string"},
                        "references": string_list,
                        "target_path": {"type": "string"},
                        "usage": string_list,
                        "tags": string_list,
                        "multiple_in_file": {"type": "boolean"},
                        "expected_elements": string_list,
                    },
                },
            },
            "relations": {"type": "array"},
        },
    }


def _text(value: Any, default: str = "") -> str:
    return str(value).strip() if value is not None else default


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if str(x).strip()]
    return []


def _fold(value: str) -> str:
    return unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()


def _slug(value: str, fallback: str = "item") -> str:
    out = re.sub(r"[^a-z0-9]+", "_", _fold(value)).strip("_")
    return out[:64] or fallback


def _stable(prefix: str, value: str, used: set[str]) -> str:
    base = value if value.startswith(prefix + "_") else f"{prefix}_{value}"
    base = re.sub(r"[^a-z0-9_]+", "_", _fold(base)).strip("_")[:72] or f"{prefix}_item"
    candidate, n = base, 2
    while candidate in used:
        candidate = f"{base}_{n}"
        n += 1
    used.add(candidate)
    return candidate


# PLAN-001: the first measure of how a request was understood. It is a deterministic gap detector
# between the request's explicit constraints/unknowns and the final spec, not a comprehension score:
# a model can still be wrong in a way this word check cannot see. The report only claims what the
# words show — a constraint the spec never addresses is surfaced, and a declared unknown is marked
# "addressed" only when its terms actually appear in the spec.
_CONSTRAINT_MARKERS = {
    "doit", "devra", "devront", "obligatoire", "obligatoirement", "imperatif", "requis", "requise",
    "must", "required", "shall",
    "sans", "aucun", "aucune", "interdit", "interdite", "jamais", "without", "never", "forbidden",
    "avant", "apres", "abord", "ensuite", "before", "after", "first",
}
_STOPWORDS = {
    "dans", "avec", "pour", "par", "sur", "sous", "une", "des", "les", "leur", "leurs", "cette",
    "ces", "cela", "ainsi", "entre", "chaque", "aussi", "plus", "peut", "peuvent", "sont", "etre",
    "tout", "tous", "avoir", "puis", "mais", "comme", "the", "and", "with", "for", "are", "that",
    "this", "each", "also", "from", "into",
}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]{2,}", _fold(text))


def comprehension_report(
    request: str,
    *,
    spec: str = "",
    acceptance: list[str] | tuple[str, ...] = (),
    constraints: list[str] | tuple[str, ...] = (),
    unknowns: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Compare the explicit constraints and declared unknowns of a request with the final spec."""
    coverage_words = set(_words(" ".join([spec, *acceptance, *constraints])))
    detected: list[str] = []
    missing: list[str] = []
    for clause in re.split(r"[.!?;,\n]+", request or ""):
        clause = clause.strip()
        if not clause:
            continue
        tokens = _words(clause)
        if not any(m in tokens for m in _CONSTRAINT_MARKERS):
            continue
        detected.append(clause)
        content = [w for w in tokens if len(w) >= 4 and w not in _STOPWORDS and w not in _CONSTRAINT_MARKERS]
        if content and not any(w in coverage_words for w in content):
            missing.append(clause)
    unknown_rows = []
    for unknown in unknowns:
        content = [w for w in _words(str(unknown)) if len(w) >= 4 and w not in _STOPWORDS]
        status = "addressed" if content and any(w in coverage_words for w in content) else "open"
        unknown_rows.append({"text": str(unknown), "status": status})
    coverage = round(1 - len(missing) / len(detected), 3) if detected else None
    return {
        "constraints_detected": detected,
        "constraints_missing": missing,
        "unknowns": unknown_rows,
        "coverage": coverage,
    }


def _infer_domain(request: str, tasks: list[dict[str, Any]] | None) -> str:
    low = _fold(request)
    caps = {str(t.get("capability", "")) for t in tasks or []}
    if any(x in low for x in ("jeu", "game", "gameplay", "joueur", "player")):
        return "game"
    if any(cap.startswith(("media.video", "content.video")) for cap in caps) or "vidéo" in low or "video" in low:
        return "video"
    if any(cap == "media.workflow" for cap in caps) or any(x in low for x in ("3d", "glb", "figurine", "modèle 3d")):
        return "3d"
    if any(cap.startswith("media.audio") for cap in caps) or any(x in low for x in ("musique", "chanson", "morceau")):
        return "music"
    if any(cap.startswith("software.") for cap in caps) or any(x in low for x in ("application", "logiciel", "site web", "programme")):
        return "application"
    if any(cap.startswith("media.image") for cap in caps) or any(x in low for x in ("image", "illustration", "affiche")):
        return "image"
    if any(x in low for x in ("document", "rapport", "présentation", "presentation")):
        return "document"
    return "product"


def _relations(value: Any) -> list[dict[str, str]]:
    out = []
    for item in value or []:
        if isinstance(item, dict):
            out.append({k: _text(item.get(k)) for k in ("type", "target", "description") if _text(item.get(k))})
        elif _text(item):
            text = _text(item)
            target = text.rsplit("->", 1)[-1].strip() if "->" in text else text
            out.append({"type": "relates_to", "target": target, "description": text})
    return out


def _fallback_blueprint(request: str, ticket_id: str, title: str, tasks: list[dict[str, Any]] | None) -> dict[str, Any]:
    """A small, honest product skeleton when the planner omitted the blueprint.

    It never invents visual content: it only turns real producer tasks into named asset requirements.
    """
    task_list = list(tasks or [])
    entities: list[dict[str, Any]] = []
    assets: list[dict[str, Any]] = []
    entity_id = "ent_product"
    entities.append({
        "entity_id": entity_id, "category": "product", "name": title or "Produit",
        "description": (request[:500] if request else "Produit demandé"), "role": "produit principal",
        "properties": {}, "relations": [], "requires_assets": bool(task_list),
    })
    for i, task in enumerate(task_list, 1):
        cap = str(task.get("capability", ""))
        if cap not in PRODUCER_CAPABILITIES:
            continue
        params = task.get("params") or {}
        name = _text(params.get("save_as")) or _text(task.get("title")) or f"Ressource {i}"
        desc = _text(params.get("prompt")) or _text(params.get("description")) or _text(task.get("title"))
        asset_id = _slug(name, f"asset_{i}")
        fmt = "png" if cap in ("media.image", "media.workflow", "render.multiview") else "bin"
        assets.append({
            "asset_id": asset_id, "entity_id": entity_id, "name": name,
            "type": "image" if fmt == "png" else cap.split(".")[-1], "description": desc,
            "required": True, "format": fmt, "target_path": _text(params.get("save_as")) or f"assets/{asset_id}.{fmt}",
            "usage": [_text(task.get("title"))], "tags": [], "multiple_in_file": False,
            "expected_elements": [], "origin_task_id": task.get("id"),
        })
    if not assets:
        entities[0]["requires_assets"] = False
    return {
        "intent": request, "description": request[:800], "domain": _infer_domain(request, task_list),
        "functional_scope": [], "composition": [], "user_scenarios": [], "success_criteria": [],
        "constraints": {"technical": [], "artistic": []},
        "art_direction": {"style": "", "palette": [], "references": [], "rules": []},
        "entities": entities, "assets": assets, "relations": [],
    }


def normalise_blueprint(
    raw: Any,
    request: str,
    ticket_id: str,
    title: str = "",
    tasks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate and stabilize ids. Missing pieces are filled with explicit, non-invented defaults."""
    source = raw if isinstance(raw, dict) and raw else _fallback_blueprint(request, ticket_id, title, tasks)
    used_entities: set[str] = set()
    entities: list[dict[str, Any]] = []
    aliases: dict[str, str] = {}
    for index, item in enumerate(source.get("entities") or []):
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        original = _text(item.get("entity_id") or item.get("id") or item.get("name") or f"item_{index + 1}")
        eid = _stable("ent", _slug(original, f"item_{index + 1}"), used_entities)
        aliases[original] = aliases[original.lower()] = eid
        if _text(item.get("name")):
            aliases[_text(item.get("name")).lower()] = eid
        ent = {
            "entity_id": eid,
            "category": _text(item.get("category"), "entity").lower(),
            "name": _text(item.get("name"), eid),
            "description": _text(item.get("description")),
            "role": _text(item.get("role")),
            "properties": item.get("properties") if isinstance(item.get("properties"), dict) else {},
            "relations": _relations(item.get("relations")),
            "requires_assets": bool(item.get("requires_assets", True)),
            "asset_ids": [],
        }
        entities.append(ent)
    if not entities:
        entities = [{
            "entity_id": "ent_product", "category": "product", "name": title or "Produit",
            "description": (request[:300] if request else ""), "role": "produit principal",
            "properties": {}, "relations": [], "requires_assets": bool(source.get("assets")), "asset_ids": [],
        }]
        aliases["ent_product"] = "ent_product"

    used_assets: set[str] = set()
    assets: list[dict[str, Any]] = []
    for index, item in enumerate(source.get("assets") or []):
        if isinstance(item, str):
            item = {"name": item, "entity_id": "ent_product"}
        if not isinstance(item, dict):
            continue
        original = _text(item.get("asset_id") or item.get("id") or item.get("name") or f"asset_{index + 1}")
        aid = _stable("asset", _slug(original, f"asset_{index + 1}"), used_assets)
        raw_entity = _text(item.get("entity_id") or item.get("entity"))
        eid = aliases.get(raw_entity) or aliases.get(raw_entity.lower())
        if not eid:
            # An unexpected reference becomes a visible extra entity rather than silently disappearing.
            eid = _stable("ent", _slug(raw_entity or "unspecified", "unspecified"), used_entities)
            entities.append({
                "entity_id": eid, "category": "entity", "name": raw_entity or "Entité non précisée",
                "description": "", "role": "", "properties": {}, "relations": [], "requires_assets": True, "asset_ids": [],
            })
            aliases[raw_entity or eid] = eid
        fmt = _text(item.get("format"), "png").lower().lstrip(".")
        asset = {
            "asset_id": aid, "entity_id": eid, "name": _text(item.get("name"), aid),
            "type": _text(item.get("type"), "image").lower(), "description": _text(item.get("description")),
            "required": bool(item.get("required", True)), "format": fmt,
            "dimensions": _text(item.get("dimensions")), "orientation": _text(item.get("orientation")),
            "transparency": _text(item.get("transparency")), "style": _text(item.get("style")),
            "references": _strings(item.get("references")), "target_path": _text(item.get("target_path")),
            "usage": _strings(item.get("usage") or item.get("usages")), "tags": _strings(item.get("tags")),
            "multiple_in_file": bool(item.get("multiple_in_file", False)),
            "expected_elements": _strings(item.get("expected_elements")),
        }
        if not asset["target_path"]:
            asset["target_path"] = f"assets/{aid}.{fmt or 'bin'}"
        if not asset["usage"]:
            asset["usage"] = [_text(item.get("role") or asset["description"] or asset["name"])]
        if item.get("origin_task_id"):
            asset["origin_task_id"] = _text(item.get("origin_task_id"))
        assets.append(asset)

    for ent in entities:
        ent["asset_ids"] = [a["asset_id"] for a in assets if a["entity_id"] == ent["entity_id"]]
    raw_dir = source.get("art_direction") if isinstance(source.get("art_direction"), dict) else {}
    raw_constraints = source.get("constraints")
    if isinstance(raw_constraints, dict):
        technical = _strings(raw_constraints.get("technical"))
        artistic = _strings(raw_constraints.get("artistic"))
    else:
        technical = _strings(raw_constraints)
        artistic = []
    relations = _relations(source.get("relations"))
    if not relations:
        for ent in entities:
            for rel in ent["relations"]:
                relations.append({"from": ent["entity_id"], **rel})
    used_criteria: set[str] = set()
    criteria: list[dict[str, Any]] = []
    for item in source.get("criteria") or []:
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        text = _text(item.get("text") or item.get("statement") or item.get("description"))
        if not text:
            continue
        cid = _stable("crit", _slug(_text(item.get("criterion_id") or item.get("id") or f"criterion_{len(criteria) + 1}")), used_criteria)
        criteria.append({
            "criterion_id": cid,
            "text": text,
            "kind": _text(item.get("kind"), "acceptance").lower(),
            "domain": conformance.normalise_domain(item.get("domain"), _text(item.get("kind"), "acceptance")),
            "required": bool(item.get("required", True)),
            "verification": _text(item.get("verification") or item.get("how_to_verify")),
        })
    if not criteria:
        for text in _strings(source.get("success_criteria")):
            cid = _stable("crit", f"criterion_{len(criteria) + 1}", used_criteria)
            criteria.append({"criterion_id": cid, "text": text, "kind": "acceptance", "domain": "acceptance",
                             "required": True, "verification": ""})
    return {
        "schema": BLUEPRINT_SCHEMA_ID,
        "blueprint_id": "bp_" + _slug(ticket_id, "ticket"),
        "ticket_id": ticket_id,
        "title": title,
        "intent": _text(source.get("intent"), request),
        "description": _text(source.get("description"), request[:600]),
        "domain": _text(source.get("domain"), _infer_domain(request, tasks)).lower(),
        "functional_scope": _strings(source.get("functional_scope")),
        "composition": _strings(source.get("composition")),
        "user_scenarios": _strings(source.get("user_scenarios")),
        "constraints": {"technical": technical, "artistic": artistic},
        "success_criteria": _strings(source.get("success_criteria")),
        "criteria": criteria,
        "art_direction": {
            "style": _text(raw_dir.get("style")),
            "palette": _strings(raw_dir.get("palette")),
            "references": _strings(raw_dir.get("references")),
            "rules": _strings(raw_dir.get("rules") or raw_dir.get("composition_rules")),
        },
        "entities": entities,
        "assets": assets,
        "relations": relations,
        "source": "planner_llm" if isinstance(raw, dict) and raw else "planner_fallback",
    }


def blueprint_brief(bp: dict[str, Any], limit: int = 7000) -> str:
    """Compact text injected in the planning prompt before the task graph is derived."""
    lines = [
        "PRODUCT BLUEPRINT (design this product BEFORE deriving the task graph):",
        f"- domain: {bp.get('domain', '')}",
        f"- description: {bp.get('description', '')[:900]}",
        f"- functional scope: {'; '.join(bp.get('functional_scope') or [])[:900]}",
        f"- composition: {'; '.join(bp.get('composition') or [])[:700]}",
        f"- success criteria: {'; '.join(bp.get('success_criteria') or [])[:700]}",
        f"- art direction: {json.dumps(bp.get('art_direction') or {}, ensure_ascii=False)[:900]}",
        "ENTITIES (stable logical identities, never one entity per file):",
    ]
    for e in bp.get("entities") or []:
        lines.append(f"- {e['entity_id']} | {e.get('category','')} | {e.get('name','')} | role: {e.get('role','')[:160]} | {e.get('description','')[:180]}")
    lines.append("ASSET REQUIREMENTS (every required asset must be produced by a task or already be an attached input):")
    for a in bp.get("assets") or []:
        lines.append(
            f"- {a['asset_id']} | entity={a['entity_id']} | {a.get('name','')} | type={a.get('type','')} | "
            f"required={bool(a.get('required', True))} | target={a.get('target_path','')} | usage={'; '.join(a.get('usage') or [])[:160]} | "
            f"{a.get('description','')[:180]} | multiple_in_file={bool(a.get('multiple_in_file'))}"
        )
    lines.append("VERIFIABLE CRITERIA (task/subgoal criterion_ids must reference these ids):")
    for c in bp.get("criteria") or []:
        lines.append(
            f"- {c.get('criterion_id')} | {c.get('kind','acceptance')} | domain={c.get('domain') or 'acceptance'} | "
            f"required={c.get('required', True)} | "
            f"{c.get('text','')[:260]} | verification={c.get('verification','')[:180]}"
        )
    lines.append(
        "Each criterion must name its requirement domain in `domain`. For a game or interactive "
        "product use the precise domains: scene, transition, movement, interaction, inventory, "
        "dialogue, puzzle, progression, resolution. For other products use functional, content, "
        "interface, visual, audio, quality, performance, security, accessibility, acceptance or "
        "assets_validated. One observable requirement per criterion, never a global score."
    )
    text = "\n".join(lines)
    return text[:limit]


def manifest_from_blueprint(bp: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    entries = []
    for a in bp.get("assets") or []:
        entries.append({
            "asset_id": a["asset_id"],
            "entity_id": a["entity_id"],
            "name": a.get("name", ""),
            "type": a.get("type", "image"),
            "tags": list(a.get("tags") or []),
            "description": a.get("description", ""),
            "required": bool(a.get("required", True)),
            "target_path": a.get("target_path", ""),
            "usages": list(a.get("usage") or []),
            "expected": {
                "format": a.get("format", ""),
                "dimensions": a.get("dimensions", ""),
                "orientation": a.get("orientation", ""),
                "transparency": a.get("transparency", ""),
                "style": a.get("style", ""),
                "multiple_in_file": bool(a.get("multiple_in_file", False)),
                "expected_elements": list(a.get("expected_elements") or []),
            },
            "status": "planned",
            "file": None,
            "artifact_id": None,
            "format": None,
            "dimensions": None,
            "provider": None,
            "producer": None,
            "inspection": {
                "state": "pending", "method": None, "checked_at": None,
                "findings": [], "uncertainties": [], "confidence": None,
            },
            "validation": {"state": "pending", "reasons": [], "validated_at": None},
            "representations": [],
        })
    return {
        "schema": MANIFEST_SCHEMA_ID,
        "manifest_id": "am_" + bp["blueprint_id"].removeprefix("bp_"),
        "ticket_id": bp.get("ticket_id"),
        "blueprint_id": bp["blueprint_id"],
        "created_at": now,
        "updated_at": now,
        "assets": entries,
        "coverage": {},
        "issues": [],
    }


def _tokens(text: str) -> set[str]:
    words = {w for w in re.findall(r"[a-z0-9]{3,}", _fold(text))}
    return {w for w in words if w not in {"les", "des", "une", "pour", "avec", "dans", "the", "and", "for", "with", "from"}}


def _score_asset(task: dict[str, Any], asset: dict[str, Any]) -> int:
    text = " ".join(
        _text(x) for x in (
            task.get("title"), (task.get("params") or {}).get("prompt"),
            (task.get("params") or {}).get("instructions"), (task.get("params") or {}).get("description"),
            (task.get("params") or {}).get("save_as"),
        )
    )
    hay = _tokens(text)
    words = _tokens(" ".join([
        asset.get("asset_id", ""), asset.get("name", ""), asset.get("description", ""),
        " ".join(asset.get("tags") or []), " ".join(asset.get("usage") or []),
    ]).replace("_", " "))
    return len(hay & words)


def bind_tasks(tasks: list[dict[str, Any]], bp: dict[str, Any]) -> dict[str, Any]:
    """Attach stable asset ids to producers, and asset usage to code tasks. Returns coverage facts.

    Explicit `params.asset_ids` from the planner always win. Otherwise a producer is bound by
    keyword overlap only (no fabricated confidence); unbound required assets stay visible as gaps.
    """
    assets = {a["asset_id"]: a for a in bp.get("assets") or []}
    all_ids = list(assets)
    for task in tasks:
        params = task.setdefault("params", {})
        params["blueprint_id"] = bp.get("blueprint_id")
        cap = str(task.get("capability", ""))
        explicit = params.get("asset_ids")
        if isinstance(explicit, list):
            params["asset_ids"] = [str(x) for x in explicit if str(x) in assets]
        if cap in CODE_CAPABILITIES:
            params["uses_assets"] = [str(x) for x in (params.get("uses_assets") or all_ids) if str(x) in assets]
            continue
        if cap not in PRODUCER_CAPABILITIES or not assets:
            continue
        chosen = list(params.get("asset_ids") or [])
        for aid, asset in assets.items():
            if asset.get("origin_task_id") == task.get("id") and aid not in chosen:
                chosen.append(aid)
            elif aid not in chosen and _score_asset(task, asset) >= 2:
                chosen.append(aid)
        params["asset_ids"] = chosen
    return plan_coverage(bp, tasks)


def plan_coverage(bp: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """What the graph promises to produce/consume, before any generation has happened."""
    assets = bp.get("assets") or []
    producers: dict[str, list[str]] = {a["asset_id"]: [] for a in assets}
    consumers: dict[str, list[str]] = {a["asset_id"]: [] for a in assets}
    for task in tasks or []:
        params = task.get("params") or {}
        for aid in params.get("asset_ids") or []:
            if aid in producers:
                producers[aid].append(task.get("id") or task.get("title") or "?")
        for aid in params.get("uses_assets") or []:
            if aid in consumers:
                consumers[aid].append(task.get("id") or task.get("title") or "?")
    gaps = [a["asset_id"] for a in assets if a.get("required", True) and not producers[a["asset_id"]]]
    return {
        "required_assets": [a["asset_id"] for a in assets if a.get("required", True)],
        "producers": producers,
        "consumers": consumers,
        "gaps": gaps,
        "integration_tasks": [t.get("id") for t in tasks or [] if t.get("capability") in CODE_CAPABILITIES],
    }


def _put_artifacts(ctx: Any, bp: dict[str, Any], manifest: dict[str, Any]) -> None:
    """Save through the RunContext when it supports artifacts (fake unit contexts may not)."""
    save = getattr(ctx, "save_json", None)
    if not callable(save):
        return
    try:
        save(BLUEPRINT_NAME, bp)
        save(MANIFEST_NAME, manifest)
        save(AUDIT_NAME, audit_manifest(bp, manifest))
    except TypeError:
        # Very small test doubles accept save_json(name, obj) only; that is enough.
        save(BLUEPRINT_NAME, bp)
        save(MANIFEST_NAME, manifest)


def prepare_for_plan(
    ctx: Any,
    raw_blueprint: Any,
    request: str,
    tasks: list[dict[str, Any]],
    attachments: list[str] | None = None,
) -> dict[str, Any] | None:
    """Normalize, bind, save and audit the product design just before the planner returns its graph.

    For short requests without a structured blueprint, leave existing plans untouched; models
    see the blueprint field in PLAN_SCHEMA and are explicitly asked to fill it.
    """
    if not raw_blueprint and len(request or "") < 500:
        return None
    ticket_id = str(getattr(getattr(ctx, "task", None), "ticket_id", ""))
    bp = normalise_blueprint(raw_blueprint, request, ticket_id, tasks=tasks)
    coverage = bind_tasks(tasks, bp)
    manifest = manifest_from_blueprint(bp)
    manifest["coverage"] = coverage
    report = audit_manifest(bp, manifest)
    manifest["issues"] = report["issues"]
    _put_artifacts(ctx, bp, manifest)
    return {"blueprint": bp, "manifest": manifest, "coverage": coverage, "report": report}


def _image_facts(path: Path) -> dict[str, Any]:
    """Read what is verifiable in the file; never infer what the pixels depict."""
    facts: dict[str, Any] = {"format": path.suffix.lstrip(".").upper() or None, "dimensions": None, "uncertainties": []}
    try:
        from PIL import Image

        with Image.open(path) as im:
            facts["format"] = im.format or facts["format"]
            facts["dimensions"] = {"width": int(im.width), "height": int(im.height)}
            facts["mode"] = im.mode
    except Exception as e:  # Pillow may not know a codec; report uncertainty instead of inventing facts
        facts["uncertainties"].append(f"dimensions/format non lus : {type(e).__name__}: {str(e)[:120]}")
    return facts


def _latest(store: Any, ticket_id: str, name: str) -> Artifact | None:
    found = [a for a in store.find(Artifact, ticket_id=ticket_id) if a.name == name]
    return max(found, key=lambda a: a.version) if found else None


def load_json(store: Any, artifacts: Any, ticket_id: str, name: str) -> dict[str, Any] | None:
    art = _latest(store, ticket_id, name)
    if art is None:
        return None
    try:
        return json.loads(artifacts.read_text(art))
    except Exception:
        return None


def append_visual_inspection(entry: dict[str, Any], inspection: dict[str, Any]) -> None:
    """Record a visual inspector's observations without replacing what another inspection found."""
    current = entry.setdefault("inspection", {})
    current.update(inspection or {})
    if current.get("findings"):
        current["state"] = "done"


def _fill_asset_from_artifact(entry: dict[str, Any], art: Artifact, artifacts: Any, store: Any) -> None:
    task = store.get(Task, art.task_id) if art.task_id else None
    runner = store.get(Run, art.run_id) if art.run_id else None
    facts = _image_facts(artifacts.path(art)) if str(art.mime or "").startswith("image/") else {
        "format": None, "dimensions": None, "uncertainties": ["analyse déterministe indisponible pour ce type"],
    }
    entry.update({
        "status": "produced", "file": art.name, "artifact_id": art.id,
        "format": facts.get("format"), "dimensions": facts.get("dimensions"),
        "provider": art.metadata.get("provider") or (runner.component_id if runner else None) or "inconnu",
        "producer": {"task_id": art.task_id, "task_title": (task.title if task else None), "run_id": art.run_id},
        "image_facts": {k: v for k, v in facts.items() if k not in ("uncertainties",)},
    })
    current_inspection = entry.setdefault("inspection", {})
    current_inspection.setdefault("uncertainties", []).extend(facts.get("uncertainties") or [])
    if art.metadata.get("visual_inspection"):
        append_visual_inspection(entry, art.metadata["visual_inspection"])


def link_artifact(manifest: dict[str, Any], asset_id: str, art: Artifact, artifacts: Any, store: Any) -> None:
    """Explicit link used when backfilling a manifest for artifacts produced before manifests existed."""
    entry = next((e for e in manifest.get("assets") or [] if e["asset_id"] == asset_id), None)
    if entry is not None:
        _fill_asset_from_artifact(entry, art, artifacts, store)


def reconcile(manifest: dict[str, Any], bp: dict[str, Any], store: Any, artifacts: Any, ticket_id: str) -> dict[str, Any]:
    """Attach produced image/media artifacts to manifest entries using only real evidence.

    Evidence: explicit asset_ids metadata or task params; exact target_path/artifact name; one
    existing artifact already linked. Everything else stays unlinked (reported by audit).
    """
    entries = {e["asset_id"]: e for e in manifest.get("assets") or []}
    all_artifacts = store.find(Artifact, ticket_id=ticket_id)
    assigned = {e.get("artifact_id") for e in entries.values() if e.get("artifact_id")}
    for entry in entries.values():
        if entry.get("artifact_id"):
            existing = store.get(Artifact, entry["artifact_id"])
            if existing is not None:
                _fill_asset_from_artifact(entry, existing, artifacts, store)
    unlinked: list[str] = []
    for art in sorted(all_artifacts, key=lambda a: (a.name, a.version)):
        if not (str(art.mime or "").startswith(("image/", "video/", "audio/")) or art.kind in ("image", "audio", "video")):
            continue
        if art.id in assigned:
            continue
        ids = list(art.metadata.get("asset_ids") or [])
        task = store.get(Task, art.task_id) if art.task_id else None
        if not ids and task is not None:
            ids = list((task.params or {}).get("asset_ids") or [])
        if not ids:
            rel = art.name.split("/", 1)[-1]
            ids = [aid for aid, e in entries.items() if rel == e.get("target_path") or art.name == e.get("target_path")]
        if not ids:
            unlinked.append(art.id)
            continue
        for aid in ids:
            entry = entries.get(aid)
            if entry is None:
                unlinked.append(art.id)
                continue
            # keep the latest produced version for each asset
            prev = entry.get("artifact_id")
            if prev and prev != art.id:
                prev_art = store.get(Artifact, prev)
                if prev_art is not None and prev_art.version > art.version and prev_art.name == art.name:
                    continue
            _fill_asset_from_artifact(entry, art, artifacts, store)
            assigned.add(art.id)
    manifest["unlinked_artifacts"] = unlinked
    manifest["updated_at"] = datetime.now(UTC).isoformat()
    return manifest


def audit_manifest(bp: dict[str, Any], manifest: dict[str, Any], unlinked: list[str] | None = None) -> dict[str, Any]:
    """Coherence between blueprint, entities, required assets, produced files and validation."""
    issues: list[dict[str, Any]] = []
    assets = manifest.get("assets") or []
    entities = bp.get("entities") or []
    by_id = {e["asset_id"]: e for e in assets}
    for e in entities:
        if e.get("requires_assets", True) and not any(a["entity_id"] == e["entity_id"] for a in assets):
            issues.append({"code": "entity_without_required_asset", "entity_id": e["entity_id"], "message": f"Entité sans ressource requise : {e.get('name', e['entity_id'])}"})
    for a in assets:
        aid = a["asset_id"]
        if not a.get("target_path") or not a.get("usages"):
            issues.append({"code": "asset_without_destination", "asset_id": aid, "message": f"Ressource sans emplacement ou usage : {aid}"})
        if a.get("required", True) and not a.get("artifact_id"):
            issues.append({"code": "required_asset_missing", "asset_id": aid, "entity_id": a.get("entity_id"), "message": f"Ressource requise non produite : {a.get('name', aid)}"})
        if a.get("artifact_id") and not a.get("file"):
            issues.append({"code": "file_missing", "asset_id": aid, "message": f"Artefact sans fichier : {aid}"})
        if (a.get("validation") or {}).get("state") == "rejected":
            issues.append({"code": "asset_rejected", "asset_id": aid, "message": f"Ressource rejetée : {a.get('name', aid)}"})
        findings = " ".join(str(x).lower() for x in ((a.get("inspection") or {}).get("findings") or []))
        if any(x in findings for x in ("planche composite", "multi-éléments", "multi elements", "plusieurs éléments")) and not (a.get("expected") or {}).get("multiple_in_file"):
            issues.append({"code": "asset_not_isolated", "asset_id": aid, "entity_id": a.get("entity_id"), "message": f"Représentation non isolée : {a.get('name', aid)} est dans une image multi-éléments"})
    for aid in unlinked or []:
        issues.append({"code": "produced_file_without_asset", "artifact_id": aid, "message": f"Fichier produit non relié au manifeste : {aid}"})
    for scenario in bp.get("user_scenarios") or []:
        if isinstance(scenario, dict):
            for aid in scenario.get("asset_ids") or []:
                if aid not in by_id:
                    issues.append({"code": "scenario_asset_unknown", "message": f"Scénario sans ressource déclarée : {aid}"})
    required = [a for a in assets if a.get("required", True)]
    summary = {
        "required": len(required),
        "produced": sum(1 for a in required if a.get("artifact_id")),
        "inspected": sum(1 for a in required if (a.get("inspection") or {}).get("state") == "done"),
        "validated": sum(1 for a in required if (a.get("validation") or {}).get("state") in ("accepted", "validated")),
        "missing": [a["asset_id"] for a in required if not a.get("artifact_id")],
        "issues": len(issues),
        "complete": not issues and bool(required),
    }
    return {
        "schema": "usine.product/coherence_report@1",
        "ticket_id": bp.get("ticket_id"),
        "blueprint_id": bp.get("blueprint_id"),
        "manifest_id": manifest.get("manifest_id"),
        "generated_at": datetime.now(UTC).isoformat(),
        "summary": summary,
        "issues": issues,
    }


def asset_brief_for_code(ctx: Any) -> str:
    """Real files and target paths for a code task; not just opaque artefact ids."""
    ticket_id = getattr(getattr(ctx, "task", None), "ticket_id", None)
    manifest = load_json(ctx.artifacts.store, ctx.artifacts, ticket_id, MANIFEST_NAME) if ticket_id else None
    if not manifest:
        return ""
    lines = []
    for a in manifest.get("assets") or []:
        if not a.get("artifact_id"):
            continue
        if (a.get("validation") or {}).get("state") == "rejected":
            continue  # un fichier refusé par l'inspection n'est jamais proposé à l'intégration
        art = ctx.artifacts.store.get(Artifact, a["artifact_id"])
        if art is None:
            continue
        try:
            actual = ctx.artifacts.path(art)
        except Exception:
            actual = None
        lines.append(
            f"- {a['asset_id']} → {a.get('target_path', '')} | fichier réel: {actual} | format={a.get('format')} dimensions={a.get('dimensions')} | validation={(a.get('validation') or {}).get('state')} | usage: {'; '.join(a.get('usages') or [])[:220]}"
        )
    if not lines:
        return ""
    return (
        "\nPRODUCT ASSET MANIFEST — real files already produced:\n" + "\n".join(lines)[:6500]
        + "\nIntegrate these real files/paths into the program; do not draw placeholders or invent paths that are not listed above."
    )


def inspect_task(ctx: Any) -> Any:
    """Builtin product.audit: reconcile produced media into the manifest and report coherence gaps."""
    from .adapters.base import AdapterError, Result

    tid = ctx.task.ticket_id
    bp = load_json(ctx.artifacts.store, ctx.artifacts, tid, BLUEPRINT_NAME)
    if not bp:
        raise AdapterError("aucun blueprint produit à contrôler")
    manifest = load_json(ctx.artifacts.store, ctx.artifacts, tid, MANIFEST_NAME) or manifest_from_blueprint(bp)
    manifest = reconcile(manifest, bp, ctx.artifacts.store, ctx.artifacts, tid)
    report = audit_manifest(bp, manifest, manifest.get("unlinked_artifacts"))
    manifest["issues"] = report["issues"]
    manifest["coverage"] = report["summary"]
    ctx.save_json(MANIFEST_NAME, manifest)
    ctx.save_json(AUDIT_NAME, report)
    out = {
        "manifest_id": manifest.get("manifest_id"),
        "coverage": report["summary"],
        "issues": report["issues"],
        "gaps": report["summary"]["missing"],
        "unlinked_artifacts": manifest.get("unlinked_artifacts", []),
        "ok": report["summary"]["complete"],
    }
    return Result(outputs=out, log=f"product.audit : {report['summary']['produced']}/{report['summary']['required']} ressources produites, {len(report['issues'])} écart(s)")
