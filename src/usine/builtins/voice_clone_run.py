"""Runs XTTS-v2 (coqui-tts, idiap fork) to speak a text with the voice of a reference recording.

Launched as a SUBPROCESS by `audio.voice` (engine=clone) with the interpreter of the factory and PYTHONPATH pointing to
<VOICE_CLONE_DIR>\\lib: torch and coqui-tts live outside the factory's environment so nothing of them can break it.
Never imported by the factory itself.  Licence of the model: Coqui Public Model License (non commercial).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--text-file", required=True)
    ap.add_argument("--reference", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--lang", default="fr")
    ap.add_argument("--models", required=True)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--temperature", type=float, default=0.5)  # XTTS default 0.75: lower = steadier, clearer speech
    a = ap.parse_args(argv)
    os.environ["TTS_HOME"] = a.models  # the model is downloaded once into <VOICE_CLONE_DIR>\models
    os.environ["COQUI_TOS_AGREED"] = "1"  # CPML (non commercial use) read and accepted by the owner's go of 26/12
    dlls = Path(a.models).parent / "ffmpeg-dlls"  # shared FFmpeg libraries torchcodec needs; Python ignores PATH for DLL dependencies
    if dlls.is_dir() and hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(dlls))
    import torch
    from TTS.api import TTS

    text = Path(a.text_file).read_text(encoding="utf-8").strip()
    if a.device == "cuda" and not torch.cuda.is_available():
        print("cuda requested but not available: CPU used", file=sys.stderr)
        a.device = "cpu"
    tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2").to(a.device)
    tts.tts_to_file(text=text, speaker_wav=a.reference, language=a.lang, file_path=a.out, temperature=a.temperature)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
