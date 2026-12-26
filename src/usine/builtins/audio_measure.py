"""Real checks on a produced sound: is the file there and not empty, how long, silent, saturated, and (voice) is the text said.

Pure standard library (the factory's venv has no numpy). Any format ffmpeg reads is converted to a 16-bit WAV first.
The checks measure; `problems()` turns the measures into reasons to refuse a result, per kind of sound.
"""

from __future__ import annotations

import array
import math
import os
import re
import shutil
import subprocess
import unicodedata
import wave
from pathlib import Path
from typing import Any

SILENCE_DB = -50.0  # a 50 ms window below this is silence
CLIP_LEVEL = 32700  # 16-bit samples at or above this are clipped
WINDOW_S = 0.05


def ffmpeg_exe() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if base.is_dir():
        for p in base.glob("Gyan.FFmpeg*/*/bin/ffmpeg.exe"):
            return str(p)
    return None


def to_wav16(src: Path, dst: Path) -> Path:
    """The same sound as a 16-bit PCM WAV (kept as it is when it already is one)."""
    try:
        with wave.open(str(src), "rb") as w:
            if w.getsampwidth() == 2:
                return src
    except (wave.Error, EOFError, OSError):
        pass
    exe = ffmpeg_exe()
    if not exe:
        raise RuntimeError("ffmpeg not found: cannot read " + src.name)
    r = subprocess.run([exe, "-y", "-v", "error", "-i", str(src), "-c:a", "pcm_s16le", str(dst)], capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or not dst.is_file():
        raise RuntimeError("ffmpeg could not decode " + src.name + ": " + (r.stderr or "")[-200:])
    return dst


def measure(path: str | Path, scratch: str | Path | None = None) -> dict[str, Any]:
    """size, duration, peak, RMS, clipping, silence (share, leading, trailing). Never raises: an unreadable file is reported."""
    p = Path(path)
    out: dict[str, Any] = {"file": p.name, "size_bytes": p.stat().st_size if p.is_file() else 0}
    if out["size_bytes"] == 0:
        out["readable"] = False
        return out
    try:
        wav = to_wav16(p, Path(scratch or p.parent) / (p.stem + ".measure.wav"))
        with wave.open(str(wav), "rb") as w:
            rate, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
            raw = w.readframes(n)
    except Exception as e:  # unreadable audio is a finding, not a crash
        out.update(readable=False, error=str(e)[:200])
        return out
    s = array.array("h")
    s.frombytes(raw[: len(raw) - len(raw) % 2])
    if ch > 1:
        s = array.array("h", (sum(s[i : i + ch]) // ch for i in range(0, len(s) - ch + 1, ch)))
    total = len(s)
    out.update(readable=True, sample_rate=rate, channels=ch, duration_s=round(total / rate, 3) if rate else 0.0)
    if not total:
        return out
    peak = max(max(s), -min(s))
    clipped = sum(1 for x in s if x >= CLIP_LEVEL or x <= -CLIP_LEVEL)
    win = max(1, int(rate * WINDOW_S))
    levels = []
    sq_total = 0
    for i in range(0, total, win):
        chunk = s[i : i + win]
        sq = sum(x * x for x in chunk)
        sq_total += sq
        levels.append(20 * math.log10(max(math.sqrt(sq / len(chunk)), 0.5) / 32768))
    silent = [lv < SILENCE_DB for lv in levels]
    lead = next((i for i, v in enumerate(silent) if not v), len(silent))
    trail = next((i for i, v in enumerate(reversed(silent)) if not v), len(silent))
    out.update(
        peak=round(peak / 32768, 4),
        rms_dbfs=round(20 * math.log10(max(math.sqrt(sq_total / total), 0.5) / 32768), 1),
        clipped_ratio=round(clipped / total, 5),
        silence_ratio=round(sum(silent) / len(silent), 3),
        leading_silence_s=round(lead * WINDOW_S, 2),
        trailing_silence_s=round(trail * WINDOW_S, 2),
    )
    return out


# per kind: duration bounds (s), most silence allowed, longest silence at the end, quietest allowed (dBFS RMS)
LIMITS = {
    "sfx": {"min_s": 0.05, "max_s": 20.0, "silence": 0.92, "trail_s": 5.0, "quiet": -45.0},
    "voice": {"min_s": 0.3, "max_s": 300.0, "silence": 0.6, "trail_s": 3.0, "quiet": -40.0},
    "music": {"min_s": 5.0, "max_s": 900.0, "silence": 0.35, "trail_s": 8.0, "quiet": -38.0},
}


def problems(m: dict[str, Any], kind: str, expected_s: float | None = None, tolerance: float = 0.3) -> list[str]:
    """Reasons to refuse the file ([] = it passes). `expected_s`: the duration that was asked for, if any."""
    lim = LIMITS[kind]
    if not m.get("size_bytes"):
        return ["the file is empty or missing"]
    if not m.get("readable"):
        return ["the audio cannot be read: " + str(m.get("error", "unknown format"))]
    bad: list[str] = []
    d = m.get("duration_s", 0.0)
    if d < lim["min_s"]:
        bad.append(f"too short: {d} s (minimum {lim['min_s']} s for {kind})")
    if d > lim["max_s"]:
        bad.append(f"too long: {d} s (maximum {lim['max_s']} s for {kind})")
    if expected_s and not (expected_s * (1 - tolerance) <= d <= expected_s * (1 + tolerance)):
        bad.append(f"duration {d} s is far from the {expected_s} s asked for")
    if m.get("peak", 0) < 0.01:
        bad.append("silent: the peak level is below 1 %")
        return bad
    if m.get("clipped_ratio", 0) > 0.005:
        bad.append(f"saturated: {m['clipped_ratio'] * 100:.2f} % of the samples are clipped")
    if m.get("silence_ratio", 0) > lim["silence"]:
        bad.append(f"mostly silence: {m['silence_ratio'] * 100:.0f} % of the file")
    if m.get("trailing_silence_s", 0) > lim["trail_s"]:
        bad.append(f"{m['trailing_silence_s']} s of silence at the end")
    if m.get("rms_dbfs", 0) < lim["quiet"]:
        bad.append(f"too quiet: {m['rms_dbfs']} dBFS RMS")
    return bad


# ---------------------------------------------------------------- is the text really said?

def pad_silence(src: Path, dst: Path, secs: float = 1.2) -> Path:
    """A copy with silence added at the end. The Windows recogniser waits for the speech to END: a file that stops right
    on the last word (every synthetic voice file does) makes it wait for ever (found 24/12, 3 s file, no answer in 60 s)."""
    with wave.open(str(src), "rb") as r:
        params, frames = r.getparams(), r.readframes(r.getnframes())
    with wave.open(str(dst), "wb") as w:
        w.setparams(params)
        w.writeframes(frames + b"\x00" * (int(params.framerate * secs) * params.sampwidth * params.nchannels))
    return dst


def words(text: str) -> list[str]:
    """Lower case, no accents, no punctuation: « fermée » and « fermé » are close, not different words to a listener."""
    t = unicodedata.normalize("NFD", text.lower().replace("’", "'"))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+", t)


def _edit(a: list[str] | str, b: list[str] | str) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def word_error_rate(expected: str, heard: str) -> float:
    """Share of words wrong, each word compared with some tolerance (one letter in a short word, two in a long one)."""
    a, b = words(expected), words(heard)
    if not a:
        return 0.0 if not b else 1.0
    # align by edit distance on words, counting a near match (small letter distance) as correct
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            near = x == y or _edit(x, y) <= (1 if len(x) <= 6 else 2) and abs(len(x) - len(y)) <= 2
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (0 if near else 1)))
        prev = cur
    return round(prev[-1] / len(a), 3)
