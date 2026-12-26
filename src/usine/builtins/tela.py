"""Optional Tela provider for ``media.video`` (sfumato-ai/tela CLI).

Tela is a local C++20/CUDA inference engine.  This module is only a connector: it never installs
Tela, never downloads weights, never starts a server and runs Tela with ``--offline``.

Licence gate: Tela's current video weights are MiniMax-H3, under a licence whose excluded
territories include the European Union.  The provider therefore stays unavailable until the
operator explicitly attests that the selected weights are licensed for their territory:
``USINE_TELA_LICENSE_OK=1`` or ``<home>/tela_license.json`` with ``{"license_ok": true,
"basis": "..."}``.  That flag records an operator decision; it is not a legal verification.

Environment:
  USINE_TELA_BIN       path to the tela executable (else PATH)
  USINE_TELA_CHECKPOINT checkpoint to pass with --checkpoint (optional; Tela may use its default)
  USINE_TELA_LICENSE_OK  "1" when the operator attests the chosen weights are licensed
  USINE_TELA_TEXT_ENCODER / _VRAM_BUDGET / _SPILL_DIR / _QUANT / _ARGS  local Tela options

Machine configuration (preferred over the environment): ``<home>/tela.json`` with keys ``bin``,
``checkpoint``, ``text_encoder``, ``vram_budget``, ``spill_dir``, ``quant`` (list), ``args``
(list), ``models`` (passed as TELA_MODELS), ``license_ok`` / ``basis`` (attestation).
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .. import host
from ..adapters.base import AdapterError, Result, RunContext
from ..contracts import Artifact

FORMATS = {"carre": "1024x1024", "paysage": "1344x768", "portrait": "768x1344"}
FPS = 24  # Tela's video rate (107 frames ~ 4.46 s, 362 frames ~ 15.1 s in its docs)
_SIZE = re.compile(r"^\d{3,5}x\d{3,5}$")


def _config(settings: Any) -> dict[str, Any]:
    """Optional machine settings from ``<home>/tela.json`` (bin, checkpoint, text_encoder, vram_budget, spill_dir, quant, args, models, license_ok, basis)."""
    home = getattr(settings, "home", None)
    if not home:
        return {}
    try:
        data = json.loads((Path(home) / "tela.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _attestation(settings: Any) -> bool:
    if os.environ.get("USINE_TELA_LICENSE_OK", "").strip().lower() in ("1", "true", "yes"):
        return True
    cfg = _config(settings)
    if cfg.get("license_ok") is True and str(cfg.get("basis") or "").strip():
        return True
    home = getattr(settings, "home", None)
    if not home:
        return False
    try:
        data = json.loads((Path(home) / "tela_license.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return data.get("license_ok") is True and bool(str(data.get("basis") or "").strip())


def _binary(settings: Any = None) -> str | None:
    configured = os.environ.get("USINE_TELA_BIN", "").strip() or str(_config(settings).get("bin") or "").strip()
    if configured:
        return configured if Path(configured).is_file() else None
    return shutil.which("tela")


def _extra(settings: Any) -> list[str]:
    """Local Tela options from USINE_TELA_* env or tela.json: text encoder, VRAM budget, spill dir, quant, extra args."""
    cfg = _config(settings)
    out: list[str] = []
    text_encoder = os.environ.get("USINE_TELA_TEXT_ENCODER", "").strip() or str(cfg.get("text_encoder") or "").strip()
    if text_encoder:
        out += ["--text-encoder", text_encoder]
    vram = os.environ.get("USINE_TELA_VRAM_BUDGET", "").strip() or str(cfg.get("vram_budget") or "").strip()
    if vram:
        out += ["--vram-budget", vram]
    spill = os.environ.get("USINE_TELA_SPILL_DIR", "").strip() or str(cfg.get("spill_dir") or "").strip()
    if spill:
        out += ["--spill-dir", spill]
    quant = os.environ.get("USINE_TELA_QUANT", "").strip() or cfg.get("quant")
    if isinstance(quant, str):
        quant = [x.strip() for x in quant.split(",") if x.strip()]
    if isinstance(quant, (list, tuple)):
        for item in quant:
            if str(item).strip():
                out += ["--quant", str(item).strip()]
    extra = os.environ.get("USINE_TELA_ARGS", "").strip() or cfg.get("args")
    if isinstance(extra, str):
        import shlex
        extra = shlex.split(extra)
    if isinstance(extra, (list, tuple)):
        out += [str(x) for x in extra]
    return out


def check(manifest: Any, settings: Any = None) -> tuple[bool, str]:
    """Fast, side-effect-free availability probe. Never starts Tela or downloads anything."""
    if not _binary(settings):
        return False, "Tela absent : installe le binaire Tela puis renseigne USINE_TELA_BIN (Usine ne télécharge rien)."
    if not _attestation(settings):
        return (
            False,
            "Tela présent mais désactivé : les poids MiniMax-H3 sont interdits dans l'UE. "
            "Renseigne USINE_TELA_LICENSE_OK=1 ou <home>/tela_license.json après avoir vérifié "
            "qu'une licence de poids compatible couvre ton territoire.",
        )
    return True, "Tela disponible (attestation de licence de l'opérateur ; vérifier tela doctor)."


def _prompt(ctx: RunContext) -> str:
    for source in (ctx.params, ctx.inputs):
        for key in ("prompt", "request"):
            value = source.get(key) if isinstance(source, dict) else None
            if isinstance(value, str) and value.strip():
                return value.strip()
    raise AdapterError("Tela: aucun prompt (params.prompt ou inputs.request)")


def _first_frame(ctx: RunContext, value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("image") or value.get("images") or value.get("path")
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if isinstance(value, str) and value.startswith("art_"):
        artifact = ctx.artifacts.store.get(Artifact, value)
        if artifact is None:
            raise AdapterError(f"Tela: image artifact {value!r} introuvable")
        return str(ctx.artifacts.path(artifact))
    if isinstance(value, str) and Path(value).is_file():
        return value
    raise AdapterError("Tela: image d'entrée introuvable (attendu: artifact art_..., chemin local ou liste)")


def _staging_dir(settings: Any) -> Path | None:
    """Optional staging directory: Tela render there, then the file is copied into the run workdir.

    On this Windows host Tela cannot create its output inside <USINE_ROOT> (CreateFileW
    error) although the ACLs are identical to a working folder; rendering to a configured staging
    directory and copying the MP4 avoids that failure (USINE_TELA_STAGING_DIR or tela.json staging_dir).
    """
    value = os.environ.get("USINE_TELA_STAGING_DIR", "").strip() or str(_config(settings).get("staging_dir") or "").strip()
    return Path(value) if value else None


def build_command(exe: str, ctx: RunContext, out: Path) -> list[str]:
    """Build the Tela CLI command without running anything. ``--offline`` is always present."""
    p = ctx.params or {}
    args = [exe, "render", "--offline", "--prompt", _prompt(ctx)]
    settings = getattr(ctx, "settings", None)
    checkpoint = p.get("checkpoint") or os.environ.get("USINE_TELA_CHECKPOINT") or str(_config(settings).get("checkpoint") or "").strip()
    if checkpoint:
        args += ["--checkpoint", str(checkpoint)]
    if p.get("preset"):
        args += ["--preset", str(p["preset"])]
    size = p.get("size") or FORMATS.get(str(p.get("format") or "").lower())
    if size:
        if not _SIZE.match(str(size)):
            raise AdapterError(f"Tela: taille invalide {size!r} (attendu WxH, ex. 1344x768)")
        args += ["--size", str(size)]
    frames = p.get("frames")
    if frames is None and p.get("seconds") is not None:
        frames = max(1, round(float(p["seconds"]) * FPS))
    if frames is not None:
        args += ["--frames", str(int(frames))]
    if p.get("seed") is not None:
        args += ["--seed", str(int(p["seed"]))]
    if p.get("audio"):
        args += ["--audio", str(p["audio"])]
    frame = _first_frame(ctx, p.get("first_frame") or ctx.inputs.get("first_frame") or ctx.inputs.get("image"))
    if frame:
        args += ["--first-frame", frame]
    args += _extra(settings)
    args += ["-o", str(out)]
    return args


def video(ctx: RunContext) -> Result:
    """Run Tela locally for one video and save the produced MP4 as ``result/video.mp4``."""
    exe = _binary(getattr(ctx, "settings", None))
    if not exe:
        raise AdapterError("Tela absent : renseigne USINE_TELA_BIN vers l'exécutable Tela.")
    if not _attestation(ctx.settings):
        raise AdapterError(
            "Tela bloqué par la licence : poids MiniMax-H3 interdits dans l'UE. "
            "Attestation opérateur requise (USINE_TELA_LICENSE_OK=1 ou <home>/tela_license.json)."
        )
    out_dir = ctx.workdir / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "tela.mp4"
    staging = _staging_dir(getattr(ctx, "settings", None))
    render_out = out
    if staging is not None:
        staging.mkdir(parents=True, exist_ok=True)
        render_out = staging / f"tela-{getattr(ctx, 'run_id', 'run')}.mp4"
    cmd = build_command(exe, ctx, render_out)
    env = {**os.environ, "TELA_OFFLINE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    models = str(_config(getattr(ctx, "settings", None)).get("models") or "").strip()
    if models:
        env["TELA_MODELS"] = models
    timeout = max(1.0, ctx.remaining_s)
    ctx.progress(0, 1, "Tela render")
    code, text = host.run_command(cmd, str(ctx.workdir), timeout, env=env)
    if code == 124:
        raise AdapterError(f"Tela: délai dépassé ({timeout:.0f} s), arbre de processus arrêté")
    if code != 0:
        raise AdapterError(f"Tela a échoué (code {code}) : {(text or '')[-1200:]}")
    if staging is not None and render_out != out:
        if not render_out.is_file() or render_out.stat().st_size == 0:
            raise AdapterError(f"Tela n'a produit aucun MP4 : {(text or '')[-800:]}")
        import shutil as _shutil
        _shutil.copyfile(render_out, out)
    if not out.is_file() or out.stat().st_size == 0:
        raise AdapterError(f"Tela n'a produit aucun MP4 : {(text or '')[-800:]}")
    artifact = ctx.save_file("result/video.mp4", out, kind="file", mime="video/mp4")
    ctx.progress(1, 1, "Tela terminé")
    return Result(
        outputs={"video": artifact.id, "provider": "tela"},
        log=(text or "")[-2000:],
    )
