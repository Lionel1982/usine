"""ComfyUI, driven by the factory itself (14/12, the owner: « le studio appelle l'usine mais envoyer quelque chose depuis l'usine ne
devrait pas appeler le studio »).

The factory talks to ComfyUI (<COMFYUI_DIR>, http://127.0.0.1:8188) directly: it starts it if it does not answer (same command as
the Studio, it survives the factory), sends a graph to /prompt, follows /history and copies the files it wrote. The two graphs the
Studio used for its image and animate jobs are taken over here, unchanged (Qwen Image Edit 2511 GGUF + 4-step LoRA, Wan 2.2 I2V
A14B GGUF + lightx2v LoRA), with the same model files. Nothing here calls or starts the Studio.

Progress is shown on the overview: every media run writes <home>/media/<ticket>/progress.json (step, shot N of M, estimated end,
files already made), and while ComfyUI works for the factory a marker (busy_file) tells the code loops why they pause.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import host
from .. import pause as PM
from ..adapters.base import AdapterError, TransientError

COMFY_URL = os.environ.get("USINE_COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
_FACTORY_COMFY_PROCESS = None
COMFY_DIR = os.environ.get("USINE_COMFY_DIR", r"<COMFYUI_DIR>")
BUSY_FRESH_S = 600  # a marker not refreshed for 10 min is stale (the run died)

MODELS = {
    "qwenUnet": "qwen-image-edit-2511-Q4_K_M.gguf",
    "qwenClip": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
    "qwenVae": "qwen_image_vae.safetensors",
    "qwenLora": "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
    "wanHi": "Wan2.2-I2V-A14B-HighNoise-Q4_K_M.gguf",
    "wanLo": "Wan2.2-I2V-A14B-LowNoise-Q4_K_M.gguf",
    "wanLightHi": "wan22_lightx2v_i2v_4steps_HIGH.safetensors",
    "wanLightLo": "wan22_lightx2v_i2v_4steps_LOW.safetensors",
    "t5": "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
    "wanVae": "wan_2.1_vae.safetensors",
}
FORMATS = {"carre": (1024, 1024), "paysage": (1344, 768), "portrait": (768, 1344)}
WAN_NEG = "camera shake, morphing, flicker, color shift, deformed, extra limbs, blurry, text, watermark"
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov", ".mkv", ".glb", ".gltf", ".obj", ".stl", ".fbx", ".ply"}


# ------------------------------------------------------------------ graphs (same as the Studio's server.js)
def qwen_graph(prompt: str, seed: int, steps: int, prefix: str, fmt: str = "carre", images: list[str] | None = None) -> dict:
    lora = steps <= 12
    g: dict[str, Any] = {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": MODELS["qwenUnet"]}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": MODELS["qwenClip"], "type": "qwen_image", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": MODELS["qwenVae"]}},
        "6": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["5" if lora else "1", 0], "shift": 3.0}},
        "7": {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["2", 0], "vae": ["3", 0], "prompt": prompt}},
        "8": {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["2", 0], "vae": ["3", 0], "prompt": ""}},
        "11": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["6", 0],
                "positive": ["7", 0],
                "negative": ["8", 0],
                "latent_image": ["9", 0],
                "seed": seed,
                "steps": steps,
                "cfg": 1.0 if lora else 4.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "12": {"class_type": "VAEDecode", "inputs": {"samples": ["11", 0], "vae": ["3", 0]}},
        "13": {"class_type": "SaveImage", "inputs": {"images": ["12", 0], "filename_prefix": prefix}},
    }
    if lora:
        g["5"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["1", 0], "lora_name": MODELS["qwenLora"], "strength_model": 1.0},
        }
    images = (images or [])[:3]
    for i, name in enumerate(images):
        a, b = str(20 + i * 2), str(21 + i * 2)
        g[a] = {"class_type": "LoadImage", "inputs": {"image": name}}
        g[b] = {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": [a, 0], "upscale_method": "lanczos", "megapixels": 1.0}}
        g["7"]["inputs"][f"image{i + 1}"] = [b, 0]
        g["8"]["inputs"][f"image{i + 1}"] = [b, 0]
    if images:
        g["9"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["21", 0], "vae": ["3", 0]}}
    else:
        w, h = FORMATS.get(fmt, FORMATS["carre"])
        g["9"] = {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}}
    return g


def wan_size(w: int, h: int, res: int = 704) -> tuple[int, int]:
    """The Studio's animate size: about res*res pixels, multiples of 16, the image's ratio (1344x768 -> 928x528)."""
    r = w / h
    H = round(((res * res) / r) ** 0.5 / 16) * 16
    return round(H * r / 16) * 16, H


def wan_length(seconds: float) -> int:
    s = max(1.0, min(float(seconds), 5.0))
    return 4 * round(s * 16 / 4) + 1


def wan_i2v_graph(prompt: str, start: str, W: int, H: int, length: int, seed: int, fast: bool, prefix: str, end: str | None = None) -> dict:
    steps, cfg = (4, 1.0) if fast else (20, 3.5)
    half = steps // 2
    g: dict[str, Any] = {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": MODELS["wanHi"]}},
        "2": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": MODELS["wanLo"]}},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": MODELS["t5"], "type": "wan", "device": "default"}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": MODELS["wanVae"]}},
        "5": {"class_type": "LoadImage", "inputs": {"image": start}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["3", 0]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": WAN_NEG, "clip": ["3", 0]}},
        "8": {
            "class_type": "WanFirstLastFrameToVideo",
            "inputs": {
                "positive": ["6", 0],
                "negative": ["7", 0],
                "vae": ["4", 0],
                "width": W,
                "height": H,
                "length": length,
                "batch_size": 1,
                "start_image": ["5", 0],
            },
        },
        "9": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["20" if fast else "1", 0], "shift": 8.0}},
        "10": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["21" if fast else "2", 0], "shift": 8.0}},
        "11": {
            "class_type": "KSamplerAdvanced",
            "inputs": {
                "model": ["9", 0],
                "add_noise": "enable",
                "noise_seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["8", 0],
                "negative": ["8", 1],
                "latent_image": ["8", 2],
                "start_at_step": 0,
                "end_at_step": half,
                "return_with_leftover_noise": "enable",
            },
        },
        "12": {
            "class_type": "KSamplerAdvanced",
            "inputs": {
                "model": ["10", 0],
                "add_noise": "disable",
                "noise_seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["8", 0],
                "negative": ["8", 1],
                "latent_image": ["11", 0],
                "start_at_step": half,
                "end_at_step": 10000,
                "return_with_leftover_noise": "disable",
            },
        },
        "13": {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["4", 0]}},
        "14": {"class_type": "SaveImage", "inputs": {"images": ["13", 0], "filename_prefix": prefix}},
    }
    if end:
        g["15"] = {"class_type": "LoadImage", "inputs": {"image": end}}
        g["8"]["inputs"]["end_image"] = ["15", 0]
    if fast:
        g["20"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["1", 0], "lora_name": MODELS["wanLightHi"], "strength_model": 1.0},
        }
        g["21"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["2", 0], "lora_name": MODELS["wanLightLo"], "strength_model": 1.0},
        }
    return g


def output_files(entry: dict, out_dir: str | Path) -> list[Path]:
    """Every file a finished prompt wrote (images, gifs, videos, 3D models), as in the Studio's fichiersSortie."""
    seen: list[Path] = []
    for node_out in (entry.get("outputs") or {}).values():
        if not isinstance(node_out, dict):
            continue
        for arr in node_out.values():
            if not isinstance(arr, list):
                continue
            for it in arr:
                if not isinstance(it, dict) or it.get("type") != "output" or not it.get("filename"):
                    continue
                if Path(it["filename"]).suffix.lower() not in MEDIA_EXT:
                    continue
                p = Path(out_dir) / (it.get("subfolder") or "") / it["filename"]
                if p not in seen:
                    seen.append(p)
    return seen


# ------------------------------------------------------------------ the client
class Comfy:
    def __init__(self, url: str = COMFY_URL, root: str = COMFY_DIR):
        self.url = url.rstrip("/")
        self.root = Path(root)
        self._schemas: dict[str, Any] = {}
        self.ticket_id = ""  # set by the caller: a direct request may ask this ticket to give its place

    def _get(self, path: str, timeout: float = 10) -> Any:
        with urllib.request.urlopen(self.url + path, timeout=timeout) as r:
            return json.loads(r.read() or b"null")

    def _post(self, path: str, body: Any, timeout: float = 60) -> Any:
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                b = r.read()
        except urllib.error.HTTPError as e:
            raise AdapterError(f"ComfyUI refused the workflow: {e.read().decode(errors='replace')[:700]}") from e
        try:
            return json.loads(b or b"null")
        except ValueError:
            return None

    def free(self) -> None:
        """Asks ComfyUI to drop its models from the card (the vision expert needs the room). Best effort."""
        try:
            self._post("/free", {"unload_models": True, "free_memory": True}, timeout=20)
        except Exception:  # noqa: BLE001
            pass

    def shutdown_if_owned(self) -> bool:
        """Stop only the ComfyUI process started by this factory process.

        An externally managed ComfyUI is never touched. This prevents a failed
        media run from leaving a factory-owned GPU service alive indefinitely.
        """
        global _FACTORY_COMFY_PROCESS
        proc = _FACTORY_COMFY_PROCESS
        if proc is None or proc.poll() is not None:
            _FACTORY_COMFY_PROCESS = None
            return False
        try:
            from ..adapters.subprocess_cmd import kill_tree
            kill_tree(proc.pid)
        finally:
            _FACTORY_COMFY_PROCESS = None
        return True

    def listening_pids(self) -> list[int]:
        """25/12 (the owner): pids of the processes listening on ComfyUI's port, whoever started it (the factory, the Studio, a terminal)."""
        import psutil

        port = int(self.url.rsplit(":", 1)[-1].split("/")[0])
        pids: set[int] = set()
        for c in psutil.net_connections(kind="tcp"):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
                pids.add(c.pid)
        return sorted(pids)

    def stop_server(self, wait_s: int = 30) -> list[int]:
        """Stops the ComfyUI server (its whole process tree) and waits until the port answers no more. Returns the pids stopped."""
        import psutil

        pids = self.listening_pids()
        for pid in pids:
            host.kill_tree(pid)
        end = time.monotonic() + wait_s
        while time.monotonic() < end and (self.alive() or any(psutil.pid_exists(p) for p in pids)):
            time.sleep(1)
        if self.alive():
            raise TransientError(f"ComfyUI still answers after {wait_s} s ({pids or 'no pid found on its port'})")
        return pids

    def restart(self, gate: Any = None, wait_s: int = 300) -> dict[str, Any]:
        """Stop then start ComfyUI again (same command as ensure). A running or queued calculation is lost."""
        stopped = self.stop_server() if self.alive() else []
        self.ensure(gate=gate, wait_s=wait_s)
        return {"stopped": stopped, "alive": self.alive()}

    def alive(self) -> bool:
        try:
            self._get("/system_stats", timeout=3)
            return True
        except Exception:
            return False

    def ensure(self, gate: Any = None, log: Callable[[str], None] = print, wait_s: int = 360) -> None:
        """ComfyUI answers, else it is started (same command as the Studio, outside the factory's job object)."""
        if self.alive():
            return
        PM.guard("ComfyUI")  # 19/12: global pause, ComfyUI is not started
        log("ComfyUI does not answer: starting it")
        if gate is not None and getattr(gate, "comfy", None):
            if gate.ensure_comfy(python=str(self.root / "venv" / "Scripts" / "python.exe"), cwd=str(self.root), wait_s=wait_s):
                return
            raise TransientError(f"ComfyUI did not start within {wait_s} s ({self.root})")
        import subprocess

        py = self.root / "venv" / "Scripts" / "python.exe"
        if not (self.root / "main.py").exists():
            raise AdapterError(f"ComfyUI is not installed in {self.root}")
        flags = (0x00000008 | 0x00000200 | 0x01000000) if os.name == "nt" else 0
        global _FACTORY_COMFY_PROCESS
        _FACTORY_COMFY_PROCESS = subprocess.Popen(
            [str(py if py.exists() else "python"), "main.py", "--listen", "127.0.0.1", "--port", self.url.rsplit(":", 1)[-1]],
            cwd=str(self.root),
            creationflags=flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True", "PYTHONIOENCODING": "utf-8"},
        )
        end = time.monotonic() + wait_s
        while time.monotonic() < end:
            time.sleep(4)
            if self.alive():
                return
        raise TransientError(f"ComfyUI did not start within {wait_s} s ({self.root})")

    def fill_defaults(self, g: dict) -> dict:
        """Required inputs missing from a graph get their default (robust to ComfyUI versions), like the Studio."""
        for n in g.values():
            ct = n["class_type"]
            if ct not in self._schemas:
                try:
                    self._schemas[ct] = (self._get("/object_info/" + urllib.request.quote(ct), timeout=15) or {}).get(ct)
                except Exception:
                    self._schemas[ct] = None
            s = self._schemas[ct]
            if s is None:
                continue  # unknown here: ComfyUI's own answer will name it
            for k, spec in ((s.get("input") or {}).get("required") or {}).items():
                if k in n["inputs"] or not isinstance(spec, list) or not spec:
                    continue
                if len(spec) > 1 and isinstance(spec[1], dict) and "default" in spec[1]:
                    n["inputs"][k] = spec[1]["default"]
                elif isinstance(spec[0], list) and spec[0]:
                    n["inputs"][k] = spec[0][0]
        return g

    def to_input(self, src: str | Path, name: str) -> str:
        """Copies a file into ComfyUI/input/usine/ (ComfyUI only reads that folder); returns the name a LoadImage takes."""
        d = self.root / "input" / "usine"
        d.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, d / name)
        return f"usine/{name}"

    def run(self, graph: dict, deadline_s: float, tick: Callable[[], None] | None = None, poll_s: float = 2) -> dict:
        """Queues the graph and waits for it; returns ComfyUI's history entry. tick() is called at every poll."""
        PM.guard("ComfyUI")  # 19/12: global pause, no graph is sent
        self._give_place(boundary=True)
        self.drop_orphans()
        self.fill_defaults(graph)
        r = self._post("/prompt", {"prompt": graph, "client_id": "usine"})
        pid = (r or {}).get("prompt_id")
        if not pid:
            raise AdapterError(f"ComfyUI gave no prompt id: {str(r)[:300]}")
        fails = 0
        end = time.monotonic() + deadline_s
        while True:
            time.sleep(poll_s)
            if tick:
                tick()
            self._give_place(pid)
            if time.monotonic() > end:
                try:
                    self._post("/queue", {"delete": [pid]}, timeout=10)
                    urllib.request.urlopen(urllib.request.Request(self.url + "/interrupt", data=b"", method="POST"), timeout=10)
                except Exception:
                    pass
                raise AdapterError("out of time in ComfyUI")
            try:
                h = self._get("/history/" + pid, timeout=10) or {}
                fails = 0
            except Exception as err:
                fails += 1
                if fails > 30:
                    raise TransientError("ComfyUI stopped answering (crash? memory?)") from err
                continue
            e = h.get(pid)
            if not e:
                continue
            st = e.get("status") or {}
            if st.get("status_str") == "error":
                msg = next((m[1] for m in st.get("messages") or [] if m and m[0] == "execution_error"), {}) or {}
                raise AdapterError("ComfyUI: " + str(msg.get("exception_message") or "execution error")[:500])
            if st.get("completed") is False:
                continue
            return e

    def drop_orphans(self) -> int:
        """18/12 (the owner, vague 16 « hyper longue »): a step cut by a restart leaves its prompt in ComfyUI, which keeps working for
        nobody (here 26 minutes) while the step starts again and queues a second prompt behind it. The factory uses the card for one
        prompt at a time, so any prompt it queued before (client « usine ») that is still there when a new one is sent is an orphan:
        the waiting ones are removed and the running one is interrupted. Best effort; returns how many were dropped."""
        try:
            q = self._get("/queue", timeout=10) or {}
        except Exception:
            return 0

        def mine(item: Any) -> bool:
            try:
                return ((item[3] or {}).get("client_id")) == "usine"
            except (IndexError, TypeError, AttributeError):
                return False

        waiting = [i[1] for i in q.get("queue_pending") or [] if mine(i)]
        running = [i for i in q.get("queue_running") or [] if mine(i)]
        try:
            if waiting:
                self._post("/queue", {"delete": waiting}, timeout=10)
            if running:
                urllib.request.urlopen(urllib.request.Request(self.url + "/interrupt", data=b"", method="POST"), timeout=10)
        except Exception:
            return 0
        return len(waiting) + len(running)

    def clear_all(self) -> dict[str, int]:
        """18/12 (the owner, bouton « Vider ComfyUI »): everything ComfyUI is computing or has waiting is cancelled, whoever sent it
        (the factory, the Studio, the owner's own browser), then its models leave the card. Best effort; returns the counts."""
        q = self._get("/queue", timeout=10) or {}
        waiting = [i[1] for i in q.get("queue_pending") or [] if isinstance(i, (list, tuple)) and len(i) > 1]
        running = len(q.get("queue_running") or [])
        if waiting:
            self._post("/queue", {"delete": waiting}, timeout=10)
        if running:
            urllib.request.urlopen(urllib.request.Request(self.url + "/interrupt", data=b"", method="POST"), timeout=10)
        self.free()
        return {"running": running, "waiting": len(waiting)}

    def _give_place(self, prompt_id: str = "", boundary: bool = False) -> None:
        """Raises CardStopped when a direct request asked for this ticket's place; the running prompt is interrupted.
        What was already written stays: the task goes back to the queue and resumes."""
        reason = host.cut_due(self.ticket_id, boundary) if self.ticket_id else None
        if not reason and PM.active():  # 19/12: global pause: what runs is interrupted at the next poll, the task goes back to the queue
            reason = "pause globale"
        if not reason:
            return
        if prompt_id:
            try:
                self._post("/queue", {"delete": [prompt_id]}, timeout=10)
                urllib.request.urlopen(urllib.request.Request(self.url + "/interrupt", data=b"", method="POST"), timeout=10)
            except Exception:
                pass  # ComfyUI gone: nothing left to interrupt
        raise host.CardStopped(reason)

    def outputs(self, entry: dict) -> list[Path]:
        return output_files(entry, self.root / "output")


def seed() -> int:
    return random.randint(1, 2**31 - 1)


# ------------------------------------------------------------------ progress and the "ComfyUI works for the factory" marker
def busy_file() -> Path:
    return Path(os.environ.get("USINE_MEDIA_BUSY") or os.path.join(tempfile.gettempdir(), "usine_media_en_cours.json"))


def _write(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


class Progress:
    """progress.json next to the media files + the busy marker the code loops read. Every write is best effort."""

    def __init__(self, folder: Path, ticket_id: str, title: str, kind: str, total: int = 1):
        self.file = Path(folder) / "progress.json"
        self.data: dict[str, Any] = {
            "ticket_id": ticket_id,
            "titre": title,
            "sorte": kind,
            "total": total,
            "fait": 0,
            "etape": "préparation",
            "debut": time.time(),
            "maj": time.time(),
            "durees_s": [],
            "fichiers": [],
            "fin_estimee": None,
            "pid": os.getpid(),
            "termine": False,
        }
        try:
            old = json.loads(self.file.read_text(encoding="utf-8"))
            self.data["durees_s"] = list(old.get("durees_s") or [])[-60:]  # earlier shots' times: a better estimate on resume
        except (OSError, ValueError):
            pass

    def step(self, etape: str, fait: int | None = None, comfy: bool = True) -> None:
        if etape != self.data["etape"] or "step_since" not in self.data:
            self.data["step_since"] = time.time()
        self.data["etape"] = etape
        if fait is not None:
            self.data["fait"] = fait
        self.data["maj"] = time.time()
        d = self.data["durees_s"]
        left = self.data["total"] - self.data["fait"]
        self.data["fin_estimee"] = (time.time() + left * (sum(d[-8:]) / len(d[-8:]))) if d and left > 0 else None
        _write(self.file, self.data)
        if comfy:
            _write(
                busy_file(),
                {k: self.data[k] for k in ("ticket_id", "titre", "sorte", "total", "fait", "etape", "maj", "pid", "fin_estimee")},
            )

    def tick(self) -> None:
        now = time.time()
        if now - self.data["maj"] >= 20:
            self.step(self.data["etape"])

    def shot_done(self, seconds: float, files: list[str]) -> None:
        self.data["durees_s"].append(round(seconds, 1))
        self.data["fichiers"] = list(dict.fromkeys(self.data["fichiers"] + files))[-80:]

    def finish(self, etape: str = "terminé") -> None:
        self.data["termine"] = True
        self.step(etape, comfy=False)
        clear_busy(self.data["ticket_id"])


def clear_busy(ticket_id: str | None = None) -> None:
    f = busy_file()
    try:
        if ticket_id is not None and json.loads(f.read_text(encoding="utf-8")).get("ticket_id") != ticket_id:
            return
        f.unlink()
    except (OSError, ValueError):
        pass


def busy(now: float | None = None) -> dict | None:
    """What the factory is making in ComfyUI right now (None if nothing, or the marker is stale / its process died)."""
    try:
        d = json.loads(busy_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (now or time.time()) - float(d.get("maj") or 0) > BUSY_FRESH_S:
        return None
    try:
        import psutil

        if d.get("pid") and not psutil.pid_exists(int(d["pid"])):
            return None
    except ImportError:
        pass
    return d


def busy_reason(d: dict) -> str:
    what = {"video": "une vidéo", "image": "une image", "workflow": "un workflow ComfyUI"}.get(d.get("sorte"), "un média")
    n = f" : plan {min(d.get('fait', 0) + 1, d['total'])} sur {d['total']}" if d.get("sorte") == "video" and d.get("total") else ""
    return f"l'usine fabrique {what} dans ComfyUI ({d.get('titre') or d.get('ticket_id')}{n}, {d.get('etape')})"


def media_progress(home: str | Path, ticket_id: str, since: float) -> dict | None:
    """progress.json in the shape every component reports (tracking.py); None when an earlier step left it."""
    d = read_progress(home, ticket_id)
    if d is None or d.get("maj", 0) < since:
        return None
    end = d.get("fin_estimee")
    left = max(0.0, end - time.time()) if end else None
    return {"done": d.get("fait"), "total": d.get("total"), "step": d.get("etape"), "eta_s": left}


def read_progress(home: str | Path, ticket_id: str) -> dict | None:
    f = Path(home) / "media" / ticket_id / "progress.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    d.pop("durees_s", None)
    d["fichiers"] = [Path(x).name for x in d.get("fichiers") or []][-30:]
    return d
