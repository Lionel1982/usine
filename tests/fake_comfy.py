"""A small HTTP server speaking ComfyUI's API (/system_stats, /object_info, /prompt, /history), used by the media tests:
a SaveImage node writes PNG files into <root>/output (1 for an image graph, 8 frames for a Wan graph)."""

import http.server
import json
import shutil
import subprocess
import threading
from pathlib import Path


def start(tmp_path, fail_if=()):
    root = Path(tmp_path) / "ComfyUI"
    (root / "output").mkdir(parents=True, exist_ok=True)
    png = Path(tmp_path) / "red.png"
    ff = shutil.which("ffmpeg")
    if ff:
        subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=64x64", "-frames:v", "1", str(png)], check=True)
    else:
        png.write_bytes(b"\x89PNG fake")
    hist: dict = {}
    calls: list = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj, code=200):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path == "/system_stats":
                return self._send({"devices": []})
            if self.path.startswith("/object_info/"):
                return self._send({})
            if self.path.startswith("/history/"):
                return self._send(hist)
            self._send({}, 404)

        def do_POST(self):
            if self.path == "/free":
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                return self._send({})
            g = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))["prompt"]
            pid = f"p{len(hist)}"
            kinds = {n["class_type"] for n in g.values()}
            texts = " ".join(str(v) for n in g.values() for v in n["inputs"].values() if isinstance(v, str))
            calls.append(
                (
                    "wan" if "WanFirstLastFrameToVideo" in kinds else "qwen" if "TextEncodeQwenImageEditPlus" in kinds else "workflow",
                    texts,
                    g,
                )
            )
            if any(w in texts for w in fail_if):
                hist[pid] = {"status": {"status_str": "error", "messages": [["execution_error", {"exception_message": "out of memory"}]]}}
                return self._send({"prompt_id": pid})
            save = (
                next(n for n in g.values() if n["class_type"] in ("SaveImage", "SaveGLB"))
                if any(n["class_type"] in ("SaveImage", "SaveGLB") for n in g.values())
                else None
            )
            prefix = (save or {}).get("inputs", {}).get("filename_prefix", "out")
            n = 8 if calls[-1][0] == "wan" else 1
            sub = str(Path(prefix).parent).replace("\\", "/")
            sub = "" if sub == "." else sub
            (root / "output" / sub).mkdir(parents=True, exist_ok=True)
            imgs = []
            for k in range(n):
                fn = f"{Path(prefix).name}_{k + 1:05d}_.png"
                shutil.copyfile(png, root / "output" / sub / fn)
                imgs.append({"filename": fn, "subfolder": sub, "type": "output"})
            hist[pid] = {"status": {"status_str": "success", "completed": True}, "outputs": {"9": {"images": imgs}}}
            self._send({"prompt_id": pid})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, calls, root


def use(monkeypatch, tmp_path, fail_if=()):
    """Points builtins.comfy at the fake server (and its own temp busy marker); returns (server, calls, root)."""
    from usine.builtins import comfy as C

    srv, calls, root = start(tmp_path, fail_if)
    url = f"http://127.0.0.1:{srv.server_port}"
    orig = C.Comfy.__init__

    def init(self, url_=url, root_=str(root)):
        orig(self, url_, root_)

    monkeypatch.setattr(C.Comfy, "__init__", init)
    monkeypatch.setenv("USINE_MEDIA_BUSY", str(Path(tmp_path) / "busy.json"))
    monkeypatch.setattr(C.time, "sleep", lambda s: None)
    return srv, calls, root
