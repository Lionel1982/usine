"""Helper for built-in components that need a language model.

Built-ins never hard-code a model: they read `[models]` in usine.toml (role -> model name); the role can be
overridden per task with params.model, follow a per-attempt sequence (`[llm] sequences`, the old factory's
sequence_dev) and be routed to the model that measurably succeeds best for the task category (routing.py).
Structured answers always go through a JSON schema + validation + corrective retries, because that is what
made small local models usable. Every call goes through models.call (token bounds, thinking models, empty
JSON retry, call log).
"""

from __future__ import annotations

import json
import re
from typing import Any

from .. import autochoice, models, routing, websearch
from ..adapters.base import AdapterError, RunContext
from ..adapters.ollama import _http, validate

DEFAULT_MODELS = {
    "planner": "qwen3-coder:30b",
    "coder": "qwen3-coder:30b",
    "writer": "qwen3-coder:30b",
    "decomposer": "qwen3-coder:30b",
    "vision": "qwen3-vl:8b-instruct",  # used instead of the role's model when pictures are attached
}


def _llm(ctx: RunContext):
    s = ctx.settings
    return getattr(s, "llm", None) if s else None


def model_for(ctx: RunContext, role: str) -> str:
    """params.model > sequence by attempt (params.round) > [models] role > default; then routing by category."""
    if ctx.params.get("model"):
        return ctx.params["model"]
    s = ctx.settings
    configured = (getattr(s, "models", None) or {}).get(role) or DEFAULT_MODELS.get(role) or DEFAULT_MODELS["writer"]
    llm = _llm(ctx)
    seq = (llm.sequences.get(role) if llm else None) or None
    attempt = int(ctx.params.get("round", 1) or 1)
    model = models.model_for_attempt(attempt, seq) or configured
    first = seq[0][0] if seq else configured
    if llm and llm.routing and s is not None and model == first:
        candidates = [m for m, _ in seq] if seq else [configured]
        files = ctx.params.get("files") or ctx.inputs.get("files") or []
        better = routing.choose(routing.category(files), candidates, model, s.db_path, llm.routing_min_attempts, llm.routing_margin)
        if better:
            ctx.log(f"[{role}] routing: {better} instead of {model} for this kind of task")
            model = better
    if llm and llm.routing and s is not None and role != "vision" and model == configured and not seq:
        better = autochoice.pick(s.home, role, model, autochoice.installed(s.ollama.url), llm.routing_min_attempts, llm.routing_margin)
        vision_model = (getattr(s, "models", None) or {}).get("vision") or DEFAULT_MODELS["vision"]
        if better and better[0] == vision_model:
            ctx.log(f"[{role}] choix automatique ignoré : {better[0]} est le modèle vision, jamais un modèle de texte pour {role}")
            better = None
        if better:
            ctx.log(f"[{role}] choix automatique : {better[1]}")
            model = better[0]
    if s is not None and role != "vision" and model == configured and not seq and not ctx.params.get("round", 1) > 1:
        try:  # 24/12: bounded trial of another model (essais_modeles.json), first attempts only
            tried = autochoice.trial(s.home, role, model, autochoice.installed(s.ollama.url))
        except Exception:  # noqa: BLE001
            tried = None
        if tried:
            ctx.log(f"[{role}] {tried[1]}")
            model = tried[0]
    return _installed_or_alternative(ctx, role, model)


def _has(installed: set[str], model: str) -> bool:
    return model in installed or f"{model}:latest" in installed


def _installed_or_alternative(ctx: RunContext, role: str, model: str) -> str:
    """23/12: a role configured on a model that Ollama no longer holds failed again and again (8 runs, planner and decomposer:
    "model gemma4-26b not found"). The factory knows what is installed: it takes the best installed model for this role
    (role sequence, then measured success, then the default of the role) and says so. Nothing is changed when the list of
    installed models is unknown (Ollama unreachable) or when no installed model can serve the role."""
    s = ctx.settings
    if s is None or ctx.params.get("model"):  # a model forced by the step is the step's business
        return model
    try:
        installed = autochoice.installed(s.ollama.url)
    except Exception:  # noqa: BLE001
        return model
    if not installed or _has(installed, model):
        return model
    llm = _llm(ctx)
    candidates = [m for m, _ in ((llm.sequences.get(role) if llm else None) or [])]
    try:
        measured = autochoice.scores(s.home, role, 3)
        candidates += sorted(measured, key=lambda m: -measured[m][0])
    except Exception:  # noqa: BLE001
        pass
    candidates.append(DEFAULT_MODELS.get(role) or DEFAULT_MODELS["writer"])
    for alt in candidates:
        if alt != model and _has(installed, alt):
            log = getattr(ctx, "log", None)
            if callable(log):
                log(f"[{role}] model {model} is not installed in Ollama: using {alt} instead")
            return alt
    return model


class ModelNeeded(BaseException):
    """Raised instead of any model call when a task runs as a probe (params._no_model_probe): the planner was asked "can you plan this
    without a model?" and the answer is no. A BaseException on purpose: no `except Exception` of the planner may swallow it and
    answer with a degraded plan."""


def ask_model(
    ctx: RunContext, role: str, prompt: str, *, schema: dict | None = None, system: str = "", json_mode: bool = False, images=None, model: str | None = None,
    agent_id: str = "",
) -> models.ModelAnswer:
    """One raw call for a role, with the role's token bound and think setting; recorded in ctx.llm_calls."""
    if (getattr(ctx.task, "params", None) or {}).get("_no_model_probe"):
        raise ModelNeeded(role)
    s = ctx.settings
    if s is not None and system:  # 25/12: consignes rechargées à chaud (hot.py), validées avant prise en compte
        from .. import hot

        system = hot.system_for(s.home, system)
    llm = _llm(ctx)
    url = s.ollama.url.rstrip("/") if s else "http://127.0.0.1:11434"
    model = model or model_for(ctx, role)
    max_tokens = (llm.max_tokens.get(role) or llm.max_tokens.get("default", 3000)) if llm else 3000
    log_path = (s.home / "logs" / "llm_calls.jsonl") if s is not None and (llm is None or llm.log_calls) else None
    if not images and role != "vision":  # 17/12: every step of a project is done in the light of the project's structure
        from .. import structure

        known = structure.block(ctx)
        if known:
            prompt = known + "\n\n---\n\n" + prompt
    if role != "vision":  # 18/12: what the owner wrote on a step or a file is an instruction for every model step of that request
        try:
            from .. import followup

            remarks = followup.remarks_text(ctx.artifacts.store, ctx.task.ticket_id)
        except Exception:  # a context without a store (tests, scripts) simply has no remarks
            remarks = ""
        if remarks:
            prompt = remarks + "\n\n---\n\n" + prompt
    if role != "vision":  # contexte propre au rôle assigné à cette tâche (params.agent_id), jamais celui d'un autre rôle
        resolved_agent = str(
            agent_id
            or (getattr(getattr(ctx, "task", None), "params", None) or {}).get("agent_id")
            or (getattr(ctx, "params", None) or {}).get("agent_id")
            or ""
        )
        home = getattr(s, "home", None)
        if resolved_agent and home:
            try:
                from .. import agent_roster

                block = agent_roster.role_context(home, resolved_agent)
                if block:
                    prompt = block + "\n\n---\n\n" + prompt
            except Exception:
                pass
    if role != "vision":  # Directive 4: the full SKILL.md bodies are loaded only for skills chosen by the planner on this task
        try:
            from .. import skill_docs

            skill_names = list((getattr(ctx.task, "params", {}) or {}).get("skills") or [])
            home = getattr(s, "home", None)
            if skill_names and home:
                docs = skill_docs.select(home, skill_names)
                block = skill_docs.prompt_block(docs)
                if block:
                    prompt = "SELECTED SKILLS (approved library, loaded on demand for this step):\n\n" + block + "\n\n---\n\n" + prompt
                    log_lines = getattr(ctx, "log_lines", None)
                    if isinstance(log_lines, list):
                        log_lines.append(f"skills loaded on demand: {', '.join(skill_names)} ({len(block)} chars)")
                    loaded = getattr(ctx, "skills_loaded", None)
                    if isinstance(loaded, list):
                        for doc in docs:
                            if doc.name not in loaded:
                                loaded.append(doc.name)
        except Exception:
            pass
    ans = models.call(
        url,
        model,
        prompt,
        web=websearch.for_role(s, role, getattr(ctx.task, "ticket_id", ""), f"{role} {ctx.task.title}", prompt) if not images else None,
        timeout=max(10.0, ctx.remaining_s),
        gate=ctx.gate,
        log_path=log_path,
        who=f"{'vision' if images else role} {ctx.task.title}"[:120],
        system=system,
        schema=schema,
        json_mode=json_mode,
        images=images,
        num_ctx=s.ollama.num_ctx if s else 32768,
        max_tokens=max_tokens,
        think=((autochoice.trial_think(s.home, role, model) if s is not None else None) or (llm.think.get(role) if llm else None)),
        keep_alive=s.ollama.keep_alive if s else "5m",
        token_floors=llm.token_floors if llm else None,
        think_all_models=llm.think_all_models if llm else False,
    )
    ctx.llm_calls.append({"model": model, **ans.log})
    return ans


def _parse_json_answer(text: str) -> Any:
    """Read the JSON the model meant: strip a fenced block and ignore leading/trailing prose when the object is whole."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as first:
        # Some local models prefix the object with "Here is the JSON:" or put a sentence after it. raw_decode finds a
        # complete object embedded in that text; a genuinely incomplete object still fails and triggers the retry/fallback.
        dec = json.JSONDecoder()
        for i, ch in enumerate(raw):
            if ch not in "{[":
                continue
            try:
                obj, _end = dec.raw_decode(raw[i:])
                return obj
            except json.JSONDecodeError:
                continue
        raise first


def _drop_optional_nulls(obj: Any, schema: dict[str, Any]) -> Any:
    """Treat null on an optional field as absent (some models emit question:null instead of omitting it).

    Required fields are left untouched, so a null answer where a value is mandatory is still rejected and retried.
    """
    if not isinstance(schema, dict):
        return obj
    if isinstance(obj, dict) and schema.get("type") == "object":
        required = set(schema.get("required") or [])
        props = schema.get("properties") or {}
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if v is None and k in props and k not in required:
                continue
            out[k] = _drop_optional_nulls(v, props[k]) if k in props else v
        return out
    if isinstance(obj, list) and isinstance(schema.get("items"), dict):
        return [_drop_optional_nulls(x, schema["items"]) for x in obj]
    return obj


def ask_json(
    ctx: RunContext,
    role: str,
    prompt: str,
    schema: dict[str, Any],
    system: str = "",
    retries: int = 1,
    check: Any = None,
    images=None,
    rejected_context: Any = None,
    agent_id: str = "",
) -> Any:
    """Ask for JSON matching schema; retry with the errors and give the last attempt to the default model.

    planner and other roles now get the same safety as coder: gpt-oss sometimes returns invalid/incomplete JSON, and the
    old last-attempt fallback applied to coder only, so a malformed plan failed outright. The last attempt uses the role's
    default model when the routed/configured one differs. Whole objects embedded in prose are extracted; null optional
    fields (question/recommended) are treated as absent instead of rejecting an otherwise valid plan.
    check(obj) -> None or an error message: a domain check that also triggers a retry.
    rejected_context(obj, problem) -> text appended to the retry: lets a component show the model the patch it
    must correct and avoid reproducing the same rejected change.
    """
    last_err = ""
    model = model_for(ctx, "vision" if images else role)
    primary = model
    fallback = DEFAULT_MODELS.get("vision" if images else role) or DEFAULT_MODELS["writer"]
    for attempt in range(retries + 1):
        p = prompt + "\n\nAnswer with JSON only, matching this schema:\n" + json.dumps(schema, ensure_ascii=False)
        if last_err:
            p += f"\n\nYour previous answer was rejected: {last_err}\nFix it and answer again."
        # 24/12: any role falls back to the default model on its last attempt; previously only coder had this safety.
        if attempt and attempt == retries and not ctx.params.get("model") and fallback != model:
            model = fallback
        ctx.log(f"[{role}] {model} attempt {attempt + 1}")
        ans = ask_model(ctx, role, p, schema=schema, system=system, model=model, images=images, agent_id=agent_id)
        text = ans.text.strip()
        if ans.raw.get("done_reason") == "length" and not ans.retried_without_format:
            last_err = "answer truncated: answer with much less (fewer and shorter items)"
            continue
        try:
            obj = _parse_json_answer(text)
        except json.JSONDecodeError as e:
            last_err = f"invalid JSON ({e})"
            continue
        obj = _drop_optional_nulls(obj, schema)
        errs = validate(obj, schema)
        if errs:
            last_err = "; ".join(errs[:6])
            continue
        problem = check(obj) if check else None
        if problem:
            last_err = problem
            if rejected_context:
                try:
                    detail = rejected_context(obj, problem) or ""
                except Exception:  # diagnostic context must never replace the real check error
                    detail = ""
                if detail:
                    last_err += "\n" + detail
            ctx.log(f"[{role}] rejected: {problem[:300]}")
            continue
        return obj
    raise AdapterError(f"{primary} could not produce valid JSON for {role}: {last_err}")

def model_check(manifest, settings) -> tuple[bool, str]:
    """Availability of an LLM-backed built-in: Ollama reachable and the role's model pulled."""
    role = manifest.execution.config.get("role", "writer")
    model = ((getattr(settings, "models", None) or {}).get(role)) or DEFAULT_MODELS.get(role, DEFAULT_MODELS["writer"])
    url = settings.ollama.url.rstrip("/") if settings else "http://127.0.0.1:11434"
    try:
        tags = _http(f"{url}/api/tags", None, timeout=3)
    except AdapterError as e:
        return False, str(e)
    names = {m.get("name") for m in tags.get("models", [])}
    if model in names or f"{model}:latest" in names:
        return True, f"{role}: {model}"
    return False, f"model {model} ({role}) not pulled in Ollama"


def preflight_models(ctx: RunContext, roles: list[str]) -> None:
    """BANC-MODEL-001: before the first model call, fail once and clearly when a configured role's model is
    not pulled in Ollama. A missing model is a configuration error, not a transient one: stop instead of a
    cascade of HTTP 404 « model not found » and useless replans. Ollama unreachable is NOT a failure here —
    the real call reports that more precisely."""
    s = ctx.settings
    if s is None:
        return
    try:
        installed = autochoice.installed(s.ollama.url)
    except Exception:  # noqa: BLE001 - reachability is reported by the real call
        return
    if not installed:
        return
    for role in roles:
        model = model_for(ctx, role)
        if model not in installed and f"{model}:latest" not in installed:
            raise AdapterError(f"modèle « {model} » ({role}) absent d'Ollama — à installer ou à remplacer avant de planifier")
