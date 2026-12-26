"""Known adapters: how to call a well-known library for a capability, as the small program the factory runs in the sandbox.

The program protocol is the factory's `subprocess` adapter: `adapter.py <inputs.json> <outputs.json> <out_dir>`; the
inputs file holds {"inputs": {...}, "params": {...}}, the program writes the outputs JSON and its files into <out_dir>.
When no template exists for a candidate, the Skill Builder asks a model to write one from the README and the capability
contract (acquisition.py); it must then pass the same functional test, so a template is only a shortcut, never a proof.
"""

from __future__ import annotations

HEAD = '''import json, sys, pathlib
inp = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
args = {**(inp.get("params") or {}), **(inp.get("inputs") or {})}
out_json, out_dir = pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
out_dir.mkdir(parents=True, exist_ok=True)
'''

TEMPLATES: dict[str, dict[str, str]] = {
    "text.markdown_to_html": {
        "markdown": HEAD + '''import markdown
text = str(args.get("markdown") or args.get("text") or "")
html = markdown.markdown(text, extensions=["extra", "sane_lists"])
(out_dir / "result.html").write_text(html, encoding="utf-8")
out_json.write_text(json.dumps({"html": html, "engine": "markdown " + markdown.__version__}), encoding="utf-8")
''',
        "markdown-it-py": HEAD + '''from markdown_it import MarkdownIt
text = str(args.get("markdown") or args.get("text") or "")
html = MarkdownIt("commonmark").enable("table").render(text)
(out_dir / "result.html").write_text(html, encoding="utf-8")
out_json.write_text(json.dumps({"html": html, "engine": "markdown-it-py"}), encoding="utf-8")
''',
        "mistune": HEAD + '''import mistune
text = str(args.get("markdown") or args.get("text") or "")
html = mistune.html(text)
(out_dir / "result.html").write_text(html, encoding="utf-8")
out_json.write_text(json.dumps({"html": html, "engine": "mistune " + mistune.__version__}), encoding="utf-8")
''',
    },
    "image.qrcode": {
        "segno": HEAD + '''import segno
text = str(args.get("text") or args.get("url") or args.get("data") or "")
qr = segno.make(text, error="m")
scale = int(args.get("scale") or 8)
qr.save(str(out_dir / "qrcode.svg"), scale=scale, border=4)
qr.save(str(out_dir / "qrcode.png"), scale=scale, border=4)
out_json.write_text(json.dumps({"svg": "qrcode.svg", "png": "qrcode.png", "version": qr.version, "engine": "segno " + segno.__version__}), encoding="utf-8")
''',
        "qrcode": HEAD + '''import qrcode, qrcode.image.svg
text = str(args.get("text") or args.get("url") or args.get("data") or "")
img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage)
img.save(str(out_dir / "qrcode.svg"))
out_json.write_text(json.dumps({"svg": "qrcode.svg", "engine": "qrcode"}), encoding="utf-8")
''',
        "pyqrcode": HEAD + '''import pyqrcode
text = str(args.get("text") or args.get("url") or args.get("data") or "")
q = pyqrcode.create(text)
q.svg(str(out_dir / "qrcode.svg"), scale=6)
out_json.write_text(json.dumps({"svg": "qrcode.svg", "engine": "pyqrcode"}), encoding="utf-8")
''',
    },
    "document.pdf_text": {
        "pypdf": HEAD + '''from pypdf import PdfReader
path = str(args.get("path") or args.get("pdf") or "")
reader = PdfReader(path)
text = "\\n".join((p.extract_text() or "") for p in reader.pages)
(out_dir / "text.txt").write_text(text, encoding="utf-8")
out_json.write_text(json.dumps({"text": text, "pages": len(reader.pages), "engine": "pypdf"}), encoding="utf-8")
''',
        "pdfminer.six": HEAD + '''from pdfminer.high_level import extract_text
path = str(args.get("path") or args.get("pdf") or "")
text = extract_text(path)
(out_dir / "text.txt").write_text(text, encoding="utf-8")
out_json.write_text(json.dumps({"text": text, "engine": "pdfminer.six"}), encoding="utf-8")
''',
    },
}

# module a package imports as (when it differs from its name) - used for the availability probe of the component
IMPORT_NAME = {"markdown-it-py": "markdown_it", "pdfminer.six": "pdfminer", "pyqrcode": "pyqrcode"}


def template(capability: str, package: str) -> str | None:
    key = package.lower().split("[")[0].split("=")[0].strip()
    return TEMPLATES.get(capability, {}).get(key)


def import_name(package: str) -> str:
    key = package.lower().split("[")[0].split("=")[0].strip()
    return IMPORT_NAME.get(key, key.replace("-", "_").replace(".", "_"))


# a minimal valid one-page PDF whose text is "Hello Usine", for the functional test of PDF skills
def fixture_pdf() -> bytes:
    stream = b"BT /F1 24 Tf 72 700 Td (Hello Usine) Tj ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


FIXTURES = {"pdf_hello": ("sample.pdf", fixture_pdf)}
