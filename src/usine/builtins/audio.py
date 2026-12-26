"""audio.sfx, audio.voice, audio.music, audio.inspect: the factory makes sounds, voices and music, and checks what it made.

  audio.sfx    sound effect by synthesis (CPU, no model): explosion, laser, coin, jump, hit, door, footstep, chime, alarm...
  audio.voice  speech by the synthetic voices installed in Windows (« Microsoft Hortense », fr-FR; Zira/David, en-US),
               then the SAME machine's French/English speech recogniser listens to the file: the text must be said.
               engine=clone speaks with the voice of the owner (XTTS-v2, local, from his own recording), only on explicit request.
  audio.music  a piece of music by ACE-Step (local, MIT licence, the card is taken through the normal queue).
  audio.inspect measures any sound file (duration, silence, saturation) and says what is wrong with it.

Every maker refuses its own result when a check fails (empty file, wrong duration, silence, saturation, text not said),
so the loop sees a failure instead of delivering a broken sound. The measures are returned with the file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ..adapters.base import AdapterError, Result, RunContext
from ..contracts import Artifact
from . import audio_measure as M
from . import audio_sfx as S

PS = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_SPEAK = r"""
param($txt, $out, $voice, $rate, $volume)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice($voice)
$s.Rate = [int]$rate
$s.Volume = [int]$volume
$s.SetOutputToWaveFile($out)
$s.Speak([IO.File]::ReadAllText($txt, [Text.Encoding]::UTF8))
$s.Dispose()
"""

_LISTEN = r"""
param($wav, $culture)
Add-Type -AssemblyName System.Speech
$rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine([Globalization.CultureInfo]::GetCultureInfo($culture))
$rec.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
$rec.SetInputToWaveFile($wav)
$parts = @()
while ($true) { $r = $rec.Recognize(); if ($null -eq $r) { break }; $parts += $r.Text }
$rec.Dispose()
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$parts -join ' '
"""

_LISTS = r"""
Add-Type -AssemblyName System.Speech
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$v = (New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() | ForEach-Object { 'V|' + $_.VoiceInfo.Name + '|' + $_.VoiceInfo.Culture.Name }
$r = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() | ForEach-Object { 'R|' + $_.Culture.Name }
$v; $r
"""


def _ps(script: str, workdir: Path, name: str, *args: str, timeout: int = 180) -> subprocess.CompletedProcess:
    f = workdir / name
    f.write_text(script, encoding="utf-8-sig")  # BOM: Windows PowerShell 5 reads the file as UTF-8
    return subprocess.run([*PS, str(f), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, creationflags=NO_WINDOW)


def installed_speech(workdir: Path) -> tuple[dict[str, str], set[str]]:
    """({voice name: culture}, {recogniser cultures}) really installed on this machine."""
    r = _ps(_LISTS, workdir, "speech_lists.ps1", timeout=60)
    voices: dict[str, str] = {}
    recs: set[str] = set()
    for line in r.stdout.splitlines():
        p = line.strip().split("|")
        if p[0] == "V" and len(p) == 3:
            voices[p[1]] = p[2]
        elif p[0] == "R" and len(p) == 2:
            recs.add(p[1])
    return voices, recs


def _param(ctx: RunContext, key: str, default: Any = None) -> Any:
    v = ctx.params.get(key)
    return ctx.inputs.get(key, default) if v is None else v


def _finish(ctx: RunContext, kind: str, path: Path, name: str, expected_s: float | None, extra: dict[str, Any]) -> Result:
    m = M.measure(path, ctx.workdir)
    bad = M.problems(m, kind, expected_s)
    extra_bad = list(extra.pop("problems", []))
    bad += extra_bad
    if bad:
        raise AdapterError(f"audio.{kind}: the sound was refused by the checks: " + "; ".join(bad) + f" [{json.dumps(m)}]")
    art = ctx.save_file(name, path, kind="file", mime="audio/wav" if path.suffix == ".wav" else "audio/mpeg")
    return Result(outputs={"files": [art.id], "audio": m, "verified": True, **extra},
                  log=f"audio.{kind}: {m['duration_s']} s, peak {m['peak']}, {m['rms_dbfs']} dBFS, silence {m['silence_ratio'] * 100:.0f} %")


# ---------------------------------------------------------------- audio.sfx

def sfx(ctx: RunContext) -> Result:
    desc = str(_param(ctx, "description") or ctx.task.title or "")
    name = S.choose(desc, _param(ctx, "kind"))
    if not name:
        raise AdapterError("audio.sfx: no recipe matches " + repr(desc[:80]) + ". This capability synthesises: " + ", ".join(S.RECIPES) +
                           ". For anything else (an animal, a crowd, rain, a creaking door) use audio.sfx_real.")
    secs = _param(ctx, "seconds")
    samples = S.render(name, int(_param(ctx, "seed", 1) or 1), float(secs) if secs else None)
    wav = S.write_wav(ctx.workdir / f"sfx_{name}.wav", samples)
    return _finish(ctx, "sfx", wav, f"result/sfx_{name}.wav", float(secs) if secs else None, {"recipe": name})


# ---------------------------------------------------------------- audio.voice

VOICE_BY_LANG = {"fr": ("fr-FR", ["Microsoft Hortense Desktop"]), "en": ("en-US", ["Microsoft Zira Desktop", "Microsoft David Desktop"])}

# Piper (24/12, the owner's go): a neural voice, MIT code, runs on the CPU. Installed OUTSIDE the factory's venv (<AI_DIR>\piper) so
# nothing of it can break the factory; the voice file is the one trained on the SIWIS corpus (CC BY 4.0: credit « SIWIS, Univ. Edinburgh »).
PIPER_DIR = Path(os.environ.get("PIPER_DIR", r"<AI_DIR>\piper"))
PIPER_VOICES = {"fr": "fr_FR-siwis-medium"}


def piper_voice(lang: str) -> Path | None:
    name = PIPER_VOICES.get(lang)
    model = PIPER_DIR / "voices" / f"{name}.onnx" if name else None
    return model if model and model.is_file() and (PIPER_DIR / "lib" / "piper").is_dir() else None


# Voice cloning (26/12, the owner's go): XTTS-v2 (coqui-tts), local and free, installed OUTSIDE the factory (<VOICE_CLONE_DIR>: lib + models).
# Licence of the model: Coqui Public Model License, NON COMMERCIAL (information, not a block). The reference is a personal recording
# (<VOICE_SAMPLE>): it is never in the repository and never copied into a result.
CLONE_DIR = Path(os.environ.get("VOICE_CLONE_DIR", r"<VOICE_CLONE_DIR>"))
CLONE_LANGS = {"fr", "en"}


def clone_reference(speaker: str = "lionel") -> Path:
    name = "".join(c for c in str(speaker or "lionel").lower() if c.isalnum() or c in "-_") or "lionel"
    return CLONE_DIR / "reference" / f"{name}.wav"


def clone_installed() -> bool:
    return (CLONE_DIR / "lib" / "TTS").is_dir()


def _clone_say(text_file: Path, reference: Path, out: Path, lang: str, device: str) -> subprocess.CompletedProcess:
    # ffmpeg-dlls: the shared FFmpeg libraries that torchcodec (required by coqui-tts) loads
    env = dict(os.environ, PYTHONPATH=str(CLONE_DIR / "lib"), PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
               PATH=str(CLONE_DIR / "ffmpeg-dlls") + os.pathsep + os.environ.get("PATH", ""))
    script = Path(__file__).with_name("voice_clone_run.py")
    return subprocess.run([sys.executable, str(script), "--text-file", str(text_file), "--reference", str(reference), "--out", str(out),
                           "--lang", lang, "--models", str(CLONE_DIR / "models"), "--device", device],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=1800, creationflags=NO_WINDOW)


def _piper_say(model: Path, text_file: Path, out: Path, speed: float) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(PIPER_DIR / "lib"), PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-m", "piper", "-m", str(model), "-i", str(text_file), "-f", str(out), "--length-scale", f"{speed:.2f}"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=300, creationflags=NO_WINDOW)


def voice(ctx: RunContext) -> Result:
    text = str(_param(ctx, "text") or "").strip()
    if not text:
        raise AdapterError("audio.voice: inputs.text (what to say) is required")
    lang = str(_param(ctx, "lang", "fr")).lower()[:2]
    if lang not in VOICE_BY_LANG:
        raise AdapterError(f"audio.voice: language {lang!r} is not available (installed: fr, en)")
    culture, prefs = VOICE_BY_LANG[lang]
    voices, recs = installed_speech(ctx.workdir)
    engine = str(_param(ctx, "engine") or "auto").lower()
    model = piper_voice(lang) if engine in ("auto", "piper") else None
    if engine == "piper" and model is None:
        raise AdapterError(f"audio.voice: the Piper voice for {lang!r} is not installed ({PIPER_DIR})")
    ref: Path | None = None
    if engine == "clone":  # explicit only: « auto » never clones a voice
        ref = clone_reference(str(_param(ctx, "speaker") or "lionel"))
        if not ref.is_file():
            raise AdapterError("audio.voice: the voice recording to copy is missing: record 6 to 30 seconds of clear speech (no music, no noise) "
                               f"and save it as {ref}")
        if not clone_installed():
            raise AdapterError(f"audio.voice: the cloning engine (XTTS-v2) is not installed ({CLONE_DIR})")
        if lang not in CLONE_LANGS:
            raise AdapterError(f"audio.voice: the cloned voice speaks {', '.join(sorted(CLONE_LANGS))}, not {lang!r}")
    txt, wav = ctx.workdir / "say.txt", ctx.workdir / "voice.wav"
    txt.write_text(text, encoding="utf-8")
    if ref is not None:
        t0 = time.time()
        r = _clone_say(txt, ref, wav, lang, str(_param(ctx, "device") or "cpu").lower())  # CPU by default: the card belongs to the productions
        if r.returncode != 0 or not wav.is_file():
            raise AdapterError("audio.voice: voice cloning failed: " + (r.stderr or r.stdout)[-400:])
        pick = f"clone:{ref.stem}"
        ctx.log(f"audio.voice: cloned voice made in {time.time() - t0:.0f} s")
    elif model is not None:
        rate = int(_param(ctx, "rate", 0) or 0)  # same -10..10 scale as Windows; Piper speaks slower with a larger length scale
        r = _piper_say(model, txt, wav, max(0.6, min(1.6, 1.0 - rate * 0.04)))
        if r.returncode != 0 or not wav.is_file():
            raise AdapterError("audio.voice: Piper failed: " + (r.stderr or r.stdout)[-300:])
        pick = f"piper:{PIPER_VOICES[lang]}"
    else:
        wanted = _param(ctx, "voice")
        pick = wanted if wanted in voices else next((v for v in prefs if v in voices), next((v for v, c in voices.items() if c == culture), None))
        if not pick:
            raise AdapterError(f"audio.voice: no {culture} synthetic voice is installed in Windows")
        r = _ps(_SPEAK, ctx.workdir, "speak.ps1", str(txt), str(wav), pick, str(int(_param(ctx, "rate", 0) or 0)), str(int(_param(ctx, "volume", 100) or 100)))
        if r.returncode != 0 or not wav.is_file():
            raise AdapterError("audio.voice: speech synthesis failed: " + (r.stderr or r.stdout)[-300:])
    extra: dict[str, Any] = {"voice": pick, "synthetic": True, "text": text}
    if ref is not None:
        extra.update(cloned=True, credit="Voice cloned locally with XTTS-v2 (Coqui Public Model License, non-commercial use only) from the owner's own recording")
    if model is not None:
        extra["credit"] = "Piper voice trained on the SIWIS corpus (CC BY 4.0, University of Edinburgh)"
    if culture in recs:
        padded = M.pad_silence(wav, ctx.workdir / "voice_listen.wav")
        try:
            h = _ps(_LISTEN, ctx.workdir, "listen.ps1", str(padded), culture, timeout=max(60, int(len(text) * 1.5)))
            heard = (h.stdout or "").strip()
        except subprocess.TimeoutExpired:
            heard = ""
        wer = M.word_error_rate(text, heard)
        extra.update(heard=heard, word_error_rate=wer, text_checked=True)
        limit = float(_param(ctx, "max_word_error", 0.25))
        if wer > limit:
            extra["problems"] = [f"the text is not clearly said: the listener heard {heard!r} (word error {wer:.0%}, limit {limit:.0%})"]
    else:
        extra.update(text_checked=False)
        ctx.log(f"audio.voice: no {culture} speech recogniser installed: the text could not be checked")
    return _finish(ctx, "voice", wav, "result/voice.wav", None, extra)


# ---------------------------------------------------------------- audio.music (ACE-Step)

ACE_DIR = Path(os.environ.get("ACESTEP_DIR", r"<AI_DIR>\music-generation\ACE-Step-1.5\official-v0.1.8"))
ACE_URL = os.environ.get("ACESTEP_URL", "http://127.0.0.1:7860")


def _http(method: str, base: str, path: str, body: Any = None, timeout: float = 30, raw: bool = False) -> Any:
    req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"} if body is not None else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (local service)
        data = r.read()
    return data if raw else json.loads(data.decode("utf-8", "replace"))


def ace_up(base: str = ACE_URL) -> bool:
    try:
        return (_http("GET", base, "/health", timeout=5).get("data") or {}).get("status") == "ok"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def ace_exe() -> Path:
    return ACE_DIR / ".venv" / "Scripts" / "acestep-api.exe"


def check_music(manifest: Any, settings: Any) -> tuple[bool, str]:
    if ace_up():
        return True, "ACE-Step answers"
    if ace_exe().is_file():
        return True, "ACE-Step installed, started on demand"
    return False, f"ACE-Step is not installed ({ace_exe()})"


def _start_ace(ctx: RunContext) -> subprocess.Popen | None:
    port = ACE_URL.rsplit(":", 1)[-1]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    log = open(ctx.workdir / "acestep.log", "ab")
    proc = subprocess.Popen([str(ace_exe()), "--host", "127.0.0.1", "--port", port], cwd=str(ACE_DIR), env=env, stdout=log, stderr=log,
                            creationflags=NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    ctx.log(f"ACE-Step started (pid {proc.pid}) for this run")
    return proc


def _take_card(ctx: RunContext) -> None:
    """Same courtesy as the video maker: wait for the code model to hand the card back, unload it, free ComfyUI."""
    gate = getattr(ctx, "gate", None)
    if gate is None:
        return
    from ..host import wait_ollama_idle

    if not wait_ollama_idle(2, every_s=1):
        ctx.log("waiting for the code model to hand the card back")
        wait_ollama_idle(3600)
    names = gate.unload_ollama()
    if names:
        ctx.log("Ollama unloaded for ACE-Step: " + ", ".join(names))
    gate.free_comfy()


def music(ctx: RunContext) -> Result:
    desc = str(_param(ctx, "description") or _param(ctx, "prompt") or "").strip()  # never the task title: it is not a musical brief
    if not desc:
        raise AdapterError("audio.music: a description of the music is required (style, mood, instruments)")
    secs = max(10.0, min(120.0, float(_param(ctx, "seconds", 30) or 30)))
    lyrics = str(_param(ctx, "lyrics") or "").strip()
    body: dict[str, Any] = {"prompt": desc, "lyrics": lyrics or "[Instrumental]", "audio_format": "wav", "batch_size": 1,
                            "audio_duration": secs, "thinking": bool(_param(ctx, "thinking", True)), "use_random_seed": _param(ctx, "seed") is None}
    if not lyrics:
        body["vocal_language"] = "unknown"
    if _param(ctx, "seed") is not None:
        body["seed"] = int(_param(ctx, "seed"))
    for k_in, k_out in (("bpm", "bpm"), ("key", "key_scale")):
        if _param(ctx, k_in):
            body[k_out] = _param(ctx, k_in)
    _take_card(ctx)
    proc = None
    try:
        if not ace_up():
            if not ace_exe().is_file():
                raise AdapterError(f"audio.music: ACE-Step is not installed ({ace_exe()})")
            proc = _start_ace(ctx)
            end = time.monotonic() + 900
            while not ace_up():
                if proc.poll() is not None:
                    raise AdapterError("audio.music: ACE-Step stopped while starting (see acestep.log in the step folder)")
                if time.monotonic() > end:
                    raise AdapterError("audio.music: ACE-Step did not answer within 15 minutes")
                time.sleep(3)
        ctx.log(f"ACE-Step: {secs:.0f} s of music, {desc[:80]!r}")
        sub = _http("POST", ACE_URL, "/release_task", body, timeout=max(60.0, ctx.remaining_s))
        task = (sub.get("data") or {}).get("task_id")
        if not task:
            raise AdapterError("audio.music: ACE-Step gave no task id: " + json.dumps(sub)[:200])
        link = None
        end = time.monotonic() + min(1500, ctx.remaining_s)
        while time.monotonic() < end:
            rows = (_http("POST", ACE_URL, "/query_result", {"task_id_list": [task]}).get("data") or [])
            row = next((x for x in rows if str(x.get("task_id")) == str(task)), None)
            if row and row.get("status") == 2:
                raise AdapterError("audio.music: ACE-Step reported a failure: " + str(row.get("result"))[:300])
            if row and row.get("status") == 1:
                res = row.get("result")
                res = json.loads(res) if isinstance(res, str) else res
                first = (res or [{}])[0] if isinstance(res, list) else (res or {})
                link = next((v for v in (first.get("url"), first.get("file")) if isinstance(v, str) and v.startswith("/v1/audio")), None)
                break
            time.sleep(3)
        if not link:
            raise AdapterError("audio.music: ACE-Step gave no audio file in time")
        dst = ctx.workdir / "music.wav"
        dst.write_bytes(_http("GET", ACE_URL, link, timeout=300, raw=True))
    finally:
        if proc is not None:
            from ..adapters.subprocess_cmd import kill_tree

            kill_tree(proc.pid)
            ctx.log("ACE-Step stopped: the card is free again")
    return _finish(ctx, "music", dst, "result/music.wav", secs, {"prompt": desc, "requested_s": secs})


# ---------------------------------------------------------------- audio.inspect

def _expected_seconds(value: Any) -> float | None:
    """A numeric duration only: a planner sometimes puts free text (e.g. 'fr') in expected_s; do not crash on it."""
    if value is None or isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


def inspect(ctx: RunContext) -> Result:
    raw = _param(ctx, "file")
    path: Path | None = None
    if isinstance(raw, str) and raw.startswith("art_"):
        art = ctx.artifacts.store.get(Artifact, raw)
        path = ctx.artifacts.path(art) if art else None
    elif isinstance(raw, str) and Path(raw).is_file():
        path = Path(raw)
    if path is None:
        raise AdapterError("audio.inspect: inputs.file must be an audio artifact id or a file path")
    kind = str(_param(ctx, "kind", "music"))
    if kind not in M.LIMITS:
        raise AdapterError("audio.inspect: kind must be one of " + ", ".join(M.LIMITS))
    m = M.measure(path, ctx.workdir)
    bad = M.problems(m, kind, _expected_seconds(_param(ctx, "expected_s")))
    return Result(outputs={"audio": m, "problems": bad, "ok": not bad}, log="audio.inspect: " + ("ok" if not bad else "; ".join(bad)))


def check_basic(manifest: Any, settings: Any) -> tuple[bool, str]:
    return True, "built in"


def check_voice(manifest: Any, settings: Any) -> tuple[bool, str]:
    return (True, "Windows speech") if os.name == "nt" else (False, "needs Windows speech (System.Speech)")


# ---------------------------------------------------------------- audio.sfx_real (Stable Audio Open through ComfyUI)

SAO_CKPT = "stable-audio-open-1.0.safetensors"  # Stability AI Community License, accepted by the owner on Hugging Face (24/12)
SAO_TEXT = "t5-base.safetensors"  # Apache 2.0
COMFY_MODELS = Path(os.environ.get("USINE_COMFY_DIR", r"<COMFYUI_DIR>")) / "models"


def sao_ready() -> tuple[bool, str]:
    miss = [p for p in (COMFY_MODELS / "checkpoints" / SAO_CKPT, COMFY_MODELS / "text_encoders" / SAO_TEXT) if not p.is_file()]
    return (False, "missing: " + ", ".join(str(p) for p in miss)) if miss else (True, "Stable Audio Open in ComfyUI")


def check_sfx_real(manifest: Any, settings: Any) -> tuple[bool, str]:
    return sao_ready()


def sao_graph(prompt: str, seconds: float, seed: int, steps: int = 50, negative: str = "", prefix: str = "usine/sfx") -> dict:
    """The ComfyUI example graph of Stable Audio Open: checkpoint (model + VAE), T5 text encoder, duration conditioning, sampler, decode, save."""
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": SAO_CKPT}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": SAO_TEXT, "type": "stable_audio", "device": "default"}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": negative}},
        "5": {"class_type": "ConditioningStableAudio", "inputs": {"positive": ["3", 0], "negative": ["4", 0], "seconds_start": 0.0, "seconds_total": float(seconds)}},
        "6": {"class_type": "EmptyLatentAudio", "inputs": {"seconds": float(seconds), "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["5", 0], "negative": ["5", 1], "latent_image": ["6", 0], "seed": int(seed),
                                                  "steps": int(steps), "cfg": 5.0, "sampler_name": "dpmpp_3m_sde_gpu", "scheduler": "exponential", "denoise": 1.0}},
        "8": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["7", 0], "vae": ["1", 2]}},
        "9": {"class_type": "SaveAudio", "inputs": {"audio": ["8", 0], "filename_prefix": prefix}},
    }


def audio_outputs(entry: dict, out_dir: Path) -> list[Path]:
    found: list[Path] = []
    for node_out in (entry.get("outputs") or {}).values():
        for it in (node_out or {}).get("audio", []) if isinstance(node_out, dict) else []:
            if isinstance(it, dict) and it.get("type") == "output" and it.get("filename"):
                found.append(out_dir / (it.get("subfolder") or "") / it["filename"])
    return found


def sfx_real(ctx: RunContext) -> Result:
    desc = str(_param(ctx, "description") or _param(ctx, "prompt") or "").strip()
    if not desc:
        raise AdapterError("audio.sfx_real: a description of the sound is required (English works best, e.g. 'heavy wooden door creaking open')")
    ok, why = sao_ready()
    if not ok:
        raise AdapterError("audio.sfx_real: " + why)
    secs = max(1.0, min(30.0, float(_param(ctx, "seconds", 8) or 8)))
    seed = int(_param(ctx, "seed", 0) or 0) or int(time.time()) % 2**31
    from . import comfy as C

    _take_card(ctx)
    cf = C.Comfy()
    cf.ensure(getattr(ctx, "gate", None), ctx.log)
    ctx.log(f"Stable Audio Open: {secs:.0f} s, {desc[:80]!r}")
    try:
        entry = cf.run(sao_graph(desc, secs, seed, negative=str(_param(ctx, "negative") or "music, speech, noise, distortion")), max(60.0, ctx.remaining_s), poll_s=2)
        files = audio_outputs(entry, cf.root / "output")
    finally:
        try:
            cf.free()
        except Exception:  # the card must be handed back even if ComfyUI is slow to answer
            pass
    if not files or not files[0].is_file():
        raise AdapterError("audio.sfx_real: ComfyUI finished without an audio file")
    # the checks work on WAV: keep the FLAC ComfyUI wrote as the master, and a WAV beside it for games and the checks
    wav = M.to_wav16(files[0], ctx.workdir / "sfx_real.wav")
    if wav == files[0]:
        wav = ctx.workdir / "sfx_real.wav"
        wav.write_bytes(files[0].read_bytes())
    return _finish(ctx, "sfx", wav, "result/sfx_real.wav", secs, {"prompt": desc, "model": "stable-audio-open-1.0", "seed": seed})