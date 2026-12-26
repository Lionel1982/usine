"""24/12: a file whose content is not the format its extension announces is rejected (ticket: a fake boucle.gif)."""
from __future__ import annotations

import struct

from usine import outcome
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus
from usine.filetype import invalid_reason

FAKE = "GIF content would be generated here. This is a placeholder for the actual GIF file."


def _w(tmp_path, name, data: bytes):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def test_valid_binaries_are_accepted(tmp_path):
    glb = b"glTF" + struct.pack("<II", 2, 12)
    mp4 = struct.pack(">I", 24) + b"ftypisom" + b"\0" * 16
    for name, data in [("a.gif", b"GIF89a" + b"\0" * 20), ("a.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 8),
                       ("a.jpg", b"\xff\xd8\xff\xe0" + b"\0" * 8), ("a.mp4", mp4), ("a.glb", glb),
                       ("a.zip", b"PK\x03\x04" + b"\0" * 8), ("a.wav", b"RIFF\0\0\0\0WAVEfmt "),
                       ("a.webp", b"RIFF\0\0\0\0WEBPVP8 "), ("a.mp3", b"ID3\x03\0\0")]:
        assert invalid_reason(f"app/{name}", _w(tmp_path, name, data)) is None, name


def test_a_fake_gif_of_83_characters_is_refused_with_a_clear_reason(tmp_path):
    assert len(FAKE) == 83
    why = invalid_reason("app/boucle.gif", _w(tmp_path, "boucle.gif", FAKE.encode()))
    assert why == "boucle.gif: le contenu n'est pas un GIF (texte de 83 caractères)"


def test_fake_png_mp4_and_glb_are_refused(tmp_path):
    for name, fmt in [("capture.png", "PNG"), ("clip.mp4", "MP4"), ("model.glb", "GLB")]:
        why = invalid_reason(f"result/{name}", _w(tmp_path, name, b"placeholder content"))
        assert why and f"pas un {fmt}" in why


def test_text_formats_and_empty_files_are_not_concerned(tmp_path):
    for name in ("a.md", "a.py", "a.html", "a.json", "a.txt", "a.css", "a.js", "a.svg", "a.toml", "a.gltf"):
        assert invalid_reason(name, _w(tmp_path, name, b"anything, not a signature")) is None
    assert invalid_reason("a.gif", _w(tmp_path, "empty.gif", b"")) is None  # empty files are handled elsewhere, as before


def test_the_engine_marks_the_file_rejected_and_never_counts_it_as_a_deliverable(tmp_path):
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Animation")
        u.engine.activate(t.id)
        task = Task(ticket_id=t.id, title="Produire", capability="software.generate", status=TaskStatus.RUNNING)
        u.store.put(task)
        bad = u.artifacts.put_bytes("app/boucle.gif", FAKE.encode(), ticket_id=t.id, task_id=task.id)
        good = u.artifacts.put_bytes("app/index.html", b"<html></html>", ticket_id=t.id, task_id=task.id)
        reasons = u.orchestrator._reject_invalid_files(task, [bad, good])
        assert reasons == ["boucle.gif: le contenu n'est pas un GIF (texte de 83 caractères)"]
        from usine.contracts import Artifact
        got = u.store.require(Artifact, bad.id)
        assert got.metadata["control_state"] == "rejected" and "pas un GIF" in got.metadata["rejected_reason"]
        assert u.store.require(Artifact, good.id).metadata["control_state"] == "uninspected"
        assert any(e.type == "artifact.invalid" for e in u.store.events(ticket_id=t.id))
        facts = outcome.deliverable_facts(u.store.find(Artifact, ticket_id=t.id))
        assert facts["produced"] == 1  # only index.html
    finally:
        u.close()


# ---- no valid format may be rejected: real files made locally, plus minimal headers ------------------------------------------
import gzip  # noqa: E402
import io  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import wave  # noqa: E402
import zipfile  # noqa: E402

import pytest  # noqa: E402


def _pil(fmt, **kw):
    from PIL import Image

    b = io.BytesIO()
    im = Image.new("RGB", (8, 8), (200, 30, 30))
    if fmt == "GIF":
        im.save(b, "GIF", save_all=True, append_images=[Image.new("RGB", (8, 8), (0, 0, 200))], duration=50, loop=0)
    else:
        im.save(b, fmt, **kw)
    return b.getvalue()


def _wav():
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0\0" * 100)
    return b.getvalue()


def _zip(empty=False):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        if not empty:
            z.writestr("a.txt", "x")
    return b.getvalue()


HEADERS = {
    "a.gif": [b"GIF87a\0\0", b"GIF89a\0\0"],
    "a.png": [b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"],
    "a.jpg": [b"\xff\xd8\xff\xe0\0\x10JFIF", b"\xff\xd8\xff\xdb"],
    "a.jpeg": [b"\xff\xd8\xff\xe1"],
    "a.webp": [b"RIFF\x24\0\0\0WEBPVP8 "],
    "a.bmp": [b"BM\x36\0\0\0"],
    "a.mp4": [b"\0\0\0\x20ftypisom", b"\0\0\0\x1cftypmp42"],
    "a.m4v": [b"\0\0\0\x18ftypM4V "],
    "a.mov": [b"\0\0\0\x14ftypqt  ", b"\0\0\0\x08wide\0\0\0\x08mdat", b"\0\0\0\x08free\0\0\0\x08moov", b"\0\0\0\x08skip\0\0\0\x08mdat",
              b"\0\0\0\x08moov\0\0\0\x08mdat", b"\0\0\0\x08mdat\0\0\0\x08moov"],
    "a.webm": [b"\x1a\x45\xdf\xa3\x01\0\0\0"],
    "a.mkv": [b"\x1a\x45\xdf\xa3\x93\x42"],
    "a.ogg": [b"OggS\0\x02\0\0"],
    "a.wav": [b"RIFF\x24\0\0\0WAVEfmt "],
    "a.mp3": [b"ID3\x04\0\0\0\0\0\0", b"\xff\xfb\x90\x64\0\0", b"\xff\xf3\x40\xc4\0\0", b"\xff\xe3\x18\xc4\0\0", b"\xff\xf2\x00\x00"],
    "a.glb": [b"glTF\x02\0\0\0"],
    "a.zip": [b"PK\x03\x04\x14\0", b"PK\x05\x06" + b"\0" * 18, b"PK\x07\x08\0\0\0\0"],
    "a.pdf": [b"%PDF-1.7\n", b"\xef\xbb\xbf%PDF-1.4\n", b"junk" * 100 + b"%PDF-1.5\n"],
    "a.gz": [b"\x1f\x8b\x08\0\0\0\0\0"],
}


@pytest.mark.parametrize("name,head", [(n, h) for n, hs in HEADERS.items() for h in hs])
def test_minimal_valid_headers_are_never_rejected(tmp_path, name, head):
    assert invalid_reason(f"result/{name}", _w(tmp_path, name, head + b"\0" * 32)) is None


@pytest.mark.parametrize("name,data", [
    ("a.gif", lambda: _pil("GIF")), ("a.png", lambda: _pil("PNG")), ("a.jpg", lambda: _pil("JPEG")),
    ("a.webp", lambda: _pil("WEBP")), ("a.bmp", lambda: _pil("BMP")), ("a.wav", _wav),
    ("a.zip", _zip), ("empty.zip", lambda: _zip(empty=True)), ("a.gz", lambda: gzip.compress(b"x")),
])
def test_files_really_written_by_pillow_wave_zipfile_gzip_are_accepted(tmp_path, name, data):
    assert invalid_reason(f"result/{name}", _w(tmp_path, name, data())) is None


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
@pytest.mark.parametrize("ext,args", [
    ("mp4", ["-c:v", "mpeg4"]), ("mov", ["-c:v", "mpeg4"]), ("webm", ["-c:v", "libvpx", "-b:v", "50k"]), ("mkv", ["-c:v", "mpeg4"]),
    ("mp4", ["-c:v", "mpeg4", "-movflags", "+faststart"]), ("mp4", ["-c:v", "mpeg4", "-movflags", "frag_keyframe+empty_moov"]),
])
def test_files_really_written_by_ffmpeg_are_accepted(tmp_path, ext, args):
    out = tmp_path / f"clip.{ext}"
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=64x64:d=0.5:r=10", *args, str(out)],
                       capture_output=True)
    if r.returncode != 0:
        pytest.skip("ffmpeg could not encode: " + r.stderr.decode(errors="replace")[:100])
    assert invalid_reason(f"result/clip.{ext}", out) is None


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
@pytest.mark.parametrize("ext,args", [("mp3", ["-c:a", "libmp3lame"]), ("mp3", ["-c:a", "libmp3lame", "-write_xing", "0", "-id3v2_version", "0"]),
                                      ("ogg", ["-c:a", "libvorbis"]), ("wav", [])])
def test_audio_really_written_by_ffmpeg_is_accepted(tmp_path, ext, args):
    out = tmp_path / f"a.{ext}"
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3", *args, str(out)],
                       capture_output=True)
    if r.returncode != 0:
        pytest.skip("encoder unavailable: " + r.stderr.decode(errors="replace")[:100])
    assert invalid_reason(f"result/a.{ext}", out) is None


def test_the_escape_hatch_disables_the_control(tmp_path, monkeypatch):
    p = _w(tmp_path, "boucle.gif", FAKE.encode())
    assert invalid_reason("boucle.gif", p)
    monkeypatch.setenv("USINE_CHECK_FILE_SIGNATURES", "0")
    assert invalid_reason("boucle.gif", p) is None
