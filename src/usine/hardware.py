"""Hardware Compatibility of the Capability Engine: what the machine has now, and whether a candidate fits.

The reference machine is a single 16 GB GPU shared by Studio, ComfyUI, Ollama and the factory. A candidate that needs
the card is only "compatible" when its estimated need fits the card's TOTAL memory and it is declared exclusive; the
factory's existing GPU lease (gpu_lease.py / resources.py) still decides when it may run. Nothing here loads a model.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

REFERENCE_VRAM_MB = 16303  # RTX 5070 Ti, used when nvidia-smi cannot answer (a CI box, a test)


@dataclass
class HardwareProfile:
    os: str
    python: str
    cpu_count: int
    ram_mb: int
    gpu_name: str = ""
    gpu_vram_total_mb: int = 0
    gpu_vram_free_mb: int = 0
    disk_free_mb: int = 0
    cuda: bool = False
    tools: dict[str, bool] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _nvidia() -> tuple[str, int, int]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return "", 0, 0
    try:
        out = subprocess.run([exe, "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout.strip().splitlines()[0]
        name, total, free = [x.strip() for x in out.split(",")]
        return name, int(float(total)), int(float(free))
    except Exception:
        return "", 0, 0


def _ram_mb() -> int:
    try:
        import psutil

        return int(psutil.virtual_memory().total / 1048576)
    except Exception:
        return 0


def profile(path: str | Path | None = None, tools: tuple[str, ...] = ("git", "node", "blender", "ffmpeg", "ollama")) -> HardwareProfile:
    name, total, free = _nvidia()
    target = str(path or Path.home())
    try:
        disk = int(shutil.disk_usage(target).free / 1048576)
    except OSError:
        disk = 0
    return HardwareProfile(
        os=f"{platform.system()} {platform.release()}", python=sys.version.split()[0], cpu_count=os.cpu_count() or 1,
        ram_mb=_ram_mb(), gpu_name=name, gpu_vram_total_mb=total, gpu_vram_free_mb=free, disk_free_mb=disk,
        cuda=bool(name), tools={t: bool(shutil.which(t)) for t in tools},
    )


@dataclass
class Fit:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    needs: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def check(needs: dict[str, Any] | None, hw: HardwareProfile | None = None, *, reference: bool = False) -> Fit:
    """`needs`: gpu_vram_mb, ram_mb, disk_mb, platform ("windows"...), tools (executables that must exist).

    VRAM is compared with the card's TOTAL memory (the running production holds part of it now: the GPU lease
    serialises the use, it is not a reason to refuse the skill). `reference=True` assumes the reference machine."""
    needs = dict(needs or {})
    hw = hw or profile()
    total = hw.gpu_vram_total_mb or (REFERENCE_VRAM_MB if reference else 0)
    reasons: list[str] = []
    notes: list[str] = []
    vram = int(needs.get("gpu_vram_mb") or 0)
    if vram:
        if not total:
            reasons.append(f"needs a GPU ({vram} MB VRAM) and none was detected")
        elif vram > total:
            reasons.append(f"needs {vram} MB VRAM, the card has {total} MB")
        else:
            notes.append(f"uses the GPU ({vram} of {total} MB): runs exclusively, through the GPU lease")
            if hw.gpu_vram_free_mb and vram > hw.gpu_vram_free_mb:
                notes.append(f"only {hw.gpu_vram_free_mb} MB free right now: it waits for the card")
    ram = int(needs.get("ram_mb") or 0)
    if ram and hw.ram_mb and ram > hw.ram_mb:
        reasons.append(f"needs {ram} MB RAM, the machine has {hw.ram_mb} MB")
    disk = int(needs.get("disk_mb") or 0)
    if disk and hw.disk_free_mb and disk * 1.25 > hw.disk_free_mb:
        reasons.append(f"needs about {disk} MB of disk, {hw.disk_free_mb} MB free")
    plat = [str(p).lower() for p in needs.get("platforms") or []]
    if plat:
        mine = {"win32": "windows", "linux": "linux", "darwin": "darwin"}.get(sys.platform, sys.platform)
        if mine not in plat and sys.platform not in plat:
            reasons.append(f"platform {mine} not supported (needs {', '.join(plat)})")
    for tool in needs.get("tools") or []:
        if hw.tools.get(tool) is False or (tool not in hw.tools and not shutil.which(tool)):
            reasons.append(f"program {tool} not found")
    return Fit(not reasons, reasons, notes, needs)


def estimate_model_vram_mb(weight_bytes: int, *, overhead: float = 1.25) -> int:
    """Rough VRAM need of a model from the size of its weight files (activations and cache: +25 %)."""
    return int(weight_bytes / 1048576 * overhead)
