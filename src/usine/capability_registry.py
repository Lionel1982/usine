"""Skill Registry, Skill Versioning and Skill Maintenance of the Capability Engine.

A skill here is something the factory ACQUIRED or qualified (a component plus the proof that it works), recorded with:
description, declared capabilities, inputs/outputs, dependencies, hardware needs, license verdict, execution mode, adapter,
tests, version history, production results and the reliability measured so far.

Lifecycle (a state is only reached by evidence, never by an agent saying so):

    installed  files are in place, nothing proved yet
    tested     a real functional test passed in the isolated environment
    validated  tested AND used successfully in a production task
    degraded   recent production failures (the engine looks for an alternative)
    obsolete   replaced or withdrawn on purpose (versions are kept)
    failed     install or test failed: never offered to a plan

Everything is stored in the factory's own database (`meta`), so it survives restarts and is read by the planner,
the web pages and `usine capabilities`.
"""

from __future__ import annotations

import math
import threading
from datetime import UTC, datetime
from typing import Any

KEY = "capengine.registry"
STATES = ("installed", "tested", "validated", "degraded", "obsolete", "failed")
USABLE = ("tested", "validated")  # states a plan may rely on
_LOCK = threading.RLock()
RECENT = 6  # production uses looked at for degradation
DEGRADED_FAIL_RATIO = 0.5


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def wilson_lower(successes: float, n: float, z: float = 1.2816) -> float:
    """Lower bound of the success rate: few observations never give a high reliability."""
    if n <= 0:
        return 0.0
    p = successes / n
    d = 1 + z * z / n
    return max(0.0, (p + z * z / (2 * n) - z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)) / d)


def reliability(rec: dict[str, Any]) -> float:
    """From production results (weight 1) and functional tests (weight 0.5): 0..1, 0 when nothing was observed."""
    prod = rec.get("production", {})
    tests = rec.get("tests", [])
    ok = prod.get("ok", 0) + 0.5 * sum(1 for t in tests if t.get("passed"))
    n = prod.get("uses", 0) + 0.5 * len(tests)
    return round(wilson_lower(ok, n), 3)


def derive_state(rec: dict[str, Any]) -> str:
    if rec.get("obsolete"):
        return "obsolete"
    tests = rec.get("tests", [])
    prod = rec.get("production", {})
    passed = [t for t in tests if t.get("passed")]
    if not passed:
        return "failed" if tests else "installed"
    recent = prod.get("recent", [])[-RECENT:]
    if len(recent) >= 3 and sum(1 for r in recent if not r) / len(recent) >= DEGRADED_FAIL_RATIO:
        return "degraded"
    if tests and not tests[-1].get("passed"):
        return "degraded"  # the last re-test failed
    return "validated" if prod.get("ok", 0) >= 1 else "tested"


class SkillRegistry:
    def __init__(self, store: Any):
        self.store = store

    # --- storage
    def all(self) -> dict[str, dict[str, Any]]:
        return self.store.meta_get(KEY, {}) or {}

    def get(self, skill_id: str) -> dict[str, Any] | None:
        return self.all().get(skill_id)

    def _save(self, data: dict[str, Any]) -> None:
        self.store.meta_set(KEY, data)

    def _mutate(self, skill_id: str, fn: Any) -> dict[str, Any]:
        with _LOCK:
            data = self.all()
            rec = data.get(skill_id)
            if rec is None:
                raise KeyError(skill_id)
            fn(rec)
            rec["state"] = derive_state(rec)
            rec["reliability"] = reliability(rec)
            rec["updated"] = _now()
            data[skill_id] = rec
            self._save(data)
            return rec

    # --- declaration
    def declare(self, skill_id: str, *, title: str, description: str, capabilities: list[str], component: str, inputs: dict[str, Any] | None = None,
                outputs: dict[str, Any] | None = None, dependencies: dict[str, Any] | None = None, hardware: dict[str, Any] | None = None,
                license: dict[str, Any] | None = None, execution: dict[str, Any] | None = None, origin: dict[str, Any] | None = None,
                version: str = "1", manifest: dict[str, Any] | None = None, sandbox: str = "", adapter: str = "") -> dict[str, Any]:
        """Create the record, or add a version to an existing one (the previous versions stay)."""
        with _LOCK:
            data = self.all()
            rec = data.get(skill_id) or {
                "id": skill_id, "created": _now(), "versions": [], "tests": [], "history": [],
                "production": {"uses": 0, "ok": 0, "fail": 0, "duration_s": 0.0, "vram_mb_peak": 0, "tokens": 0, "recent": [], "by_request_kind": {}, "by_version": {}},
            }
            rec.update({"title": title, "description": description, "capabilities": sorted(set(capabilities)), "component": component,
                        "inputs": inputs or rec.get("inputs", {}), "outputs": outputs or rec.get("outputs", {}),
                        "dependencies": dependencies or {}, "hardware": hardware or {}, "license": license or {},
                        "execution": execution or {}, "origin": origin or {}, "adapter": adapter, "obsolete": False})
            rec["versions"].append({"version": version, "at": _now(), "manifest": manifest or {}, "sandbox": sandbox, "origin": origin or {},
                                    "tests_passed": False})
            rec["current"] = version
            rec["history"].append({"at": _now(), "event": "declared", "version": version})
            rec["state"] = derive_state(rec)
            rec["reliability"] = reliability(rec)
            rec["updated"] = _now()
            data[skill_id] = rec
            self._save(data)
            return rec

    # --- evidence
    def record_test(self, skill_id: str, *, passed: bool, detail: str, name: str = "functional", evidence: dict[str, Any] | None = None,
                    duration_s: float = 0.0, version: str = "") -> dict[str, Any]:
        def f(rec: dict[str, Any]) -> None:
            v = version or rec.get("current", "")
            rec["tests"].append({"name": name, "at": _now(), "passed": bool(passed), "detail": detail[:600], "evidence": evidence or {},
                                 "duration_s": round(duration_s, 2), "version": v})
            rec["tests"] = rec["tests"][-30:]
            for ver in rec["versions"]:
                if ver["version"] == v and passed:
                    ver["tests_passed"] = True
            rec["history"].append({"at": _now(), "event": "test", "passed": bool(passed), "version": v})
        return self._mutate(skill_id, f)

    def record_use(self, skill_id: str, *, ok: bool, duration_s: float = 0.0, vram_mb: int = 0, tokens: int = 0, request_kind: str = "",
                   ticket_id: str = "", error: str = "", version: str = "") -> dict[str, Any]:
        def f(rec: dict[str, Any]) -> None:
            p = rec["production"]
            v = version or rec.get("current", "")
            p["uses"] += 1
            p["ok" if ok else "fail"] += 1
            p["duration_s"] = round(p.get("duration_s", 0.0) + duration_s, 2)
            p["vram_mb_peak"] = max(p.get("vram_mb_peak", 0), int(vram_mb))
            p["tokens"] = p.get("tokens", 0) + int(tokens)
            p["recent"] = [*p.get("recent", []), bool(ok)][-20:]
            if request_kind:
                k = p["by_request_kind"].setdefault(request_kind, {"uses": 0, "ok": 0})
                k["uses"] += 1
                k["ok"] += int(ok)
            b = p["by_version"].setdefault(v, {"uses": 0, "ok": 0})
            b["uses"] += 1
            b["ok"] += int(ok)
            p["last"] = {"at": _now(), "ok": bool(ok), "ticket": ticket_id, "error": error[:300]}
            if ticket_id:
                p["tickets"] = [*p.get("tickets", []), ticket_id][-30:]
        return self._mutate(skill_id, f)

    def mark_obsolete(self, skill_id: str, why: str, replaced_by: str = "") -> dict[str, Any]:
        def f(rec: dict[str, Any]) -> None:
            rec["obsolete"] = True
            rec["history"].append({"at": _now(), "event": "obsolete", "why": why[:300], "replaced_by": replaced_by})
            if replaced_by:
                rec["replaced_by"] = replaced_by
        return self._mutate(skill_id, f)

    def revive(self, skill_id: str) -> dict[str, Any]:
        def f(rec: dict[str, Any]) -> None:
            rec["obsolete"] = False
            rec["history"].append({"at": _now(), "event": "revived"})
        return self._mutate(skill_id, f)

    # --- queries
    def providers(self, capability: str, *, usable_only: bool = False) -> list[dict[str, Any]]:
        rows = [r for r in self.all().values() if capability in r.get("capabilities", [])]
        if usable_only:
            rows = [r for r in rows if r.get("state") in USABLE]
        return sorted(rows, key=lambda r: (-(r.get("state") == "validated"), -r.get("reliability", 0.0), -r.get("production", {}).get("uses", 0)))

    def best(self, capability: str, exclude: set[str] | None = None) -> dict[str, Any] | None:
        for r in self.providers(capability, usable_only=True):
            if not exclude or r["id"] not in exclude:
                return r
        return None

    def working_versions(self, skill_id: str) -> list[dict[str, Any]]:
        rec = self.get(skill_id) or {}
        return [v for v in rec.get("versions", []) if v.get("tests_passed")]

    def summary(self) -> dict[str, Any]:
        rows = self.all()
        by_state: dict[str, int] = {}
        for r in rows.values():
            by_state[r.get("state", "?")] = by_state.get(r.get("state", "?"), 0) + 1
        uses = sum(r.get("production", {}).get("uses", 0) for r in rows.values())
        return {"skills": len(rows), "by_state": by_state, "production_uses": uses,
                "production_ok": sum(r.get("production", {}).get("ok", 0) for r in rows.values())}
