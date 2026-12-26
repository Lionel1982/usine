"""Resource manager: GPU memory, CPU slots and named exclusive locks.

Non-blocking: the orchestrator asks for a lease; if resources are short the task simply waits for
the next tick. A lease is released exactly once, even if the run crashed.

External GPU users (ComfyUI, a game, another Ollama client) are accounted for through an optional
probe returning the VRAM currently used outside the platform.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from .contracts import ResourceRequirements


@dataclass
class Lease:
    id: int
    req: ResourceRequirements
    holder: str
    _released: bool = field(default=False, repr=False)


def detect_gpu_vram_mb() -> int:
    """Total memory of the first NVIDIA GPU in MB, 0 when there is none (or no nvidia-smi)."""
    import shutil
    import subprocess

    exe = shutil.which("nvidia-smi")
    if not exe:
        return 0
    try:
        out = subprocess.run(
            [exe, "--query-gpu=memory.total", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10
        ).stdout
        return int(float(out.strip().splitlines()[0]))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0


class ResourceManager:
    def __init__(self, gpu_vram_mb: int = 0, cpu_slots: int = 4, external_vram_probe: Callable[[], int] | None = None):
        self.gpu_vram_mb = gpu_vram_mb
        self.cpu_slots = cpu_slots
        self.probe = external_vram_probe
        self._lock = threading.Lock()
        self._leases: dict[int, Lease] = {}
        self._next = 1

    def _used(self) -> tuple[int, int, set[str]]:
        vram = sum(lease.req.gpu_vram_mb for lease in self._leases.values())
        cpu = sum(lease.req.cpu_slots for lease in self._leases.values())
        locks = {x for lease in self._leases.values() for x in lease.req.exclusive}
        return vram, cpu, locks

    def why_not(self, req: ResourceRequirements) -> str | None:
        """None if the request fits now, else a human-readable reason (shown in the dashboard)."""
        with self._lock:
            return self._why_not(req)

    def _why_not(self, req: ResourceRequirements) -> str | None:
        vram, cpu, locks = self._used()
        if req.gpu_vram_mb:
            if req.gpu_vram_mb > self.gpu_vram_mb:
                return f"needs {req.gpu_vram_mb} MB of VRAM, machine has {self.gpu_vram_mb} MB"
            external = 0
            if self.probe:
                try:
                    external = max(0, int(self.probe()))
                except Exception:
                    external = 0
            free = self.gpu_vram_mb - vram - external
            if req.gpu_vram_mb > free:
                return f"needs {req.gpu_vram_mb} MB of VRAM, {free} MB free"
        if req.cpu_slots and cpu + req.cpu_slots > self.cpu_slots:
            return f"all {self.cpu_slots} CPU slots busy"
        busy = set(req.exclusive) & locks
        if busy:
            return f"{', '.join(sorted(busy))} in use"
        return None

    def try_acquire(self, req: ResourceRequirements, holder: str) -> Lease | None:
        with self._lock:
            if self._why_not(req) is not None:
                return None
            lease = Lease(self._next, req, holder)
            self._leases[lease.id] = lease
            self._next += 1
            return lease

    def release(self, lease: Lease) -> None:
        with self._lock:
            if not lease._released:
                lease._released = True
                self._leases.pop(lease.id, None)

    def snapshot(self) -> dict:
        with self._lock:
            vram, cpu, locks = self._used()
            return {
                "gpu_vram_mb": {"total": self.gpu_vram_mb, "reserved": vram},
                "cpu_slots": {"total": self.cpu_slots, "used": cpu},
                "locks": sorted(locks),
                "leases": [{"holder": lease.holder, **lease.req.model_dump()} for lease in self._leases.values()],
            }
