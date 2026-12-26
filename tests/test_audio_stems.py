"""26/12: Demucs stem separation is back in the factory (audio.stems)."""

import math
import os
import struct
import wave

import pytest

from usine.adapters.base import AdapterError
from usine.builtins import audio_stems as S


def test_an_unknown_model_is_refused(tmp_path):
    with pytest.raises(AdapterError, match="model must be one of"):
        S.split(tmp_path / "a.wav", tmp_path / "out", model="nope")


def test_a_missing_environment_is_said(monkeypatch):
    monkeypatch.setenv("USINE_DEMUCS_PYTHON", r"C:\nowhere\python.exe")
    ok, why = S.check(None, None)
    assert not ok and "not found" in why


def _song(path, secs=6.0, rate=44100):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(int(secs * rate)):
            t = i / rate
            beat = 0.6 * math.exp(-(t % 0.5) * 30) * math.sin(2 * math.pi * 60 * (t % 0.5))
            melody = 0.25 * math.sin(2 * math.pi * (440 if int(t * 2) % 2 else 330) * t)
            v = int(max(-1, min(1, beat + melody)) * 32767)
            frames += struct.pack("<hh", v, v)
        w.writeframes(bytes(frames))
    return path


@pytest.mark.skipif(not os.environ.get("USINE_TEST_DEMUCS"), reason="runs Demucs for real (opt-in: USINE_TEST_DEMUCS=1)")
def test_a_real_split_gives_four_readable_stems(tmp_path):
    found = S.split(_song(tmp_path / "song.wav"), tmp_path / "out", device=os.environ.get("USINE_DEMUCS_DEVICE", "cpu"))
    assert sorted(found) == sorted(S.STEMS)
    assert all(p.stat().st_size > 1000 for p in found.values())
