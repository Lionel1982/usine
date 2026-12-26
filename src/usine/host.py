"""Sharing the machine with Studio Creation (and anything else that uses the GPU).

Ported from the old factory: studio_occupe / attendre_studio / liberer_gpu / liberer_comfy / assurer_comfy
(usine.py), the Ollama guard (garde_ollama.py, plan G) and lier_enfants / executer / pause_demandee
(fiabilite.py). Rules kept:
  - the Studio has priority: while ComfyUI has work queued or running, the factory starts no GPU work and
    unloads its Ollama models (once per episode), then resumes by itself;
  - with the shared GPU lease enabled (gpu_lease_dir), every generation holds the lease as "usine",
    renewed every 15 s and released even if the caller dies; a Studio priority request or a lease held by
    someone else refuses the call and unloads Ollama once for that request/lease;
  - ComfyUI unreachable counts as free; ComfyUI is started if needed, never restarted, and survives the
    factory (CREATE_BREAKAWAY_FROM_JOB);
  - a PAUSE file in the factory home: finish the current work, take nothing new, free the GPU;
  - every child process dies with the factory (Windows job object), a timed-out command loses its whole
    process tree.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from . import drain, gpu_lease
from . import pause as PM

log = logging.getLogger(__name__)

RENEW_S = 15
SHORT_S = 3
COMFY_GRACE_S = 180  # 15/12: ComfyUI counts as busy this long after its last job (the gap between two shots of a video)

# 15/12 (the owner: « hier soir mon ordi ramait énormément, Ollama et ComfyUI tournaient en même temps »): how many Ollama
# generations / developer runs are holding the card right now, in this process (engine and code loops share it). A factory
# media waits for 0 before it unloads Ollama, otherwise Aider, already running, reloads its model while Wan fills the card.
_active_lock = threading.Lock()
_active = 0
# 15/12: the code factory (Aider) and a special request used the card at once: Ollama reloaded the model at each switch
# (11 times in half an hour, calls waiting 8 min) and crashed with "CUDA error". One Ollama user at a time.
_card = threading.RLock()
_holders: list[str] = []
_owners: list[str] = []  # name of the thread of each holder


# 16/12 (a request of the owner's waited behind the ticket writer, call after call): what a person asked for goes first. The
# code factory takes the card between two of its calls only when no special request wants it.
_special_waiting = 0
_special_wanted_until = 0.0
_holds: list[dict] = []  # one entry per holder: label, thread, since, job, stopped, pid
_jobs = threading.local()
_code_hold_file: Path | None = None  # « Arrêter » on the code factory: it does not take the card again while this file exists
BACKGROUND_PHASES = ("rédacteur", "planificateur")  # ticket preparation: interrupted at once for a request of a person


KILL_AGAIN_S = 3.0

# 16/12 (direct requests of applications, usine/preempt.py): how long each kind of generation usually holds the card, and
# the media tickets asked to give their place, {ticket_id: (not before this time, reason)}
_usual: dict[tuple[str, str], list[float]] = {}
_cuts: dict[str, tuple[float, str]] = {}


def usual_hold(role: str, model: str) -> float | None:
    """Median seconds of the last generations of this role on this model, None before the first one."""
    with _active_lock:
        v = sorted(_usual.get((role or "", model or ""), []))
    return v[len(v) // 2] if v else None


def _note_hold(entry: dict) -> None:
    key = (str(entry["job"].get("role") or ""), str(entry["job"].get("model") or ""))
    v = _usual.setdefault(key, [])
    v.append(time.time() - entry["since"])
    del v[:-20]


def request_cut(ticket_id: str, reason: str, wait_s: float = 0.0) -> None:
    with _active_lock:
        _cuts[ticket_id] = (time.monotonic() + wait_s, reason)


def clear_cut(ticket_id: str) -> None:
    with _active_lock:
        _cuts.pop(ticket_id, None)


def cut_due(ticket_id: str, boundary: bool = False) -> str | None:
    """The reason to stop now, or None. boundary: between two generations nothing is lost, so no need to wait more."""
    with _active_lock:
        x = _cuts.get(ticket_id)
    return x[1] if x and (boundary or time.monotonic() >= x[0]) else None


class CardStopped(BaseException):
    """The work on the card was interrupted on purpose (button, restart, a request passing first). A BaseException so that
    no « except Exception » counts it as a failure of the model or of the ticket."""


@contextmanager
def job(**info):
    """What the current thread is about to ask the card for (shown on the dashboard)."""
    old = getattr(_jobs, "info", {})
    _jobs.info = {**old, **{k: v for k, v in info.items() if v}}
    try:
        yield
    finally:
        _jobs.info = old


def set_code_hold_file(path) -> None:
    global _code_hold_file
    _code_hold_file = Path(path) if path else None


def code_held() -> bool:
    return _code_hold_file is not None and _code_hold_file.exists()


def hold_code(stop: bool) -> None:
    if _code_hold_file is None:
        return
    if stop:
        _code_hold_file.write_text("usine de code arrêtée depuis le tableau de bord\n", encoding="utf-8")
    else:
        _code_hold_file.unlink(missing_ok=True)


def card_info() -> dict | None:
    with _active_lock:
        if not _holds:
            return None
        x = _holds[0]
        return {**x["job"], "owner": "code" if x["thread"] == "ticket-loop" else "special", "label": x["label"],
                "since": x["since"], "stopping": bool(x["stopped"])}


def _kill_runners() -> None:
    """The only way to stop a generation whatever asked for it: end Ollama's model runner (it starts again at the next call)."""
    try:
        import psutil

        for p in psutil.process_iter(["name"]):
            if (p.info.get("name") or "").lower().startswith(("llama-server", "ollama_llama_server")):
                p.kill()
    except Exception:
        log.warning("model runner not stopped", exc_info=True)


def stop_card(reason: str) -> dict | None:
    """Interrupts what holds the card. The holder gets CardStopped when it gives the card back."""
    with _active_lock:
        if not _holds or _holds[0]["stopped"]:
            return None
        x = _holds[0]
        x["stopped"] = reason
        pid = x.get("pid")
    info = card_info()
    if pid:
        kill_tree(pid)
    _kill_runners()
    threading.Thread(target=_insist, args=(x,), daemon=True).start()
    return info


def _insist(entry: dict) -> None:
    """16/12: a runner killed while it was still loading is started again by Ollama for the same request, and the work
    went on for ten minutes behind « arrêt en cours ». Kill again until the card is really given back."""
    while True:
        time.sleep(KILL_AGAIN_S)
        with _active_lock:
            if not any(h is entry for h in _holds):
                return
        _kill_runners()


def preempt_background(reason: str) -> bool:
    with _active_lock:
        busy = bool(_holds) and str(_holds[0]["job"].get("role", "")).startswith(BACKGROUND_PHASES) and _holds[0]["thread"] == "ticket-loop"
    return bool(busy and stop_card(reason))


def want_card(seconds: float = 60) -> None:
    """A special request waits for the card without blocking a thread (the orchestrator holds its task back)."""
    global _special_wanted_until
    _special_wanted_until = time.monotonic() + seconds
    if seconds > 0:
        preempt_background("une demande passe avant")


def _special_first() -> bool:
    with _active_lock:
        return _special_waiting > 0 or time.monotonic() < _special_wanted_until


@contextmanager
def _take_card():
    global _special_waiting, _special_wanted_until
    name = threading.current_thread().name
    if name == "ticket-loop":
        while name not in _owners and (_special_first() or code_held()):
            if drain.requested.is_set():
                raise CardStopped("redémarrage")
            time.sleep(1)
        with _card:
            yield
        return
    with _active_lock:
        _special_waiting += 1
    preempt_background("une demande passe avant")
    got = False
    try:
        with _card:
            with _active_lock:
                _special_waiting -= 1
                _special_wanted_until = 0.0
            got = True
            yield
    finally:
        if not got:
            with _active_lock:
                _special_waiting -= 1


def card_user() -> str | None:
    """Who generates on the card right now: "code" (the ticket loop), "special" (a special request) or None."""
    with _active_lock:
        if not _holders:
            return None
        return "code" if _owners[0] == "ticket-loop" else "special"


def card_holder() -> str | None:
    """Label of the work that holds the card for Ollama, else None."""
    with _active_lock:
        return _holders[0] if _holders else None


def ollama_actif() -> int:
    with _active_lock:
        return _active


def wait_ollama_idle(timeout_s: float, tick=None, every_s: float = 5) -> bool:
    """True once no Ollama work holds the card (at most timeout_s)."""
    end = time.monotonic() + timeout_s
    while ollama_actif():
        if time.monotonic() >= end:
            return False
        if tick:
            tick()
        time.sleep(every_s)
    return True


class GpuRefused(Exception):
    """The GPU is reserved by someone else right now (retry later)."""


def _get_json(url: str, timeout: float = SHORT_S) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def _post_json(url: str, body: dict, timeout: float = 60) -> None:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        r.read()


def _factory_media() -> dict | None:
    """The factory itself is making an image / a video in ComfyUI (marker written by builtins/comfy.py): the code loops
    wait, and say why, instead of reading it as « le Studio génère »."""
    try:
        from .builtins import comfy as comfy_media

        return comfy_media.busy()
    except Exception:
        return None


def _media_reason(d: dict) -> str:
    from .builtins import comfy as comfy_media

    return comfy_media.busy_reason(d)


class GpuGate:
    def __init__(
        self, ollama_url: str, comfy_url: str | None = "http://127.0.0.1:8188", lease_dir: str | None = None, owner: str = "usine"
    ):
        self.ollama = ollama_url.rstrip("/")
        self.comfy = comfy_url.rstrip("/") if comfy_url else None
        self.lease_dir = lease_dir
        self.owner = owner
        self._unloaded: set[str] = set()
        self._lock = threading.Lock()
        self._comfy_proc = None  # only a ComfyUI process started by this gate is ours to stop
        if lease_dir:
            os.makedirs(lease_dir, exist_ok=True)

    # ---------------------------------------------------------------- probes

    def comfy_busy(self) -> bool:
        """The Studio (or the owner) is generating in ComfyUI. Unreachable = free.
        15/12: also busy for COMFY_GRACE_S after its last job. Between two shots of a video the queue is empty for a few
        seconds: the code loop started Aider there, its model (13 to 18 Go) loaded while Wan held the card, and the PC
        crawled (14/12, 21:31 to 22:21, until Ollama itself refused the connection)."""
        if not self.comfy:
            return False
        try:
            q = _get_json(self.comfy + "/queue")
            if q.get("queue_running") or q.get("queue_pending"):
                return True
        except Exception:
            return False
        last = self.comfy_last_job()
        if not (last and time.time() - last < COMFY_GRACE_S):
            return False
        # 23/12 (Opus 5.6 analysis): the grace protects against a FOREIGN job (Studio, the owner). When the last job is one of
        # the factory's own (client_id "usine"), the next step may start at once: between two shots of a video the media
        # marker (_factory_media) already holds the card. 343 runs were refused for this, 2.9 h lost.
        return self.comfy_last_client() != "usine"

    def comfy_last_client(self) -> str | None:
        """client_id of ComfyUI's most recent job, from its history; None if unknown (then the grace applies)."""
        try:
            h = _get_json(self.comfy + "/history?max_items=1")
        except Exception:
            return None
        best, who = -1.0, None
        for v in (h or {}).values():
            if not isinstance(v, dict):
                continue
            ts = [
                float(m[1].get("timestamp") or 0)
                for m in (v.get("status") or {}).get("messages") or []
                if isinstance(m, list) and len(m) > 1 and isinstance(m[1], dict)
            ]
            try:
                client = (v["prompt"][3] or {}).get("client_id")
            except (KeyError, IndexError, TypeError, AttributeError):
                client = None
            if ts and max(ts) > best:
                best, who = max(ts), client
        return who

    def comfy_queued(self) -> bool:
        if not self.comfy:
            return False
        try:
            q = _get_json(self.comfy + "/queue")
        except Exception:
            return False
        return bool(q.get("queue_running") or q.get("queue_pending"))

    def comfy_last_job(self) -> float | None:
        """When ComfyUI last finished (or started) a job, from its history; None if unknown."""
        try:
            h = _get_json(self.comfy + "/history?max_items=1")
        except Exception:
            return None
        ts = [
            float(m[1].get("timestamp") or 0) / 1000
            for v in (h or {}).values()
            for m in ((v or {}).get("status") or {}).get("messages") or []
            if isinstance(m, list) and len(m) > 1 and isinstance(m[1], dict)
        ]
        return max(ts) if ts else None

    def blocked(self, direct: bool = False) -> tuple[str, str] | None:
        """(key, human reason) if GPU work must not start now, else None. Unloads Ollama once per
        Studio request / foreign lease, like the old guard."""
        if PM.active():  # 19/12: global pause, nothing may start on the card
            return "pause_globale", "pause globale de l'usine"
        if self.lease_dir:
            req = gpu_lease.active_request(self.lease_dir)
            if req and req.get("proprietaire") != self.owner:
                key = "demande:" + str(req.get("jeton"))
                return key, f"carte demandée en priorité par {req.get('proprietaire')} ({req.get('motif')})"
            b = gpu_lease.read_lease(self.lease_dir)
            if b and b.get("proprietaire") not in (None, self.owner) and not gpu_lease._orphaned(b, time.time(), gpu_lease.process_alive):
                return "bail:" + str(b.get("jeton")), f"carte tenue par {b.get('proprietaire')} ({b.get('motif')})"
        media = _factory_media()
        if media:
            return "media:" + str(media.get("ticket_id")), _media_reason(media)
        if self.comfy_queued() if direct else self.comfy_busy():  # a direct request does not sit out the 3 min grace
            return "comfy", "le Studio génère (file ComfyUI occupée)"
        return None

    # ---------------------------------------------------------------- actions

    def unload_ollama(self) -> list[str]:
        """Unload every model Ollama holds (keep_alive 0). Errors are logged, never raised."""
        names: list[str] = []
        try:
            for m in _get_json(self.ollama + "/api/ps", timeout=10).get("models") or []:
                name = m.get("name") or m.get("model")
                if name:
                    _post_json(self.ollama + "/api/generate", {"model": name, "keep_alive": 0})
                    names.append(name)
        except Exception as e:
            log.warning("unload_ollama: %s", e)
        return names

    def unload_once(self, key: str) -> bool:
        """Unload in the background, once per key (a Studio request, a foreign lease, a ComfyUI episode)."""
        with self._lock:
            if key in self._unloaded:
                return False
            self._unloaded.add(key)
        threading.Thread(target=self.unload_ollama, daemon=True).start()
        return True

    def episode_over(self, key: str = "comfy") -> None:
        with self._lock:
            self._unloaded.discard(key)

    def free_comfy(self) -> None:
        """After a GPU control: ComfyUI unloads its models to leave memory to the code models."""
        if not self.comfy:
            return
        try:
            _post_json(self.comfy + "/free", {"unload_models": True, "free_memory": True}, timeout=30)
        except Exception:
            pass

    def ensure_comfy(self, python: str = r"<COMFYUI_DIR>\venv\Scripts\python.exe", cwd: str = r"<COMFYUI_DIR>", wait_s: int = 360) -> bool:
        """ComfyUI must run for a GPU control: started if it does not answer (same command as the Studio),
        never restarted; it survives the factory."""
        if not self.comfy:
            return False
        if PM.active():  # 19/12: global pause, ComfyUI is not started (nor its models loaded)
            return False

        def ok() -> bool:
            try:
                _get_json(self.comfy + "/system_stats", timeout=5)
                return True
            except Exception:
                return False

        if ok():
            return True
        for flags in (0x00000008 | 0x00000200 | 0x01000000, 0x00000008 | 0x00000200):  # DETACHED | NEW_GROUP | BREAKAWAY
            try:
                self._comfy_proc = subprocess.Popen(
                    [python, "main.py", "--listen", "127.0.0.1", "--port", self.comfy.rsplit(":", 1)[-1]],
                    cwd=cwd,
                    creationflags=flags if os.name == "nt" else 0,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env={**os.environ, "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True", "PYTHONIOENCODING": "utf-8"},
                )
                break
            except OSError:
                continue
        end = time.monotonic() + wait_s
        while time.monotonic() < end:
            time.sleep(4)
            if ok():
                return True
        return False

    def shutdown_comfy_if_owned(self) -> bool:
        """Stop the ComfyUI server started for a media step, never an externally managed one.

        ComfyUI is an on-demand worker: it must not keep 6 GB of host memory and the GPU card forever after its run.
        """
        proc = getattr(self, "_comfy_proc", None)
        if proc is None or proc.poll() is not None:
            self._comfy_proc = None
            return False
        try:
            from .adapters.subprocess_cmd import kill_tree

            kill_tree(proc.pid)
        finally:
            self._comfy_proc = None
        return True

    # ---------------------------------------------------------------- one generation

    def enter(self, label: str) -> str | None:
        """Checks before a generation; returns the lease token (None when the lease is disabled).
        Raises GpuRefused with the reason. 19/12: the global pause stops the call at once (CardStopped: not an attempt, not a failure)."""
        if PM.active():
            raise CardStopped("pause globale : la carte graphique reste libre")
        if self.lease_dir:
            req = gpu_lease.active_request(self.lease_dir)
            if req and req.get("proprietaire") != self.owner:
                self.unload_once("demande:" + str(req.get("jeton")))
                raise GpuRefused(f"GPU réservé : demande de {req.get('proprietaire')} ({req.get('motif')})")
        media = _factory_media()
        if media:
            self.unload_once("media:" + str(media.get("ticket_id")))
            raise GpuRefused("GPU réservé : " + _media_reason(media))
        if self.comfy_busy():
            raise GpuRefused("GPU réservé : file ComfyUI occupée")
        self._free_idle_comfy()
        if not self.lease_dir:
            return None
        token = gpu_lease.acquire(self.lease_dir, self.owner, label)
        if not token:
            b = gpu_lease.read_lease(self.lease_dir) or {}
            if b.get("proprietaire") and b.get("proprietaire") != self.owner:
                self.unload_once("bail:" + str(b.get("jeton")))
            raise GpuRefused(f"GPU réservé : bail tenu par {b.get('proprietaire', '?')} ({b.get('motif', '?')})")
        return token

    def _free_idle_comfy(self) -> None:
        """15/12: ComfyUI idle but still holding its models (Wan 2.2, Qwen: most of the card) when a code model is about to
        load: ask it to unload them, once per idle period, so Ollama does not spill into the PC's memory."""
        if not self.comfy:
            return
        last = self.comfy_last_job()
        key = f"comfy_idle:{int(last or 0)}"
        with self._lock:
            if key in self._unloaded:
                return
            self._unloaded.add(key)
        self.free_comfy()

    @contextmanager
    def hold(self, label: str):
        """with gate.hold("generate qwen3-coder:30b"): ... (lease renewed every 15 s, always released)."""
        global _active
        with _take_card():  # waits for the current user; the checks of enter() are then fresh
            token = self.enter(label)
            with _active_lock:
                _active += 1
                _holders.append(label)
                _owners.append(threading.current_thread().name)
                entry = {"label": label, "thread": threading.current_thread().name, "since": time.time(),
                         "job": dict(getattr(_jobs, "info", {})), "stopped": None, "pid": None}
                _holds.append(entry)
            try:
                yield from self._held(token)
            finally:
                with _active_lock:
                    _active -= 1
                    _holders.pop()
                    _owners.pop()
                    _holds.remove(entry)
                    if not entry["stopped"]:
                        _note_hold(entry)
                if entry["stopped"]:
                    raise CardStopped(entry["stopped"])

    def _held(self, token):
        if token is None:
            yield
            return
        done = threading.Event()

        def renew():
            while not done.wait(RENEW_S):
                if not gpu_lease.renew(self.lease_dir, token):
                    log.warning("lease renewal refused for %s", token[:8])

        threading.Thread(target=renew, daemon=True).start()
        try:
            yield
        finally:
            done.set()
            gpu_lease.release(self.lease_dir, token)


# -------------------------------------------------------------------- factory process


def pause_requested(home: str | Path) -> bool:
    """A PAUSE file in the factory home: finish the current work, take nothing new."""
    return (Path(home) / "PAUSE").exists()


_JOB = None


def bind_children() -> bool:
    """Every process started by the factory dies with it, even on a crash (Windows job object
    KILL_ON_JOB_CLOSE | BREAKAWAY_OK). Something that must survive (ComfyUI) is started with
    CREATE_BREAKAWAY_FROM_JOB. Returns True when bound."""
    global _JOB
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)

        class BASE(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("R", "W", "O", "RT", "WT", "OT")]

        class EXT(ctypes.Structure):
            _fields_ = [
                ("Base", BASE),
                ("IO", IO),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.GetCurrentProcess.restype = wintypes.HANDLE
        h = k.CreateJobObjectW(None, None)
        if not h:
            return False
        info = EXT()
        info.Base.LimitFlags = 0x2000 | 0x0800  # KILL_ON_JOB_CLOSE | BREAKAWAY_OK
        if not k.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return False
        if not k.AssignProcessToJobObject(h, k.GetCurrentProcess()):
            return False
        _JOB = h  # keep the handle open: closing it (process end) kills the children
        return True
    except Exception:
        return False


def run_command(cmd, cwd, timeout: float, env: dict | None = None, shell: bool | None = None) -> tuple[int, str]:
    """(code, output). Past the timeout the whole process tree is killed (code 124): no grandchild can
    block the factory. No console window on Windows, output decoded as UTF-8 with replacement."""
    shell = isinstance(cmd, str) if shell is None else shell
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    p = subprocess.Popen(
        cmd,
        cwd=cwd,
        shell=shell,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=flags,
        start_new_session=os.name != "nt",
    )
    with _active_lock:  # a program run while holding the card (Aider) is ended by « Arrêter »
        for x in _holds:
            if x["thread"] == threading.current_thread().name:
                x["pid"] = p.pid
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out or ""
    except subprocess.TimeoutExpired:
        kill_tree(p.pid)
        try:
            out, _ = p.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            out = ""
        return 124, (out or "")[-4000:] + f"\ndélai dépassé ({timeout:.0f} s) : arbre de processus tué"


def kill_tree(pid: int) -> None:
    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        if result.returncode != 0:
            # taskkill can be refused by a restricted token or for a process owned by another account. Fall back to
            # psutil so the descendants are still terminated instead of keeping the output pipes open for another
            # 30 seconds. Children go first: the parent must not have time to spawn a replacement.
            try:
                import psutil

                parent = psutil.Process(pid)
                targets = [*parent.children(recursive=True), parent]
            except Exception:
                return
            for target in targets:
                try:
                    target.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            psutil.wait_procs(targets, timeout=5)
        return
    import signal

    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


class SingleInstance:
    """Only one factory loop at a time on this machine: holds a local port (the old factory used 47231;
    this one uses 47232 so both can coexist during the transition)."""

    def __init__(self, port: int = 47232):
        import socket

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: no second bind on the same port
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            self.sock.bind(("127.0.0.1", port))
            self.sock.listen(1)
            self.ok = True
        except OSError:
            self.sock.close()
            self.ok = False
