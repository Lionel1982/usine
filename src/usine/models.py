"""One call to a local model, with every rule the old factory learned (usine.py ollama() / noter_ia()).

- num_predict always bounds the answer: in JSON mode some models (qwen2.5-coder) can emit whitespace
  forever (27/11: 30 min stuck);
- a model that THINKS before answering (gpt-oss, qwen3:, deepseek-r1) gets at least 4 000 tokens in JSON
  mode, otherwise the thinking eats them all and the answer is empty (planner mute all night 10->11/12);
- `think` is sent only to gpt-oss (or to every model if think_all_models): qwen3-coder & co have no
  thinking mode;
- a per-model token floor (token_floors, tuned by the nightly retrospective) raises num_predict;
- a JSON schema is imposed through `format` (grammar-constrained output) with temperature 0;
- an EMPTY answer in JSON mode (gpt-oss, 09/12: 15 refusals "Expecting value: line 1 column 1") is asked
  again once WITHOUT the imposed format, and the first {...} object of the answer is kept;
- every call is logged (model, tokens in/out, seconds, load time, end reason, cut by length, ok/error)
  to <home>/logs/llm_calls.jsonl: the real cost of a delivery, and the input of the retrospective.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import pause as PM
from .adapters.ollama import generate

THINKING_PREFIXES = ("gpt-oss", "qwen3:", "deepseek-r1")
THINKING_JSON_MIN_TOKENS = 4000


@dataclass
class ModelAnswer:
    text: str
    raw: dict[str, Any]
    seconds: float
    retried_without_format: bool = False
    log: dict[str, Any] = field(default_factory=dict)


def thinks(model: str) -> bool:
    return str(model).startswith(THINKING_PREFIXES)


def build_payload(
    model: str,
    prompt: str,
    *,
    system: str = "",
    schema: dict | None = None,
    json_mode: bool = False,
    images: list[str] | None = None,
    num_ctx: int = 32768,
    max_tokens: int = 3000,
    think: Any = None,
    temperature: float = 0.2,
    keep_alive: str = "5m",
    token_floors: dict[str, int] | None = None,
    think_all_models: bool = False,
) -> dict[str, Any]:
    json_mode = json_mode or bool(schema)
    if json_mode and thinks(model) and think is not False and max_tokens < THINKING_JSON_MIN_TOKENS:
        max_tokens = THINKING_JSON_MIN_TOKENS
    floor = int((token_floors or {}).get(model, 0) or 0)
    body: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "keep_alive": keep_alive,
        "options": {"num_ctx": int(num_ctx), "temperature": temperature, "num_predict": max(int(max_tokens), floor)},
    }
    if system:
        body["system"] = system
    if images:
        body["images"] = images
    if schema:
        body["format"] = schema
        body["options"]["temperature"] = 0
    elif json_mode:
        body["format"] = "json"
    if think is not None and (str(model).startswith("gpt-oss") or think_all_models):
        body["think"] = think
    elif str(model).startswith("gemma4"):
        # 16/12: gemma4 26B thinks by default and the thought eats the answer's budget (empty or looping JSON all night)
        body["think"] = False
    elif str(model).startswith("gpt-oss") and json_mode:
        body["think"] = "low"  # 16/12: at the default level the coder spent its 16000 tokens thinking and wrote nothing
    return body


def first_json_object(text: str) -> str:
    d, f = text.find("{"), text.rfind("}")
    return text[d : f + 1] if d >= 0 and f > d else ""


_OUTAGE_MARKERS = (
    "gpu r", "file comfyui", "comfyui occup", "connection", "timed out", "timeout", "urlopen error", "refused",
    "http error 5", "watchdog", "delai", "d\u00e9lai", "unreachable", "carte occup",
)


def is_outage(error: Any) -> bool:
    """23/12: a card refusal, an Ollama connection error or a timeout is an infrastructure outage, not a wrong answer of
    the model. 833 of the 864 failed calls logged 12/12-23/12 were outages; counting them lowered good models' scores."""
    if error is None:
        return False
    if isinstance(error, BaseException):
        if type(error).__name__ == "GpuRefused":
            return True
        error = str(error)
    text = str(error).lower()
    return any(m in text for m in _OUTAGE_MARKERS)


def speed_fields(r: dict[str, Any]) -> dict[str, Any]:
    """24/12: how fast Ollama really ran this call, from its own counters (eval = output, prompt_eval = reading the prompt).
    The call journal had seconds and token counts but no speed: a drop from 37 to 10 tokens/s was visible only by hand."""
    out: dict[str, Any] = {}
    for key, n, d in (("tok_s", "eval_count", "eval_duration"), ("prompt_tok_s", "prompt_eval_count", "prompt_eval_duration")):
        try:
            if r.get(n) and r.get(d):
                out[key] = round(float(r[n]) / (float(r[d]) / 1e9), 1)
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    try:  # Ollama's own total (load + reading + answering): what the model really computed, as opposed to the wait for the card
        if r.get("total_duration"):
            out["calcul_s"] = round(float(r["total_duration"]) / 1e9, 1)
    except (TypeError, ValueError):
        pass
    return out


def gpu_share(url: str, model: str) -> int | None:
    """24/12: share of the model held in the card's memory (100 = all on the GPU; less = layers spilled to the CPU, which is
    what divides the speed by 2.5 to 11 on a 16 GB card). Read from Ollama's /api/ps right after the call, while the model is
    still loaded. None when unknown. Never raises, never slows a call by more than 2 s."""
    import urllib.request

    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/ps", timeout=2) as resp:
            for m in json.loads(resp.read()).get("models") or []:
                if m.get("name") == model or m.get("model") == model:
                    size = float(m.get("size") or 0)
                    return int(round(100 * float(m.get("size_vram") or 0) / size)) if size > 0 else None
    except Exception:  # noqa: BLE001
        return None
    return None


def log_call(path: Path | None, line: dict[str, Any]) -> None:
    if not path:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": int(time.time()), **line}, ensure_ascii=False) + "\n")
    except OSError:
        pass  # logging never breaks a call


def call(
    url: str,
    model: str,
    prompt: str,
    *,
    timeout: float,
    gate: Any = None,
    log_path: Path | None = None,
    who: str = "",
    **kw: Any,
) -> ModelAnswer:
    """One generation with the rules above. Raises the adapter errors of `generate` (transient or not).
    web=<WebTools>: the model may first look public facts up (websearch.py); what it finds is added to the prompt as fenced data."""
    web = kw.pop("web", None)
    if web is not None and not kw.get("images"):
        prompt += _web_notes(url, model, prompt, web, gate, log_path, who)
    body = build_payload(model, prompt, **kw)
    profile = "vision" if kw.get("images") else "texte"
    t0 = time.monotonic()
    try:
        r = generate(url, body, timeout, gate)
    except Exception as e:
        log_call(
            log_path,
            {
                "qui": who,
                "modele": model,
                "profil": profile,
                "secondes": round(time.monotonic() - t0, 1),
                "ok": False,
                "erreur": str(e)[:200],
                "panne": is_outage(e),
            },
        )
        raise
    seconds = time.monotonic() - t0
    line = {
        "qui": who,
        "modele": model,
        "profil": profile,
        "images": len(kw.get("images") or []),
        "secondes": round(seconds, 1),
        "ok": True,
        "erreur": None,
        "entree": r.get("prompt_eval_count"),
        "sortie": r.get("eval_count"),
        "chargement_s": round((r.get("load_duration") or 0) / 1e9, 1),
        "fin": r.get("done_reason"),
        "coupee": r.get("done_reason") == "length",
        "num_predict": body["options"]["num_predict"],
        **speed_fields(r),
    }
    if "calcul_s" in line:  # the rest of `secondes` is waiting for the card (lease held by ComfyUI, queue)
        line["attente_s"] = round(max(0.0, seconds - line["calcul_s"]), 1)
    if log_path:  # only when the journal is on: the extra request has no other use
        share = gpu_share(url, model)
        if share is not None:
            line["gpu_pct"] = share
    log_call(log_path, line)
    text = r.get("response") or ""
    answer = ModelAnswer(text, r, seconds, log=line)
    if "format" in body and not text.strip():
        log_call(
            log_path, {"qui": who, "modele": model, "etape": "ia_json_vide", "sortie": r.get("eval_count"), "fin": r.get("done_reason")}
        )
        b2 = {**body, "prompt": prompt + "\n\nAnswer ONLY with the requested JSON object, no text around it."}
        b2.pop("format", None)
        # 15/12 (pirate cards): gpt-oss spent its whole budget thinking and answered nothing, twice over: think less
        if r.get("done_reason") == "length" and str(model).startswith("gpt-oss"):
            b2["think"] = "low"
        t1 = time.monotonic()
        try:
            r2 = generate(url, b2, timeout, gate)
            answer = ModelAnswer(first_json_object(r2.get("response") or ""), r2, seconds + time.monotonic() - t1, True, line)
            log_call(
                log_path,
                {
                    "qui": who,
                    "modele": model,
                    "etape": "ia_json_vide_relance",
                    "secondes": round(time.monotonic() - t1, 1),
                    "entree": r2.get("prompt_eval_count"),
                    "sortie": r2.get("eval_count"),
                    "fin": r2.get("done_reason"),
                    "ok": True,
                },
            )
        except Exception as e:
            log_call(log_path, {"qui": who, "modele": model, "etape": "ia_json_vide_relance_ko", "erreur": str(e)[:200], "ok": False})
    return answer


def _web_notes(url: str, model: str, prompt: str, web: Any, gate: Any, log_path: Path | None, who: str) -> str:
    """The research phase. Never fails the call: a model without tool support, or no network, just means no notes."""
    import urllib.request

    from . import websearch

    def chat(messages: list, tools: list) -> dict:
        body = {
            "model": model,
            "messages": messages,
            "tools": tools,
            "stream": False,
            "options": {"num_ctx": 16384, "temperature": 0, "num_predict": 800},
        }
        if str(model).startswith("gpt-oss"):
            body["think"] = "low"
        elif not thinks(model):
            body["think"] = False
        req = urllib.request.Request(url.rstrip("/") + "/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})

        def go() -> dict:
            PM.guard("le modèle de recherche")  # 19/12: global pause
            with urllib.request.urlopen(req, timeout=300) as r:
                return json.loads(r.read()).get("message") or {}

        if gate is None:
            return go()
        with gate.hold(f"usine web {model}"):
            return go()

    t0 = time.monotonic()
    try:
        notes = websearch.research(chat, web, prompt)
        log_call(log_path, {"qui": who, "modele": model, "etape": "recherche_web", "secondes": round(time.monotonic() - t0, 1), "ok": True, "trouve": bool(notes)})
        return notes
    except Exception as e:
        log_call(log_path, {"qui": who, "modele": model, "etape": "recherche_web", "ok": False, "erreur": str(e)[:200]})
        return ""


def model_for_attempt(k: int, sequence: list | None) -> str | None:
    """Model of attempt k (1, 2, ...) from a sequence [[model, n_attempts], ...]; past the end, the last one;
    None without a sequence (old usine.py modele_essai, conf sequence_dev = 4 x gpt-oss:20b then 2 x qwen3-coder:30b)."""
    if not sequence:
        return None
    n = 0
    for m, x in sequence:
        n += int(x)
        if k <= n:
            return m
    return sequence[-1][0]
