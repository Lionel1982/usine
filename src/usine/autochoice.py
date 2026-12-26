"""The factory picks, for each role, the installed model that measurably succeeds best (22/12).

Evidence, strongest first: the factory's own calls (home/logs/llm_calls.jsonl: who asked, which model, ok or not), then the
role bench (role_bench results) when a model has too few real calls. A model replaces the configured one only when it is
installed, measured on enough cases, and clearly better; otherwise the configured model stays. Nothing is written to usine.toml.
"""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

from . import role_bench
from .models import is_outage

TAIL_LINES = 6000  # recent calls only: a model that was bad last week may be fine now
BENCH_MIN_TRIALS = 3
_installed_cache: dict[str, tuple[float, set[str]]] = {}


def installed(url: str, ttl: float = 120.0) -> set[str]:
    hit = _installed_cache.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=3) as r:
            names = {m["name"] for m in json.loads(r.read()).get("models", [])}
    except (OSError, ValueError):
        return hit[1] if hit else set()
    _installed_cache[url] = (time.time(), names)
    return names


def call_stats(log: Path, role: str) -> dict[str, tuple[int, int, float]]:
    """{model: (calls, ok, mean_seconds)} for the calls made for `role` (the first word of "qui")."""
    if not log.exists():
        return {}
    out: dict[str, list[float]] = {}
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines()[-TAIL_LINES:]:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if "profil" not in e or not e.get("modele"):
            continue
        who = str(e.get("qui", "")).split(" ", 1)[0]
        # 26/12: an image call (judge/expert/verdict) uses the configured vision model, but ask_json used to record it
        # under "planner ..."; these successes made autochoice pick qwen3-vl as the PLANNER and planner quality fell.
        if role == "vision":
            if e.get("profil") != "vision":
                continue
        elif who != role or e.get("profil") == "vision":
            continue
        if not e.get("ok") and (e.get("panne") or is_outage(e.get("erreur"))):
            continue  # an outage (card taken, Ollama down, timeout) says nothing about the model
        s = out.setdefault(e["modele"], [0, 0, 0.0])
        s[0] += 1
        s[1] += bool(e.get("ok"))
        s[2] += float(e.get("secondes") or 0)
    return {m: (int(n), int(ok), t / n) for m, (n, ok, t) in out.items()}


def scores(home: Path, role: str, min_calls: int) -> dict[str, tuple[float, str]]:
    """{model: (success rate, where it was measured)}"""
    out = {m: (ok / n, f"{ok}/{n} appels réels") for m, (n, ok, _t) in call_stats(home / "logs" / "llm_calls.jsonl", role).items() if n >= min_calls}
    for r in role_bench.results(home):
        if r.role == role and r.model not in out and r.trials >= BENCH_MIN_TRIALS:
            out[r.model] = (r.successes / r.trials, f"{r.successes}/{r.trials} cas du bench")
    return out


def pick(home: Path, role: str, configured: str, available: set[str], min_calls: int = 8, margin: float = 0.15) -> tuple[str, str] | None:
    """(model, reason) when an installed model is clearly better than the configured one for this role, else None."""
    sc = scores(home, role, min_calls)
    if configured not in sc:
        return None
    best = max((m for m in sc if m in available), key=lambda m: sc[m][0], default=None)
    if best and best != configured and sc[best][0] - sc[configured][0] >= margin:
        return best, f"{best} {sc[best][1]} contre {configured} {sc[configured][1]}"
    return faster(home, role, configured, available, sc, min_calls)


SPEED_RATIO = 0.6  # a model is "clearly faster" when its median call lasts at most 60 % of the configured model's
SPEED_SAME_WORK_MIN = 3  # calls of the same task title needed on each model to compare their durations
SPEED_SUCCESS_SLACK = 0.05  # ...and its measured success is no more than 5 points under the configured one


def _titles(log: Path, role: str) -> dict[str, dict[str, list[float]]]:
    """{model: {task title: [seconds]}} for the real calls of the role (the title is what follows the role in "qui")."""
    out: dict[str, dict[str, list[float]]] = {}
    if not log.exists():
        return out
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines()[-TAIL_LINES:]:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        who = str(e.get("qui", "")).split(" ", 1)
        if not e.get("modele") or not e.get("ok") or "tok_s" not in e or who[0] != role or e.get("secondes") is None:
            continue
        out.setdefault(e["modele"], {}).setdefault(who[1].strip() if len(who) > 1 else "", []).append(float(e["secondes"]))
    return out


def _same_work_ratio(base: dict[str, list[float]], cand: dict[str, list[float]]) -> float | None:
    """Candidate median duration / configured median duration on the task title both did most often, or None when no title has
    enough calls on both (25/12: a duration is only comparable on the same kind of work)."""
    import statistics

    common = [t for t in base if len(base[t]) >= SPEED_SAME_WORK_MIN and len(cand.get(t, [])) >= SPEED_SAME_WORK_MIN]
    if not common:
        return None
    t = max(common, key=lambda x: len(base[x]))
    b = statistics.median(base[t])
    return statistics.median(cand[t]) / b if b > 0 else None


def faster(home: Path, role: str, configured: str, available: set[str], sc: dict[str, tuple[float, str]], min_calls: int) -> tuple[str, str] | None:
    """24/12 (decision of the coordination, easy to undo): at nearly equal VERIFIED success, prefer the clearly faster model.
    Success stays the first criterion: only real calls count (>= min_calls with a measured speed, same role), never the bench
    alone, and the candidate must reach the configured model's success rate minus a small slack. The median call duration
    (read, thinking and answer together) is the speed that matters to a ticket waiting on the card."""
    log = home / "logs" / "llm_calls.jsonl"
    speed = speed_stats(log, role)
    base = speed.get(configured)
    if not base or base["calls"] < min_calls or not base.get("seconds"):
        return None
    real = call_stats(log, role)
    titles = _titles(log, role)
    best: tuple[float, str] | None = None
    for m, st in speed.items():
        if m == configured or m not in available or st["calls"] < min_calls or not st.get("seconds") or m not in sc or configured not in sc:
            continue
        if real.get(m, (0, 0, 0.0))[0] < min_calls or sc[m][0] < sc[configured][0] - SPEED_SUCCESS_SLACK:
            continue
        ratio = _same_work_ratio(titles.get(configured, {}), titles.get(m, {}))
        if ratio is None:
            continue  # 25/12: no task in common measured on both: not comparable (qwen3-vl took the planner on tiny verdicts)
        if ratio <= SPEED_RATIO and (best is None or ratio < best[0]):
            best = (ratio, m)
    if not best:
        return None
    m = best[1]
    return m, f"{m} {sc[m][1]}, {round(best[0] * 100)} % de la durée de {configured} sur les mêmes tâches ({sc[configured][1]})"


def speed_stats(log: Path, role: str | None = None) -> dict[str, dict[str, float | int | None]]:
    """24/12: {model: {calls, tok_s (median), prompt_tok_s (median), seconds (median), gpu_pct (lowest seen)}} from the recent
    calls that carry the speed fields. A model whose lowest gpu_pct is under 100 spilled onto the CPU at least once."""
    import statistics

    if not log.exists():
        return {}
    acc: dict[str, dict[str, list[float]]] = {}
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines()[-TAIL_LINES:]:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not e.get("modele") or not e.get("ok") or "tok_s" not in e:
            continue
        if role and str(e.get("qui", "")).split(" ", 1)[0] != role:
            continue
        a = acc.setdefault(e["modele"], {"tok_s": [], "prompt_tok_s": [], "seconds": [], "gpu_pct": []})
        a["tok_s"].append(float(e["tok_s"]))
        for src, dst in (("prompt_tok_s", "prompt_tok_s"), ("secondes", "seconds"), ("gpu_pct", "gpu_pct")):
            if e.get(src) is not None:
                a[dst].append(float(e[src]))

    def med(v: list[float]) -> float | None:
        return round(statistics.median(v), 1) if v else None

    return {
        m: {"calls": len(a["tok_s"]), "tok_s": med(a["tok_s"]), "prompt_tok_s": med(a["prompt_tok_s"]), "seconds": med(a["seconds"]),
            "gpu_pct": min(a["gpu_pct"]) if a["gpu_pct"] else None}
        for m, a in acc.items()
    }


def trial(home: Path, role: str, configured: str, available: set[str]) -> tuple[str, str] | None:
    """24/12 (the owner's go): a bounded trial of another model for a role, so the factory learns from real calls whether it does
    better. Read from <home>/essais_modeles.json, e.g. {"planner": {"model": "gpt-oss:20b", "every": 4, "max": 12}}: about one call
    in `every` goes to the trial model, at most `max` calls in all. The state is the call journal itself (no counter to lose).
    Nothing changes without that file; the configured model is never replaced for good by this (pick() above decides, on results)."""
    f = home / "essais_modeles.json"
    if not f.exists():
        return None
    try:
        conf = json.loads(f.read_text(encoding="utf-8")).get(role)
        model, every, cap = str(conf["model"]), max(2, int(conf.get("every", 4))), int(conf.get("max", 12))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if model == configured or not (model in available or f"{model}:latest" in available):
        return None
    stats = call_stats(home / "logs" / "llm_calls.jsonl", role)
    tried = stats.get(model, (0, 0, 0.0))[0]
    base = stats.get(configured, (0, 0, 0.0))[0]
    if tried >= cap or base < (tried + 1) * every:
        return None
    return model, f"essai de {model} pour {role} ({tried + 1}/{cap}, environ 1 appel sur {every})"


def trial_think(home: Path, role: str, model: str) -> str | None:
    """24/12: the trial file may also set `think` for the trial model only ({"planner": {"model": "gpt-oss:20b", "think": "low"}}).
    Measured: with think=high, gpt-oss:20b spent the whole 8 000-token budget thinking on 5 of 6 planner calls and had to be
    asked again (about 50 s lost each time)."""
    try:
        conf = json.loads((home / "essais_modeles.json").read_text(encoding="utf-8")).get(role) or {}
    except (OSError, ValueError, AttributeError):
        return None
    think = conf.get("think")
    return str(think) if conf.get("model") == model and think in ("low", "medium", "high") else None
