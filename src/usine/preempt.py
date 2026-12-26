"""A direct request takes the card from what runs (16/12, owner: "it must cut in the middle of a generation,
unless that one ends in a moment, or reloading would cost more than waiting").

    wait  if remaining <= grace                       (different model: ours must be loaded anyway)
    wait  if remaining <= grace + reload time         (same model: cutting unloads what we would load again)
    cut   otherwise, or when the remaining time is unknown

Cut work goes back to the queue and no attempt is counted. Reload times are measured: Ollama reports the load
time of every call (the loop journals it), ComfyUI's times were read from its log on 16/12 (RTX 5070 Ti).
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass
from pathlib import Path

from .backlog_map import LEGACY_CALL_JOURNAL, call_load

GRACE_S = 20.0
OLLAMA_LOAD_S = 17.0  # a model never measured: the slowest common one (qwen3-coder:30b, median of 355 loads)
# ComfyUI, from "Requested to load" to "loaded" in comfyui_8188.log: Qwen image ~20 s, Wan 2.2 (encoders + 2 UNets) ~30 s
COMFY_LOAD_S = {"image": 20.0, "video": 30.0, "workflow": 30.0}
# one ComfyUI prompt once loaded (same log): a fast image ~35 s, a 5 s animation ~155 s
COMFY_PROMPT_S = {"image": 35.0, "animation": 155.0}


@dataclass(frozen=True)
class Choice:
    action: str  # "wait" or "cut"
    wait_s: float  # how long to wait before taking the place (0 for a cut)
    reason: str


def decide(remaining_s: float | None, load_s: float, same_model: bool, grace_s: float = GRACE_S) -> Choice:
    limit = grace_s + (load_s if same_model else 0.0)
    if remaining_s is None:
        return Choice("cut", 0.0, "remaining time unknown")
    if remaining_s <= limit:
        why = f"ends in about {remaining_s:.0f} s (limit {limit:.0f} s{', same model' if same_model else ''})"
        return Choice("wait", max(0.0, remaining_s), why)
    return Choice("cut", 0.0, f"about {remaining_s:.0f} s left, over the {limit:.0f} s limit")


def load_times(home: str | Path) -> dict[str, float]:
    """Median cold load time per Ollama model, from the call journals of the code factories."""
    seen: dict[str, list[float]] = {}
    for f in Path(home).glob(f"repos/*/{LEGACY_CALL_JOURNAL}"):
        try:
            with open(f, "rb") as fh:
                fh.seek(max(0, f.stat().st_size - 2_000_000))
                lines = fh.read().decode("utf-8", "replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                model, seconds = call_load(json.loads(line))
            except (ValueError, TypeError, AttributeError):
                continue
            if model and seconds > 2:  # under 2 s the model was already there
                seen.setdefault(model, []).append(seconds)
    return {m: round(statistics.median(v), 1) for m, v in seen.items()}
