"""Le code des opérations, des contrôles et des réparations se recharge à chaud ; seul le NOYAU demande un redémarrage (26/12).

Décision de the owner (26/12) : les améliorations automatiques de l'usine ne doivent pas la faire redémarrer.

CE QUI SE RECHARGE (liste blanche HOT_PREFIXES) : les opérations de workflow (`usine.wf.*`, dont `ops_native.py`), les composants
intégrés (`usine.builtins.*` : planificateur, 3D, impression, vidéo...), les contrôles (`usine.quality.*`) et quelques modules de
réparation ou de mesure (HOT_MODULES). Ces modules sont appelés par nom au moment d'agir (`importlib.import_module(...)` de
l'adaptateur Python, registre d'opérations `wf.ops.REGISTRY`) : une nouvelle version est donc prise au prochain appel.

CE QUI RESTE LE NOYAU (redémarrage) : tout le reste, notamment engine, orchestrator, store, contracts, app, web, registry,
resources, events, config, adapters, host, hot, version, restart_pending. Ils tiennent des fils, des verrous, des abonnements
ou des classes dont l'identité compte.

COMMENT, SANS RISQUE POUR L'USINE EN MARCHE
  1. le fichier change (empreinte date + taille) ; 2. le source est compilé : une erreur de syntaxe le refuse ;
  3. instantané du module et du registre d'opérations, puis `importlib.reload` ; une exception restaure tout ;
  4. contrôle : chaque opération du registre est complète, et le module peut fournir `hot_selftest()` (échec = on restaure) ;
  5. les modules qui ont fait `from x import f` reçoivent la nouvelle fonction `f` ; les classes et constantes importées
     de cette façon gardent l'ancienne valeur jusqu'au redémarrage (le journal le dit).
Un travail en cours finit avec le code qu'il avait ; le prochain appel prend le nouveau. Retour arrière : remettre l'ancien fichier
(git revert) ; le guetteur le recharge de la même façon. Chaque rechargement ou refus est dans `<home>/hot/journal.jsonl`.
"""

from __future__ import annotations

import importlib
import logging
import re
import sys
import types
from pathlib import Path
from typing import Any

log = logging.getLogger("usine.hot_code")

HOT_PREFIXES = ("usine.wf.", "usine.builtins.", "usine.quality.")
HOT_MODULES = frozenset({
    "usine.modeler", "usine.closeups_job", "usine.figure_landmarks", "usine.start_image", "usine.simplify",
})
NEVER = frozenset({"usine.wf.__main__"})
PACKAGE_ROOT = Path(__file__).resolve().parent  # .../src/usine

_baseline: dict[str, tuple[int, int]] = {}  # empreinte au démarrage : un fichier resté tel quel est à jour
_stamps: dict[str, tuple[int, int]] = {}  # module -> (mtime_ns, size) du fichier chargé
_errors: dict[str, str] = {}
applied: dict[str, tuple[int, int]] = {}  # fichier (chemin relatif à src/) -> empreinte rechargée avec succès


def is_hot(name: str) -> bool:
    return name not in NEVER and (name in HOT_MODULES or name.startswith(HOT_PREFIXES))


def _file(mod: types.ModuleType) -> Path | None:
    f = getattr(mod, "__file__", None)
    return Path(f) if f and f.endswith(".py") else None


def _stamp(p: Path) -> tuple[int, int] | None:
    try:
        s = p.stat()
        return (s.st_mtime_ns, s.st_size)
    except OSError:
        return None


def _rel(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(PACKAGE_ROOT.parent)).replace("\\", "/")
    except ValueError:
        return str(p)


def _hot_loaded() -> dict[str, types.ModuleType]:
    return {n: m for n, m in list(sys.modules.items()) if m is not None and is_hot(n) and _file(m) is not None}


def prime() -> None:
    """Ce qui est chargé maintenant correspond aux fichiers présents : point de départ."""
    for n, m in _hot_loaded().items():
        st = _stamp(_file(m))  # type: ignore[arg-type]
        if st:
            _stamps[n] = _baseline[n] = st


def changed() -> list[str]:
    out = []
    for n, m in _hot_loaded().items():
        st = _stamp(_file(m))  # type: ignore[arg-type]
        if st is None:
            continue
        if n not in _stamps:
            _stamps[n] = _baseline[n] = st  # module importé depuis le dernier passage : il vient du disque, rien à recharger
        elif _stamps[n] != st:
            out.append(n)
    return _order(out)


def _order(names: list[str]) -> list[str]:
    """Les modules dont d'autres modules modifiés dépendent passent d'abord."""
    def uses(a: str, b: str) -> bool:  # a importe b
        f = _file(sys.modules[a])
        short = b.rsplit(".", 1)[-1]
        try:
            return bool(f and re.search(rf"^\s*(from\s+\.+\s*{short}\b|from\s+[\w.]*\b{short}\s+import|import\s+[\w.]*{short}\b)", f.read_text(encoding="utf-8-sig"), re.M))
        except OSError:
            return False
    rest, done = sorted(names), []
    while rest:
        pick = next((n for n in rest if not any(uses(n, o) for o in rest if o != n)), rest[0])
        rest.remove(pick)
        done.append(pick)
    return done


def _registry_snapshot() -> dict[str, Any] | None:
    ops = sys.modules.get("usine.wf.ops")
    return dict(ops.REGISTRY) if ops is not None else None


def _check_registry() -> str | None:
    ops = sys.modules.get("usine.wf.ops")
    if ops is None:
        return None
    for name, o in ops.REGISTRY.items():
        if not callable(o.run) or not isinstance(o.inputs, dict) or not o.output:
            return f"opération {name} incomplète"
    return None


def _rebind(old_funcs: dict[str, Any], new_mod: types.ModuleType, modname: str) -> int:
    """Les modules qui ont fait `from x import f` reçoivent la nouvelle `f`. Renvoie le nombre de liaisons mises à jour."""
    n = 0
    for dn, dm in list(sys.modules.items()):
        if dm is None or dm is new_mod or not (dn.startswith("usine.") or is_hot(dn)):
            continue
        for g, v in list(vars(dm).items()):
            if isinstance(v, types.FunctionType) and getattr(v, "__module__", "") == modname and v is old_funcs.get(v.__name__) and g == v.__name__:
                new = getattr(new_mod, v.__name__, None)
                if isinstance(new, types.FunctionType) and new is not v:
                    setattr(dm, g, new)
                    n += 1
    return n


def reload_one(name: str) -> tuple[bool, str]:
    mod = sys.modules[name]
    path = _file(mod)
    assert path is not None
    try:
        compile(path.read_text(encoding="utf-8-sig"), str(path), "exec")
    except (SyntaxError, ValueError, OSError) as e:
        return False, f"{path.name} refusé : {type(e).__name__} {str(e)[:160]}"
    old_dict = dict(vars(mod))
    old_funcs = {k: v for k, v in old_dict.items() if isinstance(v, types.FunctionType)}
    reg = _registry_snapshot()
    try:
        importlib.reload(mod)
        problem = _check_registry()
        if problem is None and callable(getattr(mod, "hot_selftest", None)):
            mod.hot_selftest()
    except BaseException as e:  # noqa: BLE001 - on restaure quoi qu'il arrive, l'usine tourne
        problem = f"{type(e).__name__}: {str(e)[:200]}"
    if problem is not None:
        vars(mod).clear()
        vars(mod).update(old_dict)
        ops = sys.modules.get("usine.wf.ops")
        if ops is not None and reg is not None:
            ops.REGISTRY.clear()
            ops.REGISTRY.update(reg)
        return False, f"{path.name} refusé, l'ancien code reste en vigueur : {problem}"
    rebound = _rebind(old_funcs, mod, name)
    return True, f"{path.name} rechargé ({rebound} liaison(s) `from … import` mises à jour)"


def reload_changed(journal: Any = None) -> list[str]:
    """Recharge les modules à chaud modifiés. Renvoie les modules rechargés. Ne lève jamais."""
    done: list[str] = []
    try:
        for name in changed():
            st = _stamp(_file(sys.modules[name]))  # type: ignore[arg-type]
            ok, msg = reload_one(name)
            _stamps[name] = st or _stamps.get(name, (0, 0))  # on ne retente pas tant que le fichier ne change pas
            rel = _rel(_file(sys.modules[name]))  # type: ignore[arg-type]
            if ok:
                _errors.pop(name, None)
                applied[rel] = st  # type: ignore[assignment]
                done.append(name)
            else:
                _errors[name] = msg
                applied.pop(rel, None)
            log.info("%s", msg)
            if journal:
                journal("accepted" if ok else "rejected", f"code:{name}", msg)
    except Exception:
        log.exception("rechargement du code à chaud")
    return done


def errors() -> list[str]:
    return list(_errors.values())


def is_applied(relpath: str) -> bool:
    """Un fichier `src/usine/...py` est à jour pour le processus : rechargé avec succès, ou jamais importé (il sera lu frais)."""
    p = (PACKAGE_ROOT.parent / relpath.removeprefix("src/")) if relpath.startswith("src/") else Path(relpath)
    try:
        rel = str(p.resolve().relative_to(PACKAGE_ROOT.parent)).replace("\\", "/")
    except ValueError:
        return False
    name = rel[:-3].replace("/", ".")
    if name.endswith(".__init__"):
        name = name[: -len(".__init__")]
    if not rel.endswith(".py") or not is_hot(name):
        return False
    if name not in sys.modules:
        return True
    st = _stamp(p)
    return st is not None and st in (applied.get(rel), _baseline.get(name))
