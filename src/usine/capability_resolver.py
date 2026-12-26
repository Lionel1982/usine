"""Capability Resolver: from a request to the capabilities it needs, and the real state of each one.

    request ──decompose──▶ functional needs (taxonomy, plus anything an LLM adds)
            ──resolve────▶ per need: missing | available | installed | tested | validated | degraded | obsolete | insufficient
            ──chain──────▶ stages ordered by what each one consumes and produces, with the breaks of the chain
            ──verify_plan▶ a plan that leaves out a mandatory capability, or runs a step on nothing that feeds it, is refused

The states come from evidence: the component registry (is it enabled and answering now?), the observed stats of the
component for that capability (runs, successes), the qualification tests, and the Skill Registry of what the engine
acquired (functional test, production uses). "Declared in a manifest" is `installed`, never `validated`.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any

from . import capability_taxonomy as tax

IMPLIES = {  # a capability that cannot work without another one
    "3d.animation": ["3d.rigging"],
    "3d.rigging": ["3d.generate"],
    "3d.uv_textures": ["3d.generate"],
    "3d.retopology": ["3d.generate"],
    "3d.export_glb": ["3d.generate"],
    "3d.inspect": ["3d.export_glb"],
    "video.assemble": ["video.generate"],
    "audio.mix_master": ["audio.music"],
}
GOOD, BAD = "usable", "not usable"


def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9+#.\- ]+", " ", t)


@dataclass
class Need:
    capability: str
    title: str = ""
    why: list[str] = field(default_factory=list)  # words of the request that triggered it
    mandatory: bool = False
    implied_by: str = ""
    consumes: list[str] = field(default_factory=list)
    produces: list[str] = field(default_factory=list)
    # resolution
    state: str = "missing"  # missing | available | installed | tested | validated | degraded | obsolete | insufficient
    providers: list[dict[str, Any]] = field(default_factory=list)
    chosen: str = ""  # component that will do it
    reason: str = ""
    acquirable: str = ""  # "auto" | "manual" | "" (nothing known)
    search: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.state in ("installed", "tested", "validated")

    @property
    def gap(self) -> bool:
        return self.state in ("missing", "insufficient", "degraded", "obsolete")


@dataclass
class Resolution:
    request: str
    needs: list[Need]
    chain: list[str] = field(default_factory=list)
    breaks: list[str] = field(default_factory=list)
    combinations: list[dict[str, Any]] = field(default_factory=list)

    def missing(self, mandatory_only: bool = False) -> list[Need]:
        return [n for n in self.needs if n.gap and (n.mandatory or not mandatory_only)]

    def by_name(self, name: str) -> Need | None:
        return next((n for n in self.needs if n.capability == name), None)

    def ready(self) -> bool:
        return not self.missing(mandatory_only=True) and not self.breaks

    def as_dict(self) -> dict[str, Any]:
        return asdict(self) | {"ready": self.ready()}

    def prompt_block(self) -> str:
        """What the planner is told, as constraints (not suggestions)."""
        if not self.needs:
            return ""
        lines = ["CAPABILITY ANALYSIS (computed by the factory from the request and the real state of its skills):"]
        for n in self.needs:
            status = {"validated": "validated in production", "tested": "tested", "installed": "installed (declared, not yet proven)",
                      "available": "available", "missing": "MISSING", "degraded": "DEGRADED", "insufficient": "INSUFFICIENT", "obsolete": "OBSOLETE"}[n.state]
            use = f" -> use task capability `{n.chosen}`" if n.chosen and n.ok else ""
            lines.append(f"- {n.capability} ({n.title}){' [MANDATORY]' if n.mandatory else ''}: {status}{use}. {n.reason}".rstrip())
        if self.chain:
            lines.append("Order of the stages: " + " -> ".join(self.chain) + ". Each stage must take the artifact of the previous one as an input ({\"from\": key}).")
        todo = [n for n in self.needs if n.mandatory and n.ok]
        if todo:
            lines.append("Every MANDATORY capability that is usable above MUST appear as a task of the plan: do not deliver a lighter result "
                         "(e.g. a static mesh when a rig and an animation were asked) without saying so.")
        miss = self.missing(mandatory_only=True)
        if miss:
            lines.append("MISSING mandatory capabilities: " + ", ".join(n.capability for n in miss) + ". Do not invent tasks for them: list them in "
                         "`staffing.missing_capabilities`; the factory is researching and acquiring them and the ticket resumes when they are proven.")
        return "\n".join(lines)


# ---------------------------------------------------------------- decomposition


def decompose(request: str, *, extra: list[str] | None = None) -> list[Need]:
    """Needs of a request. `extra`: capability names an LLM (or the planner) adds; unknown names are kept as plain needs."""
    text = norm(request)
    hits: list[tuple[int, int, str, str]] = []  # start, end, capability, trigger
    for name, spec in tax.C.items():
        for trig in spec.get("triggers", []):
            t = norm(trig).strip()
            if not t:
                continue
            for m in re.finditer(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text):
                hits.append((m.start(), m.end(), name, t))
    # a short trigger covered by a longer one of another capability ("code" inside "qr code") is not a separate need
    kept: list[tuple[int, int, str, str]] = []
    for h in hits:
        if any(o is not h and o[2] != h[2] and o[0] <= h[0] and h[1] <= o[1] and (o[1] - o[0]) > (h[1] - h[0]) for o in hits):
            continue
        kept.append(h)
    found: dict[str, list[str]] = {}
    for _s, _e, name, t in sorted(kept):
        found.setdefault(name, [])
        if t not in found[name]:
            found[name].append(t)
    for n in extra or []:
        found.setdefault(n, ["(added)"])
    # a need that supersedes another one (a CAD part is drawn, not generated) removes it, only when it was really named
    for name in [n for n in found if found[n] != ["(added)"]]:
        for gone in tax.C.get(name, {}).get("supersedes", []):
            if gone in found and found[gone] != ["(added)"]:
                found.pop(gone)
    needs: dict[str, Need] = {}

    def add(name: str, why: list[str], implied_by: str = "") -> None:
        if name in needs:
            return
        spec = tax.C.get(name, {})
        needs[name] = Need(name, spec.get("title", name), why, bool(spec.get("mandatory")), implied_by, list(spec.get("consumes", [])),
                           list(spec.get("produces", [])), search=dict(spec.get("search", {})))

    for name, why in found.items():
        add(name, why)
    changed = True
    while changed:
        changed = False
        for name in list(needs):
            for dep in IMPLIES.get(name, []):
                if dep not in needs:
                    add(dep, [], implied_by=name)
                    needs[dep].mandatory = needs[name].mandatory or needs[dep].mandatory
                    changed = True
    # a capability that a request names without a verb is optional unless it is mandatory in the taxonomy or implied by a mandatory one
    ordered = [n for n in tax.C if n in needs] + [n for n in needs if n not in tax.C]
    return [needs[n] for n in ordered]


# ---------------------------------------------------------------- resolution


class Resolver:
    def __init__(self, registry: Any = None, store: Any = None, skill_registry: Any = None, home: Any = None):
        self.registry, self.store, self.skills, self.home = registry, store, skill_registry, home

    def _components_for(self, names: list[str]) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        comps = getattr(self.registry, "components", {}) or {}
        for cid, m in comps.items():
            for c in m.capabilities:
                if c.name in names:
                    out.append((cid, c.name))
        return out

    def _provider(self, cid: str, cap: str) -> dict[str, Any]:
        reg = self.registry
        usable, why = True, ""
        if reg is not None:
            try:
                usable = bool(reg.is_enabled(cid))
                if not usable:
                    why = "disabled"
                else:
                    av = reg.availability(cid, allow_probe=False)
                    # An MCP server not probed yet is not a verdict: the background refresh settles it.
                    usable = bool(av.ok) or "vérification en cours" in str(av.detail)
                    why = "" if av.ok else str(av.detail)
            except Exception as e:  # a broken component must not break planning
                usable, why = False, str(e)
        stats = None
        if self.store is not None:
            try:
                s = self.store.get_stats(cid, cap)
                stats = {"runs": s.runs, "successes": s.successes, "success_rate": round(s.success_rate, 3), "last_error": s.last_error}
            except Exception:
                stats = None
        acquired = None
        if self.skills is not None:
            for r in self.skills.all().values():
                if r.get("component") == cid and cap in r.get("capabilities", []):
                    acquired = {"skill": r["id"], "state": r.get("state"), "reliability": r.get("reliability"), "version": r.get("current")}
        qualification = {}
        if self.store is not None:
            try:
                qualification = self.store.meta_get("skills.qualification." + cid, {}) or {}
            except Exception:
                qualification = {}
        return {"component": cid, "capability": cap, "usable": usable, "why_not": why, "stats": stats, "acquired": acquired, "qualification": qualification}

    @staticmethod
    def _state_of(p: dict[str, Any]) -> str:
        if not p["usable"]:
            return "unusable"
        acq = p["acquired"]
        if acq:
            return {"validated": "validated", "tested": "tested", "installed": "installed", "degraded": "degraded", "obsolete": "obsolete", "failed": "unusable"}.get(acq["state"], "installed")
        s = p["stats"] or {}
        if s.get("runs", 0) >= 4 and s.get("success_rate", 1.0) < 0.5:
            return "degraded"
        if p["qualification"].get("passed") is True or s.get("successes", 0) >= 1:
            return "validated" if s.get("successes", 0) >= 1 else "tested"
        return "installed"

    def resolve(self, request: str, *, extra: list[str] | None = None) -> Resolution:
        needs = decompose(request, extra=extra)
        rank = {"validated": 4, "tested": 3, "installed": 2, "degraded": 1, "obsolete": 0, "unusable": -1}
        for n in needs:
            spec = tax.C.get(n.capability, {})
            names = [n.capability, *spec.get("satisfied_by", [])]
            provs = [self._provider(cid, cap) for cid, cap in self._components_for(names)]
            # acquired skills not (yet) in the component registry still count as providers to report
            if self.skills is not None:
                known = {p["component"] for p in provs}
                for r in self.skills.providers(n.capability):
                    if r["component"] not in known:
                        provs.append({"component": r["component"], "capability": n.capability, "usable": r.get("state") in ("tested", "validated"),
                                      "why_not": "not registered as a component", "stats": None,
                                      "acquired": {"skill": r["id"], "state": r.get("state"), "reliability": r.get("reliability"), "version": r.get("current")},
                                      "qualification": {}})
            for p in provs:
                p["state"] = self._state_of(p)
            n.providers = sorted(provs, key=lambda p: -rank.get(p["state"], -2))
            best = n.providers[0] if n.providers else None
            generic = bool(best and best["capability"] != n.capability)
            if best is None:
                n.state, n.reason = "missing", "no component or acquired skill provides it"
            elif best["state"] in ("validated", "tested", "installed"):
                n.state, n.chosen = best["state"], best["capability"]
                n.reason = f"provided by {best['component']}" + (" (generic provider: domain coverage is declared, not proven)" if generic and best["state"] == "installed" else "")
                if best.get("stats") and best["stats"]["runs"]:
                    n.reason += f"; observed {best['stats']['successes']}/{best['stats']['runs']} successes"
            elif best["state"] == "degraded":
                n.state, n.reason = "degraded", f"{best['component']} fails too often ({best.get('stats') or best.get('acquired')})"
            elif best["state"] == "obsolete":
                n.state, n.reason = "obsolete", f"{best['component']} was withdrawn"
            else:
                n.state, n.reason = "insufficient", f"providers exist but none is usable now ({'; '.join(p['component'] + ': ' + (p['why_not'] or 'failed') for p in n.providers[:3])})"
            if n.gap:
                n.acquirable = "manual" if spec.get("acquirable") == "manual" else ("auto" if spec.get("search") else "")
        res = Resolution(request, needs)
        res.chain, res.breaks = self._chain(needs)
        res.combinations = self._combinations(needs)
        return res

    @staticmethod
    def _chain(needs: list[Need]) -> tuple[list[str], list[str]]:
        """Stage order and the breaks: a stage whose input type no earlier stage produces (and the request does not give)."""
        order = [n.capability for n in needs]
        given = {"text/prompt", "text/plain", "text/spec", "text/markdown", "image/png"}  # what a request/attachment can carry
        produced: set[str] = set()
        breaks: list[str] = []
        for n in needs:
            if n.consumes and not (set(n.consumes) & (produced | given)):
                breaks.append(f"{n.capability} needs {'/'.join(n.consumes)} but no earlier stage produces it")
            produced |= set(n.produces)
        return order, breaks

    @staticmethod
    def _combinations(needs: list[Need]) -> list[dict[str, Any]]:
        """For stages with several providers: the ranked alternatives, so a failure can fall back without replanning."""
        out = []
        for n in needs:
            usable = [p for p in n.providers if p["state"] in ("validated", "tested", "installed")]
            if len(usable) > 1:
                out.append({"capability": n.capability, "ranked": [p["component"] for p in usable]})
        return out


# ---------------------------------------------------------------- checking a plan


def verify_plan(res: Resolution, tasks: list[dict[str, Any]]) -> list[str]:
    """Problems of a plan against the resolution. Empty list = the plan uses what the request needs and wires it."""
    problems: list[str] = []
    by_key = {str(t.get("key")): t for t in tasks}
    cap_of = {k: str(t.get("capability") or "") for k, t in by_key.items()}

    def deps(key: str, seen: set[str] | None = None) -> set[str]:
        seen = seen if seen is not None else set()
        for d in by_key.get(key, {}).get("depends_on") or []:
            d = str(d)
            if d not in seen:
                seen.add(d)
                deps(d, seen)
        return seen

    def specific(n: Need) -> bool:
        """A dedicated provider (acquired skill, MCP tool named for the need). A generic one (media.workflow, packager...)
        covers many things: leaving it out is not evidence the need is unmet, the existing plan gates judge that."""
        return n.chosen == n.capability or n.chosen.startswith("mcp.")

    planned_for: dict[str, list[str]] = {}
    for n in res.needs:
        if n.chosen:
            planned_for[n.capability] = [k for k, c in cap_of.items() if c == n.chosen]
    for n in res.needs:
        if n.mandatory and n.ok and n.chosen and specific(n) and not planned_for.get(n.capability):
            problems.append(f"mandatory capability {n.capability} ({n.title}) is usable (`{n.chosen}`) but no task uses it: the result would be incomplete")
    # the chain: a consumer must (transitively) depend on a task of a stage that produces what it consumes
    for n in res.needs:
        keys = planned_for.get(n.capability) or []
        if not keys or not n.consumes or not specific(n):
            continue
        producers = {m.capability for m in res.needs if set(m.produces) & set(n.consumes)}
        for k in keys:
            upstream = {cap_of.get(d, "") for d in deps(k)}
            fed = any(res.by_name(p) and res.by_name(p).chosen in upstream for p in producers)
            if producers and not fed and any(planned_for.get(p) for p in producers):
                problems.append(f"task {k} ({n.capability}) is not fed by the stage that produces its input ({', '.join(sorted(producers))}): add depends_on and a {{\"from\": ...}} reference")
    return problems
