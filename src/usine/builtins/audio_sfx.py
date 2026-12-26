"""Sound effects made by synthesis (no model, no GPU, no download): recipes for the usual game and video sounds.

Honest limits: this is classic synthesis (oscillators, noise, envelopes, filters). It makes clean, recognisable effects
(explosion, laser, coin, jump, hit, door, footstep, chime, alarm, wind, water, swoosh, thunder, error); it does not make
a realistic recording of a specific thing (a dog barking, a real crowd). A request that matches no recipe is refused with
the list of kinds, so the loop knows the capability cannot do it, instead of getting a wrong sound.
"""

from __future__ import annotations

import array
import math
import random
import re
import wave
from collections.abc import Callable
from pathlib import Path

RATE = 44100


def _t(n: int):
    return (i / RATE for i in range(n))


def _env(n: int, decay: float, attack: float = 0.004) -> list[float]:
    a = max(1, int(attack * RATE))
    return [min(1.0, i / a) * math.exp(-i / RATE * decay) for i in range(n)]


def _sweep(f0: float, f1: float, secs: float, shape: str = "sine", expo: bool = True) -> list[float]:
    n = int(secs * RATE)
    phase, out = 0.0, []
    for i in range(n):
        k = i / max(1, n - 1)
        f = f0 * (f1 / f0) ** k if expo else f0 + (f1 - f0) * k
        phase += 2 * math.pi * f / RATE
        s = math.sin(phase)
        out.append(s if shape == "sine" else (1.0 if s >= 0 else -1.0) * 0.6)
    return out


def _noise(n: int, rng: random.Random) -> list[float]:
    return [rng.uniform(-1, 1) for _ in range(n)]


def _lowpass(x: list[float], cutoff_from: float, cutoff_to: float | None = None) -> list[float]:
    n, y, out = len(x), 0.0, []
    for i, v in enumerate(x):
        c = cutoff_from if cutoff_to is None else cutoff_from + (cutoff_to - cutoff_from) * i / max(1, n - 1)
        a = 1 - math.exp(-2 * math.pi * c / RATE)
        y += a * (v - y)
        out.append(y)
    return out


def _highpass(x: list[float], cutoff: float) -> list[float]:
    low = _lowpass(x, cutoff)
    return [a - b for a, b in zip(x, low, strict=False)]


def _mul(a: list[float], b: list[float]) -> list[float]:
    return [x * y for x, y in zip(a, b, strict=False)]


def _mix(*tracks: list[float]) -> list[float]:
    n = max(len(t) for t in tracks)
    return [sum(t[i] for t in tracks if i < len(t)) for i in range(n)]


def _tone(freqs: list[tuple[float, float]], secs: float, decay: float) -> list[float]:
    n = int(secs * RATE)
    env = _env(n, decay, 0.002)
    return _mul(_mix(*[[g * math.sin(2 * math.pi * f * i / RATE) for i in range(n)] for f, g in freqs]), env)


# ---------------------------------------------------------------- recipes (each returns floats, any scale)

def explosion(rng):
    n = int(1.8 * RATE)
    rumble = _mul(_lowpass(_noise(n, rng), 1800, 120), _env(n, 2.6, 0.003))
    boom = _mul(_sweep(90, 28, 1.8), _env(n, 3.2, 0.002))
    crack = _mul(_noise(int(0.08 * RATE), rng), _env(int(0.08 * RATE), 45, 0.0005))
    return _mix(rumble, [1.2 * v for v in boom], [0.6 * v for v in crack])


def laser(rng):
    n = int(0.35 * RATE)
    return _mul(_sweep(2200, 260, 0.35, "square"), _env(n, 7, 0.001))


def coin(rng):
    a, b = _tone([(988, 1), (1976, 0.3)], 0.09, 9), _tone([(1319, 1), (2638, 0.3)], 0.35, 7)
    return a + b


def jump(rng):
    return _mul(_sweep(240, 700, 0.22, "sine", False), _env(int(0.22 * RATE), 5, 0.003))


def hit(rng):
    n = int(0.22 * RATE)
    thump = _mul(_sweep(180, 55, 0.22), _env(n, 18, 0.001))
    snap = _mul(_lowpass(_noise(n, rng), 3500), _env(n, 40, 0.0005))
    return _mix([1.1 * v for v in thump], [0.7 * v for v in snap])


def door(rng):
    n = int(0.5 * RATE)
    click = _mul(_noise(int(0.01 * RATE), rng), _env(int(0.01 * RATE), 300, 0.0003))
    knock = _mul(_sweep(160, 90, 0.25), _env(int(0.25 * RATE), 16, 0.001))
    creak = _mul(_lowpass(_noise(n, rng), 500), _env(n, 6, 0.01))
    return _mix(click, [0.9 * v for v in knock], [0.25 * v for v in creak])


def footstep(rng):
    n = int(0.18 * RATE)
    return _mul(_lowpass(_noise(n, rng), 700, 200), _env(n, 22, 0.002))


def chime(rng):
    return _tone([(880, 1), (1318.5, 0.6), (1760, 0.45), (2637, 0.2)], 1.6, 3)


def alarm(rng):
    parts = []
    for i in range(6):
        parts += _mul(_sweep(880 if i % 2 == 0 else 660, 880 if i % 2 == 0 else 660, 0.25, "square"), _env(int(0.25 * RATE), 1.5, 0.003))
    return parts


def wind(rng):
    n = int(3.5 * RATE)
    base = _lowpass(_noise(n, rng), 600, 1200)
    lfo = [0.55 + 0.45 * math.sin(2 * math.pi * 0.45 * i / RATE + 1.0) for i in range(n)]
    fade = [min(1.0, i / (0.4 * RATE), (n - i) / (0.6 * RATE)) for i in range(n)]
    return _mul(_mul(base, lfo), fade)


def water(rng):
    out: list[float] = []
    for k in range(3):
        n = int(0.16 * RATE)
        d = _mul(_sweep(700 + 150 * k, 1900 + 200 * k, 0.16, "sine", True), _env(n, 22, 0.002))
        out += d + [0.0] * int(rng.uniform(0.08, 0.18) * RATE)
    return out


def swoosh(rng):
    n = int(0.45 * RATE)
    env = [math.sin(math.pi * i / n) ** 2 for i in range(n)]
    return _mul(_highpass(_lowpass(_noise(n, rng), 600, 4500), 200), env)


def thunder(rng):
    n = int(3.2 * RATE)
    rumble = _mul(_lowpass(_noise(n, rng), 300, 70), _env(n, 0.9, 0.05))
    crack = _mul(_noise(int(0.15 * RATE), rng), _env(int(0.15 * RATE), 30, 0.0005))
    return _mix(rumble, [0.5 * v for v in crack])


def error(rng):
    return _mul(_sweep(420, 420, 0.16, "square"), _env(int(0.16 * RATE), 6)) + _mul(_sweep(280, 280, 0.28, "square"), _env(int(0.28 * RATE), 7))


RECIPES: dict[str, tuple[Callable, str]] = {
    "explosion": (explosion, r"explo|boom|bombe|grenade|d[ée]tonation|blast"),
    "laser": (laser, r"laser|tir\b|shoot|blaster|pew|zap|rayon"),
    "coin": (coin, r"pi[èe]ce|coin|pickup|ramass|bonus|collect|r[ée]compense|point gagn"),
    "jump": (jump, r"saut|jump|boing|bond"),
    "hit": (hit, r"coup|hit|punch|frappe|impact|choc|poing|baston|bagarre"),
    "door": (door, r"porte|door|toc|knock|frappe à|serrure|clic|click"),
    "footstep": (footstep, r"pas\b|footstep|marche|step\b"),
    "chime": (chime, r"carillon|chime|magi|f[ée]e|clochette|bell|cloche|niveau sup|level.?up|succ[èe]s|success"),
    "alarm": (alarm, r"alarme|alarm|sir[èe]ne|siren|alerte|alert"),
    "wind": (wind, r"vent|wind|souffle|temp[êe]te|storm"),
    "water": (water, r"goutte|drop|eau|water|ruissel|plouf|bulle"),
    "swoosh": (swoosh, r"swoosh|whoosh|fouet|passage|[ée]pée|sword|rapide"),
    "thunder": (thunder, r"tonnerre|thunder|orage|foudre"),
    "error": (error, r"erreur|error|[ée]chec|fail|refus|buzz|mauvais|wrong"),
}


def choose(description: str, kind: str | None = None) -> str | None:
    """The recipe a description asks for: an explicit `kind` first, then the best keyword match (earliest word wins ties)."""
    if kind and kind in RECIPES:
        return kind
    best, where = None, 10**9
    for name, (_, pat) in RECIPES.items():
        m = re.search(pat, description or "", re.I)
        if m and m.start() < where:
            best, where = name, m.start()
    return best


def render(name: str, seed: int = 1, seconds: float | None = None) -> list[float]:
    """Samples in [-0.89, 0.89]: peak-normalised with a short fade in and out, so the result never clips."""
    x = RECIPES[name][0](random.Random(seed))
    if seconds:
        x = (x * (int(seconds * RATE) // max(1, len(x)) + 1))[: int(seconds * RATE)] if seconds > len(x) / RATE else x[: int(seconds * RATE)]
    peak = max((abs(v) for v in x), default=1.0) or 1.0
    g = 0.89 / peak
    f = int(0.003 * RATE)
    n = len(x)
    return [v * g * min(1.0, i / f, (n - i) / f) for i, v in enumerate(x)]


def write_wav(path: Path, samples: list[float]) -> Path:
    data = array.array("h", (int(max(-1.0, min(1.0, v)) * 32767) for v in samples))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(data.tobytes())
    return path
