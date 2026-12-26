"""Web dashboard: JSON API + server-sent events + one static page. Standard library only.

The page and Discord read the same event stream; every action posted here goes through the engine,
so it is recorded as an event like any other (source="web").
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import re
import threading
import time
import unicodedata
from collections import Counter
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources as pkg_resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from . import (
    atelier,
    attach,
    backlog_map,
    code_board,
    degraded,
    drain,
    equipe,
    flows,
    followup,
    git_board,
    grading,
    hot,
    journal_view,
    memory,
    meta,
    outcome,
    overview_board,
    overview_triage,
    parcours,
    review,
    selfheal,
    skills,
    step_detail,
    structure,
    tracking,
    workspace,
)
from .app import Usine, build
from .config import Settings
from .contracts import (
    Artifact,
    Decision,
    DecisionStatus,
    Project,
    Request,
    Run,
    RunStatus,
    Task,
    TaskStatus,
    Ticket,
    TicketStatus,
)
from .engine import GraphError, RetryUseless
from .host import card_info, card_user, code_held, hold_code, preempt_background, stop_card
from .repo.writer import WRITER_DEFAULTS, item_fini

log = logging.getLogger(__name__)


_ASSET_REF = re.compile(rb'(/static/[\w.\-]+)\?v=[\w.\-]*')


def _stamp_assets(html: bytes) -> bytes:
    """Remplace le ?v= des fichiers statiques de index.html par une empreinte de leur contenu.

    Une URL avec ?v= est servie « immutable » (cache d'un an) : une version écrite à la main et jamais changée
    laissait le navigateur de the owner sur un ancien app.js avec un nouvel index.html (entête sans numéro, ticket
    « Ticket… » sans fin, 24/12). L'empreinte change dès que le fichier change, sans rien à penser."""
    import hashlib

    def one(m: re.Match) -> bytes:
        try:
            body = (pkg_resources.files("usine") / "static" / m.group(1)[len(b"/static/") :].decode()).read_bytes()
        except (OSError, ValueError):
            return m.group(0)
        return m.group(1) + b"?v=" + hashlib.sha1(body).hexdigest()[:10].encode()

    return _ASSET_REF.sub(one, html)


def _dump(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, list):
        return [_dump(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _dump(v) for k, v in obj.items()}
    return obj


INCOMING_FOCUS = ("all_characters", "some_characters", "background", "animal", "objects", "other")


def _incoming_note(f: dict[str, Any]) -> dict[str, Any]:
    """Lot 1 « photos entrantes » : ce que l'humain a dit d'un fichier entrant. Jamais devine, jamais pre-analyse."""
    mode = str(f.get("mode") or "one_shot")
    if mode not in ("one_shot", "deep"):
        mode = "one_shot"
    focus = [str(x) for x in (f.get("focus") or []) if str(x) in INCOMING_FOCUS]
    focus = list(dict.fromkeys(focus))
    notes = f.get("focus_notes") if isinstance(f.get("focus_notes"), dict) else {}
    focus_notes = {str(k): str(v)[:500] for k, v in notes.items() if k in INCOMING_FOCUS and str(v).strip()}
    return {
        "filename": str(f.get("name") or ""),
        "comment": str(f.get("comment") or "")[:2000],
        "mode": mode,
        "focus": focus,
        "focus_notes": focus_notes,
    }


def _tail_jsonl(path: Path, max_lines: int, max_bytes: int = 4_000_000) -> list[dict[str, Any]]:
    """The last `max_lines` JSON objects of a .jsonl file, reading only its end (the Studio's journal is 2 MB after 3
    weeks and grows every day). A broken line, or the half line cut by the start of the read, is skipped."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            f.seek(max(0, size - max_bytes))
            raw = f.read()
    except OSError:
        return []
    lines = raw.decode("utf-8", errors="ignore").splitlines()
    if size > max_bytes:
        lines = lines[1:]  # the first line is cut in the middle
    out: list[dict[str, Any]] = []
    for ln in lines[-max_lines:]:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def waves(tasks: list[Task]) -> dict[str, int]:
    """Depth of each task in the graph (0 = no dependency): tasks of the same wave can run together."""
    by_id = {t.id: t for t in tasks}
    depth: dict[str, int] = {}

    def d(tid: str, seen: frozenset[str] = frozenset()) -> int:
        if tid in depth:
            return depth[tid]
        if tid in seen or tid not in by_id:
            return 0
        deps = [x for x in by_id[tid].depends_on if x in by_id]
        depth[tid] = 1 + max((d(x, seen | {tid}) for x in deps), default=-1)
        return depth[tid]

    for t in tasks:
        d(t.id)
    return depth


def _media_progress(home: Any, t: Any) -> dict[str, Any] | None:
    """Shot N of M, step, estimated end and files of an image / video / workflow being made in ComfyUI (14/12)."""
    if not str(t.capability or "").startswith("media."):
        return None
    try:
        from .builtins import comfy

        return comfy.read_progress(home, t.ticket_id)
    except Exception:
        return None


def _media_busy() -> dict[str, Any] | None:
    try:
        from .builtins import comfy

        d = comfy.busy()
        return d | {"raison": comfy.busy_reason(d)} if d else None
    except Exception:
        return None



def _annotate_media(media: dict[str, Any] | None, store: Any) -> dict[str, Any] | None:
    """Distinguish a ComfyUI job of one of our tickets from an outside program using the shared busy marker.

    23/12: a Claude test kept its fake ticket in a temporary home but used the real ComfyUI and wrote the shared
    busy marker. The overview said « ComfyUI fabrique ... pour l'usine » and tickets only said « attend que la
    demande qui a la carte ait fini »: the real holder (the test) was invisible. Mark it explicitly.
    """
    if not media:
        return media
    out = dict(media)
    tid = str(out.get("ticket_id") or "")
    try:
        known = bool(tid and store.get(Ticket, tid))
    except Exception:
        known = False
    out["externe"] = not known
    if out["externe"]:
        who = out.get("titre") or tid or "programme extérieur"
        step = str(out.get("etape") or "").strip()
        out["raison"] = f"programme extérieur « {who} »" + (f" : {step}" if step else "")
    return out


_GPU_WORDS = ("ollama", "comfyui", "vram", "gpu")
STALL_S = 24 * 3600


_REPLACED = "replaced by a new plan"


def _superseded(tasks: list[Task]) -> set[str]:
    """Steps of an old plan that a LATER SUCCESSFUL plan has redone: they no longer count. A step cancelled because a new
    plan was asked, but not written yet, still has to be done: it counts, as not done."""
    plans = [x.created_at for x in tasks if x.capability == "plan.request" and x.status == TaskStatus.SUCCEEDED]
    last = max(plans, default=None)
    if last is None:
        return set()
    out = set()
    for x in tasks:
        if x.capability == "plan.request" or x.created_at >= last:
            continue
        redone = any(y.title == x.title and y.capability == x.capability and y.created_at > last for y in tasks)
        if redone or (x.status == TaskStatus.CANCELLED and x.status_reason.startswith(_REPLACED)):
            out.add(x.id)
    return out


_BENCH_WAIT = "attend la fin de la mesure des modèles"


def _with_bench(state: dict[str, Any], paused: bool) -> dict[str, Any]:
    """While the bench measures the models, a request that does not hold the card is waiting for it, not « en cours »."""
    if state["state"] == "gpu":
        return state | {"state_reason": "partage la carte avec la mesure des modèles"}
    if state["state"] in ("queued", "waiting_gpu") or (state["state"] == "blocked" and paused):
        why = "en pause pendant la mesure des modèles" if paused else _BENCH_WAIT
        return state | {"state": "waiting_gpu", "state_reason": why}
    return state


# 15/12 (the owner: « moche »): a card showed a raw Python error. One French sentence, the technical text stays folded.
_CAUSES = (
    (("cannot import", "cannot load", "no available component"), "l'usine a un correctif à installer : elle reprendra après son redémarrage"),
    (("attached file",), "il manquait un fichier joint à la demande"),
    (("project setting",), "un réglage du projet manquait"),
    (("cuda", "llama-server", "ollama http", "ollama unreachable"), "le modèle local a planté sur la carte graphique"),
    (("did not answer within",), "le modèle local a mis trop de temps à répondre"),
    (("truncated", "not valid json", "invalid json", "empty"), "le modèle a donné une réponse illisible"),
    (("params.schema", "schema is required"), "le plan était incomplet"),
    (("test",), "les tests du programme échouent encore"),
)


def _plain_cause(reason: str) -> str:
    low = (reason or "").lower()
    return next((said for words, said in _CAUSES if any(w in low for w in words)), "une étape a échoué" if low else "")


def _fr_wait(why: str) -> str:
    """the orchestrator's waiting reason, said in French: « attend 12 Go de mémoire vidéo libre (3,1 Go libres) »"""
    m = re.search(r"needs (\d+) MB of VRAM, (-?\d+) MB free", why)
    if m:
        return f"attend {int(m[1]) / 1024:.0f} Go de mémoire vidéo libre ({max(0, int(m[2])) / 1024:.1f} Go libres)".replace(".", ",")
    m = re.search(r"needs (\d+) MB of VRAM, machine has", why)
    if m:
        return f"demande {int(m[1]) / 1024:.0f} Go de mémoire vidéo, plus que la carte n'en a"
    if "model bench" in why.lower():
        return _BENCH_WAIT
    if "cpu slots" in why.lower():
        return "tous les cœurs de calcul sont pris"
    if "yielding the gpu" in why.lower():
        return "attend que la carte graphique se libère"
    m = re.search(r"([a-z, ]+) in use", why)
    if m:
        return f"attend que {m[1].strip()} se libère"
    if "code factory on the card" in why.lower():
        return "l'usine de code utilise la carte graphique : cette demande passe juste après"
    if "garde la carte jusqu'à sa fin" in why:  # already French (orchestrator): not a failure
        return "attend que la demande qui a la carte ait fini"
    if why.startswith(("attend d'avoir fait ses preuves", "rend la carte aux autres")):  # the reliability rule (reliability.py), already French
        return why
    return _plain_cause(why) if why else why


def _special_state(t, tasks, gpu_holders: set, waiting_reason: dict, holder_titles: dict, external_holder: str = "") -> dict[str, Any]:
    """Where a live request really is: "gpu" (it holds the graphics card now), "running" (works without the card),
    "waiting_gpu" (ready, but the card is taken: by whom), "queued", or "blocked" (a step failed or blocked, or
    nothing moved for a day). since = the last time one of its steps changed."""
    if t.status in (TicketStatus.DONE, TicketStatus.CANCELLED, TicketStatus.FAILED):
        return {"state": "", "state_reason": "", "since": t.updated_at.isoformat()}
    live = [x for x in tasks if x.status not in (TaskStatus.CANCELLED,)]
    last = max([x.updated_at for x in live] or [t.updated_at])
    running = [x for x in live if x.status == TaskStatus.RUNNING]
    if any(x.id in gpu_holders for x in running):
        return {"state": "gpu", "state_reason": "", "since": last.isoformat()}
    if running:
        return {"state": "running", "state_reason": "", "since": last.isoformat()}
    stuck = [x for x in live if x.status in (TaskStatus.FAILED, TaskStatus.BLOCKED)]
    if t.status == TicketStatus.PAUSED:
        return {"state": "blocked", "state_reason": "mise en pause", "since": last.isoformat()}
    if t.status == TicketStatus.WAITING_DECISION:
        return {"state": "blocked", "state_reason": "attend ta décision", "since": last.isoformat()}
    if stuck:
        r = stuck[0].status_reason
        return {"state": "blocked", "state_reason": _plain_cause(r), "detail": r[:600], "since": last.isoformat()}
    ready = [x for x in live if x.status == TaskStatus.READY]
    why = next((waiting_reason[x.id] for x in ready if x.id in waiting_reason), "")
    who = external_holder or next(iter(holder_titles.values()), "")
    suffix = f" : la carte travaille pour « {who} »"
    if who and external_holder:
        suffix += " (programme extérieur, hors tickets de l'usine)"
    if why and any(w in why.lower() for w in _GPU_WORDS):
        return {"state": "waiting_gpu", "state_reason": f"{_fr_wait(why)}{suffix}" if who else _fr_wait(why),
                "detail": why[:600], "since": last.isoformat()}
    if why:
        state = "queued" if "cpu" in why.lower() else "waiting_gpu"
        return {"state": state, "state_reason": _fr_wait(why) + (suffix if state == "waiting_gpu" and who else ""),
                "detail": why[:600], "since": last.isoformat()}
    if time.time() - last.timestamp() > STALL_S:
        return {"state": "blocked", "state_reason": "rien n'a bougé depuis plus d'un jour", "since": last.isoformat()}
    return {"state": "queued", "state_reason": why, "since": last.isoformat()}

def _web_trace(home: Any, tid: str) -> list[dict[str, Any]]:
    from . import websearch

    return websearch.read_trace(home, tid)


VIEWERS = {"last": 0.0}  # when a dashboard page last listened (live stream)


def dashboard_open(home: Path | None = None) -> bool:
    """A dashboard page listens now, or listened just before the restart (17/12: the owner found 4 tabs, one per restart: the
    page needs longer than 8 s to reconnect, and the memory of the last viewer died with the process)."""
    if time.time() - VIEWERS["last"] < 20:
        return True
    try:
        return home is not None and time.time() - float((home / "viewer.txt").read_text()) < 300
    except (OSError, ValueError):
        return False


def _viewer_seen() -> None:
    now = time.time()
    if now - VIEWERS.get("saved", 0) > 5 and VIEWERS.get("file"):
        VIEWERS["saved"] = now
        try:
            VIEWERS["file"].write_text(str(now))
        except OSError:
            pass
    VIEWERS["last"] = now


# 23/12: when this server process started (shown on hover of « Redémarrer l'usine »)
PROCESS_STARTED_AT = time.time()


def _grouped(store: Any, model: Any, ids: list[str], column: str, **where: Any) -> dict[str, list[Any]]:
    """The `model` objects whose `column` is in `ids`, grouped by value, in `store.find` order
    (same result as `store.find(model, column=id)` for each id, in a few queries)."""
    out: dict[str, list[Any]] = {}
    for i in range(0, len(ids), 400):
        for o in store.find(model, **{column: ids[i : i + 400]}, **where):
            out.setdefault(getattr(o, column), []).append(o)
    return out


class Api:
    def __init__(self, u: Usine):
        self.u = u
        # La Galaxie est la seule vue qui parle à des serveurs MCP. Ce verrou empêche deux
        # rafraîchissements MCP concurrents ; le drapeau dit au navigateur qu'une lecture est en
        # cours pour qu'il puisse réinterroger /api/galaxy sans bloquer sa page d'origine.
        self._galaxy_mcp_lock = threading.Lock()
        self._galaxy_state_lock = threading.Lock()
        self._galaxy_refreshing = False

    # ------------------------------------------------------------------ reads

    def _event_with_agent(self, event: dict[str, Any]) -> dict[str, Any]:
        """Complète rétroactivement les événements de run avec l'identité de l'agent de leur tâche."""
        if not str(event.get("type") or "").startswith("run."):
            return event
        data = event.get("data")
        if not isinstance(data, dict):
            return event
        if data.get("agent_id") and data.get("agent_name") and data.get("agent_role"):
            return event
        task_id = str(event.get("task_id") or "").strip()
        if not task_id:
            return event
        task = self.u.store.get(Task, task_id)
        if task is None:
            return event
        try:
            from . import agent_roster

            identity = agent_roster.task_agent_identity(self.u.settings.home, task, create=False)
        except Exception:
            identity = {}
        if not identity:
            return event
        merged = dict(data)
        for key, value in identity.items():
            if value and not merged.get(key):
                merged[key] = value
        return event | {"data": merged}

    def _events_with_agent(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [self._event_with_agent(event) for event in events]

    def overview(self, vue: str = "") -> dict[str, Any]:
        """Vue d'ensemble. `vue` limite le calcul à ce qu'affiche l'onglet actif de l'écran :
        `direct` (ce qui tourne), `livraisons` (livrables et suites), `chiffres` (santé et bancs).
        Sans `vue`, la réponse complète est renvoyée comme avant (API et tests)."""
        vue = vue if vue in ("direct", "livraisons", "chiffres") else ""
        whole = not vue
        direct = whole or vue == "direct"
        livraisons = whole or vue == "livraisons"
        chiffres = whole or vue == "chiffres"
        s = self.u.store
        tickets = s.find(Ticket, order="id DESC")
        tasks_running = s.find(Task, status=TaskStatus.RUNNING)
        runs = {r.task_id: r for r in s.find(Run, status=RunStatus.RUNNING)}
        titles = {t.id: t.title for t in tickets}
        cancelled = {t.id for t in tickets if t.status == TicketStatus.CANCELLED}
        out: dict[str, Any] = {"tickets_by_status": Counter(str(t.status) for t in tickets)}
        # `code` sert aux cartes « en ce moment » (direct), aux suites/livraisons et aux chiffres.
        # Seul l'onglet direct a besoin de la jauge de backlog : les deux autres lisent les mêmes
        # tickets sans repayer les lectures de backlog.
        code = overview_board.code_projects(self.u.settings.home / "repos")
        if direct:
            for c in code:
                box = self._app_backlog(c["project"])
                if box is not None:
                    states = [b.get("statut") or "a_faire" for b in code_board.tickets(self.u.settings.home / "repos" / c["project"])]
                    blocked_idees = sum(x == "bloque" for x in states)
                    living = blocked_idees + sum(x in ("a_faire", "en_cours") for x in states)
                    c["backlog"] = flows.living_gauge(living, blocked_idees) | {"ideas": len(box["items"])}
        out["code"] = code
        out["pause_globale"] = self.pause_global_state()
        decisions: list[dict[str, Any]] = []
        problems: list[dict[str, Any]] = []
        abandoned = s.meta_get(followup.ABANDONED, {}) or {}
        if direct or livraisons:
            blocked = s.find(Task, status=[TaskStatus.FAILED, TaskStatus.BLOCKED], limit=50, order="id DESC")
            problems = [  # 15/12: a cancelled request (a duplicate sent again) no longer waits for anyone
                _dump(t) | {"ticket_title": titles.get(t.ticket_id, "")}
                for t in blocked
                if t.ticket_id in titles and t.ticket_id not in cancelled and t.ticket_id not in abandoned
            ]
            decisions = [_dump(d) | {"ticket_title": titles.get(d.ticket_id, "")} for d in s.find(Decision, status=DecisionStatus.OPEN)]
        aside = atelier.load(self.u.settings.home)["subjects"]
        if direct or livraisons:
            out["decisions"] = decisions
            out["problems"] = [p for p in problems if not aside.get(p["ticket_id"], {}).get("backlog")]
        bench = overview_board.bench_pause(self.u.settings.home) if (direct or chiffres) else None
        special = self._special_requests(tickets) if direct else []
        gpu = (overview_board.gpu() | {"media": _annotate_media(_media_busy(), s)}) if direct else None
        if whole or direct:
            from . import agent_roster

            running_rows = []
            for t in tasks_running:
                task_dump = _dump(t)
                identity: dict[str, Any] = {}
                try:
                    identity = agent_roster.task_agent_identity(self.u.settings.home, t, create=False)
                    task_dump.update(identity)
                except Exception:
                    pass
                running_rows.append({
                    "task": task_dump,
                    "ticket_title": titles.get(t.ticket_id, ""),
                    "run": _dump(runs.get(t.id)),
                    "media": _media_progress(self.u.settings.home, t),
                    **identity,
                })
            out["running"] = running_rows
            out["resources"] = self.u.resources.snapshot()
            out["preempt"] = getattr(getattr(self.u, "orchestrator", None), "last_preempt", None)
            out["card_job"] = card_info()
            out["code_stopped"] = code_held()
            out["card"] = card_user()  # who generates right now: the screen never shows two on the card
            out["gpu"] = gpu
            out["special"] = special
            out["bench"] = bench
            out["queue"] = self._queue(tickets)
            out["triage"] = overview_triage.triage(
                [p for p in problems if not aside.get(p["ticket_id"], {}).get("backlog")],
                [r for r in special if not r.get("atelier", {}).get("backlog")],
                decisions,
                code,
            )
            out["modes"] = self.modes()
            out["gpu_state"] = overview_triage.gpu_availability(gpu, special, bench)
            out["machine"] = getattr(self.u.orchestrator, "last_machine", None)
        if whole:
            out["artifacts"] = [
                _dump(a) | {"ticket_title": titles.get(a.ticket_id or "", "")} for a in s.find(Artifact, order="id DESC", limit=12)
            ]
            out["active_tickets"] = [
                _dump(t) | self._progress(t.id)
                for t in tickets
                if t.status not in (TicketStatus.DONE, TicketStatus.CANCELLED) and t.id not in abandoned
            ][:12]
        if livraisons:
            out["deliveries"] = self._deliveries(tickets)
            out["factory_work"] = self._factory_work()
        if chiffres:
            out["role_bench"] = self._role_bench()
            out["bench"] = bench
            try:
                out["verdicts"] = review.verdict_windows(s)
            except Exception:
                out["verdicts"] = {}
            try:
                out["memory"] = memory.stats(self.u.settings.home)
            except Exception:
                out["memory"] = {}
        return out

    # ------------------------------------------------------------------ parcours de démarrage
    # Lecture dérivée du matériel, du registre et des résultats réels. Les GET ne sondent aucun
    # fournisseur ; l'analyse est un geste explicite, et le parcours n'installe rien lui-même.

    def parcours_state(self) -> dict[str, Any]:
        """GET /api/parcours: état du démarrage, du matériel aux premières pistes réelles."""
        return parcours.get_state(self.u.settings.home, self.u.store, self.u.registry)

    def parcours_scan(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/parcours/analyser: vérifier les fournisseurs des capacités clés (aucune installation)."""
        return parcours.scan(self.u.settings.home, self.u.store, self.u.registry)

    def parcours_choose(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/parcours/choisir: choisir une piste, reporter ou reprendre le parcours."""
        b = body or {}
        return parcours.choose(
            self.u.settings.home, self.u.store, self.u.registry,
            domain_id=str(b.get("domain_id") or ""), action=str(b.get("action") or ""),
        )

    def parcours_skills_search(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/parcours/competences/rechercher: rechercher, sans rien installer, comment ajouter les capacités manquantes d’une piste."""
        b = body or {}
        state = self.parcours_state()
        domain_id = str(b.get("domain_id") or (state.get("chosen_domain") or {}).get("id") or "")
        domain = next((d for d in (state.get("domains") or []) if d.get("id") == domain_id), None)
        if domain is None:
            raise ValueError("piste inconnue")
        out = parcours.search_domain_skills(self.u.settings.home, domain)
        out["jobs"] = self.parcours_skills_status().get("jobs", {})
        return out

    def parcours_skills_add(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/parcours/competences/ajouter: demander l’installation isolée + le test fonctionnel d’une capacité manquante de la piste choisie."""
        cap = str((body or {}).get("capability") or "")
        state = self.parcours_state()
        chosen = state.get("chosen_domain") or {}
        domain = next((d for d in (state.get("domains") or []) if d.get("id") == chosen.get("id")), None)
        if domain is None:
            raise ValueError("Choisissez d’abord une piste.")
        route = next((r for r in (domain.get("routes") or []) if r.get("capability") == cap), None)
        if route is None:
            raise ValueError("Cette compétence n’appartient pas à la piste choisie.")
        if route.get("state") == "disponible":
            return {"requested": False, "already_ready": True, "capability": cap}
        if route.get("state") != "a_decouvrir":
            raise ValueError("Un fournisseur est déjà déclaré pour cette compétence : connectez-le depuis Compétences.")
        from . import capability_engine

        orch = self.u.orchestrator
        accepted = capability_engine.enqueue(
            orch, cap, request=f"Parcours — {domain.get('title') or domain.get('id')}",
            reasons=["ajout demandé depuis la piste choisie"],
        )
        try:
            capability_engine.tick(orch)  # démarre le travailleur sans attendre que la carte GPU soit libre
        except Exception:
            logging.getLogger("usine.web").warning("capability tick after Parcours add failed", exc_info=True)
        job = dict((self.u.store.meta_get(capability_engine.JOBS_KEY, {}) or {}).get(cap) or {})
        return {"requested": bool(accepted), "capability": cap, "job": job}

    def parcours_skills_status(self) -> dict[str, Any]:
        """GET /api/parcours/competences/etat: état des ajouts demandés pour les routes de la piste choisie."""
        from . import capability_engine

        state = self.parcours_state()
        routes = (state.get("chosen_domain") or {}).get("routes") or []
        jobs = self.u.store.meta_get(capability_engine.JOBS_KEY, {}) or {}
        out: dict[str, Any] = {}
        for route in routes:
            cap = str(route.get("capability") or "")
            job = jobs.get(cap)
            if not job:
                continue
            result = job.get("result") or {}
            out[cap] = {
                "state": job.get("state"), "created_at": job.get("created_at"), "started_at": job.get("started_at"),
                "finished_at": job.get("finished_at"),
                "result": {k: result.get(k) for k in ("ok", "package", "skill", "component", "error") if k in result},
            }
        return {"jobs": out}

    def parcours_quest_create(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/parcours/quetes: créer une mission secondaire validée par de nouvelles preuves."""
        b = body or {}
        return parcours.quest_create(
            self.u.settings.home, self.u.store, self.u.registry,
            title=str(b.get("title") or ""), domain_id=str(b.get("domain_id") or "*"),
            target_results=int(b.get("target_results") or 1), source=str(b.get("source") or "utilisateur"),
        )

    def parcours_quest_action(self, quest_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/parcours/quetes/<id>: abandonner ou reprendre une mission secondaire."""
        return parcours.quest_action(
            self.u.settings.home, self.u.store, self.u.registry,
            quest_id, str((body or {}).get("action") or ""),
        )

    def parcours_quest_suggestion(self, suggestion_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/parcours/suggestions/<id>: accepter ou refuser une suggestion de mission."""
        return parcours.quest_suggestion_action(
            self.u.settings.home, self.u.store, self.u.registry,
            suggestion_id, str((body or {}).get("action") or ""),
        )

    def journal(self, category: str = "", actor: str = "", limit: int = 0) -> dict[str, Any]:
        """16/12 (review of the Overview): what the factory decided, delivered, was blocked on and changed, from BOTH journals
        (the platform events and every code factory's journal.jsonl), noise left out. The summary counts all the entries,
        whatever the filter, so the page can show its tabs with their numbers."""
        # the END of the table: events(after=N) reads forward from N, so start 4000 ids before the last one
        last = self.u.store.last_event_id()
        platform = journal_view.from_platform([_dump(e) for e in self.u.store.events(after=max(0, last - 4000), limit=4000)])
        code: list[dict[str, Any]] = []
        repos = self.u.settings.home / "repos"
        for jf in sorted(repos.glob("*/journal.jsonl")) if repos.is_dir() else []:
            code += journal_view.from_code(_tail_jsonl(jf, 6000), project=jf.parent.name)
        entries = journal_view.collapse(journal_view.merge(platform, code))
        return {"entries": journal_view.select(entries, category, actor, limit or 300), "summary": journal_view.summary(entries)}

    def _role_bench(self) -> dict[str, Any] | None:
        """15/12 (the owner: see the running test bench and its % on the Overview)."""
        from . import role_bench

        try:
            return role_bench.status(self.u.settings.home)
        except Exception:
            return None

    def _special_requests(self, tickets: list[Ticket]) -> list[dict[str, Any]]:
        """15/12 (the owner: « quand je fais une demande spéciale, il n'y a rien » in the factory block): every request sent to the
        platform (image, video, figurine, workflow, cards, data...) with its production line, its steps and where it is, as
        long as it is in progress, plus those finished in the last 12 hours. A request not planned yet is shown too."""
        s = self.u.store
        horizon = time.time() - 12 * 3600
        reqs = {r.id: r for r in s.find(Request, order="id DESC", limit=60)}
        # 15/12 (the owner: « comment je peux avoir 2 trucs en même temps ? ... savoir laquelle est traitée par la CG »): several
        # requests are open at once, but only the task holding the GPU lease (ollama / comfyui / VRAM) really works on the card
        leases = self.u.resources.snapshot().get("leases", [])
        gpu_holders = {x["holder"] for x in leases if x.get("gpu_vram_mb") or {"ollama", "comfyui"} & set(x.get("exclusive") or [])}
        waiting_reason = dict(getattr(getattr(self.u, "orchestrator", None), "_waiting_reason", {}) or {})
        titles = {t.id: t.title for t in tickets}
        holder_ticket = {}
        for tk in s.find(Task, status=TaskStatus.RUNNING):
            if tk.id in gpu_holders:
                holder_ticket[tk.id] = tk.ticket_id
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        bench = overview_board.bench_pause(self.u.settings.home)
        media_holder = _annotate_media(_media_busy(), s)
        external_holder = str(media_holder.get("titre") or media_holder.get("ticket_id") or "") if media_holder and media_holder.get("externe") else ""
        abandoned = s.meta_get(followup.ABANDONED, {}) or {}
        # one query for all the steps (and one for the running runs) instead of one per request
        shown = [t.id for t in tickets if t.id not in abandoned and not t.parent_id
                 and not (t.status in (TicketStatus.DONE, TicketStatus.CANCELLED) and t.updated_at.timestamp() < horizon)]
        tasks_of = _grouped(s, Task, shown, "ticket_id")
        runs_of = _grouped(s, Run, shown, "ticket_id", status=RunStatus.RUNNING)
        atelier_subjects = atelier.load(self.u.settings.home)["subjects"]  # the file is read once, not once per request
        for t in tickets:
            if t.id in abandoned:
                continue  # an abandoned version is history, not a request the factory still works on
            live = t.status not in (TicketStatus.DONE, TicketStatus.CANCELLED, TicketStatus.FAILED)
            # a failed request stays until the user has dealt with it (16/12), however old it is
            if t.status in (TicketStatus.DONE, TicketStatus.CANCELLED) and t.updated_at.timestamp() < horizon:
                continue
            if t.parent_id:
                continue  # a sub-ticket is shown inside its root
            tasks = list(tasks_of.get(t.id, []))
            gone = _superseded(tasks)
            depth = waves(tasks)
            tasks.sort(key=lambda x: (depth.get(x.id, 0), x.created_at))
            plans = sorted([x for x in tasks if x.capability == "plan.request"], key=lambda x: x.created_at)
            plan = plans[-1] if plans else None  # a request planned again (the first plan failed) follows its last plan
            o = next((x.outputs for x in reversed(plans) if x.outputs.get("line") or x.outputs.get("recipe")), {})
            running = [x for x in tasks if x.status == TaskStatus.RUNNING]
            runs = {r.task_id: r for r in runs_of.get(t.id, [])}
            cur = running[0] if running else None
            r = reqs.get(t.request_id or "")
            seen.add(t.request_id or "")
            broke = sorted([x for x in tasks if x.status in (TaskStatus.FAILED, TaskStatus.BLOCKED)], key=lambda x: x.updated_at)
            why_failed = broke[-1].status_reason if broke and t.status == TicketStatus.FAILED else ""
            st_extra = {}
            if card_user() == "code" and cur and cur.id in gpu_holders:  # 16/12: its step holds a lease, not the card
                st_extra = {"state": "waiting_gpu", "state_reason": "l'usine de code génère en ce moment : la demande passe juste après"}
            out.append(
                {
                    "ticket_id": t.id,
                    "title": t.title,
                    "atelier": atelier_subjects.get(t.id, {}),
                    "cause": _plain_cause(why_failed),
                    "cause_detail": why_failed[:600],
                    "request": (r.text if r else t.goal)[:300],
                    "project": t.project_id,
                    "flow": t.flow,
                    "kind": t.kind,
                    "status": str(t.status),
                    **(self._outcome(t.id) if t.status in (TicketStatus.DONE, TicketStatus.FAILED) else {}),
                    "created_at": t.created_at.isoformat(),
                    "updated_at": t.updated_at.isoformat(),
                    "line": o.get("line") or "",
                    "recipe": o.get("recipe") or "",
                    "workflow": o.get("workflow") or "",
                    "steps": [
                        {
                            "title": x.title,
                            "capability": x.capability,
                            # « replaced » : its old plan was dropped and the new one is not written yet, so still to do
                            "status": "replaced" if x.status == TaskStatus.CANCELLED and x.status_reason.startswith(_REPLACED) else str(x.status),
                            "reason": x.status_reason[:240] if x.status in (TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.CANCELLED) else "",
                            "attempts": x.attempts,
                            "component": runs[x.id].component_id if x.id in runs else "",
                            "since": runs[x.id].started_at.isoformat() if x.id in runs else "",
                        }
                        for x in tasks
                        if x.capability != "plan.request" and x.id not in gone
                    ],
                    "planned": plan is not None and plan.status == TaskStatus.SUCCEEDED,
                    "current": cur.title if cur else "",
                    "media": _media_progress(self.u.settings.home, cur) if cur else self._last_media(t.id, tasks),
                }
                | (
                    _with_bench(st, t.status == TicketStatus.PAUSED)
                    if (st := _special_state(t, tasks, gpu_holders, waiting_reason, {k: titles.get(v, "") for k, v in holder_ticket.items()}, external_holder))
                    and bench
                    else st
                )
                | st_extra
            )
        for r in reqs.values():  # sent, but no ticket yet: the factory is reading it
            if r.id in seen or r.created_at.timestamp() < time.time() - 3600 or s.find(Ticket, request_id=r.id):
                continue
            out.append(
                {"ticket_id": "", "title": "", "request": r.text[:300], "project": r.project_id, "status": "new", "created_at": r.created_at.isoformat(),
                 "updated_at": r.updated_at.isoformat(), "line": "", "recipe": "", "workflow": "", "steps": [], "planned": False, "current": "", "media": None}
            )
        live = [x for x in out if x["status"] not in ("done", "failed", "cancelled")]
        order = {"gpu": 0, "running": 1, "waiting_gpu": 2, "queued": 3, "blocked": 4}
        live.sort(key=lambda x: (order.get(x.get("state", "queued"), 3), x["created_at"]))
        ended = sorted([x for x in out if x["status"] in ("done", "failed")], key=lambda x: x["updated_at"], reverse=True)
        return live + ended[:4]

    def _queue(self, tickets: list[Ticket], n: int = 10) -> dict[str, Any]:
        """15/12 (the owner: « je veux voir les 10 prochaines tâches en queue »): the steps of the special requests (ready first,
        in the engine's own order) and the code tickets (in the order the loop takes them, the projects taking turns)."""
        s = self.u.store
        active = {t.id: t for t in tickets if t.status == TicketStatus.ACTIVE}
        steps = s.find(Task, status=[TaskStatus.READY, TaskStatus.PENDING], ticket_id=list(active)) if active else []
        by_ticket = _grouped(s, Task, list(active), "ticket_id")
        depth = {k: v for t in active for k, v in waves(by_ticket.get(t, [])).items()}
        steps.sort(key=lambda x: (x.status != TaskStatus.READY, active[x.ticket_id].priority, x.ticket_id, depth.get(x.id, 0), x.id))
        platform = [{"kind": "special", "id": x.ticket_id, "title": x.title, "of": active[x.ticket_id].title,
                     "priority": active[x.ticket_id].priority, "ready": x.status == TaskStatus.READY} for x in steps]
        code = []
        for home in sorted((self.u.settings.home / "repos").glob("*")):
            if not (home / "tickets").is_dir():
                continue
            todo = sorted((t for t in code_board.tickets(home) if t.get("file")), key=lambda t: t["file"])
            code += [{"kind": "code", "project": home.name, "id": t["id"], "title": t.get("titre", ""), "rank": t["file"]}
                     for t in todo[:n]]
        code.sort(key=lambda x: (x["rank"], x["project"]))
        first = platform[: max(n // 2, n - len(code))]
        return {"items": first + code[: n - len(first)], "total": len(platform) + len(code)}

    def _last_media(self, ticket_id: str, tasks: list[Task]) -> dict[str, Any] | None:
        """the progress of a media step that is not running right now (finished, or waiting for the card)"""
        for x in tasks:
            if str(x.capability or "").startswith("media."):
                return _media_progress(self.u.settings.home, x)
        return None

    def _deliveries(self, tickets: list[Ticket]) -> list[dict[str, Any]]:
        """one line per ticket that produced something, grouped by project: its title, when, and the files worth
        opening (the zip, the documentation, the result page), not every intermediate file and version"""
        by_ticket: dict[str, dict[str, Artifact]] = {}
        for a in self.u.store.find(Artifact, order="id DESC", limit=400):
            if not a.ticket_id or a.name.startswith("inputs/"):
                continue
            cur = by_ticket.setdefault(a.ticket_id, {})
            if a.name not in cur or a.version > cur[a.name].version:
                cur[a.name] = a
        T = {t.id: t for t in tickets}
        names = {p.id: p.name for p in self.u.store.find(Project)}
        out: dict[str, dict[str, Any]] = {}
        for tid, arts in by_ticket.items():
            t = T.get(tid)
            if not t:
                continue
            L = list(arts.values())
            low = lambda a: a.name.lower()  # noqa: E731
            key = [a for a in L if low(a).endswith(".zip")][:2]
            key += [a for a in L if low(a).endswith((".html", ".pdf"))][:2]
            key += [a for a in L if low(a).rsplit("/", 1)[-1].startswith("readme") or a.kind == "report"][:2]
            seen: set[str] = set()
            files = []
            for a in key:
                if a.id in seen:
                    continue
                seen.add(a.id)
                n = low(a)
                role = (
                    "projet"
                    if a.name == workspace.ARCHIVE_NAME
                    else "zip"
                    if n.endswith(".zip")
                    else "page"
                    if n.endswith((".html", ".pdf"))
                    else "rapport"
                    if a.kind == "report"
                    else "doc"
                )
                files.append({"id": a.id, "name": a.name, "role": role})
            pid = t.project_id or ""
            g = out.setdefault(pid, {"project": pid, "name": names.get(pid, "Demandes ponctuelles"), "items": []})
            g["items"].append(
                {
                    "ticket_id": tid,
                    "title": t.title,
                    "status": str(t.status),
                    "when": max(a.created_at for a in L).isoformat(),
                    "files": files,
                    "count": len(L),
                }
            )
        for g in out.values():
            g["items"].sort(key=lambda x: x["when"], reverse=True)
        return sorted(out.values(), key=lambda g: g["items"][0]["when"], reverse=True)

    def _progress(self, ticket_id: str, tasks: list[Task] | None = None, ticket: Ticket | None = None) -> dict[str, Any]:
        """`tasks` and `ticket`: what the caller already read for this ticket (lists read them in one query for all tickets)."""
        if tasks is None:
            tasks = self.u.store.find(Task, ticket_id=ticket_id)
        gone = _superseded(tasks)
        done = sum(t.status == TaskStatus.SUCCEEDED and t.id not in gone for t in tasks)
        return {"tasks_total": len(tasks) - len(gone), "tasks_done": done} | self._outcome(ticket_id, ticket)

    def _outcome(self, ticket_id: str, ticket: Ticket | None = None) -> dict[str, Any]:
        """Execution finished is not success: one explicit outcome per ticket (see outcome.py)."""
        try:
            t = ticket if ticket is not None else self.u.store.get(Ticket, ticket_id)
            if t is not None and t.status not in (TicketStatus.DONE, TicketStatus.FAILED):  # nothing to judge yet: stay cheap on lists
                code = outcome.CANCELLED if t.status == TicketStatus.CANCELLED else outcome.IN_PROGRESS
                return {"outcome": code, "outcome_label": outcome.LABELS_FR[code], "outcome_reason": "", "success": False}
            o = outcome.for_ticket(self.u.store, ticket_id)
        except Exception:
            return {}
        return {"outcome": o["outcome"], "outcome_label": o["label"], "outcome_reason": o["reason"], "success": o["success"],
                **({"with_reserve": True} if o.get("with_reserve") else {})}

    @staticmethod
    def _ticket_brief(t: Ticket) -> dict[str, Any]:
        """Les seuls champs dont les listes ont besoin : les vues « résumé » ne transportent plus
        le spec, les critères, le goal et le reste de chaque ticket (200 tickets = ~140 Ko)."""
        d = _dump(t)
        return {
            k: d.get(k)
            for k in ("id", "title", "status", "kind", "project_id", "request_id", "parent_id", "priority", "created_at", "flow")
        }

    def requests(self, resume: bool = False) -> list[Any]:
        reqs = self.u.store.find(Request, order="id DESC", limit=100)
        out = []
        for r in reqs:
            tickets = self.u.store.find(Ticket, request_id=r.id)
            out.append(_dump(r) | {"tickets": [self._ticket_brief(t) for t in tickets] if resume else [_dump(t) for t in tickets]})
        return out

    def tickets(self, resume: bool = False) -> list[Any]:
        found = self.u.store.find(Ticket, order="id DESC")
        tasks_of = _grouped(self.u.store, Task, [t.id for t in found], "ticket_id")
        return [
            (self._ticket_brief(t) if resume else _dump(t)) | self._progress(t.id, tasks_of.get(t.id, []), t)
            for t in found
        ]

    def hidden_view(self) -> dict[str, Any]:
        """GET /api/masquees: the productions a person hid from the list (24/12, the owner). Nothing is deleted or paused."""
        return {"ids": list(self.u.store.meta_get("hidden_productions", []) or [])}

    def hidden_set(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/masquees {id, hidden}: hide or show one production in the dashboard lists."""
        tid = str(body.get("id") or "")
        if not tid or self.u.store.get(Ticket, tid) is None:
            raise ValueError("unknown ticket")
        ids = [i for i in (self.u.store.meta_get("hidden_productions", []) or []) if i != tid]
        if body.get("hidden", True):
            ids.append(tid)
        self.u.store.meta_set("hidden_productions", ids)
        return {"ok": True, "ids": ids}

    def order_view(self) -> dict[str, Any]:
        """GET /api/ordre: the tickets that wait for the card, in the order the factory will serve them, with why each waits."""
        from .orchestrator import MANUAL_ORDER_KEY

        s, orch = self.u.store, self.u.orchestrator
        manual = {tid: i for i, tid in enumerate(s.meta_get(MANUAL_ORDER_KEY, []) or [])}
        head = getattr(orch, "_head", None)
        deferred = getattr(orch, "_deferred", {}) or {}
        rows = []
        for t in s.find(Ticket, status=TicketStatus.ACTIVE, order="id DESC", limit=400):
            tasks = s.find(Task, ticket_id=t.id)
            todo = [x for x in tasks if x.status in (TaskStatus.PENDING, TaskStatus.READY, TaskStatus.RUNNING)]
            if not todo:
                continue
            cls = orch._card_class(t)
            key = (-0.5 + manual[t.id] * 1e-6) if (t.id in manual and cls >= 0) else cls
            reason = deferred.get(t.id, "")
            if not reason and head is not None and head.id != t.id:
                for e in reversed(s.events(ticket_id=t.id, limit=60)):
                    if e.type == "task.waiting":
                        reason = e.summary.split(": ", 1)[1] if ": " in e.summary else e.summary
                        break
            rows.append((key, t.priority, t.created_at, {
                "id": t.id, "title": t.title, "project_id": t.project_id, "priority": t.priority,
                "running": any(x.status == TaskStatus.RUNNING for x in todo), "pinned": t.id in manual,
                "has_card": head is not None and head.id == t.id, "reason": reason, "steps_left": len(todo)}))
        rows.sort(key=lambda r: r[:3])
        return {"items": [r[3] for r in rows[:80]], "manual": bool(manual), "total": len(rows)}

    def order_set(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/ordre {ids: [...]}: the order a person gave by hand (first = served first); [] gives it back to the factory."""
        from .orchestrator import MANUAL_ORDER_KEY

        ids = [str(x) for x in (body.get("ids") or []) if isinstance(x, str)][:200]
        known = [i for i in dict.fromkeys(ids) if self.u.store.get(Ticket, i) is not None]
        self.u.store.meta_set(MANUAL_ORDER_KEY, known)
        self.u.engine.bus.emit("queue.order", f"manual order of {len(known)} tickets (by {body.get('by') or 'web'})", data={"ids": known})
        self.u.orchestrator._wake.set()
        return {"ok": True, "n": len(known)}

    def tickets_tree(self, resume: bool = False) -> list[dict[str, Any]]:
        """Root tickets with their descendants nested (spec section 7). For each node: the count of direct children
        done over total ("7/11 done"), and for a child that cannot progress the cause (what it waits for, or the
        reason recorded when its status last changed)."""
        s = self.u.store
        everything = s.find(Ticket, order="id DESC", limit=1000)
        by_parent: dict[str | None, list[Ticket]] = {}
        for t in everything:
            by_parent.setdefault(t.parent_id, []).append(t)
        known = {t.id for t in everything}
        roots = [t for t in everything if t.parent_id is None or t.parent_id not in known]
        tasks_of = _grouped(s, Task, [t.id for t in everything], "ticket_id")

        def cause(t: Ticket) -> str:
            if t.status in (TicketStatus.DONE, TicketStatus.ACTIVE, TicketStatus.DRAFT):
                return ""
            waiting = [d for d in t.depends_on_tickets if (s.get(Ticket, d) is None or s.get(Ticket, d).status != TicketStatus.DONE)]
            last = ""
            for e in reversed(s.events(ticket_id=t.id, limit=200)):
                if e.type == "ticket.status":
                    last = e.summary.split(": ", 1)[1] if ": " in e.summary else e.summary
                    break
            if waiting and t.status == TicketStatus.PAUSED:
                return f"waiting for ticket {', '.join(waiting)}" + (f" ({last})" if last else "")
            return last

        def node(t: Ticket) -> dict[str, Any]:
            kids = sorted(by_parent.get(t.id, []), key=lambda k: k.created_at)
            done = sum(k.status == TicketStatus.DONE for k in kids)
            return (
                (self._ticket_brief(t) if resume else _dump(t))
                | self._progress(t.id, tasks_of.get(t.id, []), t)
                | {
                    "children": [node(k) for k in kids],
                    "children_total": len(kids),
                    "children_done": done,
                    "progress": f"{done}/{len(kids)} done" if kids else "",
                    "cause": cause(t),
                }
            )

        return [node(t) for t in roots]

    def _incoming_files(self, req: Request | None) -> list[dict[str, Any]]:
        """Lot 1 : les fichiers donnes avec la demande, avec les mots de l'humain (commentaire, mode, reperes).
        Ce ne sont pas des livrables : le filtrage inputs/ des productions reste inchange."""
        out: list[dict[str, Any]] = []
        for aid in (getattr(req, "attachments", None) or []):
            art = self.u.store.get(Artifact, aid)
            if art is None:
                continue
            meta = art.metadata or {}
            note = meta.get("incoming") if isinstance(meta.get("incoming"), dict) else {}
            out.append({
                "id": art.id,
                "name": str(note.get("filename") or Path(art.name).name),
                "kind": art.kind,
                "mime": art.mime,
                "url": f"/artifacts/{art.id}",
                "comment": str(note.get("comment") or ""),
                "mode": str(note.get("mode") or "one_shot"),
                "focus": [str(x) for x in (note.get("focus") or [])],
                "focus_notes": dict(note.get("focus_notes") or {}),
            })
        return out

    def ticket(self, tid: str) -> dict[str, Any]:
        s = self.u.store
        t = s.require(Ticket, tid)
        tasks = s.find(Task, ticket_id=tid)
        w = waves(tasks)
        req = s.get(Request, t.request_id) if t.request_id else None
        events = s.events(ticket_id=tid, limit=1000)[-300:]
        # why a ready task does not start: its last "task.waiting" event, cleared when it starts or changes state
        waiting: dict[str, str] = {}
        for e in events:
            if e.task_id and e.type == "task.waiting":
                waiting[e.task_id] = (e.data or {}).get("reason", e.summary)
            elif e.task_id and e.type in ("run.started", "task.status"):
                waiting.pop(e.task_id, None)
        task_agents = equipe.ticket_task_agents(self.u.settings.home, s, tid)
        return {
            "ticket": _dump(t),
            "request": (_dump(req) | {"incoming_files": self._incoming_files(req)}) if req is not None else None,
            "prompt": followup.original_prompt(s, tid),
            "tasks": [_dump(x) | {"wave": w.get(x.id, 0), "superseded": x.id in gone} for x in tasks for gone in [_superseded(tasks)]],
            "runs": _dump(sorted(s.find(Run, ticket_id=tid), key=lambda r: r.started_at)),
            "executions": tracking.executions(s, self.u.registry, self.u.settings.home, tid),
            # Réservations GPU en cours (holder = id de tâche) : la fiche d'un ticket peut ainsi
            # afficher la charge réelle de chaque étape, pas seulement son besoin déclaré.
            "resources": self.u.resources.snapshot(),
            "versions": followup.versions(s, tid),
            "attachments": attach.for_ticket(s, tid),
            "attachables": attach.catalogue(),
            "notes": followup.notes_for(s, {x.id for x in tasks} | {a.id for a in s.find(Artifact, ticket_id=tid)}),
            "review": review.view(s, tid),
            "projects": [{"id": p.id, "name": p.name} for p in s.find(Project)],
            "artifacts": _dump(s.find(Artifact, ticket_id=tid)),
            "decisions": _dump(s.find(Decision, ticket_id=tid)),
            "events": self._events_with_agent(_dump(events)),
            "waiting": waiting,
            "web": _web_trace(self.u.settings.home, tid),
            "goals": meta.summary(s, tid) if meta else None,
            "outcome": self._outcome(tid),
            "retry": dict(zip(("useful", "why"), self.u.engine.retry_is_useful(tid, by="web"), strict=False)),
            "deferred": (getattr(self.u.orchestrator, "_deferred", {}) or {}).get(tid, ""),
            "task_agents": task_agents["task_agents"],
            "participants": task_agents["participants"],
            "bonus_by_agent": task_agents["bonus_by_agent"],
        }

    def goals(self, tid: str) -> dict[str, Any] | None:
        """GET /api/tickets/<id>/goals : Goal Ledger, Progress Ledger et événements d'objectif."""
        return meta.summary(self.u.store, tid)

    def lineage(self, tid: str) -> dict[str, Any]:
        """GET /api/tickets/<id>/lineage: all the versions of a request, one after the other, each with its plan (18/12)."""
        data = followup.lineage(self.u.store, self.u.artifacts, tid)
        for v in data["versions"]:
            tasks = self.u.store.find(Task, ticket_id=v["ticket_id"])
            w, gone = waves(tasks), _superseded(tasks)
            v["tasks"] = [x | {"wave": w.get(x["id"], 0)} for x in v["tasks"] if x["id"] not in gone]
            v["attachments"] = attach.for_ticket(self.u.store, v["ticket_id"])
        data["attachables"] = attach.catalogue()
        return data

    def project_view(self, tid: str) -> dict[str, Any]:
        """GET /api/tickets/<id>/project : copie autonome, archive, point d'entrée et reprise."""
        return workspace.ensure(self.u.store, self.u.artifacts, self.u.settings.home, tid)

    def workspace_file(self, tid: str, relative: str) -> Path:
        """Fichier de la copie de travail (servi sous /workspace/<ticket>/<chemin>)."""
        return workspace.path_for_workspace(self.u.store, self.u.settings.home, tid, relative)

    def skill_catalogue(self) -> dict[str, Any]:
        from . import discovery
        from .builtins.planner import load_recipes

        u = self.u
        result = skills.catalogue(u.registry, u.store, load_recipes(u.settings), u.settings.home)
        result["discovery"] = discovery.records(u.store, sorted(u.registry.components))
        return result

    def skill_proposals(self) -> dict[str, Any]:
        """GET /api/skill-proposals: pending SKILL.md proposals, never yet visible to the Planner."""
        from . import skill_docs

        return {"proposals": [d.model_dump() for d in skill_docs.pending(self.u.settings.home)]}

    def skill_docs_list(self) -> dict[str, Any]:
        from . import skill_docs

        return {"skills": [d.model_dump() for d in skill_docs.list_all(self.u.settings.home)]}

    def skill_proposal_approve(self, name: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        from . import skill_docs

        return {"approved": skill_docs.approve(self.u.settings.home, name, str((body or {}).get("by") or "owner")).model_dump()}

    def skill_proposal_reject(self, name: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        from . import skill_docs

        skill_docs.reject(self.u.settings.home, name, str((body or {}).get("by") or "owner"), str((body or {}).get("reason") or ""))
        return {"rejected": name}

    def capability_notices_list(self) -> dict[str, Any]:
        """GET /api/capability-notices: every tool the engine installed on its own, and why."""
        from . import capability_notices

        return {"notices": capability_notices.all_notices(self.u.store)[::-1]}

    def capability_notice_ack(self, nid: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        from . import capability_notices

        return capability_notices.ack(self.u.store, nid)

    def capability_notice_undo(self, nid: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        from . import capability_notices

        notice = capability_notices.undo(self.u.store, self.u.registry, self.u.settings.home, nid)
        done = "retiré" if notice["undone_at"] else "retrait demandé, après l'étape en cours"
        self.u.engine.bus.emit("capability.undone" if notice["undone_at"] else "capability.undo_requested",
                               f"{notice['capability']}: {notice['package']} {done}", data={"notice": notice})
        return notice

    def skill_versions(self, name: str) -> dict[str, Any]:
        from . import skill_docs

        docs = skill_docs.versions(self.u.settings.home, name)
        if not docs:
            raise KeyError(name)
        return {"name": name, "versions": [d.model_dump() for d in docs]}

    def skill_rollback(self, name: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        from . import skill_docs

        return {"skill": skill_docs.rollback(self.u.settings.home, name, int((body or {}).get("version") or 0),
                                             str((body or {}).get("by") or "owner")).model_dump()}

    def skill_compare(self, name: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        from . import skill_docs

        return skill_docs.compare_versions(self.u.settings.home, name, int((body or {}).get("from") or 0),
                                           int((body or {}).get("to") or 0))

    def agent_profiles(self) -> dict[str, Any]:
        """GET /api/agent-profiles: current version of every evidence-based agent profile."""
        from . import agent_profiles as AP

        rows = []
        for profile in AP.list_profiles(self.u.settings.home):
            identity = AP.agent_identity(profile, home=self.u.settings.home)
            rows.append(profile | {"agent_name": identity["name"], "agent_role": identity["role"]})
        return {"profiles": rows}

    def agent_profile_create(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/agent-profiles: create a revision-1 profession sheet from the dashboard."""
        from . import agent_profiles as AP

        b = body or {}
        return {"profile": AP.create_initial(
            self.u.settings.home, str(b.get("agent_id") or ""), profession_id=str(b.get("profession_id") or b.get("profession") or ""),
            title=str(b.get("title") or ""), mandate=str(b.get("mandate") or ""),
            specialties=b.get("specialties") or [], required_capabilities=b.get("required_capabilities") or [],
            gaps=b.get("gaps") or [],
        )}

    def agent_profile_specialize(self, agent_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        from . import agent_profiles as AP

        b = body or {}
        profile = AP.specialize(
            self.u.settings.home, agent_id, title=b.get("title"), mandate=b.get("mandate"),
            specialties=b.get("specialties") if b.get("specialties") is not None else None,
            required_capabilities=b.get("required_capabilities") if b.get("required_capabilities") is not None else None,
            by=str(b.get("by") or "dashboard"), reason=str(b.get("reason") or ""),
        )
        return {"profile": profile}

    def agent_profile_method_withdraw(self, agent_id: str, method_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/agent-profiles/<id>/methods/<method>/withdraw|restore: retirer ou rétablir une entrée (réversible)."""
        from . import agent_profiles as AP

        b = body or {}
        profile = AP.set_method_withdrawn(
            self.u.settings.home, agent_id, method_id, bool(b.get("withdrawn", True)),
            by=str(b.get("by") or "the owner"), reason=str(b.get("reason") or ""),
        )
        equipe.invalidate_cache()
        return {"profile": profile}

    def agent_profile(self, agent_id: str) -> dict[str, Any]:
        """GET /api/agent-profiles/<id>: current profile plus its immutable revision history."""
        from . import agent_profiles as AP
        from . import skill_docs

        profile = AP.load_profile(self.u.settings.home, agent_id)
        return {"profile": profile,
                "identity": AP.agent_identity(profile, home=self.u.settings.home),
                "history": AP.history(self.u.settings.home, agent_id),
                "progression": AP.progression(self.u.settings.home, agent_id),
                "method_status_help": {k: {"label": equipe.METHOD_STATUS_LABELS.get(k, k), "help": v} for k, v in equipe.METHOD_STATUS_HELP.items()},
                "skill_gaps": skill_docs.agent_gaps(self.u.settings.home, agent_id)}

    # ------------------------------------------------------------------ quartier général de l'équipe

    def _equipe_providers(self) -> dict[str, list[str]]:
        """Capacités réellement couvertes par le registre, pour ne pas promettre une mission inexistante."""
        return self.u.registry.capabilities()

    def _equipe_dependencies(self) -> dict[str, list[str]]:
        """Dépendances déclarées par les capacités du registre : jamais une liste codée en dur."""
        dependencies: dict[str, list[str]] = {}
        for manifest in (getattr(self.u.registry, "components", {}) or {}).values():
            for capability in getattr(manifest, "capabilities", []) or []:
                raw_name = (
                    capability.get("name") if isinstance(capability, dict)
                    else getattr(capability, "name", "")
                )
                name = str(raw_name or "").strip()
                raw_dependencies = (
                    capability.get("dependencies") if isinstance(capability, dict)
                    else getattr(capability, "dependencies", None)
                )
                required = sorted({
                    str(item).strip()
                    for item in (raw_dependencies or []) if str(item).strip()
                })
                if name and required:
                    dependencies[name] = sorted(set(dependencies.get(name, [])) | set(required))
        return dependencies

    def equipe_overview(self) -> dict[str, Any]:
        """GET /api/equipe: lecture dérivée de l'équipe, sans écrire ni simuler d'activité."""
        return equipe.build_team(
            self.u.settings.home, self.u.store,
            capability_providers=self._equipe_providers(),
            capability_dependencies=self._equipe_dependencies(),
        )

    def equipe_agent(self, agent_id: str) -> dict[str, Any]:
        """GET /api/equipe/agents/<id>: fiche d'équipe, arbre de compétences et conseiller."""
        detail = equipe.agent_detail(
            self.u.settings.home, self.u.store, agent_id,
            capability_providers=self._equipe_providers(),
            capability_dependencies=self._equipe_dependencies(),
        )
        # La fiche d'équipe enrichit la fiche existante sans la remplacer : profil brut, historique
        # des révisions et progression versionnée restent disponibles pour l'écran et les API.
        detail.update(self.agent_profile(agent_id))
        return detail

    def equipe_relation(self, a: str, b: str) -> dict[str, Any]:
        """GET /api/equipe/relations/<a>/<b>: missions communes, réussites et compétences mobilisées."""
        return equipe.relation_detail(
            self.u.settings.home, self.u.store, a, b,
            capability_providers=self._equipe_providers(),
            capability_dependencies=self._equipe_dependencies(),
        )

    def equipe_export(self, agent_id: str) -> dict[str, Any]:
        """GET /api/equipe/export/<id>: export structuré prêt pour une IA externe."""
        return equipe.export_agent(
            self.u.settings.home, self.u.store, agent_id,
            capability_providers=self._equipe_providers(),
            capability_dependencies=self._equipe_dependencies(),
        )

    def equipe_quest_create(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/equipe/quetes: ouvrir une mission sur une compétence réelle de l'agent."""
        b = body or {}
        equipe.invalidate_cache()
        try:
            return equipe.create_quest(
                self.u.settings.home, self.u.store, str(b.get("agent_id") or ""), str(b.get("capability") or ""),
                title=str(b.get("title") or ""), targets=b,
                capability_providers=self._equipe_providers(),
                capability_dependencies=self._equipe_dependencies(),
                by=str(b.get("by") or "dashboard"),
            )
        finally:
            equipe.invalidate_cache()

    def equipe_quest_action(self, quest_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/equipe/quetes/<id>: abandonner ou rouvrir une mission."""
        equipe.invalidate_cache()
        try:
            return equipe.quest_action(
                self.u.settings.home, self.u.store, quest_id, str((body or {}).get("action") or ""),
                capability_providers=self._equipe_providers(),
                capability_dependencies=self._equipe_dependencies(),
            )
        finally:
            equipe.invalidate_cache()

    def equipe_quest_import(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/equipe/quetes/import: réintégrer des missions structurées proposées par une IA externe."""
        b = body or {}
        equipe.invalidate_cache()
        try:
            return equipe.import_quests(
                self.u.settings.home, self.u.store, str(b.get("agent_id") or ""), b.get("payload") or b.get("quests") or [],
                capability_providers=self._equipe_providers(),
                capability_dependencies=self._equipe_dependencies(),
            )
        finally:
            equipe.invalidate_cache()

    def ticket_why(self, tid: str) -> dict[str, Any]:
        """GET /api/tickets/<id>/why: why this pattern, agent, tool and order."""
        from . import explain

        return explain.ticket_explanation(self.u.store, tid, str(self.u.settings.home))

    def ticket_proof(self, tid: str) -> dict[str, Any]:
        from . import proof

        return proof.ticket_proof(self.u.store, tid, str(self.u.settings.home))

    def ticket_attempts(self, tid: str) -> dict[str, Any]:
        from . import attempts

        return attempts.transcript(self.u.store, tid, str(self.u.settings.home))

    def patterns_catalogue(self) -> dict[str, Any]:
        from . import patterns

        return {**patterns.comparison(), "observed": patterns.observed_performance(self.u.store)}

    def capability_metadata_audit(self) -> dict[str, Any]:
        from . import skills

        return skills.capability_metadata_audit(self.u.registry)

    # ------------------------------------------------------------------ Galaxie des compétences et connecteurs MCP

    def _galaxy_refresh_in_background(self) -> bool:
        """Démarre UNE introspection MCP en arrière-plan si le dernier résultat est périmé.

        La page ne doit jamais attendre un sous-processus MCP : elle reçoit tout de suite le dernier
        instantané connu (enregistré dans le store), puis le navigateur réinterroge /api/galaxy tant
        que `refreshing_mcp` est vrai. Seul le bouton « Actualiser » attend la fin (galaxy_refresh)."""
        from . import mcp_registry

        with self._galaxy_state_lock:
            if self._galaxy_refreshing:
                return True
            if not mcp_registry.stale_components(self.u.registry, self.u.store) and not self.u.registry.availability_stale():
                return False
            self._galaxy_refreshing = True

        def work() -> None:
            try:
                with self._galaxy_mcp_lock:
                    mcp_registry.refresh_all(self.u.registry, self.u.store, self.u.settings, force=False)
                    # Les autres composants (Ollama, ComfyUI, Blender…) sont vérifiés ici aussi,
                    # hors du chemin de la page : une vérification peut être lente (HTTP, disque).
                    for cid in self.u.registry.availability_stale():
                        try:
                            self.u.registry.availability(cid)
                        except Exception:
                            log.exception("galaxy background availability check failed for %s", cid)
            except Exception:
                log.exception("galaxy background MCP refresh failed")
            finally:
                with self._galaxy_state_lock:
                    self._galaxy_refreshing = False

        threading.Thread(target=work, daemon=True, name="galaxy-refresh").start()
        return True

    def galaxy(self) -> dict[str, Any]:
        """GET /api/galaxy: le dernier instantané du registre, tout de suite.

        Si les serveurs MCP n'ont pas été lus depuis le TTL, leur introspection part en fond et la
        réponse porte `refreshing_mcp: true`. Elle ne bloque donc plus la navigation (5 à 20 s avant)."""
        from . import galaxy as galaxy_view

        self._galaxy_refresh_in_background()
        data = galaxy_view.build(self.u.registry, self.u.store, self.u.settings, refresh_mcp=False)
        with self._galaxy_state_lock:
            data["refreshing_mcp"] = self._galaxy_refreshing
        return data

    def galaxy_refresh(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/galaxy/refresh: le clic « Actualiser » attend l'introspection réelle des serveurs MCP."""
        from . import galaxy as galaxy_view

        with self._galaxy_state_lock:
            self._galaxy_refreshing = True
        try:
            with self._galaxy_mcp_lock:
                return galaxy_view.build(self.u.registry, self.u.store, self.u.settings, force_refresh=True) | {"refreshing_mcp": False}
        finally:
            with self._galaxy_state_lock:
                self._galaxy_refreshing = False

    def ticket_state(self, tid: str) -> dict[str, Any]:
        """GET /api/tickets/<id>/state: the pinned state of a mission (goal, constraints, decisions, graph, results, artifacts, next, resume)."""
        from . import mission_state

        pack = mission_state.build(self.u.store, tid)
        text, lost = mission_state.render(pack)
        return {"pack": pack, "text": text, "lost": lost}

    def engines(self) -> dict[str, Any]:
        """GET /api/engines: loaded models, VRAM, RAM, queues and leases of the local engines in one document."""
        from . import engines_view

        return engines_view.snapshot(self.u.gate, self.u.resources)

    def engine_release(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/engines/release {engine: ollama|comfyui}: ask an idle engine to free its GPU memory."""
        from . import engines_view

        return engines_view.release(self.u.gate, str((body or {}).get("engine") or ""))

    def missions_list(self) -> list[dict[str, Any]]:
        """GET /api/missions: scheduled and recurring missions with their next date and last ticket."""
        from . import missions

        return missions.lst(self.u.store)

    def missions_add(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/missions: schedule a mission (text, at | every_s | daily, project_id, after, retries, max_runs)."""
        from . import missions

        allowed = ("text", "name", "project_id", "at", "every_s", "daily", "priority", "after", "retries", "retry_delay_s", "max_runs")
        return missions.add(self.u.store, **{k: v for k, v in (body or {}).items() if k in allowed})

    def mission_action(self, mid: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/missions/<id>/<pause|resume|remove|run_now> is routed here with action in the body."""
        from . import missions

        action = str((body or {}).get("action") or "")
        if action == "remove":
            missions.remove(self.u.store, mid)
            return {"removed": mid}
        if action == "pause":
            return missions.update(self.u.store, mid, enabled=False)
        if action in ("resume", "run_now"):
            fields: dict[str, Any] = {"enabled": True}
            if action == "run_now":
                fields["next_at"] = missions._iso(missions._now())
            return missions.update(self.u.store, mid, **fields)
        raise ValueError("action : pause, resume, run_now ou remove")

    def capability_search(self, q: str = "", ticket: str = "", limit: str = "5", all: str = "") -> dict[str, Any]:
        """GET /api/capabilities/search?q=...&ticket=...: tool search over the normalised contracts of the registry."""
        from . import capability_search as cs

        try:
            n = max(1, min(25, int(limit)))
        except ValueError:
            n = 5
        return cs.tool_search(self.u.store, self.u.registry, q, ticket_id=ticket, limit=n, ready_only=not all, home=self.u.settings.home)

    def capability_contract(self, name: str) -> dict[str, Any]:
        """GET /api/capabilities/contract?name=...: the contract of one capability."""
        from . import capability_search as cs

        found = cs.contracts(self.u.registry, self.u.store, {}, self.u.settings.home).get(name)
        if found is None:
            raise KeyError(name)
        return found

    def mcp_add_server(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/mcp/servers: connect an MCP server, discover its tools, add its skills to the registry."""
        from . import mcp_registry

        info = mcp_registry.add_server(self.u.registry, self.u.store, self.u.settings, body or {})
        rec = mcp_registry.introspection(self.u.store, info["id"])
        return {"ok": True, "id": info["id"], "introspection": rec, "connector": info["connector"]}

    def mcp_remove_server(self, sid: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/mcp/servers/<id>/remove: forget a connector that was added from the dashboard."""
        from . import mcp_registry

        return {"ok": True, **mcp_registry.remove_server(self.u.registry, self.u.store, self.u.settings, sid)}

    def skill_test(self, sid: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/skills/<name>/test: really test every provider of a skill (MCP servers are re-introspected)."""
        from . import mcp_registry
        from .builtins.planner import load_recipes

        u = self.u
        entry = skills.catalogue(u.registry, u.store, load_recipes(u.settings), u.settings.home)["skills"].get(sid)
        if entry is None:
            raise KeyError(sid)
        tested: list[dict[str, Any]] = []
        for prov in entry.get("providers", []):
            cid = prov["component"]
            manifest = u.registry.components.get(cid)
            if manifest is not None and manifest.kind == "mcp_server":
                try:
                    mcp_registry.refresh_component(u.registry, u.store, u.settings, cid, force=True)
                except Exception as e:  # a test reports the failure, it does not crash the dashboard
                    u.registry.mark_unavailable(cid, f"MCP: {e}")
            av = u.registry.availability(cid, force=True)
            skills.record_qualification(u.registry, cid, passed=av.ok, method="skill.test", detail=av.detail)
            tested.append({"component": cid, "ok": bool(av.ok), "usable": bool(u.registry.is_enabled(cid) and av.ok), "detail": av.detail})
        fresh = skills.catalogue(u.registry, u.store, load_recipes(u.settings), u.settings.home)["skills"].get(sid, {})
        return {"skill": sid, "tested": tested, "ok": any(t["ok"] for t in tested), "state": fresh.get("state", "")}

    def comfyui(self) -> dict[str, Any]:
        """18/12 (the owner): is ComfyUI running, and every workflow that exists, what it does, whether its models are installed,
        and what the factory has learnt about it (verdicts of the judge)."""
        from . import modeler
        from .builtins import comfy
        from .builtins.studio_media import inventory

        cf = comfy.Comfy()
        rows = modeler.history(skills.journal(self.u.settings.home, 2000))
        items = inventory()
        for w in items:
            mine = [r for r in rows if r["workflow"] == w["name"]]
            w["trials"], w["accepted"] = len(mine), sum(1 for r in mine if r["ok"])
        from . import exploration3d
        from .builtins.studio_media import list_workflows

        return {"alive": cf.alive(), "url": cf.url, "dir": str(cf.root), "installed": (cf.root / "main.py").is_file(), "workflows": items,
                "exploration": exploration3d.status(self.u.settings.home, list_workflows())}

    def comfyui_resources(self) -> dict[str, Any]:
        """GET /api/comfyui/resources (23/12, the owner): every model file of ComfyUI/models, what it is for, whether it is excluded."""
        from . import comfy_resources as CR

        res = CR.scan(home=self.u.settings.home)
        return {"dir": str(CR.comfy_models()), "count": len(res), "resources": res, "summary": CR.summary(res)}

    def comfyui_resource_exclude(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/comfyui/resources/exclude {file, excluded}: a resource listed but never chosen automatically."""
        from . import comfy_resources as CR

        f = str(body.get("file") or "")
        if not f:
            raise ValueError("file is required")
        return CR.set_excluded(self.u.settings.home, f, bool(body.get("excluded", True)))

    def comfyui_compose(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/comfyui/compose {workflow, request, ops?, loras?, name?, save?}: the graph the factory would run (LoRA chosen
        for the request, edits applied), checked against ComfyUI's node list when ComfyUI is up. Nothing is generated. With
        save=true and a name the copy is written as usine_<name>.api.json in ComfyUI's workflow folder (the original is never touched)."""
        import json as _json
        from pathlib import Path as _P

        from . import comfy_compose as CC
        from . import comfy_resources as CR
        from .builtins import comfy
        from .builtins.studio_media import COMFY_DIR, list_workflows

        w = next((x for x in list_workflows() if x["name"] == body.get("workflow")), None)
        if not w:
            raise ValueError(f"unknown workflow {body.get('workflow')!r}")
        g = _json.loads(_P(w["file"]).read_text(encoding="utf-8-sig"))
        res = CR.scan(home=self.u.settings.home)
        if body.get("ops"):
            g = CC.apply_ops(g, list(body["ops"]))
        if body.get("loras"):
            picks = [{"file": str(f), "strength": 1.0, "stage": ""} for f in body["loras"]]
            g, notes = CC.add_loras(g, picks)
            out = {"graph": g, "picks": picks, "notes": notes, "family": CC.family_of(w["profile"], g)}
        else:
            out = CC.compose(g, w["profile"], str(body.get("request") or ""), res, fast=bool(body.get("fast", True)))
        cf = comfy.Comfy()
        info = cf._get("/object_info", timeout=30) if cf.alive() else None
        info = info if isinstance(info, dict) else None
        already = set(CC.validate(g if not body.get("ops") and not body.get("loras") else _json.loads(_P(w["file"]).read_text(encoding="utf-8-sig")), info))
        problems = [x for x in CC.validate(out["graph"], info) if x not in already]  # only what the composition itself broke
        saved = ""
        if body.get("save") and body.get("name") and not problems:
            saved = str(CC.save(out["graph"], str(body["name"]), _P(COMFY_DIR) / "user" / "default" / "workflows"))
        return {"workflow": w["name"], "family": out["family"], "picks": out["picks"], "notes": out["notes"], "problems": problems,
                "checked_against_comfyui": info is not None, "pre_existing_warnings": sorted(already), "saved": saved, "graph": out["graph"]}

    def comfyui_exploration(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/comfyui/exploration {active}: the night comparison of the 3D workflows on or off."""
        from . import exploration3d

        st = exploration3d.load(self.u.settings.home)
        st["active"] = bool(body.get("active"))
        exploration3d.save(self.u.settings.home, st)
        return {"active": st["active"]}

    def comfyui_start(self, body: dict[str, Any]) -> dict[str, Any]:
        """Starts ComfyUI (the same command the factory uses for its own runs). It only starts the server: nothing is generated."""
        from . import pause as PM
        from .builtins import comfy

        cf = comfy.Comfy()
        if cf.alive():
            return {"alive": True, "started": False}
        if PM.active():  # 19/12: global pause
            raise ValueError("pause globale : ComfyUI ne sera pas lancé tant que la pause dure")
        if not (cf.root / "main.py").is_file():
            raise ValueError(f"ComfyUI n'est pas installé dans {cf.root}")
        cf.ensure(wait_s=300)
        return {"alive": cf.alive(), "started": True}

    def components(self) -> dict[str, Any]:
        return {"components": self.u.registry.describe(), "capabilities": self.u.registry.capabilities()}

    def models(self) -> dict[str, Any]:
        """The Models page: per role, the selected model against the best of the owner's own bench and the published claims."""
        from .evidence.view import models_view

        home = self.u.settings.home
        from . import role_bench

        return models_view(home, self._bench_files(), self.u.settings.models, role_bench.results(home), self._effective_roles())

    def _effective_roles(self) -> dict[str, dict[str, Any]]:
        """15/12: the model each role really calls when [models] says nothing: the ticket loop's key (first project with a
        loop) or the platform's default. The page used to say « no model chosen » for roles that did call a model."""
        from . import model_switch as MS
        from .builtins.llm import DEFAULT_MODELS

        out: dict[str, dict[str, Any]] = {r: {"model": m, "where": "platform_default"} for r, m in DEFAULT_MODELS.items()}
        try:
            eff = MS.effective(self.u.settings.home / "usine.toml")
        except Exception:
            eff = {}
        for pid, roles in eff.items():
            for role, x in roles.items():
                if role not in ("planner", "writer", "coder") or role not in out:
                    where = f"project:{pid}:{x['key']}" if x.get("source") == "project" else "loop_default"
                    out.setdefault(role, {"model": x.get("model"), "where": where})
            break
        return out

    def _bench_files(self, project: str | None = None) -> list[Path]:
        """Bench result files: the platform's own per project, then the legacy file of each repository."""
        from .evidence.view import bench_files

        ps = [p for p in self.u.settings.projects if project is None or p.id == project]
        return bench_files(self.u.settings.home, [Path(p.root) if p.root else None for p in ps], [p.id for p in ps])

    # ------------------------------------------------------------------ models: switch and bench

    def _known_models(self) -> set[str] | None:
        """Names the owner may choose: what Ollama has installed plus the bench's configurations. None = cannot tell (then any valid name)."""
        import json as _json
        import urllib.request

        names: set[str] = set()
        try:
            with urllib.request.urlopen(self.u.settings.ollama.url.rstrip("/") + "/api/tags", timeout=3) as r:
                names |= {m["name"] for m in _json.loads(r.read()).get("models", [])}
        except Exception:
            return None  # Ollama not answering: do not block the owner on a list we cannot read
        try:
            cfg = Path(__file__).parent / "repo" / "defaults" / "banc_modeles.json"
            names |= {c["modele"] for c in _json.loads(cfg.read_text(encoding="utf-8-sig")).get("configs", [])}
        except (OSError, ValueError, KeyError):
            pass
        return names

    def models_available(self) -> dict[str, Any]:
        known = self._known_models()
        return {"models": sorted(known) if known else [], "ollama_reachable": known is not None, "switchable_roles": list(__import__("usine.model_switch", fromlist=["SWITCHABLE"]).SWITCHABLE)}

    def models_effective(self) -> dict[str, Any]:
        """GET /api/models/effective: what the ticket loop of each project really calls for each role (and from which key)."""
        from . import model_switch as MS

        return MS.effective(self.u.settings.home / "usine.toml")

    def model_switch(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/models/switch {role, model}: write the choice in usine.toml (one line, with a backup, validated)."""
        from . import model_switch as MS

        role, model = str(body.get("role", "")), str(body.get("model", ""))
        try:
            r = MS.apply_switch(self.u.settings.home / "usine.toml", role, model, known=self._known_models())
        except MS.SwitchError as e:
            raise ValueError(str(e)) from e
        r["note"] = "the ticket loop re-reads its settings between two tickets; the platform's own components pick it up at the next start"
        return r

    def bench_jobs(self) -> list[dict[str, Any]]:
        from . import bench_runner as BR
        out = []
        for j in BR.list_jobs(self.u.settings.home):
            out.append(j | {"progress": BR.progress(j, self._bench_files(j.get("project")))})
        return out

    def bench_start(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/models/bench {role, model, project, trials, confirm}: starts a bench as a separate process. The bench pauses the
        whole factory, so without confirm=true nothing starts and the answer says how long the pause is expected to last."""
        from . import bench_runner as BR
        from . import pause as PM

        if PM.global_read(self.u.settings.home):
            raise ValueError("pause globale : aucun bench ne démarre tant que la pause dure (il chargerait des modèles sur la carte)")
        loops = {p.id for p in self.u.settings.projects if p.root and ((p.settings or {}).get("repo") or {})}
        req = BR.BenchRequest(
            role=str(body.get("role", "")), model=str(body.get("model", "")), project=str(body.get("project", "")),
            trials=int(body.get("trials", 1) or 1),
        )
        try:
            BR.validate(req, self._known_models(), loops, BR.list_jobs(self.u.settings.home))
            if body.get("confirm") is not True:
                return {"started": False, "needs_confirmation": True, "minutes_estimated": BR.estimate_minutes(req.trials),
                        "warning": "the factory stops producing while the bench runs (it waits for the current ticket, then pauses everything)"}
            return {"started": True, "job": BR.start(self.u.settings.home, req, BR.default_exe(), self._known_models(), loops)}
        except BR.BenchRefused as e:
            raise ValueError(str(e)) from e

    def bench_detail(self, jid: str) -> dict[str, Any]:
        """GET /api/models/bench/<id>: the bench screen (phase, time, one line per trial, end of the log)."""
        from . import bench_runner as BR
        job = next((j for j in BR.list_jobs(self.u.settings.home) if j["id"] == jid), None)
        if job is None:
            raise KeyError(f"no such bench: {jid}")
        return BR.detail(job, self._bench_files(job.get("project")))

    restart: Any = None  # set by serve(): asks the whole factory to stop and be started again by its launcher

    def viewers(self) -> dict[str, Any]:
        """GET /api/viewers: is a dashboard page already open (usine.cmd then opens no second one)."""
        return {"open": dashboard_open()}

    def factory_restart_state(self) -> dict[str, Any]:
        """GET /api/factory/restart: is a restart waiting, and for what."""
        return {"pending": drain.requested.is_set(), "waiting_for": self._restart_blockers(), "max_wait_min": self.RESTART_MAX_WAIT_S // 60}

    def _restart_blockers(self) -> list[str]:
        """The work a restart would cut now, said in French."""
        out = []
        if getattr(self, "u", None) is None:
            return out
        flying = getattr(getattr(self.u, "orchestrator", None), "inflight", {})
        for tid in [k for k, fut in list(flying.items()) if not fut.done()]:
            task = self.u.store.get(Task, tid)
            ticket = self.u.store.get(Ticket, task.ticket_id) if task else None
            out.append(f"demande « {ticket.title[:60]} »" if ticket else "une demande spéciale")
        if drain.code_busy.is_set():
            now = [c["current"] for c in overview_board.code_projects(self.u.settings.home / "repos") if c.get("current")]
            out += [f"ticket de code {c['id']} ({c.get('phase') or 'en cours'})" for c in now] or ["la rédaction des tickets de code"]
        return out

    def factory_restart(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/factory/restart {confirm, force, cancel}. Without force nothing is cut: no new work starts, and the
        factory restarts (exit code 42, scripts/usine.cmd starts it again) once the work in progress is finished."""
        if body.get("cancel"):
            drain.requested.clear()
            return {"restarting": False, "pending": False, "waiting_for": []}
        if self.restart is None:
            raise ValueError("ce tableau de bord a été démarré seul : rien ne relancerait l'usine. Lance usine.cmd.")
        if body.get("confirm") is not True:
            busy = self._restart_blockers()
            warning = "rien n'est coupé : l'usine attend la fin du travail en cours, puis redémarre" if busy else "l'usine redémarre tout de suite"
            return {"restarting": False, "needs_confirmation": True, "waiting_for": busy, "warning": warning}
        import threading as _t

        if body.get("force"):
            self._restart_now(10)  # running threads would hold the process for minutes: it is ended after 10 s
        elif not drain.requested.is_set():
            drain.requested.set()
            preempt_background("redémarrage")  # ticket writing is done again after the restart: no half hour of waiting
            _t.Thread(target=self._restart_when_free, daemon=True, name="restart-wait").start()
        return {"restarting": True, "pending": True, "waiting_for": [] if body.get("force") else self._restart_blockers()}

    def _restart_now(self, hard_after_s: float) -> None:
        import os
        import threading as _t

        _t.Timer(0.8, self.restart).start()  # let the answer reach the browser before the server goes down
        hard = _t.Timer(hard_after_s, os._exit, [42])
        hard.daemon = True
        hard.start()

    RESTART_MAX_WAIT_S = 15 * 60  # 17/12 (the owner: « rien ne doit rester bloqué »): a pending restart holds all new work at most this long

    def _restart_when_free(self) -> None:
        free, since = 0, time.monotonic()
        while drain.requested.is_set():
            time.sleep(2)
            free = 0 if self._restart_blockers() else free + 1
            late = time.monotonic() - since > self.RESTART_MAX_WAIT_S
            if (free >= 2 or late) and drain.requested.is_set():  # twice in a row: nothing was about to start; or too long
                if late and free < 2:
                    log.warning("restart: %s min of waiting, the work in progress is cut (it goes back to the queue)", self.RESTART_MAX_WAIT_S // 60)
                self._restart_now(30)
                return

    def card_stop(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/card/stop {confirm}: stops what is on the card. Nothing is lost: a request is put on hold (« Reprendre »
        on its card), the code factory stops taking the card until « Reprendre » here; the attempt is not counted."""
        if body.get("confirm") is not True:
            raise ValueError("confirmation manquante")
        info = card_info()
        if info is None:
            return self._stop_media()
        if info["owner"] == "code":
            hold_code(True)
        elif info.get("ticket_id"):
            self.u.engine.pause(info["ticket_id"], by="web")
        stop_card("arrêté depuis le tableau de bord")
        return {"stopped": info}

    def _stop_media(self) -> dict[str, Any]:
        """A step making an image or a video (ComfyUI): put its request on hold and interrupt ComfyUI."""
        import urllib.request

        running = [t for t in self.u.store.find(Task, status=TaskStatus.RUNNING) if t.capability.startswith(("media.", "content.video"))]
        if not running:
            raise ValueError("rien que l'usine puisse arrêter n'est sur la carte")
        for t in running:
            self.u.engine.pause(t.ticket_id, by="web")
        url = self.u.settings.host.comfy_url
        try:
            urllib.request.urlopen(urllib.request.Request(url.rstrip("/") + "/interrupt", data=b"{}"), timeout=10)
        except Exception as e:
            raise ValueError(f"demande mise en pause, mais ComfyUI n'a pas répondu : {e}") from e
        return {"stopped": {"owner": "special", "ticket_id": running[0].ticket_id}}

    def card_resume(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/card/resume: the code factory may take the card again."""
        hold_code(False)
        return {"resumed": True}

    def bench_stop(self, jid: str, body: dict[str, Any]) -> dict[str, Any]:
        from . import bench_runner as BR

        try:
            return BR.stop(self.u.settings.home, jid)
        except BR.BenchRefused as e:
            raise ValueError(str(e)) from e

    def projects(self, resume: bool = False) -> list[Any]:
        out = []
        for p in self.u.store.find(Project):
            tickets = self.u.store.find(Ticket, project_id=p.id)
            out.append(_dump(p) | {"tickets": [self._ticket_brief(t) for t in tickets] if resume else [_dump(t) for t in tickets]})
        return out

    def project_recap(self, pid: str) -> dict[str, Any]:
        """GET /api/projects/<id>/recap : la fiche récap du projet.

        Dates de début/fin, demandes, étapes, exécutions, jetons, temps LLM et de calcul, faits
        marquants de la vie du projet et accès rapide à ses derniers produits. Les totaux sont
        calculés sur les demandes du projet ; les étapes remplacées par un plan plus récent ne
        comptent pas, les demandes annulées ne comptent pas dans les étapes. Cache mémoire 8 s."""
        s = self.u.store
        p = s.get(Project, pid)
        if p is None:
            raise ValueError("unknown project")
        cache = getattr(self, "_project_recap_cache", None)
        if cache is None:
            self._project_recap_cache = cache = {}
        hit = cache.get(pid)
        if hit and time.time() - hit[0] < 8:
            return hit[1]

        tickets = s.find(Ticket, project_id=pid)
        started = min((t.created_at for t in tickets), default=None)
        last = max(((t.updated_at or t.created_at) for t in tickets), default=None)
        live = [t for t in tickets if t.status != TicketStatus.CANCELLED]
        done = [t for t in live if t.status == TicketStatus.DONE]
        ended = max(((t.updated_at or t.created_at) for t in done), default=None) if live and len(done) == len(live) else None
        tasks_total = tasks_done = runs_total = runs_ok = runs_failed = 0
        sums: dict[str, float] = {}
        life_types = {
            "ticket.created", "ticket.status", "ticket.revised", "ticket.followup",
            "plan.changed", "run.failed", "decision.opened", "decision.answered",
            "message.posted", "packaging.recovery", "experience.collected",
        }
        events_kept: list[tuple[Any, dict[str, Any]]] = []
        events_total = 0
        for t in tickets:
            tasks = s.find(Task, ticket_id=t.id)
            gone = _superseded(tasks)
            tasks_total += len(tasks) - len(gone)
            tasks_done += sum(1 for x in tasks if x.status == TaskStatus.SUCCEEDED and x.id not in gone)
            for r in s.find(Run, ticket_id=t.id):
                runs_total += 1
                if r.status == RunStatus.SUCCEEDED:
                    runs_ok += 1
                elif r.status == RunStatus.FAILED:
                    runs_failed += 1
                for k, v in (r.metrics or {}).items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        sums[k] = sums.get(k, 0.0) + float(v)
            # Tous les événements du ticket (pas seulement les derniers 8 000 globaux) : la vie
            # d'un vieux projet ne doit pas disparaître parce que d'autres tickets ont beaucoup écrit.
            for e in s.events(ticket_id=t.id, limit=4000):
                if e.type not in life_types and not e.type.startswith(("goal.", "improvement.", "review.")):
                    continue
                # Le bruit des boucles de reprise (échec → relance → échec) n'apporte rien au récit :
                # on garde les décisions de statut utiles, pas chaque retour à « active ».
                if e.type == "ticket.status" and str((e.data or {}).get("to") or "") not in ("done", "cancelled", "waiting_decision", "paused"):
                    continue
                events_total += 1
                events_kept.append((e.ts, _dump(e) | {"ticket_title": t.title}))
        events_kept.sort(key=lambda x: x[0], reverse=True)
        products = self.recent_products(limit=6, project=pid)

        def iso(dt: Any) -> str | None:
            return dt.isoformat() if isinstance(dt, datetime) else (str(dt) if dt else None)

        prompt = int(sums.get("prompt_tokens", 0))
        output = int(sums.get("output_tokens", 0))
        duration = None
        if started is not None and (ended or last) is not None:
            duration = round(((ended or last) - started).total_seconds(), 1)
        out = {
            "project_id": pid,
            "project_name": p.name,
            "started_at": iso(started),
            "ended_at": iso(ended),
            "last_activity_at": iso(last),
            "duration_seconds": duration,
            "tickets": {
                "total": len(tickets), "done": len(done), "active": len(live) - len(done),
                "cancelled": len(tickets) - len(live),
            },
            "tasks": {
                "total": tasks_total, "done": tasks_done,
                "pct": round((100 * tasks_done) / tasks_total) if tasks_total else (100 if live and len(done) == len(live) else 0),
            },
            "runs": {"total": runs_total, "succeeded": runs_ok, "failed": runs_failed},
            "tokens": {
                "prompt": prompt, "output": output, "total": prompt + output,
                "llm_calls": int(sums.get("llm_calls", 0)),
                "llm_seconds": round(sums.get("llm_seconds", 0), 1),
                "compute_seconds": round(sums.get("duration_s", 0), 1),
            },
            "metrics": {k: round(v, 2) for k, v in sums.items()},
            "events": [x[1] for x in events_kept[:60]],
            "events_total": events_total,
            "products": products,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        cache[pid] = (time.time(), out)
        return out

    def project_structure(self, pid: str) -> dict[str, Any]:
        """GET /api/projects/<id>/structure: the rubriques of the project (made on first use), with its Dossier and MCP context."""
        project = self.u.store.get(Project, pid)
        if project is None:
            raise ValueError("unknown project")
        st = structure.ensure(self.u.store, project)
        return {**st, "root": project.root, "mcp_servers": project.mcp_servers, "roles": structure.ROLES}

    def project_structure_edit(self, pid: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/projects/<id>/structure {action: add_item | remove_item | add_section | remove_section | set_kind, ...}."""
        structure.edit(self.u.store, pid, body)
        return self.project_structure(pid)

    def messages(self, after: int = 0) -> list[Any]:
        types = ("message.", "decision.", "request.created", "ticket.created", "ticket.status", "run.failed")
        evs = [e for e in self.u.store.events(after=after, limit=5000) if e.type.startswith(types)]
        return self._events_with_agent(_dump(evs[-300:]))

    def decisions(self) -> list[dict[str, Any]]:
        """GET /api/decisions : uniquement les questions ouvertes, pour l'espace Communication.

        talk() tirait toute la Vue d'ensemble (0,5 à 1,5 s) rien que pour cette liste."""
        s = self.u.store
        titles = {t.id: t.title for t in s.find(Ticket, order="id DESC", limit=200)}
        return [_dump(d) | {"ticket_title": titles.get(d.ticket_id, "")} for d in s.find(Decision, status=DecisionStatus.OPEN)]

    def chrome(self) -> dict[str, Any]:
        """GET /api/chrome : le peu dont la barre supérieure permanente a besoin (état de pause,
        réservation GPU, décisions en attente). Lecture volontairement minuscule : elle est
        rafraîchie souvent et ne doit jamais coûter le calcul de la Vue d'ensemble."""
        from . import capability_notices, overview_board, restart_pending, version

        s = self.u.store
        running = next((t.title for t in s.find(Task, status=TaskStatus.RUNNING, limit=1)), "")
        return {
            "restart_pending": restart_pending.check(self.u.settings.home, running),
            **({"acquisitions": told} if (told := capability_notices.unseen(s)[-3:]) else {}),  # only when there is something to tell
            "started_at": PROCESS_STARTED_AT,
            "version": version.current() | {"hot": hot.brief(self.u.settings.home), "degraded": degraded.snapshot()},
            "pause_globale": self.pause_global_state(),
            "resources": self.u.resources.snapshot(),
            "decisions": len(s.find(Decision, status=DecisionStatus.OPEN)),
            # instantané carte (cached 8 s côté overview_board) : vitesse, modèles chargés, programmes
            "gpu": overview_board.gpu() | {"media": _annotate_media(_media_busy(), s)},
        }

    def hot_status(self) -> dict[str, Any]:
        """GET /api/hot : réglages rechargés à chaud, leur version, les refus et ce qui demande encore un redémarrage."""
        hot.refresh(self.u.settings, self.u.registry, force=True)
        return hot.status(self.u.settings.home)

    def hot_rollback(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/hot/rollback {"what": "planner.system" | "usine.toml"} : revient à la version précédente."""
        try:
            return hot.rollback(self.u.settings, str(body.get("what", "")))
        except KeyError as e:
            raise ValueError(str(e.args[0] if e.args else e)) from e

    def timing(self, since: str = "", ticket: str = "") -> dict[str, Any]:
        """GET /api/timing : temps de génération par étape, composant et ticket, avec la version d'usine (lecture seule)."""
        from . import timing_stats

        return timing_stats.report(self.u.store, since=since, ticket=ticket)

    def recent_products(self, limit: int = 48, project: str = "") -> dict[str, Any]:
        """GET /api/recent-products : le récap des derniers médias et livrables globaux.

        Une ligne = le dernier fichier produit pour un même nom dans un ticket (pas toutes les
        versions ni les copies app/discovered/project). Les inputs, le code et les rapports sont
        exclus. Chaque élément porte son projet ; `?project=` filtre le récap (base du réglage
        futur « ce projet apparaît-il dans le récap ? »)."""
        s = self.u.store
        tickets = {t.id: t for t in s.find(Ticket)}
        names = {p.id: p.name for p in s.find(Project)}
        seen: set[tuple[str, str, str]] = set()
        items: list[dict[str, Any]] = []
        # On balaie du plus récent au plus ancien : le premier fichier d'un nom donné est sa dernière version.
        for a in s.find(Artifact, order="id DESC", limit=2000):
            if not a.ticket_id or a.name.startswith("inputs/"):
                continue
            if (a.metadata or {}).get("deleted"):
                continue
            t = tickets.get(a.ticket_id)
            if t is None:
                continue
            base = a.name.rsplit("/", 1)[-1].lower()
            mime = (a.mime or "").lower()
            kind = (
                "image" if mime.startswith("image/")
                else "video" if mime.startswith("video/")
                else "audio" if mime.startswith("audio/")
                else "glb" if base.endswith((".glb", ".gltf")) else ""
            )
            if kind:
                cat = "media"
            elif base in ("delivery.zip", "project.zip"):
                cat = "deliverable"
                kind = "projet" if base == "project.zip" else "livraison"
            else:
                continue
            key = (t.id, cat, base)
            if key in seen:
                continue
            seen.add(key)
            pid = t.project_id or ""
            ad = _dump(a)
            items.append({
                "id": a.id, "name": a.name, "short_name": a.name.rsplit("/", 1)[-1], "category": cat, "type": kind,
                "mime": a.mime, "size_bytes": a.size_bytes, "created_at": ad.get("created_at"), "version": a.version,
                "ticket_id": t.id, "ticket_title": t.title, "ticket_status": str(t.status),
                "project_id": pid, "project_name": names.get(pid, "Demandes ponctuelles"),
                "url": f"/artifacts/{a.id}",
            })
        by_proj: dict[str, dict[str, Any]] = {}
        for it in items:
            pid = it["project_id"] or "__none"
            row = by_proj.setdefault(pid, {"id": pid, "name": it["project_name"], "count": 0, "media": 0, "deliverables": 0})
            row["count"] += 1
            row["media" if it["category"] == "media" else "deliverables"] += 1
        projects = sorted(by_proj.values(), key=lambda x: (-x["count"], x["name"].lower()))
        want = (project or "").strip()
        if want:
            items = [it for it in items if (it["project_id"] or "__none") == want]
        media = [it for it in items if it["category"] == "media"]
        deliveries = [it for it in items if it["category"] == "deliverable"]
        limit = max(1, min(120, int(limit or 48)))
        # Pastille de note (26/12) : note globale du juge par ticket + oeil « masquée » (même liste que l'onglet Demandes).
        hidden = set(s.meta_get("hidden_productions", []) or [])
        grades: dict[str, Any] = {}
        for it in [*deliveries[:12], *media[:limit]]:
            tid = it["ticket_id"]
            if tid not in grades:
                grades[tid] = grading.ticket_grade(s, tid) or {}
            g = grades[tid]
            it["score"], it["tier"] = g.get("score"), g.get("tier", "")
            it["score_estimated"] = bool(g.get("estimated"))
            it["hidden"] = tid in hidden
        return {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "project": want,
            "projects": projects,
            "deliverables": deliveries[:12],
            "media": media[:limit],
            "counts": {
                "media": min(len(media), limit), "deliverables": min(len(deliveries), 12),
                "media_total": len(media), "deliverables_total": len(deliveries),
            },
        }

    def code_factories(self) -> list[dict[str, Any]]:
        """the repository factories (usine repo run <project>): read from their folders, so the view works while they run
        in their own process"""
        out = []
        base = self.u.settings.home / "repos"
        for d in sorted(base.iterdir()) if base.is_dir() else []:
            if not d.is_dir():
                continue

            def rd(name: str, default: Any, d=d) -> Any:
                try:
                    return json.loads((d / name).read_text(encoding="utf-8-sig"))
                except Exception:
                    return default

            tickets = []
            for f in sorted((d / "tickets").glob("*.json")):
                try:
                    t = json.loads(f.read_text(encoding="utf-8-sig"))
                except Exception:
                    continue
                tickets.append(
                    {
                        k: t.get(k)
                        for k in ("id", "titre", "statut", "essais", "etat_final", "raison_blocage", "fichiers", "origine", "integre")
                    }
                    | {"modifie": f.stat().st_mtime,
                       "origine_test": bool(t.get("reparation_de") or t.get("origine") == "reparation")}
                )
            tickets.sort(key=lambda t: -t["modifie"])
            notes: list[str] = []
            try:
                notes = (d / "notifications.log").read_text(encoding="utf-8", errors="replace").splitlines()[-60:]
            except OSError:
                pass
            alive = False
            try:
                alive = (d / "etat.json").stat().st_mtime > time.time() - 3600
            except OSError:
                pass
            out.append(
                {
                    "project": d.name,
                    "state": rd("etat.json", {}),
                    "state_recent": alive,
                    "tickets": tickets[:60],
                    "counts": Counter(t["statut"] for t in tickets),
                    "notifications": notes,
                    "courbe": {k: v for k, v in rd("memoire/courbe.json", {}).items() if k != "tickets"},
                }
            )
        return out

    # ------------------------------------------------------------------ code tickets (usine repo run <project>)

    def _code_project(self, project: str) -> tuple[Any, dict[str, Any], Any]:
        home = self.u.settings.home / "repos" / project
        if not re.fullmatch(r"[\w.-]+", project) or not (home / "tickets").is_dir():
            raise KeyError(project)
        proj = next((p for p in self.u.settings.projects if p.id == project), None)
        if proj is None:  # 12/12: a project added to usine.toml after the dashboard started (Règnes)
            from .config import load

            proj = next((p for p in load(self.u.settings.home).projects if p.id == project), None)
        conf = dict((proj.settings.get("repo") or {}) if proj else {})
        return home, conf, (proj.root if proj else None)

    def code_tickets(self, project: str) -> list[dict[str, Any]]:
        home, _, _ = self._code_project(project)
        return code_board.tickets(home)

    def code_ticket(self, project: str, tid: str) -> dict[str, Any]:
        home, conf, root = self._code_project(project)
        from . import websearch

        return code_board.detail(home, tid, str(root) if root else None, conf) | {"project": project, "web": websearch.read_trace(home, tid)}

    def code_order(self, project: str, body: dict[str, Any]) -> Any:
        """14/12: the owner's order of the queue; the loop reads it before choosing each ticket"""
        home, _, _ = self._code_project(project)
        return code_board.set_order(home, [str(x) for x in body.get("ordre") or []], by=str(body.get("by") or "the owner"))

    # ------------------------------------------------------------------ pause by hand (18/12, the owner)
    def _code_homes(self) -> dict[str, Any]:
        base = self.u.settings.home / "repos"
        return {d.name: d for d in sorted(base.iterdir()) if d.is_dir() and (d / "tickets").is_dir()} if base.is_dir() else {}

    def _pause_view(self, homes: dict[str, Any]) -> dict[str, Any]:
        from . import pause as PM

        return {p: PM.info(h) for p, h in homes.items()}

    def code_pause(self, project: str, body: dict[str, Any]) -> Any:
        """POST /api/code/<project>/pause {until: "19:00" | "+90" | "manuel"}: the project's loop finishes its attempt, takes
        nothing new and frees the card; it resumes at `until` or on /reprise."""
        from . import pause as PM

        home, _, _ = self._code_project(project)
        PM.request(home, body.get("until"), by=str(body.get("by") or "the owner"))
        return self._pause_view({project: home})

    def code_resume(self, project: str, body: dict[str, Any]) -> Any:
        from . import pause as PM

        home, _, _ = self._code_project(project)
        PM.lift(home)
        return self._pause_view({project: home})

    def pause_all(self, body: dict[str, Any]) -> Any:
        """POST /api/pause: every code project at once (the whole pipeline)."""
        from . import pause as PM

        homes = self._code_homes()
        until = PM.parse_until(body.get("until"))  # checked once, before touching any project
        for h in homes.values():
            PM.request(h, until, by=str(body.get("by") or "the owner"))
        return self._pause_view(homes)

    def resume_all(self, body: dict[str, Any]) -> Any:
        from . import pause as PM

        homes = self._code_homes()
        for h in homes.values():
            PM.lift(h)
        return self._pause_view(homes)

    # ------------------------------------------------------------------ GLOBAL PAUSE (19/12, the owner: « un gros bouton pause sur l'usine,
    # comme ça si je veux jouer je peux la couper complètement et être sûr qu'elle ne charge rien en CG »)
    def _ollama_loaded(self) -> list[str]:
        import urllib.request

        try:
            with urllib.request.urlopen(self.u.settings.ollama.url.rstrip("/") + "/api/ps", timeout=2) as r:
                return [m.get("name") or m.get("model") for m in (json.loads(r.read() or b"{}").get("models") or []) if m.get("name") or m.get("model")]
        except Exception:
            return []

    def _comfy_queue(self) -> dict[str, int] | None:
        """None when ComfyUI does not answer (nothing to cut there)."""
        from .builtins import comfy

        cf = comfy.Comfy()
        try:
            q = cf._get("/queue", timeout=3) or {}
        except Exception:
            return None
        return {"running": len(q.get("queue_running") or []), "waiting": len(q.get("queue_pending") or [])}

    def _running_titles(self) -> list[str]:
        """Requests with a step running right now IN THIS PROCESS's orchestrator (a row left « running » by a dead process does not count):
        they are interrupted, the step goes back in the queue."""
        orch = getattr(self.u, "orchestrator", None)
        live = [tid for tid, fut in dict(getattr(orch, "inflight", {}) or {}).items() if not fut.done()]
        out = []
        for tid in live:
            t = self.u.store.get(Task, tid)
            if t is not None and (tk := self.u.store.get(Ticket, t.ticket_id)):
                out.append(tk.title[:60])
        return list(dict.fromkeys(out))

    def _global_probe(self) -> dict[str, Any]:
        """What the global pause would cut right now (changes nothing)."""
        info = card_info()
        card = None
        if info:
            card = {k: info.get(k) for k in ("project", "ticket", "title", "role", "model", "owner", "label")}
        queue = self._comfy_queue()
        steps = self._running_titles()
        models = self._ollama_loaded()
        will_cut = {
            "card": card,
            "comfyui": queue if queue and (queue["running"] or queue["waiting"]) else None,
            "steps": steps,
            "ollama_models": models,
        }
        return {
            "will_cut": will_cut,
            "needs_confirmation": bool(card or will_cut["comfyui"] or steps),
            "unloads": {"ollama": models, "comfyui": queue is not None},
            "not_covered": [
                "un programme extérieur à l'usine qui utilise la carte (le Studio lancé à la main, un onglet ComfyUI, Ollama utilisé à la main) : "
                "la pause ne l'arrête pas, elle empêche seulement l'usine d'en charger un autre",
                "ComfyUI et Ollama restent lancés (vides, sans modèle en carte) ; la mémoire vive du PC n'est pas libérée",
            ],
        }

    def pause_global_state(self) -> dict[str, Any]:
        """GET /api/pause-globale: the state the home shows. While the pause lasts, a model found on the card (loaded by something that
        slipped through, or by hand) is unloaded in the background, at most once every 20 s."""
        from . import pause as PM

        info = PM.global_info(self.u.settings.home)
        if not info:
            return {"active": False}
        loaded = self._ollama_loaded()
        if loaded and not card_info() and time.monotonic() - getattr(self, "_pause_unload_at", 0) > 20:
            self._pause_unload_at = time.monotonic()
            threading.Thread(target=self._unload_card, daemon=True).start()
        return {"active": True, "info": info, "loaded": loaded, "busy": bool(card_info()) or bool(self._running_titles())}

    def _unload_card(self) -> dict[str, Any]:
        """Models of Ollama and ComfyUI leave the card (API calls only: no program is killed)."""
        from .builtins import comfy
        from .host import GpuGate

        gate = getattr(self.u, "gate", None) or GpuGate(self.u.settings.ollama.url, self.u.settings.host.comfy_url, None)
        out: dict[str, Any] = {"ollama": gate.unload_ollama(), "comfyui": False}
        cf = comfy.Comfy()
        if cf.alive():
            cf.free()
            out["comfyui"] = True
        return out

    def pause_global(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/pause-globale {confirm, until, by}: the WHOLE factory (every project, the platform orchestrator, ComfyUI) stops and
        nothing loads the graphics card until /api/reprise-globale. Without confirm nothing changes: the answer says what would be cut
        (what is running, the ComfyUI queue, the models on the card). With confirm: the pause is written FIRST (so nothing reloads), then
        what runs is interrupted (an attempt cut this way is not counted, a step goes back in the queue) and the models are unloaded."""
        from . import pause as PM

        probe = self._global_probe()
        if body.get("confirm") is not True:
            return {"done": False, "active": PM.global_read(self.u.settings.home) is not None, **probe}
        until = PM.parse_until(body.get("until"))  # checked before anything is touched
        PM.global_request(self.u.settings.home, until, by=str(body.get("by") or "the owner"))
        cut: dict[str, Any] = {"card": None, "comfyui": None}
        if card_info():
            cut["card"] = stop_card("pause globale")
        try:
            from .builtins import comfy

            cf = comfy.Comfy()
            if cf.alive():
                cut["comfyui"] = cf.clear_all()
        except Exception:
            log.warning("pause globale: ComfyUI not cleared", exc_info=True)
        time.sleep(1.5)  # the model runner killed by stop_card is gone: the unload below leaves nothing behind
        unloaded = self._unload_card()
        return {"done": True, "active": True, "cut": cut, "unloaded": unloaded, "info": PM.global_info(self.u.settings.home)}

    def resume_global(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/reprise-globale: the factory works again (the projects paused one by one stay paused)."""
        from . import pause as PM

        return {"active": False, "was_paused": PM.global_lift(self.u.settings.home)}

    def code_ticket_action(self, project: str, tid: str, body: dict[str, Any]) -> Any:
        home, conf, root = self._code_project(project)
        a, by = body.get("action"), body.get("by") or "the owner"
        if a in ("controles", "valider") and not root:
            raise ValueError(f"le projet {project} n'a pas de dossier (root) dans usine.toml")
        if a == "controles":
            return code_board.run_controls(home, tid, str(root), conf)
        if a == "valider":
            return code_board.validate(home, tid, str(root), conf, by=by, garder=str(body.get("garder") or ""))
        if a == "abandon":
            return code_board.confirm_abandon(home, tid, by=by)
        if a == "analyse":
            return code_board.request_analysis(home, tid, note=str(body.get("note") or "")[:2000], by=by)
        if a == "relancer":
            return code_board.relaunch(home, tid, by=by)
        if a == "priorite":  # 14/12: from the list of « Demandes et tickets »
            return code_board.set_priority(home, tid, body.get("value", 5), by=by)
        raise ValueError(f"unknown action {a!r}")

    # ------------------------------------------------------------------ git view of the projects' repositories

    def _git_project(self, project: str) -> tuple[str, dict[str, Any]]:
        proj = next((p for p in self.u.settings.projects if p.id == project), None)
        if proj is None or not proj.root:
            raise KeyError(project)
        return str(proj.root), dict(proj.settings.get("repo") or {})

    def git_projects(self) -> list[dict[str, Any]]:
        return [{"project": p.id, "name": p.name, "root": str(p.root)} for p in self.u.settings.projects if p.root]

    def git_overview(self, project: str) -> dict[str, Any]:
        root, conf = self._git_project(project)
        waiting = None
        home = self.u.settings.home / "repos" / project
        if (home / "tickets").is_dir():
            waiting = next((t["id"] for t in code_board.tickets(home) if t.get("statut") == "a_valider" and t.get("integre")), None)
        return git_board.overview(root, conf) | {"project": project, "a_valider": waiting}

    def git_action(self, project: str, body: dict[str, Any]) -> Any:
        root, _ = self._git_project(project)
        a = body.get("action")
        paths = [str(x) for x in body.get("paths") or []]
        if a == "diff":
            return git_board.diff(root, str(body.get("path") or ""))
        if a == "commit":
            return git_board.commit(root, paths, str(body.get("message") or ""))
        if a == "stash":
            return git_board.stash(root, paths, str(body.get("message") or ""))
        if a == "unstash":
            return git_board.unstash(root, str(body.get("ref") or ""))
        raise ValueError(f"unknown action {a!r}")

    # ------------------------------------------------------------------ applications (usine/flows.py)

    def _repo_settings(self, project: str) -> dict[str, Any] | None:
        p = self.u.store.get(Project, project)
        repo = (p.settings or {}).get("repo") if p else None
        return repo if isinstance(repo, dict) else None

    def _app_backlog(self, project: str) -> dict[str, Any] | None:
        """the open backlog items of the application behind a code project, None when the project has no code factory"""
        repo = self._repo_settings(project)
        if repo is None:
            return None
        app = str(repo.get("app") or WRITER_DEFAULTS["app"])
        home = self.u.settings.home
        try:
            rows = backlog_map.load_document_shared(repo.get("backlog") or WRITER_DEFAULTS["backlog"])["items"]
        except (OSError, ValueError):
            rows = []
        tickets = list(overview_board._tickets(home / "repos" / project).values())
        done = [i for i in {t.get("origine") for t in tickets} if i and item_fini(i, tickets)]
        items = flows.open_items([*rows, *flows.app_items(home, app)], app, backlog_map.excluded_ids(repo), done)
        return {"app": app, "items": items}

    def _factory_work(self) -> list[dict[str, Any]]:
        """the factory improving itself: its own backlog items and the repairs of red tests"""
        out = []
        try:
            rows = backlog_map.load_document_shared(WRITER_DEFAULTS["backlog"])["items"]
        except (OSError, ValueError):
            rows = []
        for r in flows.open_items(rows, "usine-platform", [], []):
            item = backlog_map.to_item(r)
            out.append({"id": item.id, "title": item.title, "where": "backlog"})
        for home in sorted((self.u.settings.home / "repos").glob("*")):
            for t in overview_board._tickets(home).values():
                if t.get("reparation_de") and t.get("statut") in ("a_faire", "bloque"):
                    out.append({"id": t["id"], "title": t.get("titre", ""), "where": home.name})
        return out[:12]

    def app_status(self) -> dict[str, Any]:
        return flows.estimate(self.u.store, "", code_on_card=card_user() == "code")

    def app_backlog(self, project: str) -> dict[str, Any]:
        box = self._app_backlog(project)
        if box is None:
            raise KeyError(f"no code factory for project {project!r}")
        items = [backlog_map.to_item(r) for r in box["items"]]
        return {
            "app": box["app"],
            "level": flows.gauge_level(len(items)),
            "items": [{"id": i.id, "title": i.title, "kind": i.kind, "priority": i.priority} for i in items],
        }

    def app_backlog_add(self, project: str, body: dict[str, Any]) -> dict[str, Any]:
        repo = self._repo_settings(project)
        if repo is None:
            raise KeyError(f"no code factory for project {project!r}")
        item = flows.add_app_item(
            self.u.settings.home,
            str(repo.get("app") or WRITER_DEFAULTS["app"]),
            body.get("title", ""),
            body.get("detail", ""),
            str(body.get("kind") or "bug"),
            str(body.get("priority") or ""),
        )
        return {"id": item["id"], "queued": True}

    def app_request(self, project: str, body: dict[str, Any]) -> dict[str, Any]:
        """A direct request: goes before everything else, and answers at once how long it will take."""
        if not self.u.store.get(Project, project):
            raise KeyError(f"unknown project {project!r}")
        made = self._new_request(body | {"project_id": project, "priority": 0}, source="api", author=project, flow=flows.LIVE)
        tid = made["ticket"]["id"]
        return {"request_id": made["request"]["id"], "ticket_id": tid} | flows.estimate(
            self.u.store, tid, code_on_card=card_user() == "code"
        )

    def app_request_state(self, project: str, tid: str) -> dict[str, Any]:
        t = self.u.store.get(Ticket, tid)
        if t is None or t.project_id != project:
            raise KeyError(tid)
        latest: dict[str, Artifact] = {}
        for a in self.u.store.find(Artifact, ticket_id=tid):
            if not a.name.startswith("inputs/") and (a.name not in latest or a.version > latest[a.name].version):
                latest[a.name] = a
        return {
            "ticket_id": tid,
            "status": str(t.status),
            "progress": self._progress(tid),
            "executions": tracking.executions(self.u.store, self.u.registry, self.u.settings.home, tid),
            "artifacts": [{"name": a.name, "kind": a.kind, "url": f"/artifacts/{a.id}"} for a in latest.values()],
        } | flows.estimate(self.u.store, tid, code_on_card=card_user() == "code")

    # ------------------------------------------------------------------ writes

    def create_request(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._new_request(body, source="web", author=body.get("author") or "web", flow="project")

    def _new_request(self, body: dict[str, Any], source: str, author: str, flow: str) -> dict[str, Any]:
        text = (body.get("text") or "").strip()
        title = (body.get("title") or "").strip()[:90]
        if not text and not title:
            raise ValueError("empty request")
        if title and title != text:
            text = f"{title}\n\n{text}".strip()
        kind = flows.clean_kind(body.get("kind"))
        project_id = body.get("project_id") or None
        new_project = body.get("new_project")
        if new_project is not None:
            if not isinstance(new_project, dict):
                raise ValueError("new_project must be an object with a name")
            if not str(new_project.get("name") or "").strip():
                raise ValueError("un nouveau projet doit avoir un nom")
            if project_id:
                raise ValueError("choisissez un projet existant ou créez-en un nouveau, pas les deux")
        ids = []
        for f in body.get("files") or []:
            data = base64.b64decode(f["data"])
            if len(data) > 50 * 1024 * 1024:
                raise ValueError(f"{f['name']} is larger than 50 MB")
            # 23/12 (lot 1 « photos entrantes ») : ce que l'humain a dit du fichier est garde avec l'artefact.
            note = _incoming_note(f)
            ids.append(self.u.artifacts.put_bytes(f"inputs/{f['name']}", data, filename=f["name"], metadata={"incoming": note}).id)
        created_project = self._create_project_record(new_project) if isinstance(new_project, dict) else None
        if created_project is not None:
            project_id = created_project.id
        code_factory = bool(project_id) and self._repo_settings(project_id) is not None
        flow = flows.route_of_kind(kind, code_factory, flow)
        line = str(body.get("line") or "") or ("code" if flow == "app_code" else "")
        try:
            intake = self.u.engine.create_request_and_intake(
                text,
                project_id=project_id,
                source=source,
                author=author,
                attachments=ids,
                force=bool(body.get("force")),
                priority=int(body.get("priority", 5)),
                title=title or None,
                line=line,
                flow=flow,
                kind=kind,
            )
            if intake["duplicate"]:
                request = intake["request"]
                return {"request": _dump(request) if request else None, "ticket": _dump(intake["ticket"]), "duplicate": True}
            r, t = intake["request"], intake["ticket"]
        except Exception:
            # Ne pas laisser un projet vide derrière une demande refusée.
            if created_project is not None and not self.u.store.find(Ticket, project_id=created_project.id):
                self.u.store.delete(Project, created_project.id)
            raise
        result = {"request": _dump(r), "ticket": _dump(t)}
        if created_project is not None:
            result["new_project"] = _dump(created_project)
        return result

    def _redo_shot(self, tid: str, shot: Any) -> dict[str, Any]:
        """One shot of a finished video made again, in a new ticket (a finished one is frozen); the others are reused."""
        s, e = self.u.store, self.u.engine
        old = s.require(Ticket, tid)
        n = int(shot or 0)
        if n < 1 or not (self.u.settings.home / "media" / tid / "storyboard.json").exists():
            raise ValueError("a shot number of a video made by this ticket is required")
        new = e.create_ticket(f"Shot {n} again: {old.title}"[:90], project_id=old.project_id)
        video = Task(ticket_id=new.id, title=f"Make shot {n} again", capability="media.video", inputs={"source": tid, "redo": str(n)})
        pack = Task(
            ticket_id=new.id,
            title="Package the video",
            capability="deliver.package",
            depends_on=[video.id],
            params={"include": ["result"]},
        )
        e.add_tasks(new.id, [video, pack])
        e.activate(new.id)
        return _dump(s.require(Ticket, new.id))

    # ------------------------------------------------------------------ subjects in trouble and relaunch modes (16/12)

    def subjects(self) -> list[dict[str, Any]]:
        """GET /api/subjects: every request still alive (in progress, on hold, failed, in the backlog) with its steps."""
        tickets = self.u.store.find(Ticket, order="id DESC", limit=200)
        return [r for r in self._special_requests(tickets) if r.get("ticket_id") and r.get("status") not in ("done", "cancelled")]

    def _retry_subject(self, tid: str, by: str) -> int:
        t = self.u.store.require(Ticket, tid)
        n = 0
        for task in self.u.store.find(Task, ticket_id=tid, status=TaskStatus.FAILED):
            try:
                self.u.engine.retry_task(task.id, reset_exclusions=True, by=by)
            except RetryUseless as e:
                if by.startswith("usine"):
                    log.info("automatic new try of %s skipped: %s", tid, e)  # a non-conforming ticket stays closed until something changes
                    continue
                self._new_attempt(tid)  # a person is never blocked: a separate, linked new try with the same request
                return n + 1
            n += 1
        if t.status == TicketStatus.PAUSED:
            self.u.engine.resume(tid, by=by)
        return n

    def _new_attempt(self, tid: str) -> Ticket:
        """A person retries a non-conforming ticket whose files did not change: the same request starts again as a separate ticket linked
        to the first (v1 -> v2). The old result stays a failure, unchanged and not abandoned; identical files never go back to review.
        Clicking twice returns the attempt already under way."""
        s = self.u.store
        for v in followup.versions(s, tid):
            if v["ticket_id"] != tid and v["status"] in ("active", "draft", "waiting_decision", "paused"):
                return s.require(Ticket, v["ticket_id"])
        return followup.start_over(self.u.engine, tid, followup.original_prompt(s, tid), author="web", abandon=False)

    def subject_action(self, tid: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/subjects/<id> {action: analyse | resume | backlog | corriger | verdict}."""
        home, a = self.u.settings.home, body.get("action")
        t = self.u.store.require(Ticket, tid)
        s = atelier.subject(home, tid)
        if a in ("resume", "backlog") and s.get("analyse") == "demandee":
            raise ValueError("une analyse est en cours : on attend son verdict")
        if a in ("analyse", "corriger"):
            return atelier.ask(home, tid, a, t.title)
        if a == "verdict":  # written by the workshop
            return atelier.update(home, tid, analyse="verdict", verdict=str(body.get("text", ""))[:1500])
        if a == "accepter":  # the owner's own verdict: success with reserve (owner_acceptance.py)
            from . import owner_acceptance

            rec = owner_acceptance.accept(self.u.engine, self.u.artifacts, tid, by=str(body.get("by") or "the owner"), note=str(body.get("note") or ""))
            atelier.update(home, tid, backlog=None, correction=None, analyse=None, verdict=None)
            return {"accepted": True, "reserves": rec["reserves"], "files": rec["files"],
                    "note": f"Accept\u00e9 avec r\u00e9serve ({len(rec['files'])} fichier(s)) : le paquet est refait sur ces fichiers ; il compte comme r\u00e9ussi, avec ses r\u00e9serves."}
        if a == "backlog":
            return atelier.update(home, tid, backlog=True) | {
                "note": "Mis de c\u00f4t\u00e9 : il n'est plus dans les pannes mais il reste en \u00e9chec. Il ne repart que par \u00ab Reprendre maintenant \u00bb."}
        if a == "resume":
            reopened = int(self.u.store.meta_get(f"reopen.count.{tid}", 0) or 0)
            n = self._retry_subject(tid, "web")
            kind, note = "retried", "Demande relanc\u00e9e."
            if int(self.u.store.meta_get(f"reopen.count.{tid}", 0) or 0) > reopened:
                kind, note = "defects", ("Reprise depuis les d\u00e9fauts : nouvelle revue de tous les fichiers puis corrections "
                                         "(budget remis \u00e0 z\u00e9ro). Le r\u00e9sultat ne sera livr\u00e9 que s'il est accept\u00e9.")
            elif n and [v for v in followup.versions(self.u.store, tid) if v["ticket_id"] != tid]:
                kind, note = "new_attempt", ("Rien ne pouvait changer sur ce ticket (reprises d\u00e9j\u00e0 faites, fichiers identiques) : "
                                             "une nouvelle tentative de la m\u00eame demande a \u00e9t\u00e9 ouverte et li\u00e9e \u00e0 celui-ci.")
            return atelier.update(home, tid, backlog=None, correction=None, analyse=None, verdict=None) | {"reprise": kind, "note": note}
        raise ValueError(f"unknown action {a!r}")

    def modes(self) -> dict[str, str]:
        """GET /api/modes: « auto » or « manuel » for every project (and for the requests without project)."""
        keys = [p.id for p in self.u.settings.projects] + [atelier.NO_PROJECT]
        return {k: atelier.mode(self.u.settings.home, k) for k in keys}

    def set_mode(self, body: dict[str, Any]) -> dict[str, str]:
        atelier.set_mode(self.u.settings.home, body.get("project"), str(body.get("mode")))
        return self.modes()

    def auto_retry(self, version: str | None = None) -> list[str]:
        """At start: the factory's code changed, so what failed may pass now. One try each, projects in « auto » only."""
        home, done = self.u.settings.home, []
        version = atelier.code_version() if version is None else version
        # An abandoned version (a restart went on from another one) is history: retrying it would resurrect the old
        # branch next to the version that replaced it. Only an explicit human click may take it back.
        gone = self.u.store.meta_get(followup.ABANDONED, {}) or {}
        for t in self.u.store.find(Ticket, status=TicketStatus.FAILED, limit=50, order="id DESC"):
            if t.id in gone:
                continue
            if not t.parent_id and atelier.may_try(home, t.id, t.project_id, version) and self._retry_subject(t.id, "usine (auto)"):
                done.append(t.id)
        for c in overview_board.code_projects(home / "repos"):
            repo = home / "repos" / c["project"]
            for b in code_board.tickets(repo):
                if b.get("statut") != "bloque" or not atelier.may_try(home, f"{c['project']}:{b['id']}", c["project"], version):
                    continue
                try:
                    code_board.relaunch(repo, b["id"], by="usine (auto)")
                    done.append(b["id"])
                except ValueError as e:
                    log.info("auto relaunch of %s refused: %s", b["id"], e)
        if done:
            log.warning("new factory code: tried again %s", ", ".join(done))
        return done

    def auto_retry_forever(self, stop: threading.Event | None = None, every_s: float = 1800.0) -> None:
        """16/12 (the owner: « pourquoi ça ne se relance pas tout seul ? »): the new try was made once, at start. Now every half
        hour, and what is waiting is said on the subject."""
        wait = stop or threading.Event()
        while not wait.wait(every_s):
            try:
                self.auto_retry()
                self.say_failures()
            except Exception:
                log.exception("auto retry")

    def say_failures(self) -> None:
        """On each failed subject, the cause in a line and when the next automatic try comes (unless the workshop spoke)."""
        home = self.u.settings.home
        gone = self.u.store.meta_get(followup.ABANDONED, {}) or {}
        for t in self.u.store.find(Ticket, status=TicketStatus.FAILED, limit=50, order="id DESC"):
            if t.id in gone:
                continue  # an abandoned version is not a subject in trouble any more
            s = atelier.subject(home, t.id)
            if t.parent_id or s.get("backlog") or s.get("analyse") == "demandee" or (s.get("verdict") and not s.get("auto")):
                continue  # what the workshop or the repair wrote is kept; only our own line is renewed
            task = next((x for x in self.u.store.find(Task, ticket_id=t.id, status=TaskStatus.FAILED)), None)
            cause = (task.status_reason if task else "").replace("\n", " ")[:220]
            text = f"Cause : {cause}. " if cause else ""
            atelier.update(home, t.id, analyse="verdict", verdict=(text + atelier.why_waiting(home, t.id))[:900], auto=True)

    def self_repair_forever(self, stop: threading.Event | None = None, every_s: float = 60.0) -> None:
        """The factory's own crashes are repaired by itself (usine/selfheal.py), one at a time, beside the production."""
        version, wait = atelier.code_version(), stop or threading.Event()
        while not wait.wait(every_s):
            if drain.requested.is_set():
                continue
            try:
                selfheal.tick(self.u, lambda: self.factory_restart({"confirm": True}), version)
            except Exception:
                log.exception("self repair")

    def ticket_action(self, tid: str, body: dict[str, Any]) -> Any:
        e, a = self.u.engine, body.get("action")
        if a == "duplicate":
            # ART-005: new independent ticket with the same objective, no copied history or artifacts.
            original = e.store.require(Ticket, tid)
            original_request = e.store.get(Request, original.request_id) if original.request_id else None
            new_request = e.create_request(
                original.goal or original.spec or original.title,
                project_id=original.project_id, source="web", author="web (duplicate)",
                attachments=list(original_request.attachments or []) if original_request else None,
            )
            fields: dict[str, Any] = {
                "goal": original.goal, "spec": original.spec, "unknowns": list(original.unknowns or []),
                "acceptance": list(original.acceptance or []), "priority": original.priority,
                "flow": original.flow, "kind": original.kind, "epic_id": original.epic_id,
            }
            copy = e.create_ticket(original.title, request_id=new_request.id, project_id=original.project_id,
                                   **{k: v for k, v in fields.items() if v not in (None, "")})
            return _dump(copy)
        if a == "pause":
            ticket = e.pause(tid, by="web")
            hold = card_info()
            if hold and hold.get("ticket_id") == tid and not hold.get("stopping"):
                # Suspending a ticket must release its running generation too: otherwise it keeps the only
                # GPU card while marked paused, and every queued ticket waits behind it.
                stop_card("ticket suspendu depuis le tableau de bord")
            return _dump(ticket)
        if a == "resume":
            return _dump(e.resume(tid, by="web"))
        if a == "resume_now":
            from . import reliability

            reliability.force(e.store, tid)  # a person who asks for it now is not held back by the reliability rule
            return _dump(e.resume_now(tid, by="web"))
        if a == "force_pass":
            from . import reliability

            reliability.force(e.store, tid)
            return {"forced": tid}
        if a == "followup":
            return _dump(followup.start(e, self.u.artifacts, tid, str(body.get("text", "")), author=body.get("author") or "web"))
        if a == "attach":
            return attach.attach(e, self.u.artifacts, tid, str(body.get("kind", "controleur")), str(body.get("agent", "")), str(body.get("text", "")), body.get("task") or None, body.get("artifact") or None)
        if a == "restart":
            return _dump(followup.start(e, self.u.artifacts, tid, str(body.get("text", "")), author=body.get("author") or "web", restart=True))
        if a == "comment":
            # a remark on a step or on a produced file: kept with it AND given to the factory as an instruction
            text = str(body.get("text", "")).strip()
            if not text:
                raise ValueError("write something")
            tgt = self.u.store.require(Artifact, body["artifact"]) if body.get("artifact") else self.u.store.require(Task, body["task"])
            label = tgt.name if isinstance(tgt, Artifact) else tgt.title
            followup.note(self.u.store, tgt.id, text)
            sent = self.post_message({"text": f"Remarque sur « {label} » : {text}", "ticket_id": tid, "author": body.get("author") or "the owner"})
            return sent
        if a == "note":
            if not str(body.get("text", "")).strip():
                raise ValueError("write something")
            followup.note(self.u.store, tid, str(body["text"]))
            return {"ok": True}
        if a == "review":
            what, task = body.get("what"), str(body.get("task", ""))
            if what == "start":
                return _dump(review.start(e, self.u.artifacts, tid))
            if what == "contest":
                return _dump(review.contest(e, self.u.artifacts, tid, task, str(body.get("text", ""))))
            if what == "redo":
                return _dump(review.redo(e, self.u.artifacts, tid, str(body.get("text", ""))))
            if what == "judge":
                return _dump(review.judge_comment(e, self.u.artifacts, tid, str(body.get("text", ""))))
            if what in ("ignore", "heed"):
                review.ignore(e, tid, task, ignored=what == "ignore")
                return {"ok": True}
            raise ValueError(f"unknown review action {what!r}")
        if a == "set_project":
            return _dump(self._set_project(tid, body.get("project_id") or None))
        if a == "redo_shot":
            return self._redo_shot(tid, body.get("shot"))
        if a == "start_over":
            return self._start_over(tid, str(body.get("text", "")))
        if a == "delete":
            return {"deleted": e.delete_ticket(tid, by="web")}
        if a == "cancel":
            return _dump(e.cancel_ticket(tid, reason=body.get("reason", ""), by="web"))
        if a == "priority":
            return _dump(e.set_priority(tid, int(body["value"]), by="web"))
        raise ValueError(f"unknown action {a!r}")

    def _start_over(self, tid: str, prompt: str) -> Any:
        """« Annuler tout et recommencer » (18/12): what the old request was doing is stopped (its step on the card, its calculations
        in ComfyUI, its open questions), then a new ticket takes the prompt again from zero by the normal circuit."""
        s, e = self.u.store, self.u.engine
        old = s.require(Ticket, tid)
        if not prompt.strip():
            raise ValueError("le prompt est vide")
        if old.status not in (TicketStatus.DONE, TicketStatus.CANCELLED):
            try:
                e.pause(tid, by="recommencer")
            except GraphError:
                pass
        for d in s.find(Decision, ticket_id=tid, status=DecisionStatus.OPEN):
            d.status = DecisionStatus.WITHDRAWN
            s.put(d)
        running = s.find(Task, ticket_id=tid, status=TaskStatus.RUNNING)
        if any(t.capability.startswith(("media.", "content.video")) for t in running):
            try:
                from .builtins import comfy

                comfy.Comfy().drop_orphans()  # only the prompts the factory itself sent
            except Exception:
                log.warning("start_over: ComfyUI not cleared", exc_info=True)
        info = card_info()
        if running and info and info.get("owner") != "code" and info.get("ticket_id") == tid:
            stop_card("annulé pour recommencer")
        return _dump(followup.start_over(e, tid, prompt, author="web"))

    def _media_busy(self) -> list[str]:
        """The requests whose image / video / 3D step is running in ComfyUI now."""
        out = []
        for t in self.u.store.find(Task, status=TaskStatus.RUNNING):
            if t.capability.startswith(("media.", "content.video")) and (tk := self.u.store.get(Ticket, t.ticket_id)):
                out.append(tk.title[:60])
        return list(dict.fromkeys(out))

    def comfyui_clear(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/comfyui/clear {confirm}: « Vider ComfyUI » (18/12): every calculation running or waiting in ComfyUI is cancelled and its
        models leave the card. The requests whose step was running are put on hold (« Reprendre maintenant » on their page), so the
        factory does not send the same calculation again at once. Without confirm, only says what would be cut."""
        from .builtins import comfy

        cf = comfy.Comfy()
        if not cf.alive():
            raise ValueError("ComfyUI est arrêté : rien à vider")
        q = cf._get("/queue", timeout=10) or {}
        n = {"running": len(q.get("queue_running") or []), "waiting": len(q.get("queue_pending") or [])}
        busy = self._media_busy()
        if body.get("confirm") is not True:
            return {"needs_confirmation": bool(n["running"] or n["waiting"] or busy), "queue": n, "busy": busy}
        for t in self.u.store.find(Task, status=TaskStatus.RUNNING):
            if t.capability.startswith(("media.", "content.video")):
                self.u.engine.pause(t.ticket_id, by="vider ComfyUI")
        return {"cleared": cf.clear_all(), "paused": busy}

    def comfyui_restart(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/comfyui/restart {confirm}: « Redémarrer ComfyUI » (25/12, the owner): the server is stopped and started again. What it is
        computing or has waiting is lost, so without confirm nothing changes: the answer says what would be cut. With confirm, the requests
        whose image / video / 3D step is running are put on hold (as « Vider ComfyUI » does) so the factory does not send them into a
        server that is going down."""
        from .builtins import comfy

        cf = comfy.Comfy()
        alive = cf.alive()
        q = self._comfy_queue() if alive else None
        busy = self._media_busy() if alive else []
        card = _media_busy() if alive else None
        n = q or {"running": 0, "waiting": 0}
        needs = bool(n["running"] or n["waiting"] or busy or card)
        if body.get("confirm") is not True:
            return {"alive": alive, "needs_confirmation": needs, "queue": n, "busy": busy, "media": card}
        for t in self.u.store.find(Task, status=TaskStatus.RUNNING):
            if t.capability.startswith(("media.", "content.video")):
                self.u.engine.pause(t.ticket_id, by="redémarrer ComfyUI")
        gate = getattr(self.u, "gate", None)
        r = cf.restart(gate=gate)
        return {**r, "cut": n, "paused": busy}

    def gpu_clear(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/gpu/clear {confirm}: « Vider CG » (18/12): the models Ollama and ComfyUI hold leave the graphics card. Only
        API calls: no program is killed. A request or a code ticket using a model now reloads it by itself, so a confirmation is
        asked when something is running. Without confirm, only says what is running."""
        from .builtins import comfy
        from .host import GpuGate

        busy = self._media_busy()
        info = card_info()
        if info:
            busy = list(dict.fromkeys([*busy, str(info.get("title") or info.get("ticket") or "le travail sur la carte")[:60]]))
        if body.get("confirm") is not True:
            return {"needs_confirmation": bool(busy), "busy": busy}
        gate = getattr(self.u, "gate", None) or GpuGate(self.u.settings.ollama.url, self.u.settings.host.comfy_url, None)
        unloaded = gate.unload_ollama()
        cf = comfy.Comfy()
        comfy_freed = False
        if cf.alive():
            cf.free()
            comfy_freed = True
        return {"ollama": unloaded, "comfyui": comfy_freed}

    def purge(self, body: dict[str, Any]) -> Any:
        return self.u.engine.purge_cancelled(by="web")

    def task_action(self, task_id: str, body: dict[str, Any]) -> Any:
        a = body.get("action")
        if a == "retry":
            try:
                return _dump(
                    self.u.engine.retry_task(
                        task_id, component_hint=body.get("component") or None, reset_exclusions=bool(body.get("reset")),
                        by="web", params=body.get("params") if isinstance(body.get("params"), dict) else None,
                    )
                )
            except RetryUseless:
                task = self.u.store.require(Task, task_id)
                return {"new_attempt": _dump(self._new_attempt(task.ticket_id)), "of": task.ticket_id}
        if a == "cancel":
            return _dump(self.u.engine.cancel_task(task_id, by="web"))
        if a == "skip":
            return _dump(step_detail.skip(self.u.engine, task_id, by="web"))
        raise ValueError(f"unknown action {a!r}")

    def task_detail(self, task_id: str) -> dict[str, Any]:
        """GET /api/tasks/<id>/detail (22/12): what a step does now, what it did, and what can be done about it."""
        return step_detail.build(self.u.store, self.u.registry, self.u.settings.home, task_id)

    def decide(self, did: str, body: dict[str, Any]) -> Any:
        choice = body.get("choice")
        return _dump(
            self.u.engine.answer_decision(
                did, None if choice is None else int(choice), text=body.get("text", ""), by=body.get("by") or "web", source="web"
            )
        )

    def post_message(self, body: dict[str, Any]) -> dict[str, Any]:
        author, tid = body.get("author") or "web", body.get("ticket_id") or None
        self.u.engine.post_message(body["text"], author=author, source="web", ticket_id=tid)
        t = self.u.store.get(Ticket, tid) if tid else None
        if t is not None and t.status == TicketStatus.DONE:
            # 16/12: what is written on a delivered request is its next version, never a note nobody reads
            return {"ok": True, "followup": _dump(followup.start(self.u.engine, self.u.artifacts, t.id, body["text"], author=author))}
        return {"ok": True}

    # ------------------------------------------------------------------ projects grouping requests (16/12)

    def _create_project_record(self, body: dict[str, Any]) -> Project:
        """Create the lightweight grouping project used by the dashboard; caller decides when to persist the request."""
        name = (body.get("name") or "").strip()[:80]
        if not name:
            raise ValueError("a project needs a name")
        plain = unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode()
        base = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:40] or "project"
        pid, n = base, 1
        while self.u.store.get(Project, pid) is not None:
            n += 1
            pid = f"{base}-{n}"
        project = Project(id=pid, name=name, description=(body.get("description") or "").strip()[:400])
        self.u.store.put(project)
        return project

    def create_project(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/projects {name, description}: a project that only groups requests (no folder, no configuration)."""
        project = self._create_project_record(body)
        return _dump(project)

    def update_project(self, pid: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/projects/<id> {name?, description?}: rename / describe an existing project without changing its id."""
        project = self.u.store.get(Project, pid)
        if project is None:
            raise KeyError(pid)
        if "name" in body:
            name = str(body.get("name") or "").strip()[:80]
            if not name:
                raise ValueError("a project needs a name")
            project.name = name
        if "description" in body:
            project.description = str(body.get("description") or "").strip()[:400]
        self.u.store.put(project)
        return _dump(project)

    def delete_project(self, pid: str, body: dict[str, Any]) -> dict[str, Any]:
        """Explicit destructive project deletion; confirmation must equal the project id."""
        return self.u.engine.delete_project(pid, confirm=str(body.get("confirm") or ""), by=body.get("by") or "web")

    def _set_project(self, tid: str, project_id: str | None) -> Ticket:
        """A request joins a project (or leaves it), with its sub-requests and its other versions."""
        s = self.u.store
        ticket = s.require(Ticket, tid)
        if project_id:
            s.require(Project, project_id)
        family = {tid} | {v["ticket_id"] for v in followup.versions(s, tid)}
        for child in s.find(Ticket, limit=500, order="id DESC"):
            if child.parent_id in family:
                family.add(child.id)
        for one in family:
            t = s.require(Ticket, one)
            t.project_id = project_id
            s.put(t)
            if t.request_id and (req := s.get(Request, t.request_id)) is not None:
                req.project_id = project_id
                s.put(req)
        return s.require(Ticket, ticket.id)

    def component_action(self, cid: str, body: dict[str, Any]) -> Any:
        if "enabled" in body:
            self.u.registry.set_enabled(cid, bool(body["enabled"]))
        if body.get("check"):
            self.u.registry.availability(cid, force=True)
        return next(c for c in self.u.registry.describe() if c["id"] == cid)


ROUTES: list[tuple[str, re.Pattern[str], str]] = [
    ("GET", re.compile(r"^/api/overview$"), "overview"),
    ("GET", re.compile(r"^/api/parcours$"), "parcours_state"),
    ("POST", re.compile(r"^/api/parcours/analyser$"), "parcours_scan"),
    ("POST", re.compile(r"^/api/parcours/choisir$"), "parcours_choose"),
    ("POST", re.compile(r"^/api/parcours/competences/rechercher$"), "parcours_skills_search"),
    ("POST", re.compile(r"^/api/parcours/competences/ajouter$"), "parcours_skills_add"),
    ("GET", re.compile(r"^/api/parcours/competences/etat$"), "parcours_skills_status"),
    ("POST", re.compile(r"^/api/parcours/quetes$"), "parcours_quest_create"),
    ("POST", re.compile(r"^/api/parcours/quetes/(?P<quest_id>qst_[a-f0-9]+)$"), "parcours_quest_action"),
    ("POST", re.compile(r"^/api/parcours/suggestions/(?P<suggestion_id>sug_[a-z0-9_]+)$"), "parcours_quest_suggestion"),
    ("GET", re.compile(r"^/api/requests$"), "requests"),
    ("POST", re.compile(r"^/api/requests$"), "create_request"),
    ("GET", re.compile(r"^/api/tickets$"), "tickets"),
    ("GET", re.compile(r"^/api/tickets/tree$"), "tickets_tree"),
    ("POST", re.compile(r"^/api/purge$"), "purge"),
    ("GET", re.compile(r"^/api/subjects$"), "subjects"),
    ("POST", re.compile(r"^/api/subjects/(?P<tid>[\w-]+)$"), "subject_action"),
    ("GET", re.compile(r"^/api/modes$"), "modes"),
    ("POST", re.compile(r"^/api/modes$"), "set_mode"),
    ("GET", re.compile(r"^/api/tickets/(?P<tid>[\w-]+)$"), "ticket"),
    ("GET", re.compile(r"^/api/tickets/(?P<tid>[\w-]+)/goals$"), "goals"),
    ("GET", re.compile(r"^/api/tickets/(?P<tid>[\w-]+)/lineage$"), "lineage"),
    ("GET", re.compile(r"^/api/tickets/(?P<tid>[\w-]+)/why$"), "ticket_why"),
    ("GET", re.compile(r"^/api/tickets/(?P<tid>[\w-]+)/proof$"), "ticket_proof"),
    ("GET", re.compile(r"^/api/tickets/(?P<tid>[\w-]+)/attempts$"), "ticket_attempts"),
    ("GET", re.compile(r"^/api/patterns$"), "patterns_catalogue"),
    ("GET", re.compile(r"^/api/capability-audit$"), "capability_metadata_audit"),
    ("GET", re.compile(r"^/api/tickets/(?P<tid>[\w-]+)/project$"), "project_view"),
    ("POST", re.compile(r"^/api/tickets/(?P<tid>[\w-]+)$"), "ticket_action"),
    ("GET", re.compile(r"^/api/tasks/(?P<task_id>[\w-]+)/detail$"), "task_detail"),
    ("POST", re.compile(r"^/api/tasks/(?P<task_id>[\w-]+)$"), "task_action"),
    ("POST", re.compile(r"^/api/decisions/(?P<did>[\w-]+)$"), "decide"),
    ("GET", re.compile(r"^/api/components$"), "components"),
    ("GET", re.compile(r"^/api/skills$"), "skill_catalogue"),
    ("GET", re.compile(r"^/api/capability-notices$"), "capability_notices_list"),
    ("POST", re.compile(r"^/api/capability-notices/(?P<nid>n\d+)/ack$"), "capability_notice_ack"),
    ("POST", re.compile(r"^/api/capability-notices/(?P<nid>n\d+)/undo$"), "capability_notice_undo"),
    ("GET", re.compile(r"^/api/skill-proposals$"), "skill_proposals"),
    ("GET", re.compile(r"^/api/skill-docs$"), "skill_docs_list"),
    ("POST", re.compile(r"^/api/skill-proposals/(?P<name>[a-z0-9-]+)/approve$"), "skill_proposal_approve"),
    ("POST", re.compile(r"^/api/skill-proposals/(?P<name>[a-z0-9-]+)/reject$"), "skill_proposal_reject"),
    ("GET", re.compile(r"^/api/skills/(?P<name>[a-z0-9-]+)/versions$"), "skill_versions"),
    ("POST", re.compile(r"^/api/skills/(?P<name>[a-z0-9-]+)/rollback$"), "skill_rollback"),
    ("POST", re.compile(r"^/api/skills/(?P<name>[a-z0-9-]+)/compare$"), "skill_compare"),
    ("GET", re.compile(r"^/api/agent-profiles$"), "agent_profiles"),
    ("POST", re.compile(r"^/api/agent-profiles$"), "agent_profile_create"),
    ("GET", re.compile(r"^/api/agent-profiles/(?P<agent_id>[a-z0-9_-]+)$"), "agent_profile"),
    ("POST", re.compile(r"^/api/agent-profiles/(?P<agent_id>[a-z0-9_-]+)/specialize$"), "agent_profile_specialize"),
    ("POST", re.compile(r"^/api/agent-profiles/(?P<agent_id>[a-z0-9_-]+)/methods/(?P<method_id>[a-z0-9_-]+)/withdraw$"), "agent_profile_method_withdraw"),
    ("GET", re.compile(r"^/api/equipe$"), "equipe_overview"),
    ("GET", re.compile(r"^/api/equipe/agents/(?P<agent_id>[a-z0-9_-]+)$"), "equipe_agent"),
    ("GET", re.compile(r"^/api/equipe/relations/(?P<a>[a-z0-9_-]+)/(?P<b>[a-z0-9_-]+)$"), "equipe_relation"),
    ("GET", re.compile(r"^/api/equipe/export/(?P<agent_id>[a-z0-9_-]+)$"), "equipe_export"),
    ("POST", re.compile(r"^/api/equipe/quetes$"), "equipe_quest_create"),
    ("POST", re.compile(r"^/api/equipe/quetes/import$"), "equipe_quest_import"),
    ("POST", re.compile(r"^/api/equipe/quetes/(?P<quest_id>qte_[a-f0-9]+)$"), "equipe_quest_action"),
    ("GET", re.compile(r"^/api/galaxy$"), "galaxy"),
    ("POST", re.compile(r"^/api/galaxy/refresh$"), "galaxy_refresh"),
    ("GET", re.compile(r"^/api/tickets/(?P<tid>tkt_\w+)/state$"), "ticket_state"),
    ("GET", re.compile(r"^/api/engines$"), "engines"),
    ("POST", re.compile(r"^/api/engines/release$"), "engine_release"),
    ("GET", re.compile(r"^/api/missions$"), "missions_list"),
    ("POST", re.compile(r"^/api/missions$"), "missions_add"),
    ("POST", re.compile(r"^/api/missions/(?P<mid>msn_\w+)$"), "mission_action"),
    ("GET", re.compile(r"^/api/capabilities/search$"), "capability_search"),
    ("GET", re.compile(r"^/api/capabilities/contract$"), "capability_contract"),
    ("POST", re.compile(r"^/api/mcp/servers$"), "mcp_add_server"),
    ("POST", re.compile(r"^/api/mcp/servers/(?P<sid>[\w.:/-]+)/remove$"), "mcp_remove_server"),
    ("POST", re.compile(r"^/api/skills/(?P<sid>[\w.:/-]+)/test$"), "skill_test"),
    ("GET", re.compile(r"^/api/comfyui$"), "comfyui"),
    ("GET", re.compile(r"^/api/comfyui/resources$"), "comfyui_resources"),
    ("POST", re.compile(r"^/api/comfyui/resources/exclude$"), "comfyui_resource_exclude"),
    ("POST", re.compile(r"^/api/comfyui/compose$"), "comfyui_compose"),
    ("POST", re.compile(r"^/api/comfyui/start$"), "comfyui_start"),
    ("POST", re.compile(r"^/api/comfyui/clear$"), "comfyui_clear"),
    ("POST", re.compile(r"^/api/comfyui/restart$"), "comfyui_restart"),
    ("POST", re.compile(r"^/api/gpu/clear$"), "gpu_clear"),
    ("POST", re.compile(r"^/api/comfyui/exploration$"), "comfyui_exploration"),
    ("POST", re.compile(r"^/api/components/(?P<cid>[\w.:/-]+)$"), "component_action"),
    ("GET", re.compile(r"^/api/models$"), "models"),
    ("GET", re.compile(r"^/api/journal$"), "journal"),
    ("GET", re.compile(r"^/api/models/available$"), "models_available"),
    ("GET", re.compile(r"^/api/models/effective$"), "models_effective"),
    ("POST", re.compile(r"^/api/models/switch$"), "model_switch"),
    ("GET", re.compile(r"^/api/models/bench$"), "bench_jobs"),
    ("POST", re.compile(r"^/api/models/bench$"), "bench_start"),
    ("POST", re.compile(r"^/api/factory/restart$"), "factory_restart"),
    ("GET", re.compile(r"^/api/factory/restart$"), "factory_restart_state"),
    ("GET", re.compile(r"^/api/viewers$"), "viewers"),
    ("GET", re.compile(r"^/api/models/bench/(?P<jid>[\w.-]+)$"), "bench_detail"),
    ("POST", re.compile(r"^/api/models/bench/(?P<jid>[\w.-]+)/stop$"), "bench_stop"),
    ("POST", re.compile(r"^/api/card/stop$"), "card_stop"),
    ("POST", re.compile(r"^/api/card/resume$"), "card_resume"),
    ("GET", re.compile(r"^/api/projects$"), "projects"),
    ("GET", re.compile(r"^/api/projects/(?P<pid>[\w-]+)/recap$"), "project_recap"),
    ("POST", re.compile(r"^/api/projects/(?P<pid>[\w-]+)$"), "update_project"),
    ("GET", re.compile(r"^/api/projects/(?P<pid>[\w-]+)/structure$"), "project_structure"),
    ("POST", re.compile(r"^/api/projects/(?P<pid>[\w-]+)/delete$"), "delete_project"),
    ("POST", re.compile(r"^/api/projects/(?P<pid>[\w-]+)/structure$"), "project_structure_edit"),
    ("GET", re.compile(r"^/api/messages$"), "messages"),
    ("GET", re.compile(r"^/api/decisions$"), "decisions"),
    ("GET", re.compile(r"^/api/chrome$"), "chrome"),
    ("GET", re.compile(r"^/api/hot$"), "hot_status"),
    ("POST", re.compile(r"^/api/hot/rollback$"), "hot_rollback"),
    ("GET", re.compile(r"^/api/recent-products$"), "recent_products"),
    ("GET", re.compile(r"^/api/timing$"), "timing"),
    ("GET", re.compile(r"^/api/apps/status$"), "app_status"),
    ("POST", re.compile(r"^/api/apps/(?P<project>[\w.-]+)/requests$"), "app_request"),
    ("GET", re.compile(r"^/api/apps/(?P<project>[\w.-]+)/requests/(?P<tid>[\w-]+)$"), "app_request_state"),
    ("GET", re.compile(r"^/api/apps/(?P<project>[\w.-]+)/backlog$"), "app_backlog"),
    ("POST", re.compile(r"^/api/apps/(?P<project>[\w.-]+)/backlog$"), "app_backlog_add"),
    ("GET", re.compile(r"^/api/code$"), "code_factories"),
    ("GET", re.compile(r"^/api/git$"), "git_projects"),
    ("GET", re.compile(r"^/api/git/(?P<project>[\w.-]+)$"), "git_overview"),
    ("POST", re.compile(r"^/api/git/(?P<project>[\w.-]+)$"), "git_action"),
    ("GET", re.compile(r"^/api/code/(?P<project>[\w.-]+)/tickets$"), "code_tickets"),
    ("GET", re.compile(r"^/api/code/(?P<project>[\w.-]+)/tickets/(?P<tid>[\w.-]+)$"), "code_ticket"),
    ("POST", re.compile(r"^/api/code/(?P<project>[\w.-]+)/tickets/(?P<tid>[\w.-]+)$"), "code_ticket_action"),
    ("POST", re.compile(r"^/api/code/(?P<project>[\w.-]+)/ordre$"), "code_order"),
    ("POST", re.compile(r"^/api/code/(?P<project>[\w.-]+)/pause$"), "code_pause"),
    ("POST", re.compile(r"^/api/code/(?P<project>[\w.-]+)/reprise$"), "code_resume"),
    ("GET", re.compile(r"^/api/masquees$"), "hidden_view"),
    ("POST", re.compile(r"^/api/masquees$"), "hidden_set"),
    ("GET", re.compile(r"^/api/ordre$"), "order_view"),
    ("POST", re.compile(r"^/api/ordre$"), "order_set"),
    ("GET", re.compile(r"^/api/pause-globale$"), "pause_global_state"),
    ("POST", re.compile(r"^/api/pause-globale$"), "pause_global"),
    ("POST", re.compile(r"^/api/reprise-globale$"), "resume_global"),
    ("POST", re.compile(r"^/api/pause$"), "pause_all"),
    ("POST", re.compile(r"^/api/reprise$"), "resume_all"),
    ("POST", re.compile(r"^/api/messages$"), "post_message"),
    ("POST", re.compile(r"^/api/projects$"), "create_project"),
]


def make_handler(api: Api):
    class Handler(BaseHTTPRequestHandler):
        server_version = "usine"

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug(fmt, *args)

        def _json(self, obj: Any, status: int = 200) -> None:
            data = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _route(self, method: str) -> None:
            url = urlparse(self.path)
            if method == "GET" and url.path in ("/", "/index.html"):
                return self._static("index.html")
            if method == "GET" and url.path.startswith("/static/"):
                # Une URL porteuse de ?v=<version> peut être mise en cache un an : changer le
                # contenu impose de changer la version dans index.html. Sans version, no-cache.
                return self._static(url.path[len("/static/") :], immutable=bool(parse_qs(url.query).get("v")))
            if method == "GET" and url.path == "/api/stream":
                return self._stream(parse_qs(url.query))
            if method == "GET" and url.path.startswith("/workspace/"):
                rest = unquote(url.path[len("/workspace/") :])
                tid, sep, relative = rest.partition("/")
                if sep and tid and relative:
                    return self._workspace(tid, relative)
                return self._json({"error": "not found"}, 404)
            if method == "GET" and url.path.startswith("/artifacts/"):
                return self._artifact(url.path[len("/artifacts/") :])
            m_cap = re.match(r"^/code-captures/([\w.-]+)/([\w.-]+)/([\w.-]+\.png)$", url.path)
            if method == "GET" and m_cap:
                return self._code_capture(*m_cap.groups())
            for m, rx, name in ROUTES:
                match = rx.match(url.path)
                if m == method and match:
                    try:
                        kw = match.groupdict()
                        if method == "POST":
                            n = int(self.headers.get("Content-Length") or 0)
                            body = json.loads(self.rfile.read(n) or b"{}")
                            return self._json(getattr(api, name)(*kw.values(), body))
                        if name == "messages":
                            return self._json(api.messages(int(parse_qs(url.query).get("after", ["0"])[0])))
                        if name == "journal":
                            q = {k: v[0] for k, v in parse_qs(url.query).items()}
                            return self._json(api.journal(q.get("category", ""), q.get("actor", ""), int(q.get("limit") or 0)))
                        if name == "timing":
                            q = parse_qs(url.query)
                            return self._json(api.timing(q.get("since", [""])[0], q.get("ticket", [""])[0]))
                        if name == "recent_products":
                            q = parse_qs(url.query)
                            return self._json(api.recent_products(int(q.get("limit", ["48"])[0] or 48), q.get("project", [""])[0]))
                        if name in ("overview", "requests", "tickets", "tickets_tree", "projects"):
                            # Projections légères pour les onglets actifs : `?vue=` sur la vue
                            # d'ensemble, `?resume=1` sur les listes (sans les gros champs des tickets).
                            q = parse_qs(url.query)
                            if name == "overview":
                                return self._json(api.overview(vue=q.get("vue", [""])[0]))
                            return self._json(getattr(api, name)(resume=q.get("resume", [""])[0] in ("1", "true", "yes", "on")))
                        if name in ("capability_search", "capability_contract"):
                            q = {k: v[0] for k, v in parse_qs(url.query).items()}
                            return self._json(getattr(api, name)(**{k: q[k] for k in ("q", "ticket", "limit", "all", "name") if k in q and k in getattr(api, name).__code__.co_varnames}))
                        return self._json(getattr(api, name)(*kw.values()))
                    except KeyError as e:
                        return self._json({"error": f"not found: {e}"}, 404)
                    except (ValueError, GraphError) as e:
                        return self._json({"error": str(e)}, 400)
                    except Exception as e:
                        log.exception("api error")
                        return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            self._json({"error": "no such route"}, 404)

        def do_GET(self) -> None:
            self._route("GET")

        def do_POST(self) -> None:
            if self.headers.get("Origin") and urlparse(self.headers["Origin"]).netloc != self.headers.get("Host"):
                return self._json({"error": "cross-origin request refused"}, 403)
            self._route("POST")

        def _static(self, name: str, immutable: bool = False) -> None:
            if ".." in name or name.startswith("/"):
                return self._json({"error": "bad path"}, 400)
            try:
                data = (pkg_resources.files("usine") / "static" / name).read_bytes()
            except (FileNotFoundError, IsADirectoryError):
                return self._json({"error": "not found"}, 404)
            if name == "index.html":
                data = _stamp_assets(data)
            self.send_response(200)
            self.send_header("Content-Type", (mimetypes.guess_type(name)[0] or "text/plain") + "; charset=utf-8")
            self.send_header("Cache-Control", "public, max-age=31536000, immutable" if immutable else "no-cache")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _artifact(self, aid: str) -> None:
            art = api.u.store.get(Artifact, aid)
            if not art:
                return self._json({"error": "not found"}, 404)
            p = api.u.artifacts.path(art)
            if not p.exists():
                return self._json({"error": "file missing"}, 404)
            data = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", art.mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f'inline; filename="{p.name}"')
            self.end_headers()
            self.wfile.write(data)

        def _workspace(self, tid: str, relative: str) -> None:
            try:
                p = api.workspace_file(tid, relative)
            except (KeyError, ValueError):
                return self._json({"error": "not found"}, 404)
            data = p.read_bytes()
            mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            if mime.startswith("text/") or mime in ("application/javascript", "application/json"):
                mime += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _code_capture(self, project: str, tid: str, name: str) -> None:
            try:
                home, _, _ = api._code_project(project)
                data = code_board.capture(home, tid, name).read_bytes()
            except (KeyError, ValueError, OSError):
                return self._json({"error": "not found"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _stream(self, q: dict[str, list[str]]) -> None:
            _viewer_seen()
            after = int(q.get("after", [str(api.u.store.last_event_id())])[0])
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while True:
                    _viewer_seen()
                    evs = api.u.bus.wait(after, timeout=15)
                    if not evs:
                        self.wfile.write(b": keep-alive\n\n")
                    for e in evs:
                        after = e.id or after
                        self.wfile.write(f"id: {e.id}\ndata: {e.model_dump_json()}\n\n".encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

    return Handler


def serve(settings: Settings, host: str | None = None, port: int | None = None, orchestrate: bool = True, demo: bool = False, stop: threading.Event | None = None, restart: Any = None) -> None:
    u = build(settings)
    VIEWERS["file"] = Path(settings.home) / "viewer.txt"
    if demo:
        from .demo import install

        install(u)
    if settings.connection.check_at_startup:
        try:
            from .connection import check_managed_projects

            check_managed_projects(u)
        except Exception as e:  # never prevent the dashboard from starting
            log.error("project connection check failed: %s", e)
    host = host or settings.web.host
    port = port or settings.web.port
    if orchestrate:
        threading.Thread(target=u.orchestrator.run_forever, args=(settings.poll_interval_s,), daemon=True, name="orchestrator").start()
    if settings.discord.enabled:
        try:
            from .discord_bridge import start_in_thread

            start_in_thread(u)
        except Exception as e:
            log.error("Discord bridge not started: %s", e)
    if orchestrate and restart is not None:  # the real factory only (not the tests): one Discord message per delivery
        try:
            from . import discord_notify

            discord_notify.subscribe(u, f"http://127.0.0.1:{port}")
        except Exception as e:
            log.error("Discord delivery messages not started: %s", e)
    api = Api(u)
    api.restart = restart  # None when the dashboard runs alone (no launcher to start it again)
    if orchestrate and restart is not None:  # the real factory: a new code version gives the failures of « auto » projects a new try
        timer = threading.Timer(45, api.auto_retry)
        timer.daemon = True
        timer.start()
        threading.Thread(target=api.self_repair_forever, args=(stop,), daemon=True, name="self-repair").start()
        threading.Thread(target=api.auto_retry_forever, args=(stop,), daemon=True, name="auto-retry").start()
        # 18/12: at night, when nothing else works, the 3D workflows that lack verdicts are compared on a real past request
        from . import exploration3d

        threading.Thread(target=exploration3d.forever, args=(u, stop), daemon=True, name="exploration-3d").start()
    equipe.HTTP_CACHE_SECONDS = 20.0  # équipe : valeur récente servie tout de suite, recalcul en arrière-plan
    httpd = ThreadingHTTPServer((host, port), make_handler(api))
    httpd.daemon_threads = True
    print(f"Usine dashboard: http://{host}:{port}")
    if stop is not None:  # the factory's single stop signal (icon > Quit) also stops the web server
        def _watch_stop() -> None:
            stop.wait()
            httpd.shutdown()

        threading.Thread(target=_watch_stop, daemon=True, name="stop-watcher").start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        u.close()
