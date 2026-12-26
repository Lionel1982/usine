"""What this machine can do right now, for a chain that adapts to its resources (read only, nothing is started or stopped)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from .. import modeler


def _nvidia() -> tuple[int | None, int | None]:
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.free,memory.total", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=8)
        free, total = (int(x) for x in r.stdout.strip().splitlines()[0].split(","))
        return free, total
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None, None


def probe(home: str | Path | None = None) -> dict[str, Any]:
    """{blender, comfy, vram_free_mb, vram_total_mb, ram_free_mb, gpu_busy, gpu_busy_why}. gpu_busy is true when the factory's own
    production holds the card (media marker, a running Ollama model) or too little memory is free: a chain started by hand then
    never takes the card from a production."""
    free, total = _nvidia()
    hw: dict[str, Any] = {"blender": bool(modeler.blender_exe()), "vram_free_mb": free, "vram_total_mb": total, "gpu_busy": False, "gpu_busy_why": ""}
    try:
        from ..builtins import comfy as C

        hw["comfy"] = C.Comfy().alive() or (Path(C.COMFY_DIR) / "main.py").is_file()
        marker = C.busy()
        if marker:
            hw["gpu_busy"], hw["gpu_busy_why"] = True, "the factory is generating media (ComfyUI marker)"
    except Exception:  # noqa: BLE001
        hw["comfy"] = False
    try:
        from .. import host

        n = host.ollama_actif()
        if n:
            hw["gpu_busy"], hw["gpu_busy_why"] = True, f"{n} Ollama model(s) loaded"
    except Exception:  # noqa: BLE001
        pass
    if free is not None and free < 4000:
        hw["gpu_busy"], hw["gpu_busy_why"] = True, f"only {free} MB of video memory free"
    try:
        import psutil

        hw["ram_free_mb"] = int(psutil.virtual_memory().available / 2**20)
    except Exception:  # noqa: BLE001
        hw["ram_free_mb"] = None
    hw["cpu"] = os.cpu_count()
    return hw
