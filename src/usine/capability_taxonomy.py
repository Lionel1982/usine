"""What a request can ask of the factory, as functional capabilities (Capability Resolver, step 1).

Each entry says, once and in data (not in code per tool):
  triggers     words (French and English) that make a request need it;
  consumes / produces  artifact types, so a chain can be checked before it runs (a rig needs a mesh, an animation a rig);
  satisfied_by capability names the factory ALREADY has in its component registry (builtin, MCP...);
  mandatory    true: a plan without it does not answer the request (the factory refuses to deliver a static mesh silently);
  search       what to look for when nobody provides it: need text, language, known package names, Hugging Face task;
  selftest     a deterministic functional test a new provider must pass before it counts (see acquisition.py);
  acquirable   whether the factory may fetch it alone (local, free, sandboxable) or a person must install it.

The taxonomy is only a vocabulary: a name absent here is still resolved against the registry as is.
"""

from __future__ import annotations

from typing import Any

C: dict[str, dict[str, Any]] = {
    # ------------------------------------------------------------------ documents and general utilities
    "text.markdown_to_html": {
        "title": "Markdown to HTML", "domain": "documents",
        "triggers": ["markdown", "md vers html", "markdown to html", "convertir markdown", "html a partir de markdown"],
        "consumes": ["text/markdown"], "produces": ["text/html"],
        "search": {"need": "markdown to html converter python", "language": "python", "names": ["markdown", "markdown-it-py", "mistune"], "kinds": ["pypi", "github"]},
        "selftest": {"inputs": {"markdown": "# Titre\n\n* a\n* b\n\n**gras**"}, "expect": {"contains": ["<h1", "<li>", "<strong>"], "output": "html"}},
    },
    "image.qrcode": {
        "title": "QR code generation", "domain": "images", "mandatory": True,
        "triggers": ["qr code", "qrcode", "qr-code", "code qr", "flashcode"],
        "consumes": ["text/plain"], "produces": ["image/svg+xml", "image/png"],
        "search": {"need": "qr code generator python", "language": "python", "names": ["segno", "qrcode", "pyqrcode"], "kinds": ["pypi", "github"]},
        "selftest": {"inputs": {"text": "https://example.org/usine"}, "expect": {"file_suffix": [".svg", ".png"], "contains_file": ["<svg", "PNG"]}},
    },
    "document.pdf_text": {
        "title": "Extract text from a PDF", "domain": "documents",
        "triggers": ["extraire le texte d'un pdf", "pdf vers texte", "pdf to text", "lire un pdf", "extract text from pdf"],
        "consumes": ["application/pdf"], "produces": ["text/plain"], "file_inputs": {"path": [".pdf"]},
        "search": {"need": "pdf text extraction python", "language": "python", "names": ["pypdf", "pdfminer.six", "pdfplumber"], "kinds": ["pypi", "github"]},
        "selftest": {"fixture": "pdf_hello", "expect": {"contains": ["Hello"], "output": "text"}},
    },
    # ------------------------------------------------------------------ images
    "image.generate": {
        "title": "Image generation", "domain": "images", "mandatory": True,
        "triggers": ["image", "illustration", "dessin", "affiche", "portrait", "personnage", "concept art", "visuel", "picture", "illustrer"],
        "consumes": ["text/prompt"], "produces": ["image/png"], "satisfied_by": ["media.image", "media.workflow"],
        "search": {"need": "text to image diffusion model", "kinds": ["huggingface", "github"], "pipeline_tag": "text-to-image"},
    },
    "image.edit": {
        "title": "Image editing", "domain": "images",
        "triggers": ["retoucher", "modifier l'image", "editer l'image", "image edit", "inpaint", "retouche", "changer la tenue", "changer les vetements"],
        "consumes": ["image/png"], "produces": ["image/png"], "satisfied_by": ["media.workflow"],
        "search": {"need": "image editing instruction model", "kinds": ["huggingface", "github"], "pipeline_tag": "image-to-image"},
    },
    "image.character_consistency": {
        "title": "Character consistency across images", "domain": "images",
        "triggers": ["meme personnage", "coherence du personnage", "character consistency", "consistent character", "identite du personnage", "cohérence du personnage"],
        "consumes": ["image/png"], "produces": ["image/png"], "satisfied_by": ["media.workflow"],
        "search": {"need": "consistent character generation lora ip-adapter", "kinds": ["huggingface", "github"]},
    },
    # ------------------------------------------------------------------ video
    "video.generate": {
        "title": "Video generation (text/image to video)", "domain": "video", "mandatory": True,
        "triggers": ["video", "vidéo", "clip", "animation video", "court metrage", "court-métrage", "film", "scene de combat", "scène de combat", "image-to-video", "text-to-video"],
        "consumes": ["text/prompt", "image/png"], "produces": ["video/mp4"], "satisfied_by": ["media.video", "media.workflow"],
        "search": {"need": "image to video generation model", "kinds": ["huggingface", "github"], "pipeline_tag": "image-to-video"},
    },
    "video.assemble": {
        "title": "Video editing and assembly", "domain": "video",
        "triggers": ["montage", "assembler les plans", "assemblage", "concatener", "bout a bout", "video editing", "stitch clips", "concatenate videos", "clips ensemble"],
        "consumes": ["video/mp4"], "produces": ["video/mp4"], "satisfied_by": ["deliver.package"],
        "search": {"need": "video concatenation ffmpeg python", "language": "python", "names": ["moviepy", "ffmpeg-python"], "kinds": ["pypi", "github"]},
    },
    # ------------------------------------------------------------------ 3D
    "3d.generate": {
        "title": "3D generation (image/text to mesh)", "domain": "3d", "mandatory": True,
        "triggers": ["3d", "modele 3d", "modèle 3d", "mesh", "personnage 3d", "glb", "fbx", "obj", "trellis", "hunyuan3d"],
        "consumes": ["image/png"], "produces": ["model/mesh"], "satisfied_by": ["media.workflow"],
        "search": {"need": "image to 3d mesh", "kinds": ["huggingface", "github"], "pipeline_tag": "image-to-3d"},
    },
    "3d.cad_part": {
        "title": "Precisely dimensioned printable part (parametric CAD, OpenSCAD)", "domain": "3d", "mandatory": True,
        "triggers": ["equerre", "boitier", "bride", "entretoise", "support d'etagere", "support d etagere", "support de etagere",
                     "trou de vis", "trous de vis", "openscad", "parametrique", "cotes exactes", "dimensions exactes",
                     "piece mecanique", "cuve", "couvercle"],
        "consumes": ["text/spec"], "produces": ["model/mesh"], "satisfied_by": ["3d.parametric.scad"],
        # a part whose millimetres are given is DRAWN, not generated: an image-to-mesh workflow would produce an unrelated object
        "supersedes": ["3d.generate"],
        "search": {"need": "parametric cad openscad freecad python", "kinds": ["github"]},
    },
    "3d.print_prepare": {
        "title": "Print preparation (measured check, repair, STL/3MF export, conformity report)", "domain": "3d",
        "triggers": ["etanche", "watertight", "fichier stl pret", "stl pret pour le slicer", "rapport de conformite", "3mf",
                     "repare le fichier", "reparer le maillage", "verifier l'imprimabilite"],
        "consumes": ["model/mesh"], "produces": ["file/stl"], "satisfied_by": ["3d.print.prepare", "3d.print.check"],
        "search": {"need": "mesh repair watertight stl export", "kinds": ["github"]},
    },
    "3d.retopology": {
        "title": "Retopology", "domain": "3d",
        "triggers": ["retopologie", "retopology", "quad remesh", "remaillage", "topologie propre", "animation-ready"],
        "consumes": ["model/mesh"], "produces": ["model/mesh"], "satisfied_by": ["mcp.blender.execute_blender_code"],
        "search": {"need": "automatic retopology quad remesh", "kinds": ["github", "huggingface"]},
    },
    "3d.uv_textures": {
        "title": "UV unwrapping and textures", "domain": "3d",
        "triggers": ["uv", "texture", "textures", "depliage uv", "dépliage", "pbr", "materiaux", "matériaux"],
        "consumes": ["model/mesh"], "produces": ["model/textured"], "satisfied_by": ["media.workflow", "mcp.blender.execute_blender_code"],
        "search": {"need": "mesh texture generation uv unwrap", "kinds": ["huggingface", "github"], "pipeline_tag": "image-to-3d"},
    },
    "3d.rigging": {
        "title": "Automatic rigging (skeleton and skin weights)", "domain": "3d", "mandatory": True,
        "triggers": ["rig", "rigge", "riggé", "rigging", "squelette", "skeleton", "armature", "skin weights", "personnage riggé", "rigged"],
        "consumes": ["model/mesh", "model/textured"], "produces": ["model/rigged"],
        "satisfied_by": ["mcp.blender.rigging"],
        "search": {"need": "automatic rigging skeleton skin weights mesh", "kinds": ["github", "huggingface"]},
        "program": "blender", "file_inputs": {"glb": [".glb"]},
        "selftest": {"fixture": "humanoid_glb", "expect": {"file_suffix": [".glb"], "contains": ['"skinned": true']}},
    },
    "3d.animation": {
        "title": "Skeletal animation (walk cycle)", "domain": "3d", "mandatory": True,
        "triggers": ["animation de marche", "walk cycle", "cycle de marche", "animer", "marche", "mixamo", "walking animation"],
        "consumes": ["model/rigged"], "produces": ["model/animated"], "satisfied_by": ["mcp.blender.animation"],
        "search": {"need": "motion retargeting walk cycle animation", "kinds": ["github", "huggingface"]},
        "program": "blender", "file_inputs": {"glb": [".glb"]},
        "selftest": {"fixture": "rigged_humanoid_glb", "expect": {"file_suffix": [".glb"], "contains": ['"skinned": true']}},
    },
    "export.web_capture": {
        "title": "PNG and animated GIF capture of a web page", "domain": "web",
        "triggers": ["gif anime", "gif animé", "animated gif", "capture png", "capture de la page", "capture d'ecran", "capture d'écran",
                     "screenshot", "exporter en gif", "export gif", "boucle gif"],
        "consumes": ["text/html"], "produces": ["image/png", "image/gif"], "satisfied_by": ["export.web_capture"],
        "search": {"need": "playwright screenshot animated gif capture", "language": "python", "names": ["playwright"], "kinds": ["pypi"]},
    },
    "3d.export_glb": {
        "title": "Export GLB / FBX / OBJ", "domain": "3d", "mandatory": True,
        "triggers": ["glb", "gltf", "fbx", "obj", "exporter", "export", "livrer un glb"],
        "consumes": ["model/mesh", "model/rigged", "model/animated"], "produces": ["model/glb"], "satisfied_by": ["deliver.package", "mcp.blender.execute_blender_code"],
        "search": {"need": "glb export blender python", "language": "python", "kinds": ["github"]},
    },
    "3d.inspect": {
        "title": "Inspection of a 3D result", "domain": "3d",
        "triggers": ["inspecter", "inspection", "verifier le glb", "valider le glb", "inspect"],
        "consumes": ["model/glb"], "produces": ["report/inspection"], "satisfied_by": ["render.multiview", "review.expert"],
        "search": {"need": "glb validator inspection", "kinds": ["github"]},
    },
    # ------------------------------------------------------------------ audio
    "audio.music": {
        "title": "Music generation", "domain": "audio",
        "triggers": ["musique", "chanson", "morceau", "music", "song", "ace-step", "yue", "bande son", "soundtrack", "composer"],
        "consumes": ["text/prompt"], "produces": ["audio/wav"], "satisfied_by": ["audio.music"],
        "search": {"need": "text to music generation", "kinds": ["huggingface", "github"], "pipeline_tag": "text-to-audio"},
    },
    "audio.sfx": {
        "title": "Sound effects", "domain": "audio",
        "triggers": ["bruitage", "bruitages", "effet sonore", "effets sonores", "sound effect", "sfx", "son d'explosion", "bruit de"],
        "consumes": ["text/prompt"], "produces": ["audio/wav"], "satisfied_by": ["audio.sfx", "audio.sfx_real"],
        "search": {"need": "text to sound effect generation", "kinds": ["huggingface", "github"], "pipeline_tag": "text-to-audio"},
    },
    "audio.stems": {
        "title": "Stem separation", "domain": "audio",
        "triggers": ["stems", "separer les pistes", "séparer les pistes", "voix et instruments", "source separation", "demucs"],
        "consumes": ["audio/wav"], "produces": ["audio/stems"],
        "search": {"need": "music source separation stems", "language": "python", "names": ["demucs"], "kinds": ["pypi", "github", "huggingface"]},
    },
    "audio.speech": {
        "title": "Speech synthesis", "domain": "audio",
        "triggers": ["synthese vocale", "synthèse vocale", "voix off", "text to speech", "tts", "narration", "doublage"],
        "consumes": ["text/plain"], "produces": ["audio/wav"], "satisfied_by": ["audio.voice"],
        "search": {"need": "text to speech local", "kinds": ["huggingface", "github"], "pipeline_tag": "text-to-speech"},
    },
    "audio.mix_master": {
        "title": "Mixing and mastering", "domain": "audio",
        "triggers": ["mixage", "mastering", "masteriser", "mix", "loudness", "normaliser le son"],
        "consumes": ["audio/wav"], "produces": ["audio/wav"],
        "search": {"need": "audio mastering loudness normalization python", "language": "python", "names": ["pyloudnorm", "pedalboard"], "kinds": ["pypi", "github"]},
    },
    # ------------------------------------------------------------------ software
    "software.code": {
        "title": "Code writing", "domain": "software", "mandatory": True,
        "triggers": ["application", "logiciel", "programme", "script", "code", "site web", "jeu", "outil python", "fonctionnalité", "feature"],
        "consumes": ["text/spec"], "produces": ["code/project"], "satisfied_by": ["software.generate", "software.change"],
    },
    "software.test": {
        "title": "Tests", "domain": "software",
        "triggers": ["tests", "test", "pytest", "verifier", "vérifier", "tester"],
        "consumes": ["code/project"], "produces": ["report/tests"], "satisfied_by": ["software.test", "software.verify"],
    },
    "software.debug": {
        "title": "Debugging", "domain": "software",
        "triggers": ["debug", "bug", "corriger", "réparer", "reparer", "erreur", "fix"],
        "consumes": ["code/project"], "produces": ["code/project"], "satisfied_by": ["software.repair"],
    },
    "code.simplify": {
        "title": "Code simplification", "domain": "software",
        "triggers": ["simplifier", "refactoriser", "refactorisation", "réduire le code", "reduire le code", "code dupliqué", "doublons", "dette technique", "alléger", "nanolize"],
        "consumes": ["code/project"], "produces": ["code/project", "report/simplification"], "satisfied_by": ["code.simplify", "code.measure"],
    },
    "browser.automation": {
        "title": "Browser automation", "domain": "software",
        "triggers": ["automatiser le navigateur", "navigateur", "browser automation", "playwright", "capture d'ecran", "capture d'écran", "screenshot", "scraper"],
        "consumes": ["text/spec"], "produces": ["image/png", "text/html"],
        "search": {"need": "browser automation headless", "language": "python", "names": ["playwright"], "kinds": ["pypi", "github"]},
    },
    "software.package": {
        "title": "Packaging and distribution", "domain": "software",
        "triggers": ["packaging", "livrer", "archive", "zip", "installeur", "installer", "distribution", "pyinstaller", "package"],
        "consumes": ["code/project"], "produces": ["archive/zip"], "satisfied_by": ["deliver.package"],
    },
}


def get(name: str) -> dict[str, Any] | None:
    return C.get(name)


def names() -> list[str]:
    return sorted(C)
