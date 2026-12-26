"""Politique de risque/consentement pour les outils MCP (Directive 8 — première brique).

Le nom d'un outil découvert n'est pas une garantie de sécurité. Cette politique classe les compétences
MCP par mots-clés d'action à risque et indique celles qui exigent un consentement explicite
(décision humaine déjà stockée dans ``task.params["decisions"]`` sous le libellé ``Allow <component>``,
mécanisme de permission rouge existant de l'Orchestrateur).

Ce module est volontairement sans dépendance : il fournit une base testable à raccorder au manifeste/permission.
"""

from __future__ import annotations

from typing import Any

HIGH_RISK = ("execute", "eval", "run_code", "shell", "install", "uninstall", "remove", "delete", "drop", "restart", "shutdown", "clear", "reset", "overwrite", "write", "upload", "send", "post", "publish", "deploy", "render_cloud", "download_model", "train_start", "apply_manifest", "run_tests", "call_tool")
MEDIUM_RISK = ("generate_3d", "generate_video", "generate_image", "import_asset", "download", "enqueue", "batch", "save_workflow", "create_workflow")


def assess(capability: str) -> dict[str, Any]:
    """Classify an MCP capability name into low / medium / high risk and say whether consent is required."""
    name = (capability or "").lower()
    high = [w for w in HIGH_RISK if w in name]
    medium = [w for w in MEDIUM_RISK if w in name]
    if high:
        return {"capability": capability, "level": "high", "reasons": high, "requires_consent": True}
    if medium:
        return {"capability": capability, "level": "medium", "reasons": medium, "requires_consent": True}
    return {"capability": capability, "level": "low", "reasons": [], "requires_consent": False}


def is_approved(task: Any, component_id: str, store: Any = None, ticket_id: str | None = None) -> bool:
    """Consent from a task decision, or an explicit ticket/global trust list in store meta.

    ``mcp.consent.allow`` can be ``{ticket_id: [component_id]}`` or a plain list of component ids.  The
    list is deliberately explicit: trusting mcp.blender for one ticket never auto-approves another server.
    """
    if any(str(d.get("label") or "") == f"Allow {component_id}" for d in ((getattr(task, "params", None) or {}).get("decisions") or [])):
        return True
    if store is not None:
        try:
            allowed = store.meta_get("mcp.consent.allow", []) or []
        except Exception:
            allowed = []
        if isinstance(allowed, dict):
            allowed = list(allowed.get(ticket_id or "", []) or []) + list(allowed.get("*", []) or [])
        if isinstance(allowed, (list, tuple, set)) and component_id in allowed:
            return True
    return False


def may_run(task: Any, component_id: str, capability: str, store: Any = None, ticket_id: str | None = None) -> dict[str, Any]:
    """Return the policy verdict for this task invocation (does not mutate anything)."""
    verdict = assess(capability)
    verdict["approved"] = is_approved(task, component_id, store=store, ticket_id=ticket_id)
    verdict["allowed"] = (not verdict["requires_consent"]) or verdict["approved"]
    return verdict
