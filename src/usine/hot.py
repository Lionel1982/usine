"""Réglages rechargeables à chaud (décision de the owner, 25/12 : une usine qui apprend ne doit pas redémarrer pour apprendre).

CE QUI SE RECHARGE SANS REDÉMARRAGE (des données, relues et validées avant prise en compte)
  1. Les consignes des agents : planificateur, décomposeur, vérificateur de plan, codeur.
     Fichier `<home>/hot/prompts/<clé>.md` ; absent = consigne d'origine du code. Clés : voir PROMPTS.
  2. usine.toml : les sections de HOT_SECTIONS (modèles, limites du plan, règles de revue, autonomie, recherche web...).
     Les autres sections (réseau, chemins, ressources, projets, Discord) demandent un redémarrage : le rechargement le dit.
  3. Les manifestes de composants (`*.toml` des dossiers de composants) : un manifeste neuf ou modifié est enregistré.
  4. Les recettes, la mémoire, le journal des compétences, le savoir appris : déjà relus à chaque usage, rien à faire.

CE QUI DEMANDE ENCORE UN REDÉMARRAGE : le code Python (`*.py`), et la suppression d'un composant.

GARANTIES
  - Validation avant prise en compte : un fichier invalide (texte vide, trop long, TOML cassé, section invalide, manifeste
    invalide) est REFUSÉ ; l'usine garde la dernière version valide et l'erreur est visible (entête, `GET /api/hot`).
  - Chaque version acceptée est archivée (`<home>/hot/history`, `config_revisions` pour usine.toml) : `rollback()` revient en arrière.
  - La version des réglages (`r12` : nombre de changements acceptés) est affichée dans l'entête, à côté de la version du code.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import threading
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

log = logging.getLogger("usine.hot")

# clé -> (module, attribut) où se trouve la consigne d'origine. Le remplacement se fait dans `llm.ask_model`.
PROMPTS: dict[str, tuple[str, str]] = {
    "planner.system": ("usine.builtins.planner", "SYSTEM"),
    "decomposer.system": ("usine.builtins.decompose", "SYSTEM"),
    "plan-check.system": ("usine.builtins.plan_check", "SYSTEM"),
    "coder.system": ("usine.builtins.software", "SYSTEM"),
}
HOT_SECTIONS = ("models", "llm", "plan", "review", "autonomy", "meta", "websearch", "workflow", "preempt", "capability_engine", "connection")
PROMPT_MIN, PROMPT_MAX = 20, 24000
POLL_S = 1.5

_lock = threading.RLock()
_states: dict[str, _State] = {}


class _State:
    def __init__(self, home: Path):
        self.home = home
        self.prompts: dict[str, dict[str, Any]] = {}  # clé -> {stamp, text|None, sha, since, error}
        self.settings: dict[str, Any] = {"stamp": None, "sha": "", "since": "", "error": "", "restart_needed": [], "applied_mtime_ns": 0}
        self.components: dict[str, tuple[int, int]] = {}
        self.component_errors: dict[str, str] = {}
        self.defaults: dict[str, str] = {}
        self.last_change = 0.0  # dernier apprentissage accepté dans CE processus (avant le démarrage : restart_pending.STARTED)
        self.last_check = 0.0
        self.last_components_scan = 0.0
        self.count = _count_accepted(home)


# ------------------------------------------------------------------ journal / archive

def _dir(home: Path) -> Path:
    return Path(home) / "hot"


def _journal(home: Path, event: str, what: str, **extra: Any) -> None:
    if event in ("accepted", "rollback"):
        state(home).last_change = time.time()  # lu par stale_plans : un plan fait avant est périmé
    try:
        d = _dir(home)
        d.mkdir(parents=True, exist_ok=True)
        row = {"at": datetime.now(UTC).isoformat(), "event": event, "what": what, **extra}
        with (d / "journal.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _count_accepted(home: Path) -> int:
    f = _dir(home) / "journal.jsonl"
    if not f.is_file():
        return 0
    try:
        return sum(1 for ln in f.read_text(encoding="utf-8").splitlines() if '"event": "accepted"' in ln or '"event": "rollback"' in ln)
    except OSError:
        return 0


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def state(home: str | Path) -> _State:
    h = Path(home)
    key = str(h.resolve())
    with _lock:
        st = _states.get(key)
        if st is None:
            st = _states[key] = _State(h)
        return st


def version_label(home: str | Path) -> str:
    return f"r{state(home).count}"


# ------------------------------------------------------------------ 1. consignes

def prompt_path(home: str | Path, key: str) -> Path:
    return _dir(Path(home)) / "prompts" / f"{key}.md"


def validate_prompt(text: str) -> str | None:
    """None si la consigne est acceptable, sinon la raison du refus (en français, montrée telle quelle)."""
    body = (text or "").strip()
    if len(body) < PROMPT_MIN:
        return f"consigne trop courte ({len(body)} caractères, minimum {PROMPT_MIN})"
    if len(body) > PROMPT_MAX:
        return f"consigne trop longue ({len(body)} caractères, maximum {PROMPT_MAX})"
    if "\x00" in body or "\ufffd" in body:
        return "caractères illisibles (fichier abîmé ou mal encodé)"
    if any(m in body for m in ("<<<<<<<", ">>>>>>>")):
        return "marques de conflit de fusion dans le fichier"
    return None


def _default_of(st: _State, key: str) -> str:
    if key not in st.defaults:
        mod, attr = PROMPTS[key]
        st.defaults[key] = str(getattr(importlib.import_module(mod), attr))
    return st.defaults[key]


def _archive_prompt(home: Path, key: str, text: str, sha: str) -> int:
    """Archive une version acceptée (sauf si c'est déjà la dernière archivée, par exemple après un retour arrière)."""
    folder = _dir(home) / "history" / key
    folder.mkdir(parents=True, exist_ok=True)
    existing = sorted(folder.glob("*.md"))
    if existing and _sha(existing[-1].read_text(encoding="utf-8")) == sha:
        return int(existing[-1].stem)
    n = (int(existing[-1].stem) if existing else 0) + 1
    (folder / f"{n:04d}.md").write_text(text, encoding="utf-8")
    return n


def _scan_prompts(st: _State) -> None:
    for key in PROMPTS:
        path = prompt_path(st.home, key)
        entry = st.prompts.setdefault(key, {"stamp": None, "text": None, "sha": "", "since": "", "error": ""})
        try:
            stat = path.stat()
            stamp: Any = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = None
        if stamp == entry["stamp"]:
            continue
        entry["stamp"] = stamp
        if stamp is None:  # fichier retiré : retour à la consigne d'origine
            if entry["text"] is not None:
                _journal(st.home, "accepted", f"prompt:{key}", note="retour à la consigne d'origine", sha=None)
                st.count += 1
            entry.update(text=None, sha="", since=datetime.now(UTC).isoformat(), error="")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            entry["error"] = f"lecture impossible : {e}"
            _journal(st.home, "rejected", f"prompt:{key}", reason=entry["error"])
            continue
        problem = validate_prompt(text)
        if problem:  # on garde ce qui tournait avant (texte précédent, ou consigne d'origine)
            entry["error"] = problem
            _journal(st.home, "rejected", f"prompt:{key}", reason=problem)
            log.warning("consigne %s refusée : %s", key, problem)
            continue
        sha = _sha(text)
        entry["error"] = ""
        if sha != entry["sha"]:
            n = _archive_prompt(st.home, key, text, sha)
            entry.update(text=text.strip(), sha=sha, since=datetime.now(UTC).isoformat())
            st.count += 1
            _journal(st.home, "accepted", f"prompt:{key}", sha=sha[:12], archive=n)


def system_for(home: str | Path | None, system: str) -> str:
    """Consigne à envoyer au modèle : la version rechargée si `system` est la consigne d'origine d'une clé connue."""
    if not home or not system:
        return system
    try:
        st = state(home)
        refresh(home)
        for key, entry in st.prompts.items():
            if entry["text"] is not None and _default_of(st, key) == system:
                return entry["text"]
    except Exception:  # le rechargement ne doit jamais empêcher un appel au modèle
        log.exception("rechargement des consignes")
    return system


# ------------------------------------------------------------------ 2. usine.toml

def _sync(target: Any, source: Any) -> None:
    """Copie `source` dans `target` en gardant l'identité des objets (les modules qui gardent une référence voient le changement)."""
    from pydantic import BaseModel

    for name in type(source).model_fields:
        new, old = getattr(source, name), getattr(target, name)
        if isinstance(new, BaseModel) and isinstance(old, BaseModel) and type(new) is type(old):
            _sync(old, new)
        elif isinstance(new, dict) and isinstance(old, dict):
            old.clear()
            old.update(new)
        elif isinstance(new, list) and isinstance(old, list):
            old[:] = new
        else:
            setattr(target, name, new)


def _dump(settings: Any, name: str) -> Any:
    v = getattr(settings, name)
    return v.model_dump(mode="json") if hasattr(v, "model_dump") else json.loads(json.dumps(v, default=str))


def reload_settings(settings: Any) -> dict[str, Any]:
    """Relit usine.toml si le fichier a changé ; applique les sections à chaud, signale les autres. Ne lève jamais."""
    from . import config, config_revisions

    st = state(settings.home)
    path = Path(settings.home) / "usine.toml"
    try:
        stat = path.stat()
    except OSError:
        return st.settings
    stamp = (stat.st_mtime_ns, stat.st_size)
    cur = st.settings
    if stamp == cur["stamp"]:
        return cur
    cur["stamp"] = stamp
    try:
        text = path.read_text(encoding="utf-8-sig")
        tomllib.loads(text)
        new = config.load(settings.home)  # validation complète (pydantic) AVANT de toucher aux réglages en cours
    except Exception as e:
        cur["error"] = f"usine.toml refusé, l'ancien reste en vigueur : {str(e).splitlines()[0][:200] if str(e) else type(e).__name__}"
        _journal(settings.home, "rejected", "usine.toml", reason=cur["error"])
        log.warning(cur["error"])
        return cur
    sha = _sha(text)
    restart = [n for n in type(new).model_fields if n not in HOT_SECTIONS and _dump(new, n) != _dump(settings, n)]
    # `projects`, chemins et ports se comparent tels quels : une différence demande un redémarrage
    changed = [n for n in HOT_SECTIONS if _dump(new, n) != _dump(settings, n)]
    first = not cur["sha"]
    if changed and not first:
        config_revisions.record(path, reason="avant rechargement à chaud", by="hot")
    for n in changed:
        old, val = getattr(settings, n), getattr(new, n)
        if isinstance(old, BaseModel) and type(old) is type(val):
            _sync(old, val)
        elif isinstance(old, dict):
            old.clear()
            old.update(val)
        else:
            setattr(settings, n, val)
    cur.update(error="", restart_needed=restart, applied_mtime_ns=stat.st_mtime_ns, sha=sha, since=datetime.now(UTC).isoformat())
    if changed and not first:
        config_revisions.record(path, reason="rechargé à chaud : " + ", ".join(changed), by="hot")
        st.count += 1
        _journal(settings.home, "accepted", "usine.toml", sections=changed, restart_needed=restart, sha=sha[:12])
    return cur


# ------------------------------------------------------------------ 3. composants

def reload_components(settings: Any, registry: Any) -> list[str]:
    """Enregistre les manifestes neufs ou modifiés des dossiers de composants. Un manifeste invalide est refusé, le reste continue."""
    from .contracts import ComponentManifest

    st = state(settings.home)
    loaded: list[str] = []
    primed = getattr(st, "_components_primed", False)
    seen: dict[str, tuple[int, int]] = {}
    for folder in settings.components_dirs:
        folder = Path(folder)
        if not folder.is_dir():
            continue
        for f in sorted(folder.iterdir()):
            if f.suffix not in (".toml", ".json"):
                continue
            try:
                stat = f.stat()
            except OSError:
                continue
            stamp = (stat.st_mtime_ns, stat.st_size)
            seen[str(f)] = stamp
            if st.components.get(str(f)) == stamp:
                continue
            if not primed:
                continue  # avant `prime` : ce qui existe est déjà chargé au démarrage
            try:
                raw = tomllib.loads(f.read_text(encoding="utf-8-sig")) if f.suffix == ".toml" else json.loads(f.read_text(encoding="utf-8-sig"))
                m = ComponentManifest.model_validate(raw)
            except Exception as e:
                st.component_errors[str(f)] = f"{f.name} refusé : {str(e).splitlines()[0][:160]}"
                _journal(settings.home, "rejected", f"component:{f.name}", reason=st.component_errors[str(f)])
                continue
            st.component_errors.pop(str(f), None)
            registry.register(m, source=str(f))
            loaded.append(m.id)
            st.count += 1
            _journal(settings.home, "accepted", f"component:{m.id}", file=f.name)
    st.components = seen
    st._components_primed = True  # type: ignore[attr-defined]
    return loaded


# ------------------------------------------------------------------ boucle

def refresh(home_or_settings: Any, registry: Any = None, force: bool = False) -> None:
    """Relit ce qui a changé (au plus une fois toutes les POLL_S secondes). Ne lève jamais."""
    settings = None if isinstance(home_or_settings, (str, Path)) else home_or_settings
    home = Path(settings.home if settings is not None else home_or_settings)
    st = state(home)
    now = time.monotonic()
    with _lock:
        if not force and now - st.last_check < POLL_S:
            return
        st.last_check = now
    try:
        _scan_prompts(st)
        from . import hot_code

        def jr(event: str, what: str, note: str) -> None:
            _journal(home, event, what, note=note)
            if event == "accepted":
                st.count += 1

        hot_code.reload_changed(jr)
        if settings is not None:
            reload_settings(settings)
            if registry is not None:
                reload_components(settings, registry)
    except Exception:
        log.exception("rechargement à chaud")


def prime(settings: Any, registry: Any) -> None:
    """À appeler une fois le démarrage terminé : ce qui est sur disque maintenant est déjà chargé."""
    from . import hot_code

    hot_code.prime()
    st = state(settings.home)
    seen = {}
    for folder in settings.components_dirs:
        folder = Path(folder)
        if folder.is_dir():
            for f in folder.iterdir():
                if f.suffix in (".toml", ".json"):
                    try:
                        s = f.stat()
                        seen[str(f)] = (s.st_mtime_ns, s.st_size)
                    except OSError:
                        pass
    st.components = seen
    st._components_primed = True  # type: ignore[attr-defined]
    reload_settings(settings)  # fixe l'empreinte de départ sans rien appliquer de neuf
    refresh(settings, registry, force=True)


_stops: dict[str, threading.Event] = {}


def stop_watcher(home: str | Path) -> None:
    ev = _stops.pop(str(Path(home).resolve()), None)
    if ev is not None:
        ev.set()


def start_watcher(settings: Any, registry: Any, every_s: float = 2.0) -> threading.Thread:
    prime(settings, registry)
    stop = _stops[str(Path(settings.home).resolve())] = threading.Event()

    def loop() -> None:
        while not stop.wait(every_s):
            refresh(settings, registry, force=True)

    t = threading.Thread(target=loop, name="usine-hot-reload", daemon=True)
    t.start()
    return t


# ------------------------------------------------------------------ retour arrière

def rollback(settings_or_home: Any, what: str) -> dict[str, Any]:
    """Revient à la version précédente. `what` : une clé de consigne, ou `usine.toml`. Le watcher reprend le fichier ensuite."""
    is_path = isinstance(settings_or_home, (str, Path))
    home = Path(settings_or_home if is_path else settings_or_home.home)
    st = state(home)
    if what == "usine.toml":
        from . import config_revisions

        path = home / "usine.toml"
        hist = config_revisions.history(path)
        if not hist:
            raise KeyError("aucune version archivée de usine.toml")
        cur_sha = _sha(path.read_text(encoding="utf-8-sig")) if path.is_file() else ""
        target = hist[-1] if hist[-1].get("sha256") != cur_sha else (hist[-2] if len(hist) > 1 else None)
        if target is None:
            raise KeyError("pas de version antérieure de usine.toml")
        out = config_revisions.restore(path, target["id"], by="hot-rollback")
        _journal(home, "rollback", "usine.toml", to=target["id"])
        st.count += 1
        if not is_path:
            st.settings["stamp"] = None
            reload_settings(settings_or_home)
        return {"what": what, "restored": target["id"], **{k: v for k, v in out.items() if k != "restored"}}
    if what not in PROMPTS:
        raise KeyError(f"réglage inconnu : {what}")
    folder = _dir(home) / "history" / what
    versions = sorted(folder.glob("*.md")) if folder.is_dir() else []
    path = prompt_path(home, what)
    if not path.is_file():
        raise KeyError("rien à annuler : la consigne d'origine est déjà en vigueur")
    current = _sha(path.read_text(encoding="utf-8"))
    if versions and _sha(versions[-1].read_text(encoding="utf-8")) == current:
        versions[-1].unlink()  # pile des versions : on dépile celle qu'on quitte
        versions = versions[:-1]
    previous = versions[-1] if versions else None
    if previous is not None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(previous.read_text(encoding="utf-8"), encoding="utf-8")
        tmp.replace(path)
        to = previous.stem
    else:  # plus rien d'archivé avant : retour à la consigne d'origine du code
        path.unlink()
        to = "origine"
    _journal(home, "rollback", what, to=to)
    st.count += 1
    st.prompts.get(what, {}).update(stamp="reset")
    refresh(home, force=True)
    return {"what": what, "restored": to}


# ------------------------------------------------------------------ état affiché

def brief(home: str | Path) -> dict[str, Any]:
    """Le peu qu'il faut à l'entête : version des réglages, erreurs, ce qui attend un redémarrage."""
    st = state(home)
    errors = [f"{k} : {e['error']}" for k, e in st.prompts.items() if e.get("error")]
    if st.settings.get("error"):
        errors.append(st.settings["error"])
    errors += list(st.component_errors.values())
    from . import hot_code

    errors += hot_code.errors()
    return {"version": f"r{st.count}", "errors": errors, "restart_needed": list(st.settings.get("restart_needed") or [])}


def status(home: str | Path) -> dict[str, Any]:
    st = state(home)
    prompts = [{"key": k, "source": "modifiée" if st.prompts.get(k, {}).get("text") else "origine",
                "since": st.prompts.get(k, {}).get("since", ""), "sha": (st.prompts.get(k, {}).get("sha") or "")[:12],
                "error": st.prompts.get(k, {}).get("error", ""), "file": str(prompt_path(home, k))} for k in PROMPTS]
    return brief(home) | {
        "prompts": prompts,
        "settings": {"since": st.settings.get("since", ""), "sha": (st.settings.get("sha") or "")[:12], "hot_sections": list(HOT_SECTIONS)},
        "needs_restart": ["le code Python (*.py)", "la suppression d'un composant", *[f"usine.toml : {n}" for n in st.settings.get("restart_needed") or []]],
    }
