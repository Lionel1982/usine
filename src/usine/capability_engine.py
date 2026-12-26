"""Capability Engine: the glue between the factory's loops and the resolver / research / acquisition modules.

Where it is called from (each hook is small and fails soft: the engine never stops a production):

  planner      analyse()           the request is decomposed, each capability gets its real state, missing ones that are free,
                                   local and testable are acquired BEFORE the plan is written, the analysis goes into the prompt
               plan_problems()     a plan that leaves out a usable mandatory capability or does not wire a stage is sent back once
               attach_skills()     every task receives the approved skills of its capability: selection no longer depends on a model's mood
  orchestrator on_gap()/hold_for_alternative()   a step with no provider (or whose providers all failed) starts a research + acquisition job
               tick()              runs queued jobs, re-tests degraded skills, keeps evidence cards up to date
               record_production() every finished step feeds the Skill Registry (uses, successes, duration, kind of request)
               mark_loaded()       a run by an acquired skill is a run that used a skill, and is counted as such
"""

from __future__ import annotations

import json
import logging
import threading
import time
import weakref
from pathlib import Path
from typing import Any

from . import acquisition, capability_notices, capability_registry, capability_resolver, degraded, licensing, skill_docs
from . import capability_taxonomy as tax
from .config import CapabilityEngineConfig

log = logging.getLogger("usine.capability_engine")
JOBS_KEY = acquisition.JOBS_KEY
_HOSTS: dict[str, Any] = {}  # home -> weak reference of the orchestrator (registry, bus, store)
_WORKERS: dict[str, threading.Thread] = {}
_LOCK = threading.RLock()


# ---------------------------------------------------------------- wiring


def bind(host: Any) -> None:
    home = getattr(host, "home", None)
    if home:
        _HOSTS[str(Path(home).resolve())] = weakref.ref(host)


def host_for(home: Any) -> Any | None:
    ref = _HOSTS.get(str(Path(home).resolve())) if home else None
    return ref() if ref else None


def config_of(settings: Any) -> CapabilityEngineConfig:
    return getattr(settings, "capability_engine", None) or CapabilityEngineConfig()


def acquirer_for(home: Any, store: Any, registry: Any = None, bus: Any = None, settings: Any = None, **kw: Any) -> acquisition.Acquirer:
    cfg = config_of(settings)
    return acquisition.Acquirer(home, store, registry, bus=bus, policy=licensing.Policy(region=cfg.region), **kw)


# ---------------------------------------------------------------- planner side


def line_is_insufficient(ctx: Any, request: str, line_capabilities: set[str]) -> bool:
    """True when the request needs a dedicated capability (usable, or acquirable now) that the ready-made line does not use."""
    s = ctx.settings
    cfg = config_of(s)
    home = getattr(s, "home", None)
    if not cfg.enabled or not home:
        return False
    store = ctx.artifacts.store
    res = capability_resolver.Resolver(getattr(host_for(home), "registry", None), store, capability_registry.SkillRegistry(store), home).resolve(request)
    for n in res.needs:
        if not n.mandatory or n.capability in line_capabilities or n.chosen in line_capabilities:
            continue
        spec = tax.get(n.capability) or {}
        if n.chosen == n.capability or (cfg.auto_acquire and n.gap and n.acquirable == "auto" and spec.get("selftest")):
            return True
    return False


def analyse(ctx: Any, request: str, catalogue: dict[str, Any]) -> capability_resolver.Resolution | None:
    """Resolution of the request, after acquiring what is missing and acquirable. None when the engine is off or has nothing to say."""
    s = ctx.settings
    cfg = config_of(s)
    home = getattr(s, "home", None)
    if not cfg.enabled or not home:
        return None
    store = ctx.artifacts.store
    host = host_for(home)
    registry = getattr(host, "registry", None)
    skills = capability_registry.SkillRegistry(store)
    resolver = capability_resolver.Resolver(registry, store, skills, home)
    res = resolver.resolve(request)
    if not res.needs:
        return res
    ticket_id = getattr(ctx.task, "ticket_id", "")
    bus = getattr(host, "engine", None) and host.engine.bus
    _emit(bus, "capability.analysis", f"{len(res.needs)} capabilities: " + ", ".join(f"{n.capability}={n.state}" for n in res.needs), ticket_id,
          {"needs": [{"capability": n.capability, "state": n.state, "chosen": n.chosen, "mandatory": n.mandatory} for n in res.needs], "chain": res.chain})
    if cfg.auto_acquire and cfg.acquire_in_plan:
        todo = [n for n in res.needs if n.gap and n.acquirable == "auto" and (tax.get(n.capability) or {}).get("selftest")]
        deadline = time.monotonic() + cfg.max_inline_s
        acquired = False
        for n in todo[:3]:
            if time.monotonic() > deadline:
                break
            acq = acquirer_for(home, store, registry, bus, s)
            out = acq.acquire(n.capability, ticket_id=ticket_id, request=request)
            _emit(bus, "capability.acquired" if out.ok else "capability.acquire_failed", f"{n.capability}: " + (out.package if out.ok else out.error[:200]), ticket_id,
                  {"result": _short(out)})
            acquired = acquired or out.ok
        if acquired:
            _refresh_catalogue(catalogue, registry)
            res = resolver.resolve(request)
    for n in res.missing(mandatory_only=True):
        if n.acquirable == "manual":
            _open_research_decision(home, store, host, ticket_id, n, request)
    return res


def _short(out: acquisition.Result) -> dict[str, Any]:
    return {"ok": out.ok, "capability": out.capability, "package": out.package, "skill": out.skill_id, "component": out.component_id,
            "report": out.report_path, "error": out.error[:300], "steps": [(s.name, s.ok, s.detail[:120]) for s in out.steps]}


def _emit(bus: Any, kind: str, text: str, ticket_id: str = "", data: dict[str, Any] | None = None) -> None:
    if bus is None:
        return
    try:
        bus.emit(kind, text, ticket_id=ticket_id or None, data=data or {})
    except Exception:
        log.debug("event not emitted", exc_info=True)


def _refresh_catalogue(catalogue: dict[str, Any], registry: Any) -> None:
    if registry is None:
        return
    try:
        for name, entry in registry.catalogue().items():
            catalogue.setdefault(name, entry)
    except Exception as e:
        degraded.failed("capability_engine.catalogue_refresh", e)


def _open_research_decision(home: Any, store: Any, host: Any, ticket_id: str, need: Any, request: str) -> None:
    """A mandatory capability that only a person can install (GPU model, add-on): research it now and put the sourced
    comparison in front of the owner once. The ticket does not pretend the capability is there."""
    key = f"capengine.manual.{need.capability}"
    if store.meta_get(key):
        return
    spec = tax.get(need.capability) or {}
    search = spec.get("search") or {}
    try:
        from . import techresearch

        rep = techresearch.run(search["need"], home=home, capability=need.capability, kinds=tuple(search.get("kinds", ("github", "huggingface"))),
                               names=search.get("names"), language=search.get("language", ""), pipeline_tag=search.get("pipeline_tag", ""), limit=5)
        store.meta_set(key, {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "report": rep.path, "chosen": rep.chosen, "why": spec.get("why_manual", "")})
        engine = getattr(host, "engine", None)
        if engine is not None and ticket_id:
            engine.bus.emit("capability.research", f"{need.capability}: research report {rep.path}", ticket_id=ticket_id,
                            data={"report": rep.path, "chosen": rep.chosen, "rationale": rep.rationale[:600], "why_manual": spec.get("why_manual", "")})
    except Exception:
        log.warning("manual-capability research failed", exc_info=True)


def plan_problems(res: capability_resolver.Resolution | None, tasks: list[dict[str, Any]]) -> list[str]:
    return capability_resolver.verify_plan(res, tasks) if res is not None else []


_DOMAIN_ALIASES = {"music": "audio", "sound": "audio", "son": "audio"}
_CAPABILITY_DOMAINS = (("3d.", "3d"), ("media.audio", "audio"), ("media.video", "video"), ("content.video", "video"))


def plan_domains(tasks: list[dict[str, Any]], domain: str | None = None) -> set[str]:
    """The kinds of work a plan really does: its declared domain plus what its own steps need (a 3d.* step is 3D work)."""
    out = {_DOMAIN_ALIASES.get(str(domain or "").lower(), str(domain or "").lower())} - {""}
    for t in tasks:
        cap = str(t.get("capability") or "")
        out |= {dom for prefix, dom in _CAPABILITY_DOMAINS if cap.startswith(prefix)}
    return out


def attach_skills(home: Any, tasks: list[dict[str, Any]], extra: list[str] | None = None, domain: str | None = None,
                  trace: list[dict[str, Any]] | None = None) -> list[str]:
    """Give every task the approved skills whose declared tools include the task's capability (plus the ones the planner chose).
    A skill bound to a domain (it produces 3D, audio or video files) goes only to a plan that does work of that domain: sharing
    review.panel or deliver.package with a 3D skill is not a reason to put 3D instructions in an audio or 2D plan.
    A skill left out is written in `trace` with the reason. Returns the names attached. The SKILL.md bodies are still loaded only
    when a step runs (progressive loading)."""
    if not home:
        return []
    try:
        docs = skill_docs.list_all(home)
    except Exception:
        return []
    wanted = plan_domains(tasks, domain)
    by_tool: dict[str, list[str]] = {}
    left_out: dict[str, str] = {}
    for d in docs:
        if d.status != "approved":
            continue
        bound = skill_docs.bound_domains(d)
        if bound and not (bound & wanted):
            left_out[d.name] = f"skill bound to {sorted(bound)}, plan is {sorted(wanted) or 'unspecified'}"
            continue
        for tool in d.tools:
            by_tool.setdefault(tool, []).append(d.name)
    used: list[str] = []
    for t in tasks:
        names = [n for n in dict.fromkeys([*(extra or []), *by_tool.get(str(t.get("capability") or ""), [])]) if n not in left_out]
        if t.get("params") and t["params"].get("skills"):  # a skill the model picked for the wrong kind of work is dropped too
            kept = [n for n in t["params"]["skills"] if n not in left_out]
            if kept != t["params"]["skills"]:
                t["params"] = {**t["params"], "skills": kept}
                if not kept:
                    t["params"].pop("skills")
        if not names:
            continue
        params = dict(t.get("params") or {})
        params["skills"] = list(dict.fromkeys([*(params.get("skills") or []), *names]))
        t["params"] = params
        used += names
    if trace is not None:
        trace.extend({"skill": n, "excluded": why} for n, why in sorted(left_out.items()))
    return list(dict.fromkeys(used))


# ---------------------------------------------------------------- orchestrator side


def on_gap(host: Any, task: Any, reasons: list[str]) -> bool:
    """A step has no usable provider. True = the engine took it (research + acquisition queued), so the old owner question is skipped."""
    cfg = config_of(getattr(host, "settings", None))
    if not cfg.enabled or not cfg.auto_acquire or not host.home:
        return False
    spec = tax.get(task.capability) or {}
    mcp_first = _mcp_candidates(host, task.capability, getattr(task, "title", ""))
    if mcp_first:  # a local MCP server may already offer it: adopted by the background job, before any download
        return enqueue(host, task.capability, ticket_id=task.ticket_id, request=getattr(task, "title", ""), reasons=reasons, mcp=True)
    if not (spec.get("search") and spec.get("selftest") and spec.get("acquirable") != "manual"):
        return False
    # an acquired skill that exists but cannot run is broken: look for another library, not the same one again
    skills = capability_registry.SkillRegistry(host.engine.store)
    broken = sorted({str(r.get("origin", {}).get("package", "")) for r in skills.all().values()
                     if task.capability in r.get("capabilities", []) and r.get("component") in host.registry.components} - {""})
    return enqueue(host, task.capability, ticket_id=task.ticket_id, request=getattr(task, "title", ""), exclude=broken, alt_for=broken,
                   reasons=reasons)


def hold_for_alternative(host: Any, task: Any, ruled_out: list[str]) -> bool:
    """Every capable component already failed this step. Look for another way (excluding what failed) instead of failing the step.
    True = a job is pending or running; the step waits."""
    cfg = config_of(getattr(host, "settings", None))
    if not cfg.enabled or not cfg.auto_acquire or not host.home:
        return False
    spec = tax.get(task.capability) or {}
    if not (spec.get("search") and spec.get("selftest")):
        return False
    skills = capability_registry.SkillRegistry(host.engine.store)
    failed_components = {r.split(":", 1)[0] for r in ruled_out if "already failed" in r}
    exclude = set()
    for rec in skills.all().values():
        if rec.get("component") in failed_components:
            pkg = str(rec.get("origin", {}).get("package", ""))
            if pkg:
                exclude.add(pkg)
            if rec.get("state") not in ("failed", "obsolete"):
                skills.record_use(rec["id"], ok=False, ticket_id=task.ticket_id, error="every run of this step failed", request_kind=spec.get("domain", ""))
    jobs = host.engine.store.meta_get(JOBS_KEY, {}) or {}
    job = jobs.get(task.capability)
    if job and job.get("state") in ("queued", "running"):
        return True
    if job and job.get("state") == "failed" and job.get("alt_for") == sorted(exclude):
        return False  # already looked for this exact alternative and found none
    return enqueue(host, task.capability, ticket_id=task.ticket_id, request=getattr(task, "title", ""), exclude=sorted(exclude), alt_for=sorted(exclude),
                   reasons=["alternative needed: " + "; ".join(ruled_out[:3])])


def _mcp_candidates(host: Any, capability: str, request: str) -> bool:
    """Is there an installed local MCP server (named in a known config file) that could offer this capability?"""
    try:
        from . import mcp_discovery

        return mcp_discovery.has_candidates(host.home, host.registry, host.engine.store, capability, request)
    except Exception:  # noqa: BLE001 - discovery is an extra road, never a reason to fail a step
        log.warning("mcp discovery failed", exc_info=True)
        return False


def enqueue(host: Any, capability: str, *, ticket_id: str = "", request: str = "", exclude: list[str] | None = None, alt_for: list[str] | None = None,
            reasons: list[str] | None = None, mcp: bool = False) -> bool:
    store = host.engine.store
    with _LOCK:
        jobs = store.meta_get(JOBS_KEY, {}) or {}
        cur = jobs.get(capability)
        if cur and cur.get("state") in ("queued", "running"):
            return True
        if cur and cur.get("state") == "done" and (alt_for or []) == cur.get("alt_for", []) and time.time() - cur.get("finished_at", 0) < 3600:
            return False  # acquired and still missing: acquiring it again would loop for ever
        if cur and cur.get("state") == "failed" and not alt_for and time.time() - cur.get("finished_at", 0) < 3600:
            return False  # a failed search is not repeated every tick; it is retried after an hour
        jobs[capability] = {"state": "queued", "created_at": time.time(), "ticket": ticket_id, "request": request[:200], "exclude": exclude or [],
                            "alt_for": alt_for or [], "reasons": (reasons or [])[:3], "mcp": mcp}
        store.meta_set(JOBS_KEY, jobs)
    host.engine.bus.emit("capability.gap", f"missing {capability}: acquisition queued", ticket_id=ticket_id or None,
                         data={"capability": capability, "reasons": (reasons or [])[:3], "exclude": exclude or []})
    return True


def _run_job(host: Any, capability: str) -> None:
    store = host.engine.store
    try:
        jobs = store.meta_get(JOBS_KEY, {}) or {}
        job = jobs.get(capability) or {}
        jobs[capability] = {**job, "state": "running", "started_at": time.time()}
        store.meta_set(JOBS_KEY, jobs)
        if job.get("mcp"):
            from . import mcp_discovery

            notice = mcp_discovery.adopt(host, capability, request=job.get("request", ""), ticket_id=job.get("ticket", ""))
            if notice is not None:
                jobs = store.meta_get(JOBS_KEY, {}) or {}
                jobs[capability] = {**jobs.get(capability, {}), "state": "done", "finished_at": time.time(), "result": {"mcp": notice["component"]}}
                store.meta_set(JOBS_KEY, jobs)
                host._wake.set()
                return
            spec = tax.get(capability) or {}
            if not (spec.get("search") and spec.get("selftest") and spec.get("acquirable") != "manual"):  # no other road: the job ends here
                jobs = store.meta_get(JOBS_KEY, {}) or {}
                jobs[capability] = {**jobs.get(capability, {}), "state": "failed", "finished_at": time.time(), "result": {"error": "aucun serveur MCP local ne convient"}}
                store.meta_set(JOBS_KEY, jobs)
                host.engine.bus.emit("capability.acquire_failed", f"{capability}: aucun serveur MCP local ne convient", ticket_id=job.get("ticket") or None)
                return
        acq = acquirer_for(host.home, store, host.registry, host.engine.bus, host.settings)
        out = acq.acquire(capability, ticket_id=job.get("ticket", ""), request=job.get("request", ""), exclude=set(job.get("exclude") or []))
        jobs = store.meta_get(JOBS_KEY, {}) or {}
        jobs[capability] = {**jobs.get(capability, {}), "state": "done" if out.ok else "failed", "finished_at": time.time(), "result": _short(out)}
        store.meta_set(JOBS_KEY, jobs)
        host.engine.bus.emit("capability.acquired" if out.ok else "capability.acquire_failed", f"{capability}: " + (out.package if out.ok else out.error[:200]),
                             ticket_id=job.get("ticket") or None, data={"result": _short(out)})
        host._wake.set()
    except Exception as e:
        log.exception("acquisition job %s crashed", capability)
        jobs = store.meta_get(JOBS_KEY, {}) or {}
        jobs[capability] = {**jobs.get(capability, {}), "state": "failed", "finished_at": time.time(), "result": {"error": f"{type(e).__name__}: {e}"}}
        store.meta_set(JOBS_KEY, jobs)


def tick(host: Any) -> None:
    """Called by the orchestrator's tick: start one queued job in the background, maintain skills, refresh evidence cards."""
    cfg = config_of(getattr(host, "settings", None))
    if not cfg.enabled or not host.home:
        return
    bind(host)
    store = host.engine.store
    try:
        for n in capability_notices.apply_requested(store, host.registry, host.home):
            host.engine.bus.emit("capability.undone", f"{n['capability']}: {n['package']} retiré", data={"notice": n})
    except Exception:
        log.warning("pending undo failed", exc_info=True)
    key = str(host.home)
    worker = _WORKERS.get(key)
    if worker is None or not worker.is_alive():
        jobs = store.meta_get(JOBS_KEY, {}) or {}
        # a job found 'running' without a live worker was interrupted by a restart: run it again
        pending = [c for c, j in jobs.items() if j.get("state") in ("queued", "running")]
        if pending:
            t = threading.Thread(target=_run_job, args=(host, pending[0]), name=f"capability-{pending[0]}", daemon=True)
            _WORKERS[key] = t
            t.start()
    last = getattr(host, "_cap_maintained_at", 0.0)
    if time.monotonic() - last >= cfg.maintenance_interval_s:
        host._cap_maintained_at = time.monotonic()
        try:
            maintain(host)
        except Exception:
            log.warning("capability maintenance failed", exc_info=True)
        if cfg.evidence_skills:
            try:
                sync_evidence_cards(host.home, host.registry, store, cfg)
            except Exception:
                log.warning("evidence cards failed", exc_info=True)


def maintain(host: Any) -> list[str]:
    """Skill Maintenance: re-test degraded skills; one that still fails is replaced by an alternative (its versions are kept)."""
    store = host.engine.store
    skills = capability_registry.SkillRegistry(store)
    done: list[str] = []
    for rec in list(skills.all().values()):
        if rec.get("state") != "degraded":
            continue
        cap = rec["capabilities"][0]
        spec = tax.get(cap) or {}
        acq = acquirer_for(host.home, store, host.registry, host.engine.bus, host.settings)
        adapter, py = Path(rec.get("adapter") or ""), (rec.get("execution") or {}).get("python", "")
        test = {"passed": False, "detail": "sandbox missing", "evidence": {}}
        if adapter.is_file() and py and Path(py).is_file() and spec.get("selftest"):
            test = acq.run_selftest(cap, py, adapter, adapter.parent, spec["selftest"])
        skills.record_test(rec["id"], passed=test["passed"], detail="re-test: " + test["detail"], evidence=test.get("evidence"), name="maintenance")
        done.append(f"{rec['id']}: re-test {'passed' if test['passed'] else 'FAILED'}")
        if not test["passed"]:
            skills.mark_obsolete(rec["id"], "re-test failed after production failures", "")
            if not config_of(host.settings).auto_acquire:
                continue
            enqueue(host, cap, request="replace " + rec["id"], exclude=[str(rec.get("origin", {}).get("package", ""))], alt_for=[str(rec.get("origin", {}).get("package", ""))],
                    reasons=["degraded skill withdrawn"])
    return done


def record_production(host: Any, task: Any, component_id: str, ok: bool, duration_s: float = 0.0, error: str = "") -> None:
    try:
        acquisition.record_production(host.engine.store, component_id, task.capability, ok, duration_s=duration_s, ticket_id=task.ticket_id, error=error)
    except Exception as e:
        degraded.failed("capability_engine.record_production", e)


def skill_name_of(store: Any, component_id: str) -> str:
    for rec in capability_registry.SkillRegistry(store).all().values():
        if rec.get("component") == component_id:
            return str(rec["id"]).removeprefix("skill.")[:60]
    return ""


def mark_loaded(host: Any, component_id: str, ctx: Any) -> None:
    """A run executed by an acquired skill is a run that used that skill (counted in the metrics next to the loaded SKILL.md)."""
    try:
        name = skill_name_of(host.engine.store, component_id)
        loaded = getattr(ctx, "skills_loaded", None)
        if name and isinstance(loaded, list) and name not in loaded:
            loaded.append(name)
    except Exception as e:
        degraded.failed("capability_engine.mark_loaded", e)


# ---------------------------------------------------------------- composition: files between steps


def file_inputs_of(manifest: Any, capability: str) -> dict[str, list[str]]:
    for c in manifest.capabilities:
        if c.name == capability:
            return {k: list(v.get("x_file")) for k, v in (c.inputs or {}).get("properties", {}).items() if isinstance(v, dict) and v.get("x_file")}
    return {}


def materialize_inputs(host: Any, task: Any, manifest: Any, inputs: dict[str, Any], params: dict[str, Any], workdir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """An acquired skill is a program: it takes files by path. Turn what the plan passed (an artifact id or name, the
    outputs of an earlier step, or nothing at all) into a real file of the ticket, copied into the run folder."""
    wanted = file_inputs_of(manifest, task.capability)
    if not wanted:
        return inputs, params
    from .contracts import Artifact

    arts = host.engine.store.find(Artifact, ticket_id=task.ticket_id)
    by_id = {a.id: a for a in arts}
    latest: dict[str, Any] = {}
    for a in sorted(arts, key=lambda a: (a.created_at, a.version)):
        latest[a.name] = a
    upstream = set(task.depends_on)
    from .contracts import Task

    for t in host.engine.store.find(Task, ticket_id=task.ticket_id):  # the files the request came with belong to the ticket too
        for ref in t.inputs.get("attachments") or []:
            a = host.engine.store.get(Artifact, str(ref))
            if a is not None and a.id not in by_id:
                by_id[a.id] = a
                latest.setdefault(a.name, a)

    def pick(value: Any, suffixes: list[str]) -> Any | None:
        if isinstance(value, str):
            if value in by_id:
                return by_id[value]
            if value in latest:
                return latest[value]
            hits = [a for n, a in latest.items() if n.endswith("/" + value)]
            if hits:
                return hits[-1]
        candidates = [a for a in latest.values() if Path(a.name).suffix.lower() in suffixes]
        if isinstance(value, dict):
            names = {str(v) for v in value.values() if isinstance(v, str)}
            named = [a for a in candidates if a.name in names or Path(a.name).name in names]
            candidates = named or candidates
        preferred = [a for a in candidates if a.task_id in upstream]
        return (preferred or candidates or [None])[-1]

    inputs, params = dict(inputs), dict(params)
    for key, suffixes in wanted.items():
        current = inputs.get(key, params.get(key))
        if isinstance(current, str) and Path(current).is_file():
            continue
        art = pick(current, suffixes)
        if art is None:
            raise ValueError(f"no file {'/'.join(suffixes)} of this ticket for input {key!r}")
        source = host.artifacts.path(art)
        dst = workdir / "in" / f"{key}{Path(art.name).suffix.lower()}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(Path(source).read_bytes())
        inputs[key] = str(dst)
        params.pop(key, None)
    return inputs, params


# ---------------------------------------------------------------- evidence cards


def sync_evidence_cards(home: Any, registry: Any, store: Any, cfg: CapabilityEngineConfig | None = None) -> list[str]:
    """One approved SKILL.md card per capability that has MEASURED production evidence (runs, success rate), with the inputs
    and outputs its components declare, the failures seen and the last parameters that worked. Approved by the evidence,
    refreshed (new version, history kept) when the numbers or the lessons change."""
    cfg = cfg or CapabilityEngineConfig()
    stats: dict[str, dict[str, Any]] = {}
    for s in store.all_stats():
        e = stats.setdefault(s.capability, {"runs": 0, "ok": 0, "components": {}, "params": None, "error": ""})
        e["runs"] += s.runs
        e["ok"] += s.successes
        e["components"][s.component_id] = (s.runs, s.successes)
        if s.successes and s.last_parameters and not e["params"]:
            e["params"] = s.last_parameters
        if s.last_error:
            e["error"] = s.last_error
    catalogue = registry.catalogue() if registry is not None else {}
    written: list[str] = []
    for cap, e in sorted(stats.items()):
        if cap.startswith(("plan.", "mcp.")) or e["runs"] < cfg.min_runs_for_card or e["ok"] / max(e["runs"], 1) < cfg.min_success_for_card:
            continue
        entry = catalogue.get(cap, {})
        name = "cap-" + cap.replace(".", "-").replace("_", "-")
        rate = round(100 * e["ok"] / e["runs"])
        inputs = ", ".join(sorted((entry.get("inputs") or {}).get("properties", {}))) or "see the catalogue"
        outputs = ", ".join(sorted((entry.get("outputs") or {}).get("properties", {}))) or "see the catalogue"
        lessons = _lessons(home, cap)
        params = json.dumps(e["params"], ensure_ascii=False)[:400] if e["params"] else ""
        body = (f"Capability `{cap}` — {entry.get('description', '')[:240]}\n\n"
                f"Measured in production: {e['ok']}/{e['runs']} successful runs ({rate} %) across {len(e['components'])} component(s).\n"
                f"Inputs: {inputs}. Outputs: {outputs}.\n"
                + (f"Parameters of a run that worked: {params}\n" if params else "")
                + (f"Known failures — avoid them:\n{lessons}\n" if lessons else ""))
        existing = next((d for d in skill_docs.list_all(home) if d.name == name), None)
        if existing is not None and existing.instructions.strip() == body.strip():
            continue
        skill_docs.propose(home, fields={"name": name, "description": f"{cap}: {rate} % of {e['runs']} measured runs; inputs, outputs and known failures",
                                         "triggers": [cap], "tools": [cap], "instructions": body, "source_run": "capability-engine:production-stats"})
        skill_docs.approve(home, name, by="capability-engine:production-evidence")
        written.append(name)
    return written


def _lessons(home: Any, capability: str, limit: int = 3) -> str:
    from . import skills as legacy

    seen: list[str] = []
    for row in reversed(legacy.journal(home)):
        if row.get("skill") == capability and not row.get("ok"):
            text = f"- {str(row.get('detail', ''))[:160]}"
            if text not in seen:
                seen.append(text)
        if len(seen) >= limit:
            break
    return "\n".join(seen)
