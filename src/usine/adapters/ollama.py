"""Local models served by Ollama.

config:
  model           = "qwen3-coder:30b"
  system          = "You are ..."                 (optional)
  prompt          = "Write {count} cards about {theme}"   (template over inputs; default: inputs.prompt)
  json_schema     = { ...JSON schema... }          (optional: structured output, validated)
  think           = false                         (optional)
  temperature     = 0.2                           (optional; forced to 0 for structured output)
  save_as         = "cards.json"                  (optional: also store the answer as an artifact)

Lessons kept from the first factory (measured on a 16 GB card):
  - num_ctx is always sent: Ollama silently truncates the context otherwise;
  - structured output = the JSON schema itself in `format`, temperature 0, strict validation;
  - an empty / truncated / invalid answer is a failure of the component, never "best effort".
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

from .. import pause as PM
from ..contracts import ComponentManifest
from .base import Adapter, AdapterError, CardBusy, ModelUnavailable, Result, RunContext, TransientError, render

# 16/12 (pirate cards): the model could not load because the PC's memory was full. It is not the step's fault: it waits in the
# queue, no attempt counted.
NO_MEMORY = ("failed to allocate", "requires more system memory", "out of memory")
NO_MEMORY_WAIT_S = 60.0


def _http(url: str, payload: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
    if (payload or {}).get("keep_alive") not in (0, "0"):  # an unload never loads anything
        PM.guard("le modèle Ollama")  # 19/12: global pause
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        # 404 « model not found »: the configured model is not installed (or is being swapped). It is not a
        # quality failure of the step; the orchestrator waits for the model instead of failing the task.
        error = body.lower()
        if e.code == 404 and "not found" in error and "model" in error and isinstance(payload, dict) and payload.get("model"):
            raise ModelUnavailable(
                f"ollama: modèle « {payload['model']} » absent du serveur (HTTP 404) — "
                "l'étape attend qu'il soit installé ou choisi, aucun essai n'est décompté"
            ) from e
        cls = TransientError if e.code >= 500 else AdapterError  # 5xx: model runner crashed or overloaded
        if e.code >= 500 and any(x in body.lower() for x in NO_MEMORY):
            time.sleep(NO_MEMORY_WAIT_S)
            raise CardBusy("mémoire du PC insuffisante pour charger le modèle : l'étape attend et réessaie") from e
        raise cls(f"ollama HTTP {e.code}: {body[:300]}") from e
    except urllib.error.URLError as e:
        raise TransientError(f"ollama unreachable: {e}") from e
    except TimeoutError as e:  # read timeout: the call used its whole time budget
        raise AdapterError(f"ollama did not answer within {timeout:.0f} s") from e


def generate(url: str, payload: dict[str, Any], timeout: float, gate: Any = None) -> dict[str, Any]:
    """One generation. With a GPU gate, the call yields to the Studio and holds the shared GPU lease while it
    runs; a refusal is not a failure (CardBusy: the step is put back in the queue)."""
    if gate is None:
        return _http(f"{url}/api/generate", payload, timeout)
    from ..host import GpuRefused

    try:
        with gate.hold(f"usine {payload.get('model', '?')}"):
            return _http(f"{url}/api/generate", payload, timeout)
    except GpuRefused as e:
        raise CardBusy(str(e)) from e


def validate(obj: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Small JSON-schema subset (type, required, properties, items, enum, minItems). Enough to reject
    the classic small-model failures: missing fields, wrong types, empty lists."""
    errs: list[str] = []
    t = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool}
    if t in types and not isinstance(obj, types[t]) or (t in ("integer", "number") and isinstance(obj, bool)):
        return [f"{path}: expected {t}, got {type(obj).__name__}"]
    if "enum" in schema and obj not in schema["enum"]:
        errs.append(f"{path}: {obj!r} not in {schema['enum']}")
    if isinstance(obj, dict):
        for k in schema.get("required", []):
            if k not in obj:
                errs.append(f"{path}: missing {k!r}")
        for k, sub in schema.get("properties", {}).items():
            if k in obj:
                errs += validate(obj[k], sub, f"{path}.{k}")
    if isinstance(obj, list):
        if len(obj) < schema.get("minItems", 0):
            errs.append(f"{path}: needs at least {schema['minItems']} items")
        if "items" in schema:
            for i, x in enumerate(obj):
                errs += validate(x, schema["items"], f"{path}[{i}]")
    return errs


class OllamaAdapter(Adapter):
    name = "ollama"

    def __init__(self, url: str = "http://127.0.0.1:11434", num_ctx: int = 32768, keep_alive: str = "5m"):
        self.url = url.rstrip("/")
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive

    def check(self, manifest: ComponentManifest) -> tuple[bool, str]:
        model = manifest.execution.config.get("model", "")
        try:
            tags = _http(f"{self.url}/api/tags", None, timeout=3)
        except AdapterError as e:
            return False, str(e)
        names = {m.get("name") for m in tags.get("models", [])} | {m.get("model") for m in tags.get("models", [])}
        if model in names or f"{model}:latest" in names:
            return True, "ok"
        return False, f"model {model} not pulled"

    def run(self, manifest: ComponentManifest, ctx: RunContext) -> Result:
        cfg = manifest.execution.config
        values = {**ctx.inputs, **{k: v for k, v in ctx.params.items() if isinstance(v, (str, int, float))}}
        prompt = render(cfg["prompt"], values) if cfg.get("prompt") else ctx.inputs.get("prompt")
        if not prompt:
            raise AdapterError("no prompt: set config.prompt or inputs.prompt")
        if not isinstance(prompt, str):
            prompt = json.dumps(prompt, ensure_ascii=False)
        decisions = ctx.params.get("decisions")
        if decisions:
            prompt += "\n\nHuman decisions already taken:\n" + "\n".join(
                f"- {d['question']} -> {d.get('label') or d.get('text')}" for d in decisions
            )
        schema = ctx.params.get("json_schema") or cfg.get("json_schema")
        if schema:
            prompt += "\n\nAnswer with JSON only, matching this schema:\n" + json.dumps(schema, ensure_ascii=False)
        from ..models import call

        s = ctx.settings
        llm = getattr(s, "llm", None)
        t0 = time.monotonic()
        ans = call(
            self.url,
            cfg["model"],
            prompt,
            timeout=max(5.0, ctx.remaining_s),
            gate=ctx.gate,
            log_path=(s.home / "logs" / "llm_calls.jsonl") if s is not None and (llm is None or llm.log_calls) else None,
            who=f"{manifest.id} {ctx.task.title}"[:120],
            system=render(cfg.get("system"), values) or "",
            schema=schema,
            num_ctx=int(cfg.get("num_ctx", self.num_ctx)),
            max_tokens=int(cfg.get("max_tokens", 3000)),
            think=cfg.get("think"),
            temperature=float(cfg.get("temperature", 0.2)),
            keep_alive=cfg.get("keep_alive", self.keep_alive),
            token_floors=llm.token_floors if llm else None,
            think_all_models=llm.think_all_models if llm else False,
        )
        ctx.llm_calls.append({"model": cfg["model"], **ans.log})
        r = ans.raw
        text = ans.text.strip()
        metrics = {
            "duration_s": time.monotonic() - t0,
            "prompt_tokens": float(r.get("prompt_eval_count") or 0),
            "output_tokens": float(r.get("eval_count") or 0),
        }
        if not text:
            raise AdapterError("empty answer")
        if r.get("done_reason") == "length" and not ans.retried_without_format:
            raise AdapterError("answer truncated (length limit)")
        if schema:
            try:
                obj = json.loads(text)
            except json.JSONDecodeError as e:
                raise AdapterError(f"invalid JSON: {e}; start: {text[:200]}") from e
            errs = validate(obj, schema)
            if errs:
                raise AdapterError("JSON does not match the schema: " + "; ".join(errs[:5]))
            outputs = obj if isinstance(obj, dict) else {"items": obj}
        else:
            outputs = {"text": text}
        if cfg.get("save_as"):
            if schema:
                ctx.save_json(cfg["save_as"], obj)
            else:
                ctx.save_text(cfg["save_as"], text)
        return Result(outputs=outputs, metrics=metrics)
