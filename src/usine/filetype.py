"""Generic file-type control: a file whose extension names a known binary format must start with that format's signature.

24/12 (ticket): a generator wrote "GIF content would be generated here..." into boucle.gif and a PNG-named text file;
both were registered as deliverables. Text formats (md, py, html, json, svg...) are never checked; an empty file keeps the earlier
handling (size 0 is counted as empty elsewhere).
"""
from __future__ import annotations

import os
from pathlib import Path

# Escape hatch: USINE_CHECK_FILE_SIGNATURES=0 (or false/no/off) disables the control without touching the code.
_OFF = {"0", "false", "no", "off"}

_PREFIX = {
    ".gif": (b"GIF87a", b"GIF89a"),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",),
    ".glb": (b"glTF",),
    ".zip": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
    ".webm": (b"\x1a\x45\xdf\xa3",), ".mkv": (b"\x1a\x45\xdf\xa3",),
    ".ogg": (b"OggS",),
    ".bmp": (b"BM",),
    ".gz": (b"\x1f\x8b",),
}
_FORMAT = {".gif": "GIF", ".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".glb": "GLB", ".zip": "ZIP", ".pdf": "PDF",
           ".webm": "WebM", ".mkv": "Matroska", ".ogg": "Ogg", ".bmp": "BMP", ".gz": "gzip", ".mp4": "MP4", ".mov": "QuickTime",
           ".m4v": "MP4", ".webp": "WebP", ".wav": "WAV", ".mp3": "MP3"}
_MP4_BOXES = (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot", b"junk", b"styp")


def binary_extensions() -> frozenset[str]:
    """Extensions of the formats this module can check: a text answer can never be a valid file of these."""
    return frozenset(_FORMAT)


def _matches(ext: str, head: bytes) -> bool:
    if ext in _PREFIX:
        return head.startswith(_PREFIX[ext])
    if ext in (".mp4", ".mov", ".m4v"):
        return head[4:8] in _MP4_BOXES
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext == ".wav":
        return (head[:4] == b"RIFF" and head[8:12] == b"WAVE") or head[:4] in (b"RF64", b"BW64", b"RIFX")
    if ext == ".pdf":
        return b"%PDF" in head  # the header may follow up to 1024 bytes of junk
    if ext == ".mp3":
        return head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)
    return True  # unknown or text format: never rejected on signature


def invalid_artifact_reason(artifacts: object, art: object) -> str | None:
    """The single check on an Artifact that already exists (a review, an inspection, the packaging): its recorded `rejected_reason`
    if a control rejected it, else the signature check on the real file. None when the file is fine or not concerned."""
    meta = getattr(art, "metadata", None) or {}
    if meta.get("control_state") == "rejected":
        return str(meta.get("rejected_reason") or f"{Path(str(art.name)).name}: fichier rejeté par un contrôle")
    try:
        return invalid_reason(art.name, artifacts.path(art))
    except Exception:
        return None


def invalid_reason(name: str, path: Path) -> str | None:
    """None when the file is fine (or not concerned); else why its content is not the format its extension announces."""
    if os.environ.get("USINE_CHECK_FILE_SIGNATURES", "1").strip().lower() in _OFF:
        return None
    ext = Path(str(name)).suffix.lower()
    if ext not in _FORMAT:
        return None
    try:
        size = path.stat().st_size
        if size <= 0:
            return None
        with open(path, "rb") as f:
            head = f.read(1024)
    except OSError:
        return None
    if _matches(ext, head):
        return None
    what = f"{size} octets"
    try:
        with open(path, "rb") as f:
            f.read(min(size, 1 << 20)).decode("utf-8")
        what = f"texte de {size} caractères" if size < (1 << 20) else what
    except UnicodeDecodeError:
        pass
    return f"{Path(str(name)).name}: le contenu n'est pas un {_FORMAT[ext]} ({what})"
