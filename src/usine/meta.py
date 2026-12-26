"""Goal-ledger meta planner: observe real evidence, decide the next useful move, stop on budget.

It is not a second engine: it reads normal Store/ArtifactStore/Run facts, adds normal Tasks through
Engine.add_tasks, and records its decisions in the existing meta table and Events. Only product
tickets carrying a product blueprint are picked up automatically; older tickets keep running.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import conformance, improvements, modeler, product, review
from .contracts import Artifact, Decision, DecisionStatus, Run, Task, TaskStatus, Ticket, TicketStatus

log = logging.getLogger("usine.meta")
GOAL_KEY = "goal_ledger:{tid}"
PROGRESS_KEY = "progress_ledger:{tid}"
SCHEMA_GOAL = "usine.goal_ledger@1"
SCHEMA_PROGRESS = "usine.progress_ledger@1"
DEFAULT_BUDGETS = {
    "max_subgoals": 8, "max_depth": 2, "max_seconds": 14400.0, "max_gpu_seconds": 3600.0,
    "max_tokens": 600000, "max_corrections": 6, "repetition_limit": 2, "max_evaluations": 40,
}


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat()


def _parse(value: Any) -> datetime:
    try:
        out = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return out if out.tzinfo else out.replace(tzinfo=UTC)
    except Exception:
        return _now()


def _hash(value: Any, size: int = 16) -> str:
    raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:size]


def _norm(value: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()).strip()


def _save_goal(store: Any, ledger: dict[str, Any]) -> None:
    ledger["updated_at"] = _iso()
    store.meta_set(GOAL_KEY.format(tid=ledger["ticket_id"]), ledger)


def _save_progress(store: Any, progress: dict[str, Any]) -> None:
    store.meta_set(PROGRESS_KEY.format(tid=progress["ticket_id"]), progress)


def load_goal(store: Any, tid: str) -> dict[str, Any] | None:
    value = store.meta_get(GOAL_KEY.format(tid=tid))
    return value if isinstance(value, dict) and value.get("schema") == SCHEMA_GOAL else None


def load_progress(store: Any, tid: str) -> dict[str, Any] | None:
    value = store.meta_get(PROGRESS_KEY.format(tid=tid))
    return value if isinstance(value, dict) and value.get("schema") == SCHEMA_PROGRESS else None


def _budgets(host: Any) -> dict[str, Any]:
    cfg = getattr(getattr(host, "settings", None), "meta", None)
    raw = cfg.model_dump() if hasattr(cfg, "model_dump") else (dict(cfg) if isinstance(cfg, dict) else {})
    return {k: raw.get(k, v) for k, v in DEFAULT_BUDGETS.items()}


def _latest_artifact(store: Any, tid: str, name: str) -> Artifact | None:
    found = [a for a in store.find(Artifact, ticket_id=tid) if a.name == name]
    return max(found, key=lambda a: a.version) if found else None


def _capabilities(host: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    registry = getattr(host, "registry", None)
    components = getattr(registry, "components", None)
    if isinstance(components, dict):
        for component in components.values():
            for capability in getattr(component, "capabilities", []) or []:
                if isinstance(capability, dict):
                    name, desc = capability.get("name"), capability.get("description", "")
                else:
                    name, desc = getattr(capability, "name", None), getattr(capability, "description", "")
                if name:
                    out[str(name)] = str(desc or "")
    if not out and isinstance(getattr(host, "catalogue", None), dict):
        out = {str(k): str(v) for k, v in host.catalogue.items()}
    return out


def _criteria(ticket: Ticket, blueprint: dict[str, Any] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    by_key: dict[str, dict[str, Any]] = {}

    def add(text: Any, source: str, kind: str = "acceptance", asset_ids: list[str] | None = None,
            blueprint_criterion_id: str | None = None, required: bool = True, verification: str = "",
            domain: str = "") -> None:
        text = str(text or "").strip()
        key = _norm(text)
        if not text:
            return
        if key in seen:
            existing = by_key[key]
            if blueprint_criterion_id and not existing.get("blueprint_criterion_id"):
                existing["blueprint_criterion_id"] = blueprint_criterion_id
            if verification and not existing.get("verification"):
                existing["verification"] = verification
            if domain and not existing.get("domain"):
                existing["domain"] = conformance.normalise_domain(domain, kind)
            return
        seen.add(key)
        entry = {
            "id": f"crit_{len(out) + 1:02d}", "text": text, "source": source, "required": True,
            "type": kind, "asset_ids": list(asset_ids or []), "status": "unsatisfied",
            "reason": "pas encore évalué", "evidence_ids": [], "assessed_at": None,
            "blueprint_criterion_id": blueprint_criterion_id, "verification": verification,
            "domain": conformance.normalise_domain(domain, kind),
        }
        entry["required"] = required
        out.append(entry)
        by_key[key] = entry

    for item in ticket.acceptance or []:
        add(item, "ticket.acceptance")
    if blueprint:
        for item in blueprint.get("criteria") or []:
            if isinstance(item, dict):
                add(item.get("text") or item.get("statement"), "blueprint.criteria",
                    str(item.get("kind") or "functional"), blueprint_criterion_id=str(item.get("criterion_id") or ""),
                    required=bool(item.get("required", True)), verification=str(item.get("verification") or ""),
                    domain=str(item.get("domain") or ""))
        for item in blueprint.get("success_criteria") or []:
            add(item, "blueprint.success_criteria")
        required_assets = [a["asset_id"] for a in blueprint.get("assets") or [] if a.get("required", True)]
        if required_assets:
            add("Toutes les ressources requises sont produites, inspectées et validées, aux chemins cibles prévus.",
                "blueprint.assets", "assets_validated", required_assets)
    if not out:
        add("La demande initiale est satisfaite avec des preuves vérifiables.", "goal")
    return out


def _emit(host: Any, ledger: dict[str, Any], type_: str, summary: str, *, progress: dict[str, Any] | None = None,
          subgoal: dict[str, Any] | None = None, branch: dict[str, Any] | None = None, parent_event_id: Any = None,
          justification: str = "", prev_state: Any = None, new_state: Any = None, expected_value: Any = "",
          evidence_ids: list[Any] | None = None, extra: dict[str, Any] | None = None) -> Any:
    limits, use = ledger.get("budgets") or {}, ledger.get("budget_usage") or {}
    pairs = (("subgoals", "max_subgoals"), ("depth", "max_depth"), ("gpu_seconds", "max_gpu_seconds"),
             ("tokens", "max_tokens"), ("corrections", "max_corrections"), ("elapsed_seconds", "max_seconds"),
             ("evaluations", "max_evaluations"))
    consumed, remaining = {}, {}
    for key, limit_key in pairs:
        value, limit = float(use.get(key, 0) or 0), float(limits.get(limit_key, 0) or 0)
        consumed[key], remaining[key] = value, max(0.0, limit - value)
    payload = {
        "goal_id": ledger["goal_id"], "subgoal_id": subgoal.get("id") if subgoal else None,
        "branch_id": branch.get("branch_id") if branch else None, "parent_event_id": parent_event_id,
        "justification": justification, "previous_state": prev_state, "new_state": new_state,
        "expected_value": expected_value, "budget": {"limits": limits, "consumed": consumed, "remaining": remaining},
        "budget_consumed": consumed, "budget_remaining": remaining,
        "evidence_ids": list(dict.fromkeys(x for x in (evidence_ids or []) if x)),
    }
    if extra:
        payload.update(extra)
    return host.engine.bus.emit(type_, summary, ticket_id=ledger["ticket_id"], data=payload)


def _reconcile_blueprint_criteria(host: Any, ticket: Ticket, ledger: dict[str, Any],
                                  blueprint: dict[str, Any] | None, now: datetime) -> dict[str, Any] | None:
    """Link criteria when a ledger was created before the Blueprint (e.g. after a planner timeout).

    The original goal and existing criteria are preserved. Missing Blueprint criteria are added
    with their stable blueprint_criterion_id; obsolete fallback criteria are marked superseded
    (not deleted). Returns the change summary or None when nothing changes.
    """
    if not blueprint or not blueprint.get("blueprint_id"):
        return None
    wanted = _criteria(ticket, blueprint)
    if not wanted:
        return None
    bp_id = str(blueprint["blueprint_id"])
    existing = list(ledger.get("success_criteria") or [])
    by_key = {_norm(c.get("text")): c for c in existing if isinstance(c, dict) and c.get("text")}
    next_n = max([int(m.group(1)) for c in existing if (m := re.match(r"crit_(\d+)$", str(c.get("id") or "")))] or [0])
    added: list[str] = []
    updated: list[str] = []
    for item in wanted:
        key = _norm(item.get("text"))
        if key in by_key:
            current = by_key[key]
            for field in ("blueprint_criterion_id", "verification", "domain"):
                if item.get(field) and not current.get(field):
                    current[field] = item[field]
                    if current.get("id") not in updated:
                        updated.append(str(current.get("id")))
            if item.get("required") and not current.get("required"):
                current["required"] = True
                if current.get("id") not in updated:
                    updated.append(str(current.get("id")))
            continue
        next_n += 1
        item = dict(item)
        item["id"] = f"crit_{next_n:02d}"
        item.update({"status": "unsatisfied", "reason": "nouveau critère lié au Blueprint", "evidence_ids": [], "assessed_at": None})
        existing.append(item)
        by_key[key] = item
        added.append(item["id"])
    wanted_keys = {_norm(item.get("text")) for item in wanted}
    superseded: list[str] = []
    for current in existing:
        if current.get("id") in added:
            continue
        if _norm(current.get("text")) not in wanted_keys and current.get("required", True) and current.get("source") in ("goal", "ticket.acceptance"):
            current["required"] = False
            current["superseded_at"] = _iso(now)
            current["superseded_by_blueprint_id"] = bp_id
            superseded.append(str(current.get("id")))
    if not (added or updated or superseded or str(ledger.get("blueprint_id") or "") != bp_id):
        return None
    ledger["success_criteria"] = existing
    ledger["blueprint_id"] = bp_id
    if blueprint.get("constraints") and not ledger.get("constraints"):
        ledger["constraints"] = blueprint["constraints"]
    store = host.engine.store
    bp_art = _latest_artifact(store, ticket.id, product.BLUEPRINT_NAME)
    manifest_art = _latest_artifact(store, ticket.id, product.MANIFEST_NAME)
    if bp_art:
        ledger["blueprint_artifact_id"] = bp_art.id
    if manifest_art:
        ledger["manifest_artifact_id"] = manifest_art.id
    ledger["meta_enabled"] = True
    ledger["criteria_reconciled_at"] = _iso(now)
    ledger["criteria_reconciled"] = {"blueprint_id": bp_id, "added": added, "updated": updated, "superseded": superseded}
    return ledger["criteria_reconciled"]


def ensure_ledger(host: Any, tid: str, ticket: Ticket | None = None) -> tuple[dict[str, Any], Any | None]:
    """Create once and never rewrite the original goal; returns (ledger, goal.created event if new)."""
    store = host.engine.store
    ticket = ticket or store.require(Ticket, tid)
    existing = load_goal(store, tid)
    now = _now()
    blueprint = product.load_json(store, host.artifacts, tid, product.BLUEPRINT_NAME)
    if existing is not None:
        current_goal = str(ticket.goal or ticket.title or "")
        if current_goal and current_goal != existing.get("original_goal"):
            drift_key = _hash(current_goal)
            if (existing.get("goal_drift") or {}).get("hash") != drift_key:
                existing["goal_drift"] = {"hash": drift_key, "observed_at": _iso(now), "ticket_goal_now": current_goal[:4000],
                                           "note": "Le champ goal du ticket a changé ; l'objectif initial du ledger reste inchangé."}
                existing.setdefault("facts", []).append({
                    "id": "fact_goal_drift_" + drift_key, "observed_at": _iso(now), "evidence_ids": [],
                    "text": "Divergence ticket.goal / objectif initial : l'original du ledger est conservé.",
                })
                _save_goal(store, existing)
        reconciled = _reconcile_blueprint_criteria(host, ticket, existing, blueprint, now)
        if reconciled is not None:
            _save_goal(store, existing)
            ev = _emit(host, existing, "goal.criteria_reconciled",
                       "Critères du Goal Ledger reliés au Blueprint",
                       justification="Le ledger avait été créé avant le Blueprint ; les critères manquants sont ajoutés sans modifier l'objectif initial.",
                       prev_state="sans blueprint", new_state="critères reliés",
                       evidence_ids=[v for v in [existing.get("blueprint_artifact_id")] if v],
                       extra={"criteria_reconciled": reconciled})
            return existing, ev
        return existing, None
    if blueprint and product.load_json(store, host.artifacts, tid, product.MANIFEST_NAME) is None:
        host.artifacts.put_json(product.MANIFEST_NAME, product.manifest_from_blueprint(blueprint),
                                ticket_id=tid, metadata={"source": "meta.ensure_ledger"})
    original = str(ticket.goal or ticket.title or "")
    bp_art = _latest_artifact(store, tid, product.BLUEPRINT_NAME)
    manifest_art = _latest_artifact(store, tid, product.MANIFEST_NAME)
    ledger = {
        "schema": SCHEMA_GOAL, "goal_id": "goal_" + re.sub(r"[^a-zA-Z0-9_]", "_", tid),
        "ticket_id": tid, "title": ticket.title, "original_goal": original,
        "original_goal_sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
        "status": "active", "created_at": _iso(now), "updated_at": _iso(now),
        "success_criteria": _criteria(ticket, blueprint),
        "constraints": (blueprint or {}).get("constraints") or {"technical": [], "artistic": []},
        "budgets": _budgets(host),
        "budget_usage": {"subgoals": 0, "depth": 0, "gpu_seconds": 0.0, "tokens": 0, "corrections": 0,
                          "elapsed_seconds": 0.0, "evaluations": 0},
        "subgoals": [], "branches": [], "facts": [], "decisions": [], "blocked_gaps": {},
        "delivery": {"state": "not_ready", "ready": False, "delivered": False,
                     "conditions": ["tous les critères obligatoires sont satisfaits par des preuves",
                                    "les contrôles applicables sont validés", "l'archive de livraison existe et est validée"],
                     "reasons": ["évaluation initiale en attente"]},
        "stop_conditions": ["livraison vérifiée dès que les critères obligatoires sont atteints",
                            "budget épuisé ou boucle détectée : état bloqué ou partiel explicite",
                            "aucune tâche facultative ne retarde la livraison"],
        "blueprint_id": (blueprint or {}).get("blueprint_id"), "blueprint_artifact_id": bp_art.id if bp_art else None,
        "manifest_artifact_id": manifest_art.id if manifest_art else None,
        "last_evaluated_event_id": 0, "last_signature": "", "signature_repeats": 0,
        "evaluation_count": 0, "facts_recorded": [], "delivery_ready_emitted": False,
        "meta_enabled": bool(blueprint),
    }
    _save_goal(store, ledger)
    ev = _emit(host, ledger, "goal.created", "Objectif initial enregistré — original conservé tel quel",
               justification="L'objectif initial est repris de la demande sans être reformulé par le Planner.",
               prev_state=None, new_state="active", expected_value=original[:2000],
               evidence_ids=[v for v in [ticket.request_id, ledger.get("blueprint_artifact_id")] if v])
    return ledger, ev


def reconcile_ticket(host: Any, tid: str) -> dict[str, Any]:
    """Re-read Blueprint/criteria and recompute Progress Ledger without running a model or a task.

    Safe for a delivered ticket: it adds missing criteria / review truth and recalculates the
    observed progress. It never reopens the ticket, creates tasks or resets the original goal.
    """
    store = host.engine.store
    ledger, event = ensure_ledger(host, tid)
    progress = observe(host, tid, ledger)
    _save_progress(store, progress)
    return {"ledger": ledger, "progress": progress, "event": event}


_ARTIFACT_PATH_RE = re.compile(
    r"(?<![\w/\\])([A-Za-z0-9_.-]+(?:[/\\][A-Za-z0-9_.-]+)*\.[A-Za-z][A-Za-z0-9]{1,7})(?![\w/\\])"
)


def _cited_artifact(text: str) -> str:
    """The file path cited in a review block, normalized to forward slashes; empty when there is none."""
    match = _ARTIFACT_PATH_RE.search(str(text or ""))
    if not match:
        return ""
    path = match.group(1).replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def _canonical_artifacts(paths: list[str]) -> dict[str, str]:
    """A bare filename joins the single cited path with the same basename; ambiguous or different paths stay distinct."""
    full_by_base: dict[str, set[str]] = {}
    for path in paths:
        if "/" in path:
            full_by_base.setdefault(path.rsplit("/", 1)[-1].lower(), set()).add(path)
    out: dict[str, str] = {}
    for path in paths:
        if "/" not in path:
            candidates = full_by_base.get(path.lower()) or set()
            if len(candidates) == 1:
                out[path] = next(iter(candidates))
                continue
        out[path] = path
    return out


def _group_review_blocks(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One block per blocked artifact (motifs listed, full texts kept), free-text blocks deduplicated by text."""
    paths = [_cited_artifact(record["text"]) for record in records]
    canonical = _canonical_artifacts([path for path in paths if path])
    groups: dict[str, dict[str, Any]] = {}
    order: list[tuple[str, Any]] = []
    for record, path in zip(records, paths, strict=True):
        if not path:
            order.append(("plain", record))
            continue
        artifact = canonical.get(path, path)
        key = artifact.lower()
        if key not in groups:
            group = {"artifact": artifact, "items": []}
            groups[key] = group
            order.append(("group", group))
        groups[key]["items"].append(record)
    blocks: list[dict[str, Any]] = []
    for kind, value in order:
        if kind == "plain":
            record = value
            text = record["text"]
            blocks.append({
                "key": "review_block:" + _hash(_norm(text), 10), "text": text, "texts": [text],
                "argument": record.get("argument", ""), "expert": record.get("expert", ""),
                "task_id": record.get("task_id", ""), "round": int(record.get("round") or 1),
            })
            continue
        artifact, items = value["artifact"], value["items"]
        texts = [item["text"] for item in items]
        arguments = list(dict.fromkeys(item.get("argument", "") for item in items if item.get("argument")))
        experts = list(dict.fromkeys(item.get("expert", "") for item in items if item.get("expert")))
        task_ids = list(dict.fromkeys(item.get("task_id", "") for item in items if item.get("task_id")))
        blocks.append({
            "key": "review_block:" + _hash("artifact:" + artifact.lower(), 10), "text": " ; ".join(texts),
            "texts": texts, "artifact": artifact, "argument": " ; ".join(arguments), "expert": ", ".join(experts),
            "task_id": task_ids[0] if task_ids else "", "task_ids": task_ids,
            "round": max(int(item.get("round") or 1) for item in items),
            "items": [{"text": item["text"], "argument": item.get("argument", ""), "expert": item.get("expert", ""),
                       "task_id": item.get("task_id", "")} for item in items],
        })
    return blocks


def _review_info(store: Any, tid: str, tasks: list[Task]) -> dict[str, Any]:
    try:
        from . import review as review_module
        data = review_module.view(store, tid) or {}
    except Exception:
        data = {}
    opinions = [o for o in data.get("opinions", []) if o.get("status") == "succeeded" and not o.get("ignored") and not o.get("replaced")]
    max_round = max((int(o.get("round") or 1) for o in opinions), default=0)
    opinions = [o for o in opinions if int(o.get("round") or 1) == max_round] if max_round else []
    verdicts = [v for v in data.get("verdicts", []) if v.get("status") == "succeeded"]
    latest = max(verdicts, key=lambda v: int(v.get("round") or 1), default=None)
    seen: set[str] = set()
    records: list[dict[str, Any]] = []
    if latest is not None:
        # The judge arbitrates experts' block proposals. Only upheld blocks remain real blockers;
        # rejected proposals are not blocking and must not be counted as review gaps.
        for item in latest.get("upheld") or []:
            if not isinstance(item, dict) or item.get("kind", "block") != "block":
                continue
            text, key = str(item.get("text") or "").strip(), _norm(item.get("text"))
            if not text or key in seen:
                continue
            seen.add(key)
            records.append({"text": text,
                            "argument": str(item.get("argument") or item.get("judge") or ""),
                            "expert": str(item.get("expert") or ""), "task_id": str(item.get("task") or item.get("task_id") or ""),
                            "round": int(latest.get("round") or max_round)})
    else:
        for o in opinions:
            for item in o.get("items", []) or []:
                if item.get("kind") != "block":
                    continue
                text, key = str(item.get("text") or "").strip(), _norm(item.get("text"))
                if not text or key in seen:
                    continue
                seen.add(key)
                records.append({"text": text, "argument": str(item.get("argument") or ""),
                                "expert": str(o.get("expert") or ""), "task_id": str(item.get("task") or ""), "round": max_round})
    blocks = _group_review_blocks(records)
    review_tasks = [t for t in tasks if t.capability in ("review.expert", "review.verdict")]
    pending = [t.id for t in review_tasks if t.status not in (TaskStatus.SUCCEEDED, TaskStatus.CANCELLED)]
    return {"tasks_exist": bool(review_tasks), "pending_task_ids": pending, "blocks": blocks, "latest_verdict": latest,
            "accepted": bool(latest and latest.get("decision") in ("accepted", "reservations", "accepted_with_reservations")),
            "round": max_round}


def _asset_ok(entry: dict[str, Any], store: Any, artifacts: Any) -> bool:
    aid = entry.get("artifact_id")
    art = store.get(Artifact, aid) if aid else None
    if art is None:
        return False
    try:
        path = artifacts.path(art)
        if not path.is_file() or path.stat().st_size <= 0:
            return False
    except Exception:
        return False
    valid = (entry.get("validation") or {}).get("state")
    insp = (entry.get("inspection") or {}).get("state")
    control = str((art.metadata or {}).get("control_state") or "")
    return (valid in ("accepted", "validated") or control in ("validated", "accepted")) and (insp in ("done", "inspected", "validated", "accepted") or control in ("validated", "accepted"))


_LOWER_BOUND_WORDS = ("superieur", "minimum", "au moins", "plus de", ">=")
_TRIANGLE_NOISE = ("style", "textur", "fidel", "concept", "coher", "detail", "rendu", "anim", "couleur", "materiau")
# BANC-CONF-001: a criterion that names a deliverable format is checked against the real produced file
# extensions; a criterion that names a skeleton/rig is checked against the .glb's skinning, so a static
# mesh cannot pass for a rigged character and a video cannot pass for an HTML page.
_FORMAT_EXTENSIONS = {
    "html": (".html", ".htm"), "htm": (".html", ".htm"),
    "glb": (".glb", ".gltf"), "gltf": (".glb", ".gltf"),
    "mp4": (".mp4",), "webm": (".webm",), "mov": (".mov",),
    "png": (".png",), "jpg": (".jpg", ".jpeg"), "jpeg": (".jpg", ".jpeg"),
    "wav": (".wav",), "mp3": (".mp3",), "svg": (".svg",),
}
_RIG_RE = r"\b(squelette|rigge|rig|ossature|bone|bones|skeleton)\b"
_RIG_NOISE = ("anim", "marche", "clip", "video", "mouvement", "textur", "style")


def _criterion_verdict(c: dict[str, Any], glb_facts: dict[str, Any], glb_name: str | None, extensions: set[str]) -> tuple[str, str] | None:
    """(status, reason) when one deterministic fact can settle the criterion, else None.

    Only file facts are ever claimed here — triangle count, the presence/format of a produced file and
    whether a mesh is rigged — because they are read from the artifacts themselves, never from a model.
    Everything else falls back to the general (delivery + review) verdict, so a criterion that also
    mentions style, fidelity or animation is never reduced to one of these facts."""
    text = _norm(c.get("text"))
    if not text:
        return None
    # a pure triangle-count criterion: a number + « triangle », with no style/fidelity/quality word
    if "triangle" in text and not any(w in text for w in _TRIANGLE_NOISE):
        nums = [int(n) for n in re.findall(r"\d+", text)]
        if nums:
            limit = nums[0]
            lower = any(w in text for w in _LOWER_BOUND_WORDS)
            if not glb_facts:
                return ("unsatisfied", "aucun maillage .glb lisible pour compter les triangles")
            triangles = int(glb_facts.get("triangles") or 0)
            ok = triangles >= limit if lower else triangles <= limit
            qualifier = "au moins" if lower else "au plus"
            return ("satisfied" if ok else "unsatisfied", f"le maillage compte {triangles} triangles ({qualifier} {limit})")
    # a pure skeleton/rig criterion: the produced mesh must really be skinned
    if re.search(_RIG_RE, text) and not any(w in text for w in _RIG_NOISE):
        if not glb_facts:
            return ("unsatisfied", "aucun maillage .glb lisible pour vérifier le squelette")
        if glb_facts.get("rigged"):
            return ("satisfied", "le maillage est riggé (squelette présent)")
        return ("unsatisfied", "le maillage n'est pas riggé (aucun squelette)")
    # a criterion that names a deliverable format: the real produced files decide
    for word, exts in _FORMAT_EXTENSIONS.items():
        if re.search(rf"\b{word}\b", text):
            if any(e in extensions for e in exts):
                return ("satisfied", f"livrable {word} présent")
            return ("unsatisfied", f"aucun livrable {word} ({', '.join(sorted(exts))}) produit")
    return None


def _build_gaps(store: Any, artifacts: Any, tid: str, ledger: dict[str, Any], criteria: list[dict[str, Any]],
                manifest: dict[str, Any] | None, blueprint: dict[str, Any] | None, review_info: dict[str, Any],
                tasks: list[Task], manifest_art: Artifact | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    gaps, asset_states = [], {}
    if manifest:
        for entry in manifest.get("assets") or []:
            if not entry.get("required", True):
                continue
            aid = entry["asset_id"]
            ok = _asset_ok(entry, store, artifacts)
            asset_states[aid] = {"ok": ok, "artifact_id": entry.get("artifact_id"), "validation": (entry.get("validation") or {}).get("state")}
            if ok:
                continue
            reasons = list((entry.get("validation") or {}).get("reasons") or [])
            findings = list((entry.get("inspection") or {}).get("findings") or [])
            missing = not entry.get("artifact_id")
            code = "asset_missing" if missing else "asset_rework"
            detail = "; ".join(reasons[:2] or findings[:2]) or ("Aucun fichier réel n'est relié à cette ressource requise." if missing else "La ressource n'a pas encore une validation et une inspection acceptées.")
            evidence = [v for v in [manifest_art.id if manifest_art else None, entry.get("artifact_id")] if v] or [v for v in [ledger.get("manifest_artifact_id"), ledger.get("blueprint_artifact_id")] if v]
            gaps.append({
                "key": f"{code}:{aid}", "code": code,
                "title": ("Produire la ressource manquante : " if missing else "Reprendre la ressource refusée : ") + str(entry.get("name") or aid),
                "detail": detail, "priority": 1, "required": True, "asset_id": aid, "evidence_ids": evidence,
                "criterion_id": next((c["id"] for c in criteria if c.get("type") == "assets_validated"), None),
                "data": {"asset": {k: entry.get(k) for k in ("asset_id", "entity_id", "name", "type", "description", "target_path", "usages", "required", "artifact_id")} | {
                    "format": (entry.get("expected") or {}).get("format", ""), "dimensions": (entry.get("expected") or {}).get("dimensions", ""),
                    "orientation": (entry.get("expected") or {}).get("orientation", ""), "transparency": (entry.get("expected") or {}).get("transparency", ""),
                    "style": (entry.get("expected") or {}).get("style", ""), "multiple_in_file": bool((entry.get("expected") or {}).get("multiple_in_file")),
                    "expected_elements": list((entry.get("expected") or {}).get("expected_elements") or []), "reasons": reasons, "findings": findings}},
            })
    for block in review_info.get("blocks") or []:
        data = {"text": block["text"], "texts": block.get("texts") or [block["text"]],
                "argument": block.get("argument") or "", "expert": block.get("expert") or ""}
        if block.get("artifact"):
            data["artifact"] = block["artifact"]
        if block.get("task_ids"):
            data["task_ids"] = block["task_ids"]
        if block.get("items"):
            data["items"] = block["items"]
        task_ids = block.get("task_ids") or ([block["task_id"]] if block.get("task_id") else [])
        gaps.append({"key": block["key"], "code": "review_block", "title": "Répondre au blocage de revue : " + block["text"][:300],
                     "detail": block.get("argument") or block["text"], "priority": 4, "required": True, "criterion_id": None,
                     "evidence_ids": list(dict.fromkeys(task_ids)), "data": data})
    for task in tasks:
        if task.status == TaskStatus.FAILED:
            gaps.append({"key": "task_failed:" + task.id, "code": "task_failed", "title": "Débloquer l'étape échouée : " + task.title,
                         "detail": task.status_reason or "La tâche a échoué.", "priority": 3, "required": True,
                         "criterion_id": None, "evidence_ids": [task.id], "data": {"task_id": task.id}})
    for c in criteria:
        if c.get("required", True) and c.get("status") != "satisfied" and c.get("type") != "assets_validated":
            gaps.append({"key": "criterion:" + c["id"], "code": "criterion_unsatisfied",
                         "title": "Apporter la preuve du critère : " + c["text"][:150], "detail": c.get("reason") or "Critère non satisfait.",
                         "priority": 6, "required": True, "criterion_id": c["id"], "evidence_ids": list(c.get("evidence_ids") or []),
                         "data": {"criterion_id": c["id"], "criterion_type": c.get("type")}})
    gaps.sort(key=lambda g: (int(g.get("priority") or 9), g["key"]))
    return gaps, asset_states


def observe(host: Any, tid: str, ledger: dict[str, Any]) -> dict[str, Any]:
    """Compute progress from real tasks, files, control states, review verdicts and the manifest."""
    store, artifacts = host.engine.store, host.artifacts
    ticket = store.require(Ticket, tid)
    tasks, runs = store.find(Task, ticket_id=tid), store.find(Run, ticket_id=tid)
    all_artifacts = store.find(Artifact, ticket_id=tid)
    task_by_id = {t.id: t for t in tasks}
    present, missing_files, checked = [], [], []
    for art in sorted(all_artifacts, key=lambda a: (a.name, a.version)):
        try:
            path = artifacts.path(art)
            exists = path.is_file() and path.stat().st_size > 0
        except Exception:
            exists = False
        state = str((art.metadata or {}).get("control_state") or "uninspected")
        (present if exists else missing_files).append(art if exists else art.id)
        checked.append({"id": art.id, "name": art.name, "version": art.version, "kind": art.kind,
                        "mime": art.mime, "task_id": art.task_id, "control_state": state, "exists": exists, "size_bytes": art.size_bytes})
    validated = [a for a in present if str((a.metadata or {}).get("control_state") or "") in ("validated", "accepted")]
    inspected = [a for a in present if str((a.metadata or {}).get("control_state") or "") in ("inspected", "validated", "accepted")]
    delivery_arts = [a for a in all_artifacts if a.name == "delivery.zip"]
    delivery_art = max(delivery_arts, key=lambda a: a.version) if delivery_arts else None
    delivery_exists = bool(delivery_art and delivery_art in present)
    delivery_valid = bool(delivery_art and delivery_art in validated)
    delivery = {"state": "validated" if delivery_valid else ("unvalidated" if delivery_exists else "missing"),
                "artifact_id": delivery_art.id if delivery_art else None, "version": delivery_art.version if delivery_art else None,
                "exists": delivery_exists, "validated": delivery_valid,
                "control_state": str((delivery_art.metadata or {}).get("control_state") or "uninspected") if delivery_art else None}
    blueprint = product.load_json(store, artifacts, tid, product.BLUEPRINT_NAME)
    manifest = product.load_json(store, artifacts, tid, product.MANIFEST_NAME)
    manifest_art = _latest_artifact(store, tid, product.MANIFEST_NAME)
    review_info = _review_info(store, tid, tasks)
    general_evidence = [v for v in [delivery.get("artifact_id"), (review_info.get("latest_verdict") or {}).get("task")] if v]
    assets_ok, assets_reason, assets_evidence = True, "", []
    if any(c.get("type") == "assets_validated" for c in ledger.get("success_criteria", [])):
        entries = [a for a in (manifest or {}).get("assets") or [] if a.get("required", True)]
        if not manifest:
            assets_ok, assets_reason = False, "manifeste d'assets absent"
        elif not entries:
            assets_ok, assets_reason = False, "aucune ressource requise dans le manifeste"
        else:
            bad = [a["asset_id"] for a in entries if not _asset_ok(a, store, artifacts)]
            assets_ok = not bad
            assets_reason = "toutes les ressources requises sont acceptées et inspectées" if assets_ok else f"{len(bad)} ressource(s) requise(s) non acceptée(s) : {', '.join(bad[:8])}"
            assets_evidence = [v for v in [manifest_art.id if manifest_art else None, ledger.get("blueprint_artifact_id")] if v]
    review_ok = (
        not review_info.get("pending_task_ids") and not review_info.get("blocks")
        and (review_info.get("latest_verdict") is None or review_info.get("accepted"))
    )
    general_ok = bool(ticket.status == TicketStatus.DONE and delivery_valid and not review_info.get("blocks") and review_ok)
    if general_ok:
        general_reason = "archive de livraison validée, contrôles applicables acceptés, aucun blocage de revue"
    elif ticket.status != TicketStatus.DONE:
        general_reason = f"le ticket n'est pas terminé (statut {ticket.status.value})"
    elif not delivery_exists:
        general_reason = "aucune archive de livraison réelle"
    elif not delivery_valid:
        general_reason = "l'archive de livraison existe mais n'est pas validée"
    elif review_info.get("blocks"):
        general_reason = f"{len(review_info['blocks'])} blocage(s) de revue non résolu(s)"
    elif review_info.get("pending_task_ids"):
        general_reason = "des contrôles de revue sont encore en attente"
    elif review_info.get("tasks_exist") and not review_info.get("accepted"):
        general_reason = "le verdict de revue n'est pas accepté"
    else:
        general_reason = "preuves insuffisantes pour déclarer le critère satisfait"
    glb_art = max((a for a in present if str(a.name).lower().endswith((".glb", ".gltf"))), key=lambda a: a.version, default=None)
    glb_facts: dict[str, Any] = {}
    if glb_art is not None:
        try:
            glb_facts = modeler.glb_facts(artifacts.path(glb_art))
        except Exception:
            glb_facts = {}
    extensions = {Path(str(a.name)).suffix.lower() for a in present}
    stamp = _iso()
    # PLAN-005 / FIAB-001: a blueprint criterion is satisfied only by a real, inspected proof
    # produced by a succeeded task explicitly linked to it (see conformance.assess). The
    # global delivery gate stays necessary but is no longer enough on its own. Two families
    # keep their own deterministic verdict: required assets (manifest) and the pure 3D facts
    # read from the produced file (triangle count, .glb presence) evaluated by _criterion_verdict.
    preset: dict[str, dict[str, Any]] = {}
    for base in ledger.get("success_criteria", []):
        cid = str(base.get("id") or "")
        if base.get("type") == "assets_validated":
            preset[cid] = {"status": "satisfied" if assets_ok else "unsatisfied",
                           "reason": assets_reason, "evidence_ids": assets_evidence, "evidence_rule": "asset"}
            continue
        verdict = _criterion_verdict(base, glb_facts, glb_art.name if glb_art is not None else None, extensions)
        if verdict is not None:
            preset[cid] = {"status": verdict[0], "reason": verdict[1],
                           "evidence_ids": [glb_art.id] if glb_art is not None else [], "evidence_rule": "deterministic_fact"}
    assessment = conformance.assess(
        ledger.get("success_criteria", []), tasks, checked,
        general_ok=general_ok, general_reason=general_reason,
        general_evidence=general_evidence, preset=preset,
    )
    criteria = []
    for c in assessment["criteria"]:
        c["assessed_at"] = stamp
        if c.get("status") == "unsatisfied" and not c.get("evidence_ids"):
            if review_info.get("blocks"):
                c["evidence_ids"] = [b["task_id"] for b in review_info["blocks"] if b.get("task_id")]
            elif delivery_art:
                c["evidence_ids"] = [delivery_art.id]
        criteria.append(c)
    gaps, asset_states = _build_gaps(store, artifacts, tid, ledger, criteria, manifest, blueprint, review_info, tasks, manifest_art)
    resources = {"tokens": 0.0, "prompt_tokens": 0.0, "output_tokens": 0.0, "llm_calls": 0.0, "run_seconds": 0.0,
                 "gpu_seconds": 0.0, "artifacts_bytes": sum(a.size_bytes for a in present)}
    for run in runs:
        metrics = run.metrics or {}
        pt, ot = float(metrics.get("prompt_tokens") or 0), float(metrics.get("output_tokens") or 0)
        resources["prompt_tokens"] += pt
        resources["output_tokens"] += ot
        resources["tokens"] += pt + ot
        resources["llm_calls"] += float(metrics.get("llm_calls") or 0)
        duration = float(metrics.get("duration_s") or 0)
        resources["run_seconds"] += duration
        task = task_by_id.get(run.task_id)
        if task and (task.capability.startswith(("media.", "render.")) or int(getattr(task.requirements, "gpu_vram_mb", 0) or 0) > 0):
            resources["gpu_seconds"] += duration
    resources["review_corrections"] = review.correction_usage(store, tid)["rounds"]
    # Active time = time the runs really worked, not wall-clock since creation (pauses, waits for a decision or for the
    # GPU used to count: B05V02 reached 69 399 s on a 14 400 s budget). `time_offset` is the part already forgiven by a retry.
    resources["elapsed_seconds"] = max(0.0, resources["run_seconds"] - float(ledger.get("time_offset") or 0))
    waiting = [{"id": d.id, "question": str(d.data.get("question") if isinstance(d.data, dict) else getattr(d, "text", ""))[:400]}
               for d in store.find(Decision, ticket_id=tid) if getattr(d, "status", None) == DecisionStatus.OPEN]
    progress = {
        "schema": SCHEMA_PROGRESS, "ticket_id": tid, "goal_id": ledger["goal_id"], "observed_at": stamp,
        "tasks": {"total": len(tasks), "by_status": {s.value: sum(1 for t in tasks if t.status == s) for s in TaskStatus},
                  "done_ids": [t.id for t in tasks if t.status == TaskStatus.SUCCEEDED], "running_ids": [t.id for t in tasks if t.status == TaskStatus.RUNNING],
                  "failed_ids": [t.id for t in tasks if t.status == TaskStatus.FAILED], "blocked_ids": [t.id for t in tasks if t.status == TaskStatus.BLOCKED],
                  "pending_or_ready_ids": [t.id for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.READY, TaskStatus.WAITING_DECISION)]},
        "artifacts": {"produced": len(present), "inspected": len(inspected), "validated": len(validated), "missing_files": missing_files, "items": checked},
        "criteria": criteria, "conformance": assessment["summary"], "gaps": gaps,
        "asset_states": asset_states, "review": review_info, "delivery": delivery,
        "human_interventions": waiting, "resources": resources,
        "criteria_all_satisfied": all(c.get("status") == "satisfied" for c in criteria if c.get("required", True)),
        "counts": {"criteria_total": len(criteria), "criteria_satisfied": sum(1 for c in criteria if c.get("status") == "satisfied"),
                   "gaps": len(gaps), "artifacts_validated": len(validated)},
    }
    sig_facts = {"tasks": sorted((t.id, t.status.value) for t in tasks),
                 "artifacts": sorted((a.id, a.version, str((a.metadata or {}).get("control_state") or "")) for a in present),
                 "delivery": [delivery.get("artifact_id"), delivery.get("validated")],
                 "criteria": [(c["id"], c["status"]) for c in criteria],
                 "review_blocks": [b["key"] for b in review_info.get("blocks") or []], "gaps": [g["key"] for g in gaps]}
    progress["signature"] = _hash(sig_facts, 24)
    return progress


def _refresh_product(host: Any, tid: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Relire les sorties réelles dans le manifeste existant ; aucune génération n'est lancée."""
    store, artifacts = host.engine.store, host.artifacts
    bp = product.load_json(store, artifacts, tid, product.BLUEPRINT_NAME)
    if not bp:
        return None, None
    manifest = product.load_json(store, artifacts, tid, product.MANIFEST_NAME)
    if manifest is None:
        manifest = product.manifest_from_blueprint(bp)
        artifacts.put_json(product.MANIFEST_NAME, manifest, ticket_id=tid, metadata={"source": "meta.observe"})
    before = json.dumps({k: manifest.get(k) for k in ("assets", "unlinked_artifacts")}, sort_keys=True, default=str)
    manifest = product.reconcile(manifest, bp, store, artifacts, tid)
    after = json.dumps({k: manifest.get(k) for k in ("assets", "unlinked_artifacts")}, sort_keys=True, default=str)
    if before != after:
        report = product.audit_manifest(bp, manifest, manifest.get("unlinked_artifacts"))
        manifest["issues"] = report["issues"]
        artifacts.put_json(product.MANIFEST_NAME, manifest, ticket_id=tid, metadata={"source": "meta.observe"})
        artifacts.put_json(product.AUDIT_NAME, report, ticket_id=tid, metadata={"source": "meta.observe"})
    return bp, manifest


def _update_usage(ledger: dict[str, Any], progress: dict[str, Any], proposal_count: int = 0) -> None:
    res = progress.get("resources") or {}
    ledger["budget_usage"] = {
        "subgoals": len(ledger.get("subgoals", [])) + int(proposal_count),
        "depth": max([int(s.get("depth") or 0) for s in ledger.get("subgoals", [])] + ([1] if proposal_count else [0])),
        "gpu_seconds": round(float(res.get("gpu_seconds") or 0), 2),
        "tokens": int(res.get("tokens") or 0),
        "corrections": sum(1 for s in ledger.get("subgoals", []) if s.get("kind") in ("correction", "asset", "review"))
        + int(res.get("review_corrections") or 0),  # the rounds the judge asked for
        "elapsed_seconds": round(float(res.get("elapsed_seconds") or 0), 2),
        "evaluations": int(ledger.get("evaluation_count") or 0),
    }


def reset_time_budget(host: Any, tid: str) -> bool:
    """A human retry gives the time budget a fresh start (and lifts a stop caused by it); True when something changed."""
    store = host.engine.store
    ledger = load_goal(store, tid)
    if not ledger:
        return False
    runs = [r for r in store.find(Run, ticket_id=tid)]
    spent = sum(float((r.metrics or {}).get("duration_s") or 0) for r in runs)
    ledger["time_offset"] = round(spent, 2)
    use = ledger.setdefault("budget_usage", {})
    use["elapsed_seconds"] = 0.0
    if ledger.get("status") in ("blocked", "partial") and ledger.get("blocked_kind") == "budget_time":
        ledger["status"] = "active"
        ledger.pop("blocked_reason", None)
        ledger.pop("blocked_kind", None)
    _save_goal(store, ledger)
    return True


def _budget_exhausted(ledger: dict[str, Any]) -> str | None:
    use, lim = ledger.get("budget_usage") or {}, ledger.get("budgets") or {}
    checks = (("subgoals", "max_subgoals", "nombre maximal de sous-objectifs"),
              ("gpu_seconds", "max_gpu_seconds", "budget GPU"), ("tokens", "max_tokens", "budget de tokens"),
              ("corrections", "max_corrections", "budget de corrections"), ("elapsed_seconds", "max_seconds", "budget temporel"),
              ("evaluations", "max_evaluations", "nombre maximal d'évaluations"))
    for use_key, limit_key, label in checks:
        if float(use.get(use_key, 0) or 0) >= float(lim.get(limit_key, 0) or 0):
            return f"{label} épuisé ({use.get(use_key)} / {lim.get(limit_key)})"
    if int(use.get("depth", 0) or 0) > int(lim.get("max_depth", 0) or 0):
        return f"profondeur maximale de décomposition dépassée ({use.get('depth')} / {lim.get('max_depth')})"
    return None


def _record_facts(ledger: dict[str, Any], progress: dict[str, Any]) -> None:
    facts = ledger.setdefault("facts", [])
    seen = {f.get("id") for f in facts}
    base = {"id": "fact_obs_" + progress["signature"][:16], "observed_at": progress["observed_at"],
            "text": f"{len(progress['tasks']['done_ids'])} tâche(s) réussie(s), {len(progress['tasks']['failed_ids'])} échouée(s), "
                    f"{len(progress['tasks']['blocked_ids'])} bloquée(s) ; {progress['artifacts']['produced']} fichier(s) présent(s), "
                    f"{progress['artifacts']['inspected']} inspecté(s), {progress['artifacts']['validated']} validé(s) ; "
                    f"{progress['counts']['criteria_satisfied']}/{progress['counts']['criteria_total']} critère(s) satisfait(s).",
            "evidence_ids": [progress["delivery"]["artifact_id"]] if progress.get("delivery", {}).get("artifact_id") else []}
    if base["id"] not in seen:
        facts.append(base)
        ledger.setdefault("facts_recorded", []).append(base["id"])
    for gap in progress.get("gaps", [])[:8]:
        fid = "fact_gap_" + _hash(gap["key"], 12)
        if fid not in seen:
            facts.append({"id": fid, "observed_at": progress["observed_at"],
                          "text": f"Écart constaté : {gap['title']} — {str(gap.get('detail', ''))[:300]}",
                          "evidence_ids": list(gap.get("evidence_ids") or [])})
    ledger["facts"] = facts[-120:]


def _asset_action(host: Any, ledger: dict[str, Any], gap: dict[str, Any], progress: dict[str, Any],
                  available: dict[str, str], attempt: int) -> dict[str, Any] | None:
    data = gap.get("data", {}).get("asset") or {}
    aid = gap.get("asset_id")
    if not aid:
        return None
    fmt, type_ = str(data.get("format") or "").lower(), str(data.get("type") or "").lower()
    is_video = "video" in type_ or fmt in ("mp4", "webm", "mov")
    cap = None
    imageish = fmt in ("png", "jpg", "jpeg", "webp", "gif", "svg", "") and not any(x in type_ for x in ("sound", "sfx", "music", "audio", "video", "model", "3d"))
    if imageish and "media.image" in available:
        cap = "media.image"
    elif is_video and "media.video" in available:
        cap = "media.video"
    elif "media.image" in available and any(x in type_ for x in ("sprite", "ui", "image", "concept", "tileset", "screen", "icon", "texture", "hud", "graphic")):
        cap = "media.image"
    if cap is None:
        return None
    art = product.load_json(host.engine.store, host.artifacts, ledger["ticket_id"], product.BLUEPRINT_NAME) or {}
    entity = next((e for e in art.get("entities") or [] if e.get("entity_id") == data.get("entity_id")), {})
    style = str(data.get("style") or (art.get("art_direction") or {}).get("style") or "")
    palette = ", ".join((art.get("art_direction") or {}).get("palette") or [])
    # 24/12: this text is read by the image model. The asset id, the target path and the name of the tool that makes the
    # picture are not part of the picture: they were drawn as letters in the image (ticket).
    shown = re.sub(r"\s*\([^)]*(?:Qwen|Wan\b|ComfyUI|Flux|Pixal|Hunyuan|workflow)[^)]*\)", "", str(data.get("name") or aid)).strip() or str(aid)
    parts = [f"ASSET UNIQUE À PRODUIRE : {shown}.", str(data.get("description") or ""),
             f"Entité logique : {entity.get('name') or data.get('entity_id')} — {entity.get('role') or ''}.",
             f"Usage : {'; '.join(data.get('usages') or [])}.",
             f"Format {data.get('format') or 'png'}; dimensions {data.get('dimensions') or 'adaptées au produit'}; orientation {data.get('orientation') or 'à définir'}; transparence {data.get('transparency') or 'selon usage'}.",
             f"Style : {style or 'cohérent avec la direction artistique'}." + (f" Palette : {palette}." if palette else "")]
    if cap == "media.video":
        # 22/12 (Combat Épique): the generic single-sprite text (« UNE SEULE occurrence isolée… fond uni ») was sent to a
        # media.video task, with format=portrait. A video is not a sprite sheet: ask for one coherent film, not an isolated image.
        parts.append(
            "Vidéo finale demandée : une seule vidéo cohérente et jouable (début, action, fin). Ce n'est pas une planche "
            "d'images, pas un sprite isolé et pas un fond uni. Utilise les personnages, références et décors réellement "
            "produits pour ce ticket et conserve leur apparence."
        )
    elif data.get("multiple_in_file"):
        parts.append("Planche ordonnée explicitement demandée : sépare clairement les éléments suivants : " + ", ".join(data.get("expected_elements") or []) + ". N'ajoute ni autre objet, ni texte décoratif, ni scène complète.")
    else:
        parts.append("UNE SEULE occurrence isolée, lisible et réutilisable comme sprite ou écran. Aucune planche, aucun autre objet, aucun personnage supplémentaire, aucun texte décoratif, aucune scène complète. Fond uni ou transparent, sans cadre immersif.")
    if gap["code"] == "asset_rework":
        reasons = "; ".join(data.get("reasons") or []) or "; ".join(data.get("findings") or [])[:600]
        parts.append("Corrige précisément le rejet précédent : " + reasons[:900])
    prompt = "\n".join(p for p in parts if p).strip()
    noun = "la vidéo" if cap == "media.video" else "l'asset isolé"
    params: dict[str, Any] = {
        "prompt": prompt, "quality": "qualite", "asset_ids": [aid], "blueprint_id": ledger.get("blueprint_id"),
        "meta_subgoal": True,
    }
    if cap == "media.image":
        params.update(
            count=1,
            format="portrait" if "sprite" in type_ or "character" in str(entity.get("category") or "") else "paysage",
        )
    task = Task(
        ticket_id=ledger["ticket_id"],
        title=("Refaire " if gap["code"] == "asset_rework" else "Produire ") + f"{noun} — {data.get('name') or aid}",
        capability=cap, inputs={}, params=params, priority=3, max_attempts=2,
    )
    return {"kind": "asset", "task": task, "gap": gap, "capability": cap,
            "objective": f"Produire puis faire accepter la ressource {aid} pour l'entité {data.get('entity_id')}.",
            "success_check": {"type": "asset_accepted", "asset_id": aid},
            "success_condition": "La ressource existe réellement, est inspectée et sa validation est acceptée/validée.",
            "stop_condition": "Arrêter l'essai après le nombre de répétitions autorisé et signaler le blocage avec preuves.",
            "expected_value": f"Fichier réel conforme pour {data.get('target_path') or aid}",
            "expected_evidence": [f"artefact validé de {aid}", "inspection réelle", "entrée du manifeste acceptée"]}


def _research_action(host: Any, ledger: dict[str, Any], gap: dict[str, Any], progress: dict[str, Any],
                     available: dict[str, str], attempt: int) -> dict[str, Any] | None:
    if "plan.research" not in available:
        return None
    data = gap.get("data", {}).get("asset") or {}
    words = " ".join(str(x) for x in (data.get("name"), data.get("type"), data.get("description"), gap.get("title"), gap.get("detail")) if x)
    words = re.sub(r"[^a-z0-9_\s-]", " ", _norm(words))
    keywords = list(dict.fromkeys(w for w in re.findall(r"[a-z0-9_]{3,}", words)))[:12]
    if gap["code"] in ("asset_missing", "asset_rework"):
        ops = ["skills_inventory", "mcp_inventory", "workflows_inventory"]
    elif gap["code"] in ("review_block", "criterion_unsatisfied", "task_failed"):
        ops = ["artifact_analysis", "skills_inventory"]
    else:
        ops = ["artifact_analysis"]
    task = Task(ticket_id=ledger["ticket_id"], title="Rechercher une capacité pour : " + gap["title"][:110],
                capability="plan.research", inputs={},
                params={"question": f"Identifier les capacités ou workflows locaux utilisables pour : {gap['title']}",
                        "operations": ops, "keywords": keywords, "gap_key": gap["key"], "asset_id": gap.get("asset_id"), "meta_subgoal": True},
                priority=4, max_attempts=2)
    return {"kind": "research", "task": task, "gap": gap, "capability": "plan.research",
            "objective": "Chercher une capacité locale ou un workflow capable de réduire l'écart : " + gap["title"],
            "success_check": {"type": "research_evidence"},
            "success_condition": "Un rapport de recherche est enregistré comme preuve, avec ses sources et ses limites.",
            "stop_condition": "Ne pas relancer la même recherche sans nouvelle preuve ; abandonner cette piste si elle ne débloque rien.",
            "expected_value": "Une conclusion sourcée : capacité utilisable, ou aucune piste locale pertinente.",
            "expected_evidence": ["artefact research/*.json", "identifiants de capacités ou workflows candidats", "conclusion explicite"]}


def _review_action(host: Any, ledger: dict[str, Any], gap: dict[str, Any], progress: dict[str, Any],
                   available: dict[str, str], attempt: int) -> dict[str, Any] | None:
    tid = ledger["ticket_id"]
    has_app = any(a.name.startswith("app/") for a in host.engine.store.find(Artifact, ticket_id=tid))
    if "software.change" in available and has_app:
        data = gap.get("data") or {}
        instruction = ("Un contrôle de revue a signalé un blocage. Corrige précisément ce point dans le projet existant, "
                       "sans réécrire tout le projet ni supprimer les acquis.\n"
                       f"BLOCAGE : {data.get('text') or gap.get('title')}\nARGUMENT : {data.get('argument') or gap.get('detail')}\n"
                       f"CRITÈRE DU MANDAT : {ledger.get('original_goal', '')[:1200]}")
        task = Task(ticket_id=tid, title="Corriger le blocage de revue : " + str(data.get("text") or gap.get("title"))[:95],
                    capability="software.change", inputs={},
                    params={"project": "app", "instruction": instruction[:7000], "blueprint_id": ledger.get("blueprint_id"), "meta_subgoal": True},
                    priority=3, max_attempts=2)
        return {"kind": "review", "task": task, "gap": gap, "capability": "software.change",
                "objective": "Corriger le blocage de revue et obtenir une nouvelle évaluation sans blocage : " + str(data.get("text") or "")[:220],
                "success_check": {"type": "gap_resolved", "gap_key": gap["key"]},
                "success_condition": "Le blocage n'apparaît plus dans la revue réussie suivante et les critères concernés sont satisfaits.",
                "stop_condition": "Après les tentatives autorisées, conserver le blocage et ses preuves dans l'état bloqué.",
                "expected_value": "Blocage levé et preuve de revue mise à jour.",
                "expected_evidence": ["sortie de software.change", "avis/verdict de revue suivant", "tests applicables"]}
    return _research_action(host, ledger, gap, progress, available, attempt)


def _delivery_action(host: Any, ledger: dict[str, Any], gap: dict[str, Any], progress: dict[str, Any],
                     available: dict[str, str], attempt: int) -> dict[str, Any] | None:
    tid = ledger["ticket_id"]
    if progress.get("delivery", {}).get("state") == "missing" and "deliver.package" in available:
        tasks = host.engine.store.find(Task, ticket_id=tid)
        deliveries = [t for t in tasks if t.capability == "deliver.package"]
        active = [t for t in deliveries if t.status in (TaskStatus.PENDING, TaskStatus.READY, TaskStatus.RUNNING)]
        failed = [t for t in deliveries if t.status == TaskStatus.FAILED]
        # 22/12 (Combat Épique): four identical "Livrer le résultat vérifié" tasks were spawned and failed on the same
        # uninspected image. Respawn only after a newer review has ACCEPTED the production; a repeated observation of the
        # same missing delivery is not new work.
        accepted_at = max(
            (t.updated_at for t in tasks if t.capability == "review.verdict" and t.status == TaskStatus.SUCCEEDED
             and (t.outputs or {}).get("decision") == "accepted"),
            default=None,
        )
        failed_at = max((t.updated_at for t in failed), default=None)
        may_retry = not failed or (accepted_at is not None and failed_at is not None and accepted_at > failed_at)
        if not active and may_retry:
            task = Task(ticket_id=tid, title="Livrer le résultat vérifié", capability="deliver.package", inputs={},
                        params={"include": ["app", "result"], "meta_subgoal": True}, priority=2, max_attempts=2)
            return {"kind": "delivery", "task": task, "gap": gap, "capability": "deliver.package",
                    "objective": "Produire une archive de livraison réelle à partir des résultats déjà vérifiés.",
                    "success_check": {"type": "delivery_validated"},
                    "success_condition": "delivery.zip existe et son contrôle est validé/accepted.",
                    "stop_condition": "Ne pas relancer si l'archive existe déjà et est validée.",
                    "expected_value": "Archive de livraison vérifiée", "expected_evidence": ["artefact delivery.zip", "validation du colisage"]}
    # 21/12: an unsatisfied CRITERION is proven by inspecting/auditing what was produced, never by searching for a
    # capability. The plan.research spawned here finished in 0.1 s, "completed" its sub-goal without changing the
    # criterion, and five of them ate the sub-goal budget (8) of the Observatoire des Brumes before real asset
    # work could start. No action = the loop waits for the inspections instead of burning budget.
    return None


def _choose_action(host: Any, ledger: dict[str, Any], progress: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    available = _capabilities(host)
    active = {s.get("gap_key") for s in ledger.get("subgoals", []) if s.get("status") in ("open", "in_progress")}
    active |= improvements.active_gap_keys(host.engine.store, ledger["ticket_id"])
    attempted: dict[str, int] = {}
    for s in ledger.get("subgoals", []):
        attempted[s.get("gap_key")] = attempted.get(s.get("gap_key"), 0) + 1
    for p in improvements.load(host.engine.store, ledger["ticket_id"]):
        attempted[p.get("gap_key")] = attempted.get(p.get("gap_key"), 0) + 1
    limit = int((ledger.get("budgets") or {}).get("repetition_limit", 2))

    def pick(gap: dict[str, Any]) -> dict[str, Any] | None:
        if gap["code"] in ("asset_missing", "asset_rework"):
            action = _asset_action(host, ledger, gap, progress, available, attempted.get(gap["key"], 0) + 1)
            if action is None:
                action = _research_action(host, ledger, gap, progress, available, attempted.get(gap["key"], 0) + 1)
        elif gap["code"] == "review_block":
            action = _review_action(host, ledger, gap, progress, available, attempted.get(gap["key"], 0) + 1)
        elif gap["code"] == "task_failed":
            action = _research_action(host, ledger, gap, progress, available, attempted.get(gap["key"], 0) + 1)
        elif gap["code"] == "criterion_unsatisfied":
            action = _delivery_action(host, ledger, gap, progress, available, attempted.get(gap["key"], 0) + 1)
        else:
            action = None
        return action

    # First look for a gap that needs research because no direct producer is available.
    # Then fall back to the normal bounded work (asset/review/delivery).
    for pass_no in (0, 1):
        for gap in progress.get("gaps", []):
            if gap["key"] in active:
                continue
            if attempted.get(gap["key"], 0) >= limit:
                ledger.setdefault("blocked_gaps", {})[gap["key"]] = f"écart toujours présent après {attempted[gap['key']]} tentative(s)"
                continue
            prior_research = next((
                s for s in ledger.get("subgoals", [])
                if s.get("gap_key") == gap["key"] and s.get("kind") == "research"
                and s.get("status") in ("completed", "blocked", "abandoned")
            ), None)
            if prior_research is not None:
                ledger.setdefault("blocked_gaps", {})[gap["key"]] = "recherche déjà menée sans nouveau producteur applicable"
                continue
            action = pick(gap)
            if action is None:
                continue
            research_first = gap.get("code") in ("asset_missing", "asset_rework", "review_block", "task_failed")
            if pass_no == 0 and not (action.get("kind") == "research" and research_first):
                continue
            return action, "spawn"
    return None, "wait"


def _subgoal_done(subgoal: dict[str, Any], progress: dict[str, Any], store: Any) -> bool:
    check = subgoal.get("success_check") or {}
    kind = check.get("type")
    if kind == "asset_accepted":
        return bool((progress.get("asset_states") or {}).get(check.get("asset_id"), {}).get("ok"))
    if kind == "research_evidence":
        for tid in subgoal.get("task_ids") or []:
            task = store.get(Task, tid)
            if task is not None and task.status == TaskStatus.SUCCEEDED:
                return True
        return False
    if kind == "delivery_validated":
        return bool((progress.get("delivery") or {}).get("validated"))
    if kind == "gap_resolved":
        return check.get("gap_key") not in {g["key"] for g in progress.get("gaps", [])}
    return False


def _new_subgoal_id(ledger: dict[str, Any], gap_key: str) -> tuple[str, str]:
    base = "sg_" + _hash(gap_key, 10)
    count = sum(1 for s in ledger.get("subgoals", []) if s.get("gap_key") == gap_key)
    sid = base if count == 0 else f"{base}_r{count + 1}"
    return sid, "br_" + sid[3:]


def evaluate(host: Any, tid: str, *, trigger: str = "wave") -> dict[str, Any]:
    """One evidence-based evaluation. The caller only invokes it after a real new run result."""
    store = host.engine.store
    ticket = store.require(Ticket, tid)
    ledger, created_event = ensure_ledger(host, tid, ticket)
    _refresh_product(host, tid)
    progress = observe(host, tid, ledger)
    now = _iso()
    by_cid = {c["id"]: c for c in progress["criteria"]}
    for c in ledger.get("success_criteria", []):
        fresh = by_cid.get(c["id"])
        if fresh:
            c.update({k: fresh[k] for k in ("status", "reason", "evidence_ids", "assessed_at")})
    _record_facts(ledger, progress)
    ledger["evaluation_count"] = int(ledger.get("evaluation_count") or 0) + 1
    _update_usage(ledger, progress, len(improvements.load(store, tid)))
    signature = progress["signature"]
    if signature == ledger.get("last_signature"):
        ledger["signature_repeats"] = int(ledger.get("signature_repeats") or 0) + 1
    else:
        ledger["signature_repeats"] = 0
    ledger["last_signature"] = signature
    repeats = int(ledger.get("signature_repeats") or 0)
    repeat_limit = int((ledger.get("budgets") or {}).get("repetition_limit", 2))
    prev_root = ledger.get("status", "active")
    transitions: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for sg in ledger.get("subgoals", []):
        if sg.get("status") in ("open", "in_progress") and _subgoal_done(sg, progress, store):
            sg["status"] = "completed"
            sg["updated_at"] = sg["completed_at"] = now
            branch = next((b for b in ledger.get("branches", []) if b.get("branch_id") == sg.get("branch_id")), {})
            transitions.append((sg, branch))

    decisions: list[str] = []
    action = None
    blocked_reason = None
    blocked_kind = None
    all_met = bool(progress.get("criteria_all_satisfied"))
    if all_met:
        if repeats >= repeat_limit and not progress["delivery"].get("validated"):
            blocked_reason = "aucun progrès observable sur les preuves après plusieurs évaluations"
        else:
            decisions.append("deliver")
    elif progress.get("human_interventions"):
        decisions.append("wait_human")
    elif repeats >= repeat_limit:
        blocked_reason = f"aucun progrès observable : même état de preuves après {repeats} évaluation(s)"
    else:
        budget_reason = _budget_exhausted(ledger)
        if budget_reason:
            blocked_reason = budget_reason
            blocked_kind = "budget_time" if budget_reason.startswith("budget temporel") else "budget"
        else:
            action, action_decision = _choose_action(host, ledger, progress)
            decisions.append(action_decision)
            if action is None and ledger.get("blocked_gaps"):
                blocked_reason = "aucune action restante : " + "; ".join(
                    f"{k} ({v})" for k, v in list(ledger["blocked_gaps"].items())[:5]
                )

    eval_event = _emit(
        host, ledger, "goal.evaluated",
        f"Évaluation {ledger['evaluation_count']} : {len(progress['gaps'])} écart(s), "
        f"{progress['counts']['criteria_satisfied']}/{progress['counts']['criteria_total']} critère(s) satisfait(s)",
        progress=progress, justification=f"observation factuelle ({trigger}) : tâches, fichiers réels, validations, revue et manifeste",
        prev_state=prev_root, new_state=prev_root, expected_value="réduire les écarts obligatoires jusqu'à livraison vérifiée",
        evidence_ids=([created_event.id] if created_event else []) + [v for g in progress["gaps"][:5] for v in (g.get("evidence_ids") or [])[:1]],
        extra={"decision": "deliver" if all_met else (blocked_reason and "blocked" or (decisions[-1] if decisions else "wait")),
               "trigger": trigger, "signature": signature, "signature_repeats": repeats,
               "gaps": [{"key": g["key"], "code": g["code"], "title": g["title"]} for g in progress["gaps"]]},
    )
    parent = eval_event.id

    for sg, branch in transitions:
        if branch:
            branch.update({"status": "completed", "updated_at": now})
            proven = list(sg.get("evidence_ids") or [])
            for task_id in sg.get("task_ids") or []:
                finished = store.get(Task, task_id)
                if finished is not None:
                    proven.extend(finished.artifact_ids or [])
                    if (finished.outputs or {}).get("evidence_artifact"):
                        proven.append(finished.outputs["evidence_artifact"])
            proven = list(dict.fromkeys(proven))
            sg["evidence_ids"] = proven
            _emit(host, ledger, "goal.completed", f"Sous-objectif atteint : {sg['title']}", progress=progress,
                  subgoal=sg, branch=branch, parent_event_id=parent, justification=sg.get("success_condition") or "condition de réussite satisfaite",
                  prev_state="in_progress", new_state="completed", expected_value=sg.get("expected_value"),
                  evidence_ids=proven, extra={"decision": "completed"})
            _emit(host, ledger, "branch.completed", f"Branche terminée : {branch.get('title') or sg['title']}", progress=progress,
                  subgoal=sg, branch=branch, parent_event_id=parent, justification="la condition de réussite du sous-objectif est prouvée",
                  prev_state="active", new_state="completed", expected_value=sg.get("expected_value"), evidence_ids=proven)

    new_subgoal: dict[str, Any] | None = None
    new_proposal: dict[str, Any] | None = None
    new_task_ids: list[str] = []
    if all_met:
        if not ledger.get("delivery_ready_emitted"):
            ledger["delivery_ready_emitted"] = True
            _emit(host, ledger, "goal.delivery_ready", "Critères obligatoires satisfaits et contrôles validés : livraison prête",
                  progress=progress, parent_event_id=parent,
                  justification="toutes les preuves obligatoires sont satisfaites ; aucune amélioration facultative n'est ajoutée",
                  prev_state=prev_root, new_state="delivery_ready", expected_value="livraison conforme sans travail facultatif",
                  evidence_ids=[progress["delivery"].get("artifact_id")] if progress["delivery"].get("artifact_id") else [],
                  extra={"decision": "deliver"})
        ledger["delivery"].update({"state": "delivered", "ready": True, "delivered": True, "artifact_id": progress["delivery"].get("artifact_id")})
        ledger["status"] = "delivered"
        ledger["delivery"]["reasons"] = ["critères obligatoires satisfaits selon les preuves observées"]
        for sg in ledger.get("subgoals", []):
            if sg.get("status") in ("open", "in_progress"):
                sg.update({"status": "completed", "updated_at": now, "completed_at": now})
        for branch in ledger.get("branches", []):
            if branch.get("status") == "active":
                branch.update({"status": "completed", "updated_at": now})
        _emit(host, ledger, "goal.completed", "Objectif livré : toutes les preuves obligatoires sont satisfaites",
              progress=progress, parent_event_id=parent, justification="livraison validée par les faits ; arrêt de la boucle sans travail facultatif",
              prev_state=prev_root, new_state="delivered", expected_value=ledger.get("original_goal", "")[:2000],
              evidence_ids=[progress["delivery"].get("artifact_id")] if progress["delivery"].get("artifact_id") else [],
              extra={"decision": "delivered"})
        decisions.append("delivered")
    elif blocked_reason:
        state = "partial" if progress["artifacts"]["produced"] or progress["counts"]["criteria_satisfied"] else "blocked"
        # Same stop => same event: the reason carries the live numbers (23 087 / 14 400, then 23 150 / 14 400...), so
        # comparing the text re-emitted goal.blocked at every wave (B02A01: 9 times in 4 minutes).
        same_stop = (ledger.get("status") in ("blocked", "partial") and blocked_kind is not None
                     and ledger.get("blocked_kind") == blocked_kind)
        if not same_stop and (ledger.get("status") not in ("blocked", "partial") or ledger.get("blocked_reason") != blocked_reason):
            ledger["status"] = state
            ledger["blocked_reason"] = blocked_reason
            ledger["blocked_kind"] = blocked_kind
            ledger["delivery"]["state"] = state
            ledger["delivery"]["reasons"] = [blocked_reason]
            _emit(host, ledger, "goal.blocked", f"Boucle arrêtée sans livraison : {blocked_reason}", progress=progress,
                  parent_event_id=parent, justification=blocked_reason, prev_state=prev_root, new_state=state,
                  expected_value="état explicite avec preuves et raison d'arrêt",
                  evidence_ids=[g["key"] for g in progress.get("gaps", [])[:6]], extra={"decision": "blocked", "reason": blocked_reason})
            for branch in ledger.get("branches", []):
                if branch.get("status") == "active":
                    sg = next((s for s in ledger.get("subgoals", []) if s.get("branch_id") == branch.get("branch_id")), {})
                    branch.update({"status": "abandoned", "updated_at": now})
                    _emit(host, ledger, "branch.abandoned", f"Branche abandonnée : {branch.get('title')}", progress=progress,
                          subgoal=sg, branch=branch, parent_event_id=parent, justification=blocked_reason,
                          prev_state="active", new_state="abandoned", expected_value=sg.get("expected_value"),
                          evidence_ids=sg.get("evidence_ids") or [])
        decisions.append("blocked")
    elif action is not None:
        # A meta-planner discovery is a PROPOSAL, not a change to the candidate deliverable. Only the Judge
        # arbitrates it; accepted blocking/high proposals are then scheduled as a new coherent version.
        gap = action["gap"]
        proposal = improvements.propose(
            store, tid, gap_key=gap["key"], title=gap["title"], objective=action["objective"],
            justification="Écart observé dans les preuves : " + gap["title"], task=action["task"],
            criticality="haute" if action["kind"] in ("asset", "review", "delivery") else "normale",
            required=bool(gap.get("required", True)), kind=action["kind"], expected_value=action["expected_value"],
            expected_evidence=action["expected_evidence"], success_condition=action["success_condition"],
            success_check=action["success_check"], criterion_id=gap.get("criterion_id"),
            evidence_ids=list(gap.get("evidence_ids") or []),
            affected=[x for x in (gap.get("asset_id"), gap.get("criterion_id")) if x],
        )
        new_proposal = proposal
        ledger.setdefault("decisions", []).append({
            "at": now, "decision": "proposal", "proposal_id": proposal["id"], "gap_key": gap["key"],
            "criticality": proposal["criticality"], "reason": "écart observé ; aucune modification du livrable sans arbitrage",
            "evidence_ids": list(gap.get("evidence_ids") or []),
        })
        decisions.append("proposed")

    _update_usage(ledger, progress, len(improvements.load(store, tid)))
    progress["decision"] = decisions[-1] if decisions else "wait"
    progress["evaluation_event_id"] = eval_event.id
    progress["subgoals_created_this_eval"] = [new_subgoal["id"]] if new_subgoal else []
    progress["proposals_created_this_eval"] = [new_proposal["id"]] if new_proposal else []
    progress["new_tasks_this_eval"] = new_task_ids
    events_now = store.events(ticket_id=tid, limit=5000)
    ledger["last_evaluated_event_id"] = events_now[-1].id if events_now else eval_event.id
    ledger["last_trigger"] = trigger
    _save_goal(store, ledger)
    _save_progress(store, progress)
    return {"ledger": ledger, "progress": progress, "new_subgoal": new_subgoal, "new_proposal": new_proposal,
            "new_tasks": new_task_ids,
            "decision": decisions[-1] if decisions else "wait", "event_id": eval_event.id}


def after_wave(host: Any) -> list[dict[str, Any]]:
    """Called by Orchestrator.tick between waves: only product tickets with a blueprint or ledger."""
    store = host.engine.store
    if getattr(getattr(getattr(host, "settings", None), "meta", None), "enabled", True) is False:
        return []
    out: list[dict[str, Any]] = []
    tickets = list(store.find(Ticket, status=TicketStatus.ACTIVE)) + list(store.find(Ticket, status=TicketStatus.DONE))
    for ticket in tickets:
        tid = ticket.id
        ledger = load_goal(store, tid)
        blueprint_exists = _latest_artifact(store, tid, product.BLUEPRINT_NAME) is not None
        if ledger is not None and ledger.get("status") == "delivered":
            continue
        if ledger is not None and not ledger.get("meta_enabled", False) and not blueprint_exists:
            continue
        if store.find(Task, ticket_id=tid, status=TaskStatus.RUNNING):
            continue
        if ledger is not None and ledger.get("status") in ("blocked", "partial") and ledger.get("blocked_kind") in ("budget", "budget_time") \
                and _budget_exhausted(ledger):
            continue  # stopped on its budget: no new evaluation until a retry resets it
        cursor = int(ledger.get("last_evaluated_event_id", 0)) if ledger else 0
        recent = store.events(after=cursor, ticket_id=tid, limit=5000)
        if not any(e.type in ("run.succeeded", "run.failed") for e in recent):
            continue
        if ledger is None and not blueprint_exists:
            # Every ticket that has really started gets its persistent original-goal record.
            # Only product tickets with a blueprint are auto-extended by the meta loop.
            try:
                ensure_ledger(host, tid, ticket)
            except Exception:
                log.warning("goal ledger creation failed for %s", tid, exc_info=True)
            continue
        try:
            out.append(evaluate(host, tid, trigger="wave"))
        except Exception:
            log.warning("meta evaluation failed for %s", tid, exc_info=True)
    return out


def summary(store: Any, tid: str) -> dict[str, Any] | None:
    """Light read-only view used by the ticket API/UI; never evaluates or writes."""
    ledger = load_goal(store, tid)
    if ledger is None:
        return None
    goal_events = [e for e in store.events(ticket_id=tid, limit=2000)
                   if e.type.startswith(("goal.", "branch.", "improvement.", "delivery.version."))]
    return {"ledger": ledger, "progress": load_progress(store, tid),
            "improvements": improvements.load(store, tid), "versions": improvements.versions(store, tid),
            "events": [e.model_dump(mode="json") for e in goal_events[-80:]]}


def research_task(ctx: Any) -> Any:
    """Builtin plan.research: deterministic local inventory + guarded web lookup; evidence as artifact."""
    from .adapters.base import Result

    params = getattr(ctx, "params", None) or getattr(ctx.task, "params", {}) or {}
    ops = [str(x) for x in (params.get("operations") or (params.get("operation") and [params.get("operation")]) or [])]
    if not ops:
        ops = ["skills_inventory", "artifact_analysis"]
    question = str(params.get("question") or ctx.task.title or "recherche")
    keywords = [str(x).lower() for x in (params.get("keywords") or []) if str(x).strip()]

    def matches(text: Any) -> bool:
        words = set(re.findall(r"[a-z0-9_]{3,}", _norm(text)))
        return not keywords or bool(words.intersection(keywords))

    findings: list[dict[str, Any]] = []
    sources: list[str] = []
    uncertainties: list[str] = []
    for op in ops:
        if op == "skills_inventory":
            cat = getattr(ctx, "catalogue", {}) or {}
            hits = [{"name": name, "description": str(desc)[:220]} for name, desc in cat.items()
                    if matches(str(name) + " " + str(desc))]
            findings.append({"operation": op, "count": len(hits), "hits": hits[:24]})
            sources.append("catalogue des compétences du registre")
        elif op == "mcp_inventory":
            cat = getattr(ctx, "catalogue", {}) or {}
            hits = [{"name": n, "description": str(d)[:220]} for n, d in cat.items()
                    if str(n).startswith("mcp.") and matches(str(n) + " " + str(d))]
            findings.append({"operation": op, "count": len(hits), "hits": hits[:24],
                             "note": "Seules les capacités MCP déjà déclarées sont listées ; aucune installation automatique."})
            sources.append("catalogue MCP du registre")
        elif op == "workflows_inventory":
            try:
                from .builtins import studio_media
                ws = studio_media.list_workflows()
                hits = [{"name": w.get("name"), "title": w.get("title"), "summary": (w.get("profile") or {}).get("summary", "")}
                        for w in ws if matches(str(w.get("name")) + " " + str(w.get("title")) + " " + str((w.get("profile") or {}).get("summary", "")))]
                findings.append({"operation": op, "count": len(hits), "hits": hits[:16]})
                sources.append("inventaire local des workflows ComfyUI (Studio)")
            except Exception as e:
                uncertainties.append(f"inventaire des workflows illisible : {type(e).__name__}")
        elif op == "artifact_analysis":
            bp = product.load_json(ctx.artifacts.store, ctx.artifacts, ctx.task.ticket_id, product.BLUEPRINT_NAME)
            ma = product.load_json(ctx.artifacts.store, ctx.artifacts, ctx.task.ticket_id, product.MANIFEST_NAME)
            if bp and ma:
                report = product.audit_manifest(bp, ma, ma.get("unlinked_artifacts"))
                findings.append({"operation": op, "manifest_id": ma.get("manifest_id"), "summary": report["summary"], "issues": report["issues"][:20]})
                sources.append("product/blueprint.json + product/asset_manifest.json (audit de cohérence)")
            else:
                findings.append({"operation": op, "summary": None, "note": "blueprint ou manifeste absent"})
                uncertainties.append("aucun manifeste produit à analyser")
        elif op == "web":
            query = str(params.get("web_query") or question)
            try:
                from . import websearch
                tools = websearch.for_role(ctx.settings, "planner", ctx.task.ticket_id, "goal research", question)
                if tools is None:
                    findings.append({"operation": op, "enabled": False, "query": query})
                    uncertainties.append("recherche web désactivée ou non autorisée pour ce rôle par la configuration")
                else:
                    text = tools.web_search(query)
                    findings.append({"operation": op, "query": query, "result": str(text)[:6000], "requests_used": tools.used})
                    sources.append("recherche web via le garde-fou websearch existant")
            except Exception as e:
                uncertainties.append(f"recherche web refusée ou échouée : {type(e).__name__}: {str(e)[:180]}")
        elif op == "documentation":
            cat = getattr(ctx, "catalogue", {}) or {}
            hits = [{"name": n, "description": str(d)} for n, d in cat.items() if "doc" in str(d).lower()]
            findings.append({"operation": op, "hits": hits[:20]})
            sources.append("descriptions et documents déclarés au registre")
        else:
            uncertainties.append(f"opération de recherche inconnue : {op}")
    candidates = list(dict.fromkeys(hit["name"] for f in findings for hit in f.get("hits") or [] if hit.get("name")))
    conclusion = f"{len(candidates)} piste(s) candidate(s) ; " + ("capacité(s) à considérer avant toute nouvelle génération." if candidates else "aucune piste locale identifiée dans cette recherche.")
    evidence_name = "research/" + re.sub(r"[^a-z0-9]+", "_", str(params.get("gap_key") or question).lower()).strip("_")[:70] + ".json"
    report = {"schema": "usine.research_evidence@1", "question": question, "operations": ops, "keywords": keywords,
              "findings": findings, "sources": sources, "uncertainties": uncertainties,
              "candidates": candidates[:30], "conclusion": conclusion, "created_at": _iso()}
    art = ctx.save_json(evidence_name, report)
    out = {"question": question, "operations": ops, "findings": findings, "sources": sources, "uncertainties": uncertainties,
           "candidates": report["candidates"], "conclusion": conclusion, "evidence_artifact": art.id,
           "useful": bool(candidates), "verified": False}
    return Result(outputs=out, log=f"recherche enregistrée : {evidence_name} ; {conclusion}")
