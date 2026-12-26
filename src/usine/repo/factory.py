"""Shared state of the repository factory: settings, journal, phases, notifications, shell, tickets on disk,
per-ticket memory and model calls. Port of the top of the old usine.py (j, phase, discord, sh, noter_ia, ollama,
liberer_gpu, assurer_comfy, liberer_comfy, studio_occupe, attendre_studio, tickets, contrat_ok, num_max, sauver,
pret, memoire, tentatives, noter_tentative, consigne, lire_pieges, ajouter_piege).

Ticket files keep the old French schema (id, titre, statut, spec, fichiers, controles, essais, apres, priorite...)
so the old agents/usine/tickets/*.json are read unchanged.
"""

from __future__ import annotations

import ast
import glob
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import models
from ..host import job as card_job
from ..host import ollama_actif, run_command
from ..quality import checks as FB
from ..quality import contract as CT
from ..quality import permissions as PE
from . import states as ET

DEFAULTS_DIR = Path(__file__).parent / "defaults"

# Values of the old conf.json (12/12) and of every CONF.get(key, default) of usine.py.
DEFAULT_CONF: dict[str, Any] = {
    "dev_modeles": ["gpt-oss:20b", "qwen3-coder:30b"],
    "relecteur_modele": "qwen2.5-coder:14b",
    "designer_modele": "qwen3-vl:8b-instruct",
    "architecte_modele": "qwen3-coder:30b",
    "redacteur_modele": "qwen3-coder:30b",
    "juge_test_modele": "qwen3-coder:30b",
    "max_essais": 6,
    "budget_min": 45,
    "prolongation_max_essais": 4,
    "prolongation_max_min": 45,
    "prolongation_max_jetons": 1_200_000,
    "delai_dev_s": 1200,
    "rapport_min": 15,
    "veille_min": 25,
    "harnais": "aider",
    "aider": r"<WORKDIR>\aider-venv\Scripts\aider.exe",
    "edit_format": "diff",
    "whole_max_lignes": 300,
    "relances_mecaniques": 2,
    "sequence_dev": [["gpt-oss:20b", 4], ["qwen3-coder:30b", 2]],
    "routage": True,
    "architecte": True,
    "pieges": True,
    "pieges_max": 25,
    "pieges_garder": 60,
    "quarantaine_pieges": True,
    "verrou_perimetre": True,
    "lint": True,
    "verificateur": True,
    "simplifier": True,
    "redecouper": True,
    "suppression_max": 40,
    "json_schema": True,
    "permissions_orange": [],
    "menage": True,
    "archives_jours": 15,
    "archives": "",  # archive folder purged after archives_jours days (Studio: agents/_archives/usine)
    "menage_audio": "",  # daily cleaning script (Studio: <WORKDIR>\\menage_taches.py)
    "resume_heure": "08:00",
    "comfy_python": r"<COMFYUI_DIR>\venv\Scripts\python.exe",
    "python": "",  # interpreter for Python tests of the project (old PY = the ComfyUI venv)
    "branche_prefixe": "usine/",  # old branch names: usine/<id>, usine/integration, usine/dernier-vert
    "branche_principale": "main",
    "regles_communes": "agents/REGLES-COMMUNES.md",
    "exemples": {},  # {"src/espaces/": "path/of/an/accepted/file.jsx"} (old EXEMPLES)
    "lier_node_modules": True,
    "navigateurs": r"<WORKDIR>\_navigateurs",  # PLAYWRIGHT_BROWSERS_PATH when the folder exists
    "discord_webhook": "data/discord_webhook.txt",  # file (in the repository) holding the webhook URL of the old factory's channel
    # 12/12 (Règnes, second project): what was written for the Studio only became settings, Studio values by default
    "prefixe_ticket": "U",  # ticket ids <prefix><n>: U12 for the Studio, R3 for Règnes (two projects, never the same id)
    "test_exemple": "tests/<nom>.mjs ou projets/<dossier>/test_<nom>.py",  # the same, as told to the models
    "test_motif": r"tests/[\w-]+\.mjs|projets/[\w/-]+/test_\w+\.py",  # where an acceptance test may live (no anchors)
    "fichiers_interdits": r"^(agents/|data/|\.git)|package(-lock)?\.json$",  # never in a ticket's files
    "controle_build": "npx vite build --outDir {tmp}{sep}usine-build-{id} --emptyOutDir",  # added when a file under build_si changes
    "build_si": "src/",  # "" or controle_build "" = no build check
    "suite_dossiers": [],  # 14/12 (R36): test folders run in full by the regression suite, whichever project's ticket wrote the test
    "boucle_partagee": False,  # True: this project joins the machine's single loop (`usine repo run studio` also runs it)
}

# 09/12 (good practice): JSON schemas imposed on Ollama (grammar-constrained output) instead of format="json"
_S = lambda props, req=None: {"type": "object", "properties": props, "required": req or list(props)}  # noqa: E731
_STR = {"type": "string"}
_LSTR = {"type": "array", "items": {"type": "string"}}
SCHEMAS = {
    "lire": _S({"lire": _LSTR}),
    "lecons": _S({"lecons": _LSTR}),
    "verdict": _S({"verdict": {"type": "string", "enum": ["ok", "ko"]}, "problemes": _LSTR}),
    "red_phase1": _S({"lire": _LSTR, "existant_a_reutiliser": _LSTR, "etapes": _LSTR, "risques": _LSTR}),
    "red_phase2": _S(
        {
            "faisable": {"type": "boolean"},
            "raison": _STR,
            "titre": _STR,
            "fichiers": _LSTR,
            "spec": _STR,
            "test_chemin": _STR,
            "test_contenu": _STR,
            "fini_item": {"type": "boolean"},
        }
    ),
}


def sha_of(output: str) -> str:
    """First git id (40 hex) of an output that may hold warnings (line endings...)."""
    m = re.search(r"\b[0-9a-f]{40}\b", output or "")
    return m.group(0) if m else ""


def spec_text(t: dict) -> str:
    return t["spec"] if isinstance(t.get("spec"), str) else "\n".join(t.get("spec") or [])


def cmd_of(c) -> str:
    return c if isinstance(c, str) else c.get("cmd", "")


class Factory:
    """Everything the loop shares. `root` is the project's git repository; `home` holds tickets, memory and journal."""

    def __init__(
        self,
        root: str | Path,
        home: str | Path,
        conf: dict | None = None,
        *,
        ollama_url: str = "http://127.0.0.1:11434",
        gate: Any = None,
        notify: Callable[[str], None] | None = None,
        consignes_dir: str | Path | None = None,
        log_calls: Path | None = None,
    ):
        self.root = str(Path(root).resolve())
        self.home = Path(home)
        self.nom_projet = self.home.name  # shown when several projects share the loop (cli: the project's name)
        self.conf = {**DEFAULT_CONF, **(conf or {}), **self._reglages()}
        # 11/12 (U212/U214): in the factory's process Playwright did not find its browser under AppData; browsers copied to a
        # fixed folder, passed to every test and to the developer
        if self.conf.get("navigateurs") and os.path.isdir(self.conf["navigateurs"]):
            os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", self.conf["navigateurs"])
        self.web_policy: Callable[[], Any] | None = None  # web research of the local models (websearch.py); None = off
        self.conf_loader: Callable[[], dict] | None = None  # re-reads the project's settings (usine.toml) between two tickets
        self._code = self._code_mtimes()
        self._restart_deferred = False
        self.ollama_url = ollama_url
        self.gate = gate
        self._notify = notify
        self.tk_dir = self.home / "tickets"
        self.mem_dir = self.home / "memoire"
        self.work_dir = Path(self.conf.get("travail") or self.home / "copies")
        self.out_dir = self.home / "sorties"
        self.consignes_dir = (
            Path(consignes_dir)
            if consignes_dir
            else (self.home / "consignes" if (self.home / "consignes").is_dir() else DEFAULTS_DIR / "consignes")
        )
        self.db = str(self.mem_dir / "usine.db")
        self.journal_path = self.home / "journal.jsonl"
        self.log_calls = log_calls or self.home / "ia_appels.jsonl"
        self.pieges = self.mem_dir / "pieges.md"
        self.pieges_proposes = self.mem_dir / "pieges_proposes.md"
        for d in (self.tk_dir, self.mem_dir, self.work_dir, self.out_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.state: dict[str, Any] = {
            "depuis": time.strftime("%H:%M"),
            "ticket": None,
            "phase": "attente",
            "essai": 0,
            "faits": [],
            "bloques": [],
            "a_valider": [],
        }
        self.lock = threading.Lock()
        self.last_model: str | None = None
        self._unreadable: set[str] = set()
        self._contract_said: dict[str, list[str]] = {}
        self.local_bins = PE.local_bins(self.root)
        p = self.conf["branche_prefixe"]
        self.INTEG, self.VERT = p + "integration", p + "dernier-vert"
        self.DINT = str(self.work_dir / "_integration")
        self.etat_integ = self.mem_dir / "integration_etat.json"

    # ------------------------------------------------------------------ settings and code reloaded between two tickets
    def _reglages(self) -> dict:
        """settings tuned by the nightly retrospective (<home>/reglages.json), laid over the project's settings"""
        try:
            r = json.load(open(self.home / "reglages.json", encoding="utf-8-sig"))
            return r if isinstance(r, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _code_mtimes() -> dict[str, float]:
        """the code the loop runs (the old factory watched usine.py and fiabilite.py): repo/, quality/ and the shared
        modules; a change in the dashboard or the platform engine does not restart the loop"""
        pkg = Path(__file__).resolve().parent.parent
        files = [
            *pkg.glob("repo/*.py"),
            *pkg.glob("quality/*.py"),
            *(pkg / n for n in ("models.py", "host.py", "routing.py", "gpu_lease.py")),
        ]
        return {str(p): p.stat().st_mtime for p in files if p.exists()}

    def recharger(self) -> None:
        """between two tickets (port of recharger): settings re-read without restarting; if the factory's code changed,
        clean stop so that the launcher restarts with the new code (old code kept if the new one does not parse)"""
        try:
            base = self.conf_loader() if self.conf_loader else None
            if base is not None:
                n = {**DEFAULT_CONF, **base, **self._reglages()}
                if n != self.conf:
                    self.conf.clear()
                    self.conf.update(n)
                    self.j(etape="conf_rechargee")
        except Exception as e:
            self.j(etape="conf_illisible", erreur=str(e)[:200])  # keep the old one
        media = None
        for p, m in self._code_mtimes().items():
            if self._code.get(p) == m:
                continue
            media = media or self.media_usine()
            if not media and ollama_actif():  # 15/12: nor while a special request generates (same process)
                return
            if media:  # 15/12 (the owner): never restart while the factory makes a video / an image: the restart would cut it
                if not self._restart_deferred:
                    self._restart_deferred = True
                    self.j(etape="redemarrage_differe", fichier=os.path.basename(p), media=media.get("ticket_id"))
                return
            try:
                ast.parse(open(p, encoding="utf-8-sig").read())
            except SyntaxError as e:
                self.j(etape="code_casse", fichier=os.path.basename(p), erreur=str(e)[:200])
                self.discord(f"⚠️ {os.path.basename(p)} modifié mais en erreur de syntaxe ({e}) : je garde l'ancien code")
                self._code[p] = m
                continue
            self.j(etape="redemarrage_code", fichier=os.path.basename(p))
            self.discord(f"🔄 {os.path.basename(p)} modifié : l'usine redémarre avec le nouveau code")
            self.phase("arrêt (nouveau code)", ticket=None)
            raise SystemExit(0)

    # ------------------------------------------------------------------ journal, phase, notification, shell
    def j(self, **k) -> None:
        k["t"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(self.journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(k, ensure_ascii=False, default=str) + "\n")
        print(f"[usine {k['t'][11:]}] " + " ".join(f"{a}={str(b)[:160]}" for a, b in k.items() if a != "t"), flush=True)

    def phase(self, p: str, **k) -> None:
        end = None
        changed = False
        with self.lock:
            if self.state.get("phase") != p or ("ticket" in k and k["ticket"] != self.state.get("ticket")):
                changed = True
                if self.state.get("ticket") and self.state.get("phase_ts"):  # 11/12 (retrospective): duration of the phase that ends
                    end = {
                        "ticket": self.state.get("ticket"),
                        "essai": self.state.get("essai"),
                        "phase": self.state.get("phase"),
                        "s": round(time.time() - self.state["phase_ts"]),
                    }
                self.state["phase_ts"] = time.time()
            self.state.update(phase=p, **k)
        if end and end["s"] >= 1:
            self.j(etape="duree_phase", **end)
        if changed and self.state.get("ticket"):
            ET.transition(self.state.get("ticket"), self.state.get("essai"), "phase:" + str(p), db=self.db)  # P0: persistent state
        try:
            (self.home / "etat.json").write_text(json.dumps(self.state, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        except OSError:
            pass

    def discord(self, txt: str) -> None:
        if self._notify:
            try:
                self._notify(txt)
            except Exception as e:
                print("notify:", e, flush=True)
        w = self.conf.get("discord_webhook")
        p = os.path.join(self.root, w) if w else ""
        if p and os.path.isfile(p):  # the old factory's channel (webhook "Usine locale"); the URL is never written anywhere
            try:
                url = open(p, encoding="utf-8").read().strip()
                urllib.request.urlopen(
                    urllib.request.Request(
                        url,
                        data=json.dumps({"content": txt[:1900], "username": "Usine locale"}).encode(),
                        headers={"Content-Type": "application/json", "User-Agent": "studio"},
                    ),
                    timeout=15,
                )
            except Exception as e:
                print("discord:", type(e).__name__, flush=True)

    def sh(self, cmd, cwd, timeout: float = 1800, env: dict | None = None) -> tuple[int, str]:
        try:
            return run_command(cmd, cwd, timeout, env=env)
        except subprocess.TimeoutExpired:
            return 124, f"délai dépassé ({timeout} s)"

    # ------------------------------------------------------------------ models and GPU
    def ollama(
        self,
        model: str,
        prompt: str,
        images=None,
        ctx: int = 32768,
        json_mode: bool = False,
        max_tokens: int = 3000,
        delai: float = 600,
        think=None,
        schema=None,
        web: bool = False,
    ) -> str:
        """max_tokens bounds the answer: in JSON mode some models (qwen2.5-coder) can emit blanks forever (27/11: 30 min stuck)."""
        sch = None
        if json_mode and schema and self.conf.get("json_schema"):
            sch = SCHEMAS[schema] if isinstance(schema, str) else schema
        who = f"usine:{self.state.get('phase')} {self.state.get('ticket') or ''}".strip()
        tools = None
        if web and self.web_policy and self.conf.get("recherche_web", True) and not images:
            try:
                from ..websearch import WebTools

                pol = self.web_policy()
                if pol is not None:
                    tools = WebTools(self.home, str(self.state.get("ticket") or ""), pol, who, prompt)
            except Exception:
                tools = None
        with card_job(project=self.nom_projet, role=self.state.get("phase"), ticket=self.state.get("ticket"), model=model):
            a = models.call(
                self.ollama_url,
                model,
                prompt,
                web=tools,
                timeout=delai,
                gate=self.gate,
                log_path=self.log_calls,
                who=who,
                schema=sch,
                json_mode=json_mode,
                images=images,
                num_ctx=ctx,
                keep_alive=str(self.conf.get("keep_alive") or "1m"),
                max_tokens=max_tokens,
                think=think,
                token_floors=self.conf.get("jetons_min") or {},
                think_all_models=bool(self.conf.get("think_tous_modeles")),
            )
        return a.text

    def liberer_gpu(self) -> None:
        if self.gate is not None:
            self.gate.unload_ollama()
        else:
            try:
                import urllib.request

                for m in json.loads(urllib.request.urlopen(self.ollama_url + "/api/ps", timeout=10).read()).get("models", []):
                    urllib.request.urlopen(
                        urllib.request.Request(
                            self.ollama_url + "/api/generate", data=json.dumps({"model": m["name"], "keep_alive": 0}).encode()
                        ),
                        timeout=60,
                    )
            except Exception as e:
                print("liberer_gpu:", e, flush=True)

    def assurer_comfy(self) -> bool:
        return bool(self.gate and self.gate.comfy and self.gate.ensure_comfy(python=self.conf["comfy_python"]))

    def liberer_comfy(self) -> None:
        if self.gate is not None and self.gate.comfy:
            self.gate.free_comfy()

    def media_usine(self) -> dict | None:
        """15/12: what the factory itself is making in ComfyUI (image, video, workflow), None if nothing."""
        if self.gate is None:
            return None
        try:
            from ..host import _factory_media

            return _factory_media()
        except Exception:
            return None

    def studio_occupe(self) -> bool:
        """The card is taken by ComfyUI: the Studio's queue, or (15/12, U192) a video the factory itself is making. Before,
        only the queue was read: between two shots of a video it is empty for a moment, the developer started, Aider was
        refused (« GPU réservé ») and the attempt was lost; the ticket then blocked as a « stagnation »."""
        return bool(self.gate is not None and ((self.gate.comfy and self.gate.comfy_busy()) or self.media_usine()))

    def attendre_studio(self) -> None:
        if not self.studio_occupe():
            return
        self.liberer_gpu()
        while self.studio_occupe():
            m = self.media_usine()
            quoi = {"video": "une vidéo", "image": "une image", "workflow": "un workflow ComfyUI"}.get((m or {}).get("sorte"), "un média")
            self.phase(f"en pause : l'usine fabrique {quoi} ({(m.get('titre') or m.get('ticket_id') or '')[:80]})" if m else "en pause : le Studio génère")
            time.sleep(30)

    # ------------------------------------------------------------------ tickets on disk
    def tickets(self) -> list[dict]:
        out = []
        for f in sorted(glob.glob(str(self.tk_dir / "*.json"))):
            try:
                t = json.load(open(f, encoding="utf-8"))
            except Exception as e:  # P0: one damaged ticket no longer stops the whole factory
                if f not in self._unreadable:
                    self._unreadable.add(f)
                    self.j(etape="ticket_illisible", fichier=os.path.basename(f), erreur=str(e)[:200])
                    self.discord(f"⚠️ ticket illisible, ignoré : {os.path.basename(f)} ({str(e)[:120]})")
                continue
            t["_f"] = f
            out.append(t)
        return out

    def contrat_ok(self, t: dict) -> bool:
        """P0: an open ticket starts only if its contract is complete (scope, acceptance test, objective); reported once."""
        e = CT.errors(t, self.conf.get("permissions_orange"), self.local_bins)
        if e and self._contract_said.get(t.get("id")) != e:
            self._contract_said[t.get("id")] = e
            self.j(ticket=t.get("id"), etape="contrat_invalide", erreurs=e)
            self.discord(f"📋 {t.get('id')} n'est pas lancé, contrat incomplet : " + " ; ".join(e)[:400])
        return not e

    def num_max(self) -> int:
        """Highest ticket number ON DISK (not the list in memory, stale if a supervisor added tickets): never overwrite a ticket."""
        px = self.conf.get("prefixe_ticket") or "U"
        return max(
            [
                int(m.group(1))
                for m in (
                    re.match(re.escape(px) + r"(\d+)\.json$", os.path.basename(f)) for f in glob.glob(str(self.tk_dir / f"{px}*.json"))
                )
                if m
            ]
            + [0]
        )

    def id_ticket(self, n: int) -> str:
        return f"{self.conf.get('prefixe_ticket') or 'U'}{n:02d}"

    def nouvel_id(self) -> str:
        return self.id_ticket(self.num_max() + 1)

    def test_re(self) -> str:
        """pattern of an acceptance test path (group-free, no anchors)"""
        return self.conf.get("test_motif") or DEFAULT_CONF["test_motif"]

    def est_test(self, chemin: str) -> bool:
        return bool(re.fullmatch(f"(?:{self.test_re()})", chemin))

    def interdit(self, chemin: str) -> bool:
        return bool(re.search(self.conf.get("fichiers_interdits") or DEFAULT_CONF["fichiers_interdits"], chemin))

    def controle_build(self, tid: str, fichiers: list[str]) -> list[str]:
        """the build check of a ticket touching the screens (Studio: vite build in a temp folder), [] if none"""
        c, si = self.conf.get("controle_build"), self.conf.get("build_si")
        if not c or not si or not any(x.startswith(si) for x in fichiers):
            return []
        return [c.format(tmp=os.environ.get("TEMP", "/tmp"), sep=os.sep, id=tid.lower())]

    def new_ticket(self, tk: dict) -> dict:
        f = str(self.tk_dir / (tk["id"] + ".json"))
        json.dump(tk, open(f, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        tk["_f"] = f
        return tk

    def sauver(self, t: dict) -> None:
        f = t.pop("_f", None) or str(self.tk_dir / (t["id"] + ".json"))
        try:  # P0: atomic write (a hard stop during the write left an empty or truncated ticket)
            with open(f + ".tmp", "w", encoding="utf-8") as fo:
                json.dump(t, fo, ensure_ascii=False, indent=1)
            os.replace(f + ".tmp", f)
        finally:
            t["_f"] = f
        st = t.get("statut")
        if st and ET.last_state(t["id"], "statut:", db=self.db) != "statut:" + st:
            ET.transition(t["id"], t.get("essais"), "statut:" + st, db=self.db)
            if st != "a_faire":
                ET.attempt_end(t["id"], st, db=self.db)

    def pret(self, t: dict, L: list[dict]) -> bool:
        return (
            t.get("statut", "a_faire") == "a_faire"
            and self.contrat_ok(t)
            and all(FB.dependency_delivered(d, L) for d in t.get("apres", []))
        )

    # ------------------------------------------------------------------ per-ticket memory
    def memoire(self, t: dict) -> str:
        m = self.mem_dir / t["id"]
        m.mkdir(parents=True, exist_ok=True)
        return str(m)

    def tentatives(self, t: dict) -> list[dict]:
        f = os.path.join(self.memoire(t), "tentatives.jsonl")
        return [json.loads(x) for x in open(f, encoding="utf-8") if x.strip()] if os.path.exists(f) else []

    def noter_tentative(self, t: dict, **k) -> None:
        with open(os.path.join(self.memoire(t), "tentatives.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%H:%M:%S"), **k}, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------ role sheets and lessons
    def consigne(self, nom: str) -> str:
        """LOT 2: role sheet (consignes/<nom>.md) preceded by the factory's common rules of the project."""
        f = self.consignes_dir / (nom + ".md")
        fiche = f.read_text(encoding="utf-8") if f.exists() else ""
        rules = FB.common_rules(os.path.join(self.root, self.conf.get("regles_communes") or "agents/REGLES-COMMUNES.md"))
        if nom == "developpeur":
            rules = (rules + "\n\n" + FB.agents_file(self.root)).strip()
        known = ""
        if nom in ("developpeur", "redacteur", "planificateur", "designer"):  # 17/12: the request is done in the light of the project
            from .. import structure

            known = structure.for_repo(self.home, self.nom_projet)
        return "\n\n".join(x for x in (known, rules, fiche) if x).strip()

    def lire_pieges(self, n: int | None = None) -> list[str]:
        """Lessons shared by all tickets (one per "- ..." line), most recent first."""
        if not self.pieges.exists():
            return []
        L = [x[2:].strip() for x in self.pieges.read_text(encoding="utf-8").splitlines() if x.startswith("- ")]
        return L[::-1][: n or self.conf.get("pieges_max", 25)]

    def lessons_for_ticket(self, t: dict) -> list[str]:
        """lire_pieges() narrowed to the ticket: a lesson naming a file is only read by the tickets naming that file."""
        from .guards import lessons_for

        text = " ".join([str(t.get("spec", "")), str(t.get("titre", "")), *map(str, t.get("fichiers", [])), str(t.get("controles", ""))])
        return lessons_for(self.lire_pieges(1000), text, self.conf.get("pieges_max", 25))

    def ajouter_piege(self, txt: str, source: str) -> bool:
        """Lot 4 (01/12): a learnt lesson goes to QUARANTINE (pieges_proposes.md); a supervisor validates it by moving it
        to pieges.md (2 wrong lessons had been read by the developer the night of 30/11). The developer only reads pieges.md."""
        if self.conf.get("quarantaine_pieges", True):
            r = FB.propose_lesson(txt, source, str(self.pieges), str(self.pieges_proposes))
            if r:
                self.j(etape="piege_ajoute" if r == "promoted" else "piege_propose", source=source, piege=str(txt)[:300])
            return bool(r)
        return self.ajouter_piege_direct(txt, source)

    def ajouter_piege_direct(self, txt: str, source: str) -> bool:
        """Old behaviour (quarantaine_pieges: false): straight into pieges.md."""
        txt = re.sub(r"\s+", " ", str(txt)).strip()[:300]
        if len(txt) < 20:
            return False

        def words(x):
            return set(re.findall(r"\w{4,}", x.lower()))

        for line in self.lire_pieges(1000):
            a, b = words(line), words(txt)
            if a and b and len(a & b) / len(a | b) > 0.6:
                return False  # already known
        L = (
            self.pieges.read_text(encoding="utf-8").splitlines()
            if self.pieges.exists()
            else ["# Pièges connus de l'usine (écrits automatiquement après des échecs résolus ; tu peux en corriger ou en supprimer)", ""]
        )
        L.append(f"- {txt} ({source}, {time.strftime('%d/%m')})")
        head = [x for x in L if not x.startswith("- ")]
        body = [x for x in L if x.startswith("- ")][-self.conf.get("pieges_garder", 60) :]
        self.pieges.write_text("\n".join(head + body) + "\n", encoding="utf-8")
        self.j(etape="piege_ajoute", source=source, piege=txt)
        return True

    def python(self) -> str:
        import sys

        return self.conf.get("python") or sys.executable
