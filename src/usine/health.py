"""Machine health guard: RAM/commit pressure is checked continuously and can stop new model loads.

The factory loads models of 8–26 B parameters on a single workstation. A brief commit exhaustion slows every other
program on the machine, so memory headroom is a hard resource alongside the GPU (and takes priority over the queue).
"""
from __future__ import annotations

import ctypes
import os
from typing import Any

MB = 1024 * 1024


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def snapshot() -> dict[str, Any]:
    """Physical memory and commit (RAM + pagefile) in MiB, without spawning a process."""
    if os.name == "nt":
        try:
            st = _MemoryStatusEx()
            st.dwLength = ctypes.sizeof(st)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                total = st.ullTotalPhys // MB
                avail = st.ullAvailPhys // MB
                commit_total = st.ullTotalPageFile // MB
                commit_avail = st.ullAvailPageFile // MB
                return {
                    "available_mb": int(avail), "total_mb": int(total),
                    "commit_available_mb": int(commit_avail), "commit_total_mb": int(commit_total),
                    "used_percent": round(100.0 * (1 - avail / total), 1) if total else None,
                    "commit_percent": round(100.0 * (1 - commit_avail / commit_total), 1) if commit_total else None,
                }
        except Exception:
            pass
    try:
        import psutil

        m = psutil.virtual_memory()
        sw = psutil.swap_memory()
        commit_total = m.total + getattr(sw, "total", 0)
        commit_avail = m.available + getattr(sw, "free", 0)
        return {
            "available_mb": int(m.available // MB), "total_mb": int(m.total // MB),
            "commit_available_mb": int(commit_avail // MB), "commit_total_mb": int(commit_total // MB),
            "used_percent": round(float(m.percent), 1),
            "commit_percent": round(100.0 * (1 - commit_avail / commit_total), 1) if commit_total else None,
        }
    except Exception:
        return {}


def assess(sample: dict[str, Any], cfg: Any = None) -> dict[str, Any]:
    """Return {state: ok|warn|critical, reasons: [...], metrics: sample}. Pure and testable."""
    if not sample:
        return {"state": "ok", "reasons": [], "metrics": {}}
    warn_ram = int(getattr(cfg, "warn_available_mb", 4096) or 4096)
    crit_ram = int(getattr(cfg, "critical_available_mb", 1536) or 1536)
    warn_commit = int(getattr(cfg, "warn_commit_mb", 8192) or 8192)
    crit_commit = int(getattr(cfg, "critical_commit_mb", 3072) or 3072)
    avail = sample.get("available_mb")
    commit_avail = sample.get("commit_available_mb")
    reasons: list[str] = []
    state = "ok"
    if isinstance(avail, (int, float)):
        if avail < crit_ram:
            state = "critical"
            reasons.append(f"RAM disponible critique : {avail:.0f} Mo < {crit_ram} Mo")
        elif avail < warn_ram and state == "ok":
            state = "warn"
            reasons.append(f"RAM disponible faible : {avail:.0f} Mo < {warn_ram} Mo")
    if isinstance(commit_avail, (int, float)):
        if commit_avail < crit_commit:
            state = "critical"
            reasons.append(f"commit mémoire critique : {commit_avail:.0f} Mo libres < {crit_commit} Mo")
        elif commit_avail < warn_commit and state == "ok":
            state = "warn"
            reasons.append(f"commit mémoire faible : {commit_avail:.0f} Mo libres < {warn_commit} Mo")
    return {"state": state, "reasons": reasons, "metrics": sample}


def with_hysteresis(previous: str, verdict: dict[str, Any], sample: dict[str, Any], cfg: Any = None) -> dict[str, Any]:
    """Avoid guard flapping around a threshold: re-enter OK only after ``hysteresis_mb`` of extra headroom.

    Example: the default commit warning at 4 GiB used to sit permanently around 8 GiB free, toggling every tick
    and starving all new runs. With hysteresis, leaving WARN needs commit_available >= warn + hysteresis.
    """
    if not sample or previous == "ok" or verdict.get("state") == "critical":
        return verdict
    if verdict.get("state") == "ok":
        margin = int(getattr(cfg, "hysteresis_mb", 1024) or 1024)
        warn_ram = int(getattr(cfg, "warn_available_mb", 3072) or 3072)
        warn_commit = int(getattr(cfg, "warn_commit_mb", 4096) or 4096)
        avail = sample.get("available_mb")
        commit_avail = sample.get("commit_available_mb")
        still_tight = (
            (isinstance(avail, (int, float)) and avail < warn_ram + margin)
            or (isinstance(commit_avail, (int, float)) and commit_avail < warn_commit + margin)
        )
        if still_tight:
            return {**verdict, "state": previous,
                    "reasons": [*verdict.get("reasons", []), "marge de récupération mémoire non encore retrouvée"]}
    return verdict
