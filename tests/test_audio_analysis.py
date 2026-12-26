"""26/12: the audio analysis of the old audio project is back in the factory (tempo, key, spectrum, comparison)."""

import math
import struct
import wave

import pytest

from usine.adapters.base import AdapterError
from usine.builtins import audio_analysis as A

try:
    A._python()
    HAVE = True
except AdapterError:
    HAVE = False
pytestmark = pytest.mark.skipif(not HAVE, reason="needs a Python with numpy (USINE_AUDIO_PYTHON)")


def _click_track(path, bpm=120.0, secs=12.0, rate=22050, freq=0.0):
    """A click on every beat (the tempo is known), optionally over a tone."""
    n = int(secs * rate)
    beat = 60.0 / bpm
    frames = []
    for i in range(n):
        t = i / rate
        ph = t % beat
        v = (0.9 * math.exp(-ph * 60) * math.sin(2 * math.pi * 1000 * ph)) if ph < 0.1 else 0.0
        if freq:
            v += 0.2 * math.sin(2 * math.pi * freq * t)
        frames.append(struct.pack("<h", int(max(-1, min(1, v)) * 32767)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(frames))
    return path


def test_the_tempo_of_a_click_track_is_measured(tmp_path):
    data = A.run_tool("analyse_fichier.py", [_click_track(tmp_path / "c.wav", 120.0)])
    assert data["ok"], data.get("erreurs")
    assert abs(data["duree"]["secondes"] - 12.0) < 0.1
    bpm = data["tempo"]["bpm"]
    assert bpm is not None and (abs(bpm - 120) < 3 or abs(bpm - 60) < 2 or abs(bpm - 240) < 5)  # an octave away is allowed, the file says so
    assert data["resume"]


def test_a_missing_file_is_reported_not_crashed(tmp_path):
    data = A.run_tool("analyse_fichier.py", [tmp_path / "nope.wav"])
    assert data["ok"] is False and data["erreur"]["code"] == "FICHIER_INTROUVABLE"


def test_two_versions_are_compared(tmp_path):
    a = _click_track(tmp_path / "a.wav", 120.0)
    b = _click_track(tmp_path / "b.wav", 120.0, freq=440.0)
    data = A.run_tool("comparer_fichiers.py", [a, b])
    assert data.get("ecarts") and data.get("constats") is not None
