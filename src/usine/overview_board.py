"""What the overview page shows about the work that really runs (11/12, the owner: « la vue d'ensemble ce n'est pas terrible »).

The repository factories (usine repo run <project>) run in their own process and write files, so the dashboard reads
them here: the ticket being worked on, the next one, useful numbers over today and the last 7 days, and the
deliveries. The graphics card is read from the card itself (nvidia-smi) and from Ollama, not from this process's own
bookkeeping, which is 0 when the work runs elsewhere. Everything is read-only and every reader tolerates missing files."""

from __future__ import annotations

import collections
import json
import os
import shutil
import subprocess
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import gpu_lease, readcache
from . import pause as PM
from .repo import ordre as ORD

_cache: dict[str, tuple[float, Any]] = {}


def _cached(key: str, ttl: float, fn):
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (now, val)
    return val


def _json(p: Path, default: Any) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _journal(p: Path, since: str) -> list[dict]:
    """journal lines at or after `since` ("YYYY-MM-DD HH:MM:SS"), cached on the file's size and date"""
    try:
        st = p.stat()
    except OSError:
        return []
    key = f"journal:{p}"
    hit = _cache.get(key)
    if hit and hit[1][0] == (st.st_size, st.st_mtime):
        lines = hit[1][1]
    else:
        lines = []
        with open(p, encoding="utf-8", errors="replace") as f:
            for x in f:
                try:
                    y = json.loads(x)
                except Exception:
                    continue
                if isinstance(y, dict) and y.get("t"):
                    lines.append(y)
        _cache[key] = (time.monotonic(), ((st.st_size, st.st_mtime), lines))
    return [y for y in lines if str(y["t"]) >= since]


def _tickets(d: Path) -> dict[str, dict]:
    out = {}
    for f in (d / "tickets").glob("*.json"):
        try:
            t = readcache.load_json(f)  # shared object: read only
        except Exception:
            continue
        if isinstance(t, dict) and t.get("id"):
            out[t["id"]] = t
    return out


def _ready(t: dict, T: dict[str, dict]) -> bool:
    """the factory's own rule (Factory.pret) without the contract check: a_faire, and what it waits for is delivered"""
    if t.get("statut", "a_faire") != "a_faire":
        return False
    for dep in t.get("apres", []) or []:
        x = T.get(dep)
        if not x or not (x.get("statut") == "fait" or (x.get("statut") == "a_valider" and x.get("integre"))):
            return False
    return True


def _delivered(e: dict) -> bool:
    """the factory delivered a ticket (not the owner's validation, which is counted apart)"""
    return e.get("ticket") and e.get("statut") in ("a_valider", "fait") and not e.get("validation")


def code_project(d: Path, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now()
    today = now.strftime("%Y-%m-%d 00:00:00")
    week = (now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    T = _tickets(d)
    etat = _json(d / "etat.json", {})
    try:
        alive = (d / "etat.json").stat().st_mtime > time.time() - 6 * 3600
    except OSError:
        alive = False
    E = _journal(d / "journal.jsonl", week)
    paused = (d / "PAUSE").exists() or PM.read(d) is not None  # PAUSE: model bench; PAUSE_MAIN: the owner's pause (18/12)

    cur = None
    if etat.get("ticket"):
        t = T.get(etat["ticket"], {})
        cur = {
            "id": etat["ticket"],
            "titre": t.get("titre", ""),
            "phase": etat.get("phase", ""),
            "essai": etat.get("essai") or t.get("essais") or 0,
            "phase_depuis_s": max(0, int(time.time() - etat["phase_ts"])) if etat.get("phase_ts") else None,
            "debut": next((e["t"] for e in reversed(E) if e.get("ticket") == etat["ticket"] and e.get("etape") == "architecte"), None),
            "fichiers": t.get("fichiers", []),
            "origine": t.get("origine"),
        }
    ready = sorted(
        (t for t in T.values() if _ready(t, T) and t["id"] != (cur or {}).get("id")),
        key=ORD.cle(list(T.values()), ORD.lire(d)),  # 14/12: same order as the loop (repairs, then the owner's order)
    )
    nxt = [{"id": t["id"], "titre": t.get("titre", ""), "priorite": t.get("priorite", 5)} for t in ready[:3]]

    # numbers
    liv_today = {e["ticket"] for e in E if _delivered(e) and e["t"] >= today}
    liv_week = {e["ticket"] for e in E if _delivered(e)}
    blo_week = {e["ticket"] for e in E if e.get("ticket") and e.get("statut") == "bloque"}
    valides_week = {e["ticket"] for e in E if e.get("validation") and e.get("statut") == "fait"}
    finis = liv_week | blo_week
    reussis = liv_week - {i for i in blo_week if T.get(i, {}).get("statut") == "bloque"}
    essais = [T[i].get("essais", 0) for i in liv_week if i in T and T[i].get("essais")]
    durees = [T[i].get("duree_active_s", 0) for i in liv_week if i in T and T[i].get("duree_active_s")]
    modeles = collections.Counter(e.get("modele") for e in E if e.get("etape") == "dev" and e.get("modele"))
    dev_ok: collections.Counter = collections.Counter()
    by_attempt: dict[tuple, str] = {}
    for e in E:  # which model wrote the code of an attempt that then passed the controls
        if e.get("etape") == "dev" and e.get("modele"):
            by_attempt[(e.get("ticket"), e.get("essai"))] = e["modele"]
        elif e.get("etape") == "controles" and e.get("ok") and (e.get("ticket"), e.get("essai")) in by_attempt:
            dev_ok[by_attempt[(e.get("ticket"), e.get("essai"))]] += 1
    jetons_today = sum(int(e.get("jetons_essai") or 0) for e in E if e.get("etape") == "progres" and e["t"] >= today)
    essais_today = sum(1 for e in E if e.get("etape") == "dev" and e["t"] >= today)
    counts = collections.Counter(t.get("statut", "a_faire") for t in T.values())
    a_valider = [i for i, t in T.items() if t.get("statut") == "a_valider"]
    bloques = sorted((t for t in T.values() if t.get("statut") == "bloque"), key=lambda t: t["id"], reverse=True)
    courbe = _json(d / "memoire" / "courbe.json", {})

    last = []
    seen = set()
    for e in reversed(E):
        if (_delivered(e) or (e.get("validation") and e.get("statut") == "fait")) and e["ticket"] not in seen:
            seen.add(e["ticket"])
            t = T.get(e["ticket"], {})
            if t.get("statut") in ("abandonne", "decoupe"):
                continue  # delivered once, then rejected or split: it is no longer a delivery waiting for anyone (13/12: R22 to R25)
            last.append({"id": e["ticket"], "titre": t.get("titre", ""), "t": e["t"], "statut": t.get("statut", e["statut"])})
        if len(last) >= 5:
            break

    return {
        "project": d.name,
        "alive": alive,
        "paused": paused,
        "pause": pause_info(d) if paused else None,
        "phase": etat.get("phase", ""),
        "depuis": etat.get("depuis"),
        "current": cur,
        "next": nxt,
        "ready_count": len(ready),
        "stats": {
            "livres_aujourdhui": len(liv_today),
            "livres_7j": len(liv_week),
            "bloques_7j": len(blo_week),
            "valides_7j": len(valides_week),
            "reussite_7j": round(100 * len(reussis) / len(finis)) if finis else None,
            "essais_moyens": round(sum(essais) / len(essais), 1) if essais else None,
            "duree_moyenne_min": round(sum(durees) / len(durees) / 60) if durees else None,
            "essais_aujourdhui": essais_today,
            "jetons_aujourdhui": jetons_today,
            "modeles_7j": [{"modele": m, "essais": n, "reussis": dev_ok.get(m, 0)} for m, n in modeles.most_common(4)]
            + (
                [{"modele": "non noté (avant le 11/12)", "essais": sans_modele, "reussis": None}]
                if (sans_modele := sum(1 for e in E if e.get("etape") == "dev" and not e.get("modele")))
                else []
            ),
            "seul_10_derniers": courbe.get("taux_usine_10_derniers"),
            "a_faire": counts.get("a_faire", 0),
            "a_valider": len(a_valider),
            "bloques": len(bloques),
            "faits": counts.get("fait", 0),
        },
        "a_valider": a_valider[:8],
        "bloques": [
            {"id": t["id"], "titre": t.get("titre", ""), "raison": t.get("raison_blocage") or t.get("etat_final", "")} for t in bloques[:5]
        ],
        "derniers": last,
    }


def pause_info(d: Path, manual_too: bool = True) -> dict[str, Any] | None:
    """Why a factory is paused (15/12, the owner: « finit son essai, son essai de quoi ? »): the PAUSE file says who put it,
    its date says since when."""
    manual = PM.info(d) if manual_too else None
    if manual:
        return {"reason": "demandée à la main", "since": manual["since"], "bench": False, **manual}
    p = Path(d) / "PAUSE"
    try:
        text = p.read_text(encoding="utf-8", errors="replace").strip()
        since = datetime.fromtimestamp(p.stat().st_mtime).strftime("%H:%M")
    except OSError:
        return None
    return {"reason": text[:120], "since": since, "bench": text.lower().startswith("banc")}


def bench_pause(home: Path) -> dict[str, Any] | None:
    """The model bench is measuring: it puts a PAUSE file starting with « banc » in each code factory."""
    for d in sorted((Path(home) / "repos").glob("*")):
        info = pause_info(d, manual_too=False)
        if info and info["bench"]:
            return info
    return None


def code_projects(repos: Path) -> list[dict[str, Any]]:
    if not repos.is_dir():
        return []
    out = []
    for d in sorted(repos.iterdir()):
        if d.is_dir() and (d / "tickets").is_dir():
            try:
                out.append(code_project(d))
            except Exception as e:  # one broken project never hides the others
                out.append({"project": d.name, "error": str(e)[:300]})
    return out


# ------------------------------------------------------------------ graphics card


def _nvidia() -> dict[str, Any] | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
        name, used, total, util = [x.strip() for x in out.strip().splitlines()[0].split(",")]
        return {"name": name, "used_mb": int(float(used)), "total_mb": int(float(total)), "util": int(float(util))}
    except Exception:
        return None


def _ollama() -> list[dict[str, Any]]:
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=1.5) as r:
            d = json.loads(r.read().decode("utf-8"))
        return [{"name": m.get("name"), "vram_mb": round((m.get("size_vram") or 0) / 1e6)} for m in d.get("models", [])]
    except Exception:
        return []


def _lease() -> dict[str, Any] | None:
    try:
        b = gpu_lease.read_lease(gpu_lease.DEFAULT_DIR)
    except Exception:
        return None
    if not b or b.get("bail_jusqu_a", 0) < time.time():
        return None
    return {"owner": b.get("proprietaire"), "reason": b.get("motif"), "since": b.get("acquis_a")}


# 15/12 (the owner: « ça manque de jauges pour montrer à quel point la CG est occupée par un modèle, par un jeu etc. »): the
# share of the card each program takes. nvidia-smi says « N/A » per process on Windows; the Windows counters « GPU Process
# Memory » and « GPU Engine » give it, but take several seconds: read in the background every 15 s, never in a request.
_PS = r"""
$ErrorActionPreference='SilentlyContinue'
# only the card itself: the busiest adapter (the processor's integrated chip has its own counters)
$a=(Get-Counter '\GPU Adapter Memory(*)\Dedicated Usage').CounterSamples | Sort-Object CookedValue -Descending | Select-Object -First 1
$id=$a.InstanceName
$m=(Get-Counter '\GPU Process Memory(*)\Dedicated Usage').CounterSamples | ? {$_.CookedValue -gt 50MB -and $_.InstanceName -like "*$id*"} | % { '{0} {1}' -f ($_.InstanceName -replace '^pid_(\d+)_.*','$1'), [int]($_.CookedValue/1MB) }
$u=(Get-Counter '\GPU Engine(*)\Utilization Percentage').CounterSamples | ? {$_.CookedValue -gt 0.5 -and $_.InstanceName -like "*$id*"} | % { '{0} {1}' -f ($_.InstanceName -replace '^pid_(\d+)_.*','$1'), [math]::Round($_.CookedValue,1) }
'M'; $m; 'U'; $u
"""
_procs: dict[str, Any] = {"at": 0.0, "list": []}
_procs_thread: list[Any] = []
FRIENDLY = {"dwm": "Windows (affichage)", "llama-server": "Ollama", "ollama": "Ollama", "chrome": "Chrome", "msedge": "Edge",
            "msedgewebview2": "Edge WebView", "discord": "Discord", "steam": "Steam", "steamwebhelper": "Steam", "explorer": "Explorateur Windows",
            "claude": "Claude", "spotify": "Spotify", "obs64": "OBS"}


def _name(pid: int) -> tuple[str, str]:
    """(label, kind) of a process: kind is model, comfy, system or app (a game or any other application)."""
    try:
        import psutil

        p = psutil.Process(pid)
        exe = p.name().rsplit(".", 1)[0]
        cmd = " ".join(p.cmdline()[:4]).lower() if exe.lower().startswith("python") else ""
    except Exception:
        return f"programme {pid}", "app"
    low = exe.lower()
    if low in ("llama-server", "ollama", "ollama_llama_server"):
        return "Ollama", "model"
    if "comfyui" in cmd or ("main.py" in cmd and "--port" in cmd):
        return "ComfyUI", "comfy"
    if low.startswith("python"):
        return "Python (" + (cmd.split("\\")[-1][:40] or "script") + ")", "app"
    if low in ("dwm", "explorer", "shellhost", "searchhost", "textinputhost", "startmenuexperiencehost", "shellexperiencehost"):
        return FRIENDLY.get(low, exe), "system"
    return FRIENDLY.get(low, exe), "app"


def _read_procs() -> list[dict[str, Any]]:
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS],
            capture_output=True, text=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except Exception:
        return []
    mem: dict[int, int] = {}
    use: dict[int, float] = collections.defaultdict(float)
    part = ""
    for line in out.splitlines():
        line = line.strip()
        if line in ("M", "U"):
            part = line
            continue
        try:
            pid_s, v = line.split()
            pid, val = int(pid_s), float(v.replace(",", "."))
        except ValueError:
            continue
        if part == "M":
            mem[pid] = mem.get(pid, 0) + int(val)
        elif part == "U":
            use[pid] += val
    rows: dict[str, dict[str, Any]] = {}
    for pid in set(mem) | set(use):
        label, kind = _name(pid)
        r = rows.setdefault(label, {"name": label, "kind": kind, "vram_mb": 0, "util": 0.0})
        r["vram_mb"] += mem.get(pid, 0)
        r["util"] = min(100.0, r["util"] + use.get(pid, 0.0))
    return sorted(rows.values(), key=lambda r: (-r["vram_mb"], -r["util"]))


def _procs_loop() -> None:
    while True:
        _procs["list"], _procs["at"] = _read_procs(), time.time()
        time.sleep(15)


def gpu_programs() -> list[dict[str, Any]]:
    """Per program: memory taken on the card (Mo) and compute use (%), refreshed in the background."""
    if os.name != "nt":
        return []
    if not _procs_thread:
        import threading

        t = threading.Thread(target=_procs_loop, name="gpu-programs", daemon=True)
        _procs_thread.append(t)
        t.start()
    return _procs["list"] if time.time() - _procs["at"] < 120 else []


def fit_to_card(programs: list[dict[str, Any]], used_mb: int | None) -> list[dict[str, Any]]:
    """16/12 (the owner: « edge à 248 Go » on a 16 GB card): the Windows per-process counter sometimes returns nonsense, and
    counts memory shared between processes several times. A reading above what the card holds is unknown (0, shown « — »);
    when the lines still add up to more than the card holds, the model and ComfyUI keep theirs (reliable) and the others
    share what is left."""
    if not used_mb:
        return programs
    rows = [dict(p, vram_mb=p["vram_mb"] if 0 <= p["vram_mb"] <= used_mb else 0) for p in programs]
    big = sum(p["vram_mb"] for p in rows if p["kind"] in ("model", "comfy"))
    rest = sum(p["vram_mb"] for p in rows) - big
    if big + rest > used_mb:
        for p in rows:
            if p["kind"] in ("model", "comfy"):
                # `big` peut être nul (aucun modèle lu, compteurs Windows fantaisistes) : sans ce
                # garde, la vue d'ensemble tombait en ZeroDivisionError à la place d'afficher « — ».
                if big:
                    p["vram_mb"] = int(p["vram_mb"] * min(1.0, used_mb / big))
            elif rest:
                p["vram_mb"] = int(p["vram_mb"] * max(0, used_mb - big) / rest)
    return sorted(rows, key=lambda r: (-r["vram_mb"], -r["util"]))


def gpu() -> dict[str, Any]:
    d = _cached("gpu", 8, lambda: {"card": _nvidia(), "models": _ollama(), "lease": _lease()})
    return d | {"programs": fit_to_card(gpu_programs(), (d.get("card") or {}).get("used_mb"))}
