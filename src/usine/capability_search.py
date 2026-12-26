"""Normalised capability contracts and tool search (what an agent or the Planner loads on demand).

The registry (registry.py, mcp_registry.py, skills.py) stays the single source of truth. This module is a
read model over it: it turns every registered capability into ONE contract, whatever its provider (MCP
server, Ollama, ComfyUI, local program, native adapter), and finds the few contracts a goal needs, so
that a planner or an agent is no longer handed every capability of the factory.

Contract (usine.capability@1), all fields always present:
  id, name, description, brief (one line), category, provider (component id), providers (all of them),
  engine (adapter: mcp, ollama, comfyui, python, subprocess...), origin (usine, MCP, composant),
  inputs, outputs (JSON schema), required (input names), dependencies, status (ready, unavailable, missing),
  availability (usable now? why not), execution (adapter, timeout, long_running, gpu_vram_mb, exclusive,
  network, resumable), reliability (runs, successes), tags.

Search is plain word matching (accents folded, French and English, prefix match) over name, brief,
description and tags, with a bonus for what really works (successes) and a malus for what is unavailable.
No embedding: it must work when no model is loaded and the GPU is busy.

Unlocking: a search can unlock capabilities for a ticket; the Planner and the agents of that ticket then
see their full contracts. State lives in the store meta (survives restarts, no schema migration).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

SCHEMA = "usine.capability@1"
UNLOCK_PREFIX = "capability_search.unlocked."
DEFAULT_LIMIT = 5

_STOP = {
    "a", "an", "the", "to", "of", "and", "or", "for", "in", "on", "with", "from", "tool", "tools", "my", "me", "it",
    "is", "that", "this", "le", "la", "les", "un", "une", "des", "du", "de", "et", "ou", "pour", "avec", "dans",
    "sur", "en", "au", "aux", "mon", "ma", "mes", "qui", "que", "outil", "outils", "faire", "fait", "mcp",
}

# category of a capability name when the taxonomy does not know it: first segment of the name
_CATEGORY_BY_PREFIX = {
    "media": "media", "image": "image", "video": "video", "audio": "audio", "music": "audio", "musique": "audio",
    "speech": "audio", "transcribe": "audio", "3d": "3d", "render": "3d", "blender": "3d", "mesh": "3d",
    "text": "document", "document": "document", "plan": "orchestration", "review": "quality", "quality": "quality",
    "software": "software", "code": "software", "project": "software", "export": "delivery", "deliver": "delivery",
    "web": "web", "search": "web", "game": "game", "mcp": "external",
}


def fold(text: str) -> str:
    plain = unicodedata.normalize("NFKD", str(text or "").lower()).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def words(text: str) -> list[str]:
    return [w for w in fold(text).split() if len(w) > 1 and w not in _STOP]


def _close(a: str, b: str) -> bool:
    """generate ~ generation, image ~ images: equal, or one starts with the other's stem (4 letters at least)."""
    if a == b:
        return True
    n = min(len(a), len(b))
    return n >= 4 and (a.startswith(b[: max(4, n - 2)]) or b.startswith(a[: max(4, n - 2)]))


def brief_of(description: str, limit: int = 140) -> str:
    """One line: the first sentence, without the tool author's markup."""
    flat = re.sub(r"\s+", " ", re.sub(r"[`*#>]", "", str(description or ""))).strip()
    first = re.match(r"^.+?[.!?](?=\s|$)", flat)
    line = first.group(0) if first else flat
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def category_of(name: str) -> str:
    try:
        from . import capability_taxonomy

        entry = capability_taxonomy.get(name)
        if entry and entry.get("domain"):
            return str(entry["domain"])
    except Exception:  # noqa: BLE001
        pass
    head = name.split(".")[0]
    if head == "mcp":
        # mcp.<server>.<tool>: the tool name usually tells the domain better than the word "mcp"
        for w in words(" ".join(name.split(".")[1:]).replace("_", " ")):
            for key, cat in _CATEGORY_BY_PREFIX.items():
                if _close(w, key) and key != "mcp":
                    return cat
        return "external"
    return _CATEGORY_BY_PREFIX.get(head, head or "other")


# --- what a tool really costs: decided by how it runs, never by the words of its description -----------------------
# Verified against the tools' own arguments (their JSON schema) and the behaviour documented by their servers.
# Key: "<server>.<tool>" (the capability is mcp.<server>.<tool>). Value: "paid" (always a paid or rented service),
# or a function of the call's arguments returning "paid" or "local" (a tool that has a local mode stays usable).
def _arg(args: dict[str, Any], key: str, default: str = "") -> str:
    v = (args or {}).get(key, default)
    return str(v if v is not None else default).strip().lower()


_PROFILES: dict[str, Any] = {
    # Blender MCP: the generators call hosted services (Tripo, Meshy, Nano Banana, World Labs, RenderBoy credit).
    "blender.generate_3d": "paid",
    "blender.generate_image": "paid",
    "blender.generate_gaussian_world": "paid",
    "blender.render_cloud": "paid",
    "blender.rig_model": lambda a: "local" if _arg(a, "provider") == "blender" else "paid",  # auto/tripo/meshy = a service
    # ComfyUI MCP: local GPU by default; only the hosted partner nodes and rented pods spend money.
    "comfyui.train_start": lambda a: "paid" if _arg(a, "target", "local") == "pod" else "local",  # 'local' = docker on this PC
    "comfyui.runpod": lambda a: "paid" if _arg(a, "action") in {"create", "start"} else "local",  # stop/status/list/use_local cost nothing
    "comfyui.list_api_nodes": lambda a: "paid" if _arg(a, "action") == "generate" else "local",  # list/schema only read
}
_MIXED_HINT = {
    "blender.rig_model": 'provider="blender" keeps it local',
    "comfyui.train_start": 'target="local" (default) trains on this PC',
    "comfyui.runpod": "only create/start rent a pod",
    "comfyui.list_api_nodes": "only action=generate calls a hosted node",
}


def _profile_key(name: str) -> str:
    parts = name.split(".")
    return ".".join(parts[1:3]) if parts[0] == "mcp" and len(parts) >= 3 else name


def cost_mode(name: str, description: str = "", schema: dict[str, Any] | None = None) -> str:
    """How this tool runs, before any call: 'paid' (always a paid or rented service), 'mixed' (a local mode exists, the
    paid mode is refused per call) or 'local'. The description alone never decides: only the tool's known profile, or
    a structural signal in its schema (a `confirm_spend` argument), does. A tool the factory has no profile for is local."""
    entry = _PROFILES.get(_profile_key(name))
    if entry == "paid":
        return "paid"
    if callable(entry):
        return "mixed"
    props = ((schema or {}).get("properties") or {}).keys()
    return "paid" if any("confirm_spend" in str(k) for k in props) else "local"


def call_cost(name: str, args: dict[str, Any] | None = None, schema: dict[str, Any] | None = None) -> str:
    """'paid' or 'local' for one call with these arguments (what the MCP adapter checks)."""
    entry = _PROFILES.get(_profile_key(name))
    if callable(entry):
        return entry(args or {})
    return "paid" if cost_mode(name, "", schema) == "paid" else "local"


def cost_hint(name: str) -> str:
    return _MIXED_HINT.get(_profile_key(name), "")


def paid_risk(name: str, description: str = "", schema: dict[str, Any] | None = None) -> bool:
    """True only for a tool that is always paid. The factory has no paid dependency: such a tool stays in the registry
    but is never offered to a planner or a search by default, and the MCP adapter refuses it unless the connector says
    `allow_paid` (decision of the owner). A tool with a local mode is not paid: only its paid calls are refused."""
    return cost_mode(name, description, schema) == "paid"


def required_inputs(schema: dict[str, Any]) -> list[str]:
    req = (schema or {}).get("required")
    return [str(x) for x in req] if isinstance(req, list) else []


def contract(name: str, entry: dict[str, Any], registry: Any = None) -> dict[str, Any]:
    """The normalised contract of one capability. `entry` is a skills.catalogue() skill entry."""
    providers = list(entry.get("providers") or [])
    usable = [p for p in providers if p.get("usable")]
    best = (usable or providers or [{}])[0]
    manifest = registry.components.get(best.get("component")) if (registry is not None and best.get("component")) else None
    spec = next((c for c in (manifest.capabilities if manifest else []) if c.name == name), None)
    inputs = dict(spec.inputs) if spec is not None else {}
    outputs = dict(spec.outputs) if spec is not None else {}
    needs = best.get("needs") or {}
    adapter = needs.get("adapter") or (manifest.execution.adapter if manifest else "")
    description = entry.get("description") or (spec.description if spec is not None else "")
    state = entry.get("state") or ("ready" if usable else ("unavailable" if providers else "missing"))
    cfg = (manifest.execution.config if manifest else {}) or {}
    runs = sum(int(p.get("runs") or 0) for p in providers)
    wins = sum(int(p.get("successes") or 0) for p in providers)
    return {
        "schema": SCHEMA,
        "id": name,
        "name": name.split(".", 1)[-1].replace("_", " ").replace(".", " · ") if name.startswith("mcp.") else name,
        "description": description,
        "brief": brief_of(description),
        "category": category_of(name),
        "provider": best.get("component", ""),
        "providers": [p.get("component", "") for p in providers],
        "engine": adapter,
        "origin": best.get("origin", ""),
        "transport": ("http" if cfg.get("url") and not cfg.get("command") else "stdio") if adapter == "mcp" else "",
        "inputs": inputs,
        "outputs": outputs,
        "required": required_inputs(inputs),
        "paid_risk": paid_risk(name, description, inputs),
        "cost_mode": cost_mode(name, description, inputs),
        "cost_hint": cost_hint(name),
        "dependencies": sorted(set((list(spec.dependencies) if spec is not None else []) + list(needs.get("dependencies") or []))),
        "status": state,
        "availability": {"usable": bool(usable), "why_not": "" if usable else (best.get("why_not") or ("no provider" if not providers else "unavailable"))},
        "execution": {
            "adapter": adapter,
            "timeout_s": manifest.execution.timeout_s if manifest else 0,
            "long_running": bool((manifest.execution.timeout_s if manifest else 0) > 120 or needs.get("gpu_vram_mb")),
            "gpu_vram_mb": needs.get("gpu_vram_mb") or 0,
            "exclusive": bool(needs.get("exclusive")),
            "network": needs.get("network") or "",
            "resumable": bool(best.get("resume")),
        },
        "reliability": {"runs": runs, "successes": wins},
        "qualification": (best.get("qualification") or {}).get("state", ""),
        "tags": sorted(set(words(name.replace("_", " ")) + words(category_of(name)))),
    }


def contracts(registry: Any, store: Any, recipes: dict[str, dict[str, Any]] | None = None, home: Any = None, probe: bool = False) -> dict[str, dict[str, Any]]:
    """Every capability as a contract. `probe=False`: read the last known availability, start nothing."""
    from . import skills

    cat = skills.catalogue(registry, store, recipes or {}, home, probe=probe)
    return {name: contract(name, entry, registry) for name, entry in cat["skills"].items()}


def _score(q: list[str], c: dict[str, Any]) -> float:
    name_w = words(c["id"].replace("_", " "))
    brief_w = words(c["brief"])
    desc_w = words(c["description"])[:80]
    tag_w = c.get("tags") or []
    score = 0.0
    matched = 0
    for w in q:
        if any(_close(n, w) for n in name_w):
            score += 3
            matched += 1
        elif any(_close(n, w) for n in brief_w):
            score += 2
            matched += 1
        elif any(_close(n, w) for n in tag_w):
            score += 1.5
            matched += 1
        elif any(_close(n, w) for n in desc_w):
            score += 1
            matched += 1
    if not matched:
        return 0.0
    score += 2.0 * matched / len(q)  # covering every word of the question beats one strong word
    rel = c["reliability"]
    if rel["successes"]:
        score += min(1.0, rel["successes"] / 5)
    if c["status"] != "ready":
        score *= 0.5
    return score


def search(query: str, all_contracts: dict[str, dict[str, Any]], limit: int = DEFAULT_LIMIT, ready_only: bool = False, category: str = "", allow_paid: bool = False) -> list[dict[str, Any]]:
    """The contracts that fit `query`, best first. A hit must reach half of the best score."""
    q = words(query)
    if not q:
        return []
    scored = []
    for c in all_contracts.values():
        if ready_only and c["status"] != "ready":
            continue
        if c.get("paid_risk") and not allow_paid:
            continue
        if category and c["category"] != category:
            continue
        s = _score(q, c)
        if s > 0:
            scored.append((s, c))
    scored.sort(key=lambda x: (-x[0], x[1]["id"]))
    if not scored:
        return []
    floor = scored[0][0] / 2
    return [{**c, "score": round(s, 2)} for s, c in scored if s > floor][: max(1, limit)]


def index_lines(all_contracts: dict[str, dict[str, Any]], exclude: set[str] | None = None) -> list[str]:
    """One line per MCP server / provider group for the capabilities that are not described in full:
    'mcp.comfyui (41): generate_image, upscale_image, ...' so a planner still knows the exact names."""
    groups: dict[str, list[str]] = {}
    for name, _c in sorted(all_contracts.items()):
        if exclude and name in exclude:
            continue
        if not name.startswith("mcp."):
            continue
        parts = name.split(".", 2)
        groups.setdefault(".".join(parts[:2]), []).append(parts[2] if len(parts) > 2 else name)
    return [f"{server} ({len(tools)}): " + ", ".join(tools) for server, tools in groups.items()]


# ------------------------------------------------------------------ unlocking (per ticket, persisted)


def unlocked(store: Any, ticket_id: str) -> set[str]:
    if not ticket_id:
        return set()
    try:
        return set(store.meta_get(UNLOCK_PREFIX + ticket_id, []) or [])
    except Exception:  # noqa: BLE001
        return set()


def unlock(store: Any, ticket_id: str, names: list[str]) -> set[str]:
    if not ticket_id or not names:
        return unlocked(store, ticket_id)
    current = unlocked(store, ticket_id) | set(names)
    store.meta_set(UNLOCK_PREFIX + ticket_id, sorted(current))
    return current


def tool_search(store: Any, registry: Any, query: str, *, ticket_id: str = "", limit: int = DEFAULT_LIMIT, ready_only: bool = True,
                recipes: dict[str, dict[str, Any]] | None = None, home: Any = None) -> dict[str, Any]:
    """The meta tool of an agent: ask for a capability in your own words, get the few contracts back
    (full schema), and they are unlocked for the ticket from then on."""
    found = search(query, contracts(registry, store, recipes, home), limit=limit, ready_only=ready_only)
    if ticket_id and found:
        unlock(store, ticket_id, [c["id"] for c in found])
    return {"query": query, "count": len(found), "unlocked": [c["id"] for c in found] if ticket_id else [], "capabilities": found}


# ------------------------------------------------------------------ narrowing of a planner prompt


def light_contracts(catalogue: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Contracts built from a registry.catalogue() alone (no store, no probe): enough to rank capabilities."""
    out: dict[str, dict[str, Any]] = {}
    for name, v in catalogue.items():
        desc = v.get("description", "") if isinstance(v, dict) else str(v)
        out[name] = {
            "id": name, "description": desc, "brief": brief_of(desc), "category": category_of(name), "status": "ready",
            "reliability": {"runs": 0, "successes": 0}, "tags": sorted(set(words(name.replace("_", " ")))),
        }
    return out


def narrow_catalogue(catalogue: dict[str, Any], request: str, unlocked_names: set[str] | None = None, top_k: int = 12) -> tuple[set[str], list[str]]:
    """Which `mcp.*` capabilities a planner prompt describes in full for this request, and the one-line index
    (server and exact tool names) of the others. Nothing is removed: the others stay usable by exact name.
    The factory's own capabilities are never narrowed. Below `top_k` MCP capabilities everything is shown."""
    mcp = {k: v for k, v in catalogue.items() if k.startswith("mcp.") and not paid_risk(k, v.get("description", "") if isinstance(v, dict) else str(v), (v.get("inputs") if isinstance(v, dict) else None))}
    if len(mcp) <= top_k:
        return set(mcp), []
    keep = {n for n in (unlocked_names or set()) if n in mcp}
    hits = search(request, light_contracts(mcp), limit=top_k)
    keep |= {h["id"] for h in hits}
    # a capability named in the request is always shown
    low = fold(request)
    keep |= {n for n in mcp if fold(n.split(".", 2)[-1]) and fold(n.split(".", 2)[-1]) in low}
    rest = {k: v for k, v in light_contracts(mcp).items() if k not in keep}
    return keep, index_lines(rest)
