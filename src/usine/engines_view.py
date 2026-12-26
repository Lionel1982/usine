"""What the local engines hold right now, and a single way to ask one of them to let go.

The decisions about the card stay where they already live (host.GpuGate: Studio lease, pause, ComfyUI grace period;
resources.ResourceManager: leases and queueing of tasks that do not fit; orchestrator._machine_guard: low memory).
This module adds the missing piece the mission asked for: ONE read model of the engines (loaded models, VRAM, RAM,
queues, leases) and ONE release command, so that an agent, the dashboard or an engine adapter does not need to know
how each engine frees memory. It reads with short timeouts, never raises, and a probe that fails is a field, not a crash.

`release()` refuses to cut an engine that is working: ComfyUI with a job running or pending, Ollama while the
factory itself is generating (host.generating()). A refused release says why, so the caller can wait or queue.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from typing import Any

from . import host as host_mod


def _gpu_numbers() -> dict[str, int]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {}
    try:
        out = subprocess.run([exe, "--query-gpu=memory.total,memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=8).stdout
        total, used = (int(float(x)) for x in out.strip().splitlines()[0].split(","))
        return {"total_mb": total, "used_mb": used, "free_mb": total - used}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return {}


def _ram() -> dict[str, int]:
    try:
        import psutil

        vm = psutil.virtual_memory()
        return {"total_mb": int(vm.total / 1048576), "free_mb": int(vm.available / 1048576)}
    except Exception:  # noqa: BLE001
        return {}


def snapshot(gate: Any, resources: Any = None, *, get: Callable[[str], dict] | None = None, gpu: Callable[[], dict] | None = None, ram: Callable[[], dict] | None = None) -> dict[str, Any]:
    """Engines, memory and leases in one document. `get`, `gpu`, `ram` are injectable for tests."""
    fetch = get or (lambda url: host_mod._get_json(url, timeout=4))
    out: dict[str, Any] = {"gpu": (gpu or _gpu_numbers)(), "ram": (ram or _ram)(), "engines": {}, "leases": resources.snapshot() if resources is not None else {}}
    if gate is None:
        return out
    ollama: dict[str, Any] = {"reachable": False, "models": [], "vram_mb": 0}
    try:
        models = fetch(gate.ollama + "/api/ps").get("models") or []
        ollama.update(reachable=True, models=[{"name": m.get("name") or m.get("model"), "size_mb": int((m.get("size") or 0) / 1048576), "vram_mb": int((m.get("size_vram") or 0) / 1048576)} for m in models])
        ollama["vram_mb"] = sum(m["vram_mb"] for m in ollama["models"])
    except Exception as e:  # noqa: BLE001
        ollama["error"] = f"{type(e).__name__}"
    out["engines"]["ollama"] = ollama
    if gate.comfy:
        comfy: dict[str, Any] = {"reachable": False, "running": 0, "pending": 0}
        try:
            q = fetch(gate.comfy + "/queue")
            comfy.update(reachable=True, running=len(q.get("queue_running") or []), pending=len(q.get("queue_pending") or []))
            try:
                dev = (fetch(gate.comfy + "/system_stats").get("devices") or [{}])[0]
                comfy["vram_free_mb"] = int((dev.get("vram_free") or 0) / 1048576)
                comfy["vram_total_mb"] = int((dev.get("vram_total") or 0) / 1048576)
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001
            comfy["error"] = f"{type(e).__name__}"
        comfy["busy"] = bool(comfy["running"] or comfy["pending"])
        out["engines"]["comfyui"] = comfy
    return out


def release(gate: Any, engine: str, *, view: dict[str, Any] | None = None) -> dict[str, Any]:
    """Ask one engine to free its GPU memory: ollama (unload its models) or comfyui (unload models, free memory)."""
    view = view if view is not None else snapshot(gate)
    eng = view["engines"].get(engine)
    if gate is None or eng is None:
        return {"ok": False, "engine": engine, "why": "moteur inconnu ou non configuré"}
    if engine == "comfyui":
        if eng.get("busy"):
            return {"ok": False, "engine": engine, "why": "ComfyUI travaille (file non vide) : on n'interrompt pas une génération"}
        gate.free_comfy()
        return {"ok": True, "engine": engine, "freed": "modèles ComfyUI"}
    if engine == "ollama":
        try:
            if host_mod.ollama_actif():
                return {"ok": False, "engine": engine, "why": "l'usine génère avec Ollama en ce moment"}
        except Exception:  # noqa: BLE001
            pass
        names = gate.unload_ollama()
        return {"ok": True, "engine": engine, "freed": names}
    return {"ok": False, "engine": engine, "why": "moteur inconnu"}


def advice(view: dict[str, Any], needed_vram_mb: int) -> dict[str, Any]:
    """What to release, in order, so that `needed_vram_mb` fits: idle engines first, never a working one."""
    free = int((view.get("gpu") or {}).get("free_mb") or 0)
    if not view.get("gpu"):
        return {"fits": None, "free_mb": None, "release": [], "why": "carte graphique non lisible (nvidia-smi)"}
    if free >= needed_vram_mb:
        return {"fits": True, "free_mb": free, "release": []}
    plan, gained = [], 0
    ol = view["engines"].get("ollama") or {}
    cf = view["engines"].get("comfyui") or {}
    if ol.get("vram_mb"):
        plan.append({"engine": "ollama", "gain_mb": ol["vram_mb"]})
        gained += ol["vram_mb"]
    if cf.get("reachable") and not cf.get("busy") and cf.get("vram_total_mb"):
        held = max(0, cf["vram_total_mb"] - cf.get("vram_free_mb", cf["vram_total_mb"]))
        if held:
            plan.append({"engine": "comfyui", "gain_mb": held})
            gained += held
    busy = [n for n, e in view["engines"].items() if e.get("busy")]
    return {"fits": free + gained >= needed_vram_mb, "free_mb": free, "release": plan, "busy_engines": busy,
            "why": "" if free + gained >= needed_vram_mb else "même après libération des moteurs inactifs, la mémoire ne suffit pas : mettre la tâche en attente"}
