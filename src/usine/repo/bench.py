"""MODEL BENCH of the repository factory (port of banc.py, lot 5: wave 0 on 27/11, bench of 28/11, wave 1 - the owner's
decisions of 28/11 13:01).

Replays REAL tickets already delivered on each model, in separate copies (<work dir>/_bench), never on the integration.
Base = the commit just before the factory's delivery; acceptance test = its CURRENT version on the main branch.
Same conditions as the factory (Aider, edit format, developer sheet), WITHOUT architect nor history: every model gets
exactly the same instructions. Wave-0 protocol unchanged (model unloaded before each attempt).

WAVE 1: one configuration per model in banc_modeles.json (engine, model, quantisation, context, temperature, generation
limit, timeout, engine options). null = the engine's default, not imposed but MEASURED and recorded. Each attempt writes a
line in the model-call log (qui = "banc") and in memoire/_banc/resultats.jsonl.

During the bench the factory is paused (PAUSE file in its home); the pause is lifted at the end, even on error.

Adaptations: the cases (ticket -> delivery commit) are the setting `banc_cas` (default: the Studio's); the tickets are read
from the factory's tickets folder, else from the old factory's `agents/usine/tickets` in the repository; the configurations
come from <home>/banc_modeles.json, else from the copy shipped with the package (add, never modify a used one).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request

from .. import pause as PM
from ..host import run_command
from ..quality import checks as FB
from .factory import DEFAULTS_DIR, Factory
from .workspace import write_work_file

CAS_STUDIO = {
    "U13": "d04bdb7",
    "U14": "222a048",
    "U18": "776acf4",
    "U19": "29ea1ad",
    # 09/12: recent and hard tickets (several attempts in the factory); commit = FIRST delivery of the ticket (base = its parent)
    "U180": "b1341a3",
    "U186": "3b8c0be",
    "U187": "6f2ef39",
    "U188": "76323bf",
    "U190": "af2e726",
}
TEST_RE = r"(tests/[\w-]+\.mjs|projets/[\w/-]+/test_\w+\.py)"
CHAMPS = ("moteur", "modele", "quantification", "contexte", "temperature", "max_tokens", "delai_s", "endpoint", "options")
PRECEDENT: dict = {"modele": None}  # last heavy model loaded by the bench (may influence load times)


class Bench:
    def __init__(self, f: Factory, edit_format: str | None = None):
        self.f = f
        self.root = f.root
        self.ollama = f.ollama_url
        self.aider = f.conf["aider"]
        self.dir = str(f.work_dir / "_bench")
        self.out = str(f.mem_dir / "_banc")
        self.cas = f.conf.get("banc_cas") or CAS_STUDIO
        self.edit_format = edit_format or f.conf.get("edit_format", "diff")
        self.comfy = getattr(f.gate, "comfy", None) if f.gate is not None else None
        os.makedirs(self.out, exist_ok=True)
        os.makedirs(self.dir, exist_ok=True)

    # ------------------------------------------------------------ helpers
    def sh(self, cmd, cwd, timeout=600):
        try:
            r = subprocess.run(
                cmd,
                cwd=cwd,
                shell=isinstance(cmd, str),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "OLLAMA_API_BASE": self.ollama},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return r.returncode, (r.stdout or "") + (r.stderr or "")
        except subprocess.TimeoutExpired as e:
            return -9, f"DELAI DEPASSE ({timeout} s)\n" + str(e.stdout or "")[-3000:]

    def attendre_pause_globale(self):
        """19/12: the global pause lets nothing load the card, the bench waits for the end of the pause (its measure is not spoiled)."""
        while PM.global_for(self.f.home):
            time.sleep(30)

    def api(self, chemin, corps=None, timeout=60, base=None):
        if chemin == "/api/generate" and isinstance(corps, dict) and corps.get("keep_alive") not in (0, "0"):
            self.attendre_pause_globale()
        req = urllib.request.Request((base or self.ollama) + chemin, data=json.dumps(corps).encode() if corps is not None else None)
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read() or b"{}")

    def liberer(self):
        try:
            for m in self.api("/api/ps").get("models", []):
                self.api("/api/generate", {"model": m["name"], "keep_alive": 0})
        except Exception as e:
            print("liberer:", e, flush=True)

    def liberer_comfy(self, max_min=60):
        """frees the VRAM held by ComfyUI (15 GB on 27/11: Ollama crashed with 0xc0000005); waits for a running generation, never interrupts it"""
        if not self.comfy:
            return
        fin = time.time() + max_min * 60
        while time.time() < fin:
            try:
                q = json.loads(urllib.request.urlopen(self.comfy + "/queue", timeout=5).read())
            except Exception:
                return  # ComfyUI off: nothing to free
            if not (q.get("queue_running") or q.get("queue_pending")):
                break
            print("[banc] generation ComfyUI en cours : j'attends", flush=True)
            time.sleep(30)
        try:
            urllib.request.urlopen(
                urllib.request.Request(
                    self.comfy + "/free",
                    data=json.dumps({"unload_models": True, "free_memory": True}).encode(),
                    headers={"Content-Type": "application/json"},
                ),
                timeout=30,
            )
            time.sleep(5)
        except Exception as e:
            print("liberer_comfy:", e, flush=True)

    def mettre_en_pause(self, max_min=90, pas_s=30):
        open(self.f.home / "PAUSE", "w").write(time.strftime("%Y-%m-%d %H:%M:%S") + " banc\n")
        fin = time.time() + max_min * 60
        while time.time() < fin:
            try:
                ph = json.load(open(self.f.home / "etat.json", encoding="utf-8")).get("phase", "")
            except Exception:
                ph = ""
            if not ph or str(ph).startswith(("en pause", "attente", "arrêt")):
                return  # the factory waits, is paused or stopped: the bench can start
            print(f"[banc] attente de la pause de l'usine (phase actuelle : {ph})", flush=True)
            time.sleep(pas_s)
        raise SystemExit("l'usine n'est pas passee en pause : banc annule")

    def lever_pause(self):
        try:
            os.remove(self.f.home / "PAUSE")
        except OSError:
            pass

    # ------------------------------------------------------------ configurations
    def config_par_defaut(self, modele, delai):
        """old usage --modeles: Ollama, nothing imposed (wave-0 conditions)"""
        return {
            "id": modele,
            "moteur": "ollama",
            "modele": modele,
            "quantification": None,
            "contexte": None,
            "temperature": None,
            "max_tokens": None,
            "delai_s": delai,
            "endpoint": self.ollama,
            "options": {},
        }

    def fichier_configs(self) -> str:
        p = self.f.home / "banc_modeles.json"
        return str(p if p.exists() else DEFAULTS_DIR / "banc_modeles.json")

    def toutes_configs(self) -> list[dict]:
        return json.load(open(self.fichier_configs(), encoding="utf-8"))["configs"]

    def charger_configs(self, ids):
        tout = {c["id"]: c for c in self.toutes_configs()}
        manque = [i for i in ids if i not in tout]
        if manque:
            raise SystemExit(f"configurations inconnues dans banc_modeles.json : {manque}")
        for i in ids:
            c = tout[i]
            absents = [k for k in CHAMPS if k not in c]
            if absents:
                raise SystemExit(f"{i} : champs manquants {absents} (null = valeur par defaut du moteur)")
            if c["moteur"] not in ("ollama", "openai"):
                raise SystemExit(f"{i} : moteur {c['moteur']} inconnu (ollama ou openai : vLLM et llama-server)")
        return [tout[i] for i in ids]

    def version_moteur(self, cfg):
        try:
            if cfg["moteur"] == "ollama":
                return "ollama " + self.api("/api/version", base=cfg["endpoint"]).get("version", "?")
            m = self.api("/models", base=cfg["endpoint"])
            return "openai : " + ", ".join(x.get("id", "?") + "/" + str(x.get("owned_by", "?")) for x in m.get("data", []))
        except Exception as e:
            return f"inconnue ({e})"

    @staticmethod
    def reglages_aider(cfg, d):
        """(Aider arguments, environment variables, imposed values); parameters imposed only if set in the configuration"""
        extra = {}
        if cfg["temperature"] is not None:
            extra["temperature"] = cfg["temperature"]
        if cfg["max_tokens"] is not None:
            extra["max_tokens"] = cfg["max_tokens"]
        if cfg["moteur"] == "ollama" and cfg["contexte"] is not None:
            extra["num_ctx"] = cfg["contexte"]
        extra.update(cfg.get("options") or {})
        if cfg["moteur"] == "ollama":
            nom, env = f"ollama_chat/{cfg['modele']}", {"OLLAMA_API_BASE": cfg["endpoint"]}
        else:  # vLLM or llama-server: same OpenAI-compatible API; the context is a server setting (measured, not imposed here)
            nom, env = f"openai/{cfg['modele']}", {"OPENAI_API_BASE": cfg["endpoint"], "OPENAI_API_KEY": "banc-local-sans-cle"}
        args = ["--model", nom]
        if extra:
            p = os.path.join(d, "_banc_reglages.yml")
            open(p, "w", encoding="utf-8").write(
                f"- name: {nom}\n  extra_params:\n" + "".join(f"    {k}: {json.dumps(v)}\n" for k, v in extra.items())
            )
            args += ["--model-settings-file", p]
        return args, env, extra

    # ------------------------------------------------------------ loads
    def chargements(self, cfg):
        """cold then warm load time, measured by Ollama (load_duration), outside Aider's work; model unloaded afterwards (wave-0 protocol)"""
        if cfg["moteur"] != "ollama":
            return {
                "chargement_froid_s": None,
                "chargement_chaud_s": None,
                "chargement_note": "serveur externe : modele charge au demarrage du serveur",
            }
        self.liberer()
        self.liberer_comfy()
        try:
            corps = {"model": cfg["modele"], "prompt": "ok", "keep_alive": "5m", "stream": False, "options": {"num_predict": 1}}
            # empty prompt: Ollama does not return load_duration (replay 28/11 13:22)
            if cfg["contexte"] is not None:
                corps["options"]["num_ctx"] = cfg["contexte"]
            fr = self.api("/api/generate", corps, timeout=900).get("load_duration", 0) / 1e9
            ch = self.api("/api/generate", corps, timeout=900).get("load_duration", 0) / 1e9
            r = {"chargement_froid_s": round(fr, 2), "chargement_chaud_s": round(ch, 2), "chargement_precede_de": PRECEDENT["modele"]}
        except Exception as e:
            r = {"chargement_froid_s": None, "chargement_chaud_s": None, "chargement_erreur": str(e)[:300]}
        self.liberer()
        PRECEDENT["modele"] = cfg["modele"]
        return r

    def noter(self, ligne):
        with open(os.path.join(self.out, "resultats.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ligne, ensure_ascii=False) + "\n")
        with open(self.f.log_calls, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"qui": "banc", **ligne}, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------ one attempt
    def retirer_copie(self, d):
        """the node_modules junction is removed BEFORE the copy (rmdir on a junction does not touch the target)"""
        nm = os.path.join(d, "node_modules")
        if os.path.lexists(nm):
            if os.name == "nt":
                self.sh(f'cmd /c rmdir "{nm}"', self.root)
            else:
                os.unlink(nm)
        self.sh(["git", "worktree", "remove", "--force", d], self.root)
        shutil.rmtree(d, ignore_errors=True)

    def ticket(self, tid) -> dict:
        for p in (self.f.tk_dir / f"{tid}.json", os.path.join(self.root, "agents", "usine", "tickets", f"{tid}.json")):
            if os.path.exists(p):
                return json.load(open(p, encoding="utf-8-sig"))
        raise RuntimeError(f"ticket {tid} introuvable")

    def preparer(self, cfg, tid, n):
        """working copy at the parent of the delivery commit, current tests of main, empty files of the ticket; calibration"""
        t = self.ticket(tid)
        d = os.path.join(self.dir, f"{tid}_{re.sub(r'[^A-Za-z0-9]+', '-', cfg['id'])}_{n}")
        if os.path.exists(d):
            self.retirer_copie(d)
        code, out = self.sh(["git", "worktree", "add", "--detach", d, self.cas[tid] + "~1"], self.root)
        if code:
            raise RuntimeError(out)
        # 10/12: without node_modules, the screen tests (esbuild import) failed for ALL models (U186, U188 on 09/12)
        src_nm = os.path.join(self.root, "node_modules")
        if os.path.isdir(src_nm):
            if os.name == "nt":
                self.sh(f'cmd /c mklink /J "{os.path.join(d, "node_modules")}" "{src_nm}"', self.root)
            else:
                os.symlink(src_nm, os.path.join(d, "node_modules"))
        controles = [c["cmd"] if isinstance(c, dict) else c for c in t.get("controles", [])]
        controles = [c for c in controles if "vite build" not in c]  # the build is not replayed
        tests = sorted({m for c in controles for m in re.findall(TEST_RE, c)})
        main = self.f.conf.get("branche_principale", "main")
        for tp in tests:  # main's test, strengthened version
            os.makedirs(os.path.dirname(os.path.join(d, tp)), exist_ok=True)
            open(os.path.join(d, tp), "w", encoding="utf-8", newline="").write(self.sh(["git", "show", f"{main}:{tp}"], self.root)[1])
        fichiers = [x for x in t.get("fichiers", []) if "*" not in x]
        for x in fichiers:
            if not os.path.exists(os.path.join(d, x)):
                os.makedirs(os.path.dirname(os.path.join(d, x)) or d, exist_ok=True)
                open(os.path.join(d, x), "w").close()
        base_verte = all(self.sh(c, d, timeout=300)[0] == 0 for c in controles if re.search(TEST_RE, c))
        if base_verte:
            self.retirer_copie(d)
            raise RuntimeError("etalonnage : le test passe deja a la base, essai sans valeur")
        return t, d, controles, tests, fichiers

    def un_essai(self, cfg, tid, n, serie):
        t, d, controles, tests, fichiers = self.preparer(cfg, tid, n)
        spec = t["spec"] if isinstance(t["spec"], str) else "\n".join(t["spec"])
        consigne = (
            open(self.f.consignes_dir / "developpeur.md", encoding="utf-8").read()
            + f"\n\n# TICKET {t['id']} - {t['titre']}\n\n{spec}\n\n# Fichiers que tu peux creer ou modifier\n"
            + "\n".join(fichiers)
            + "\n\n# Controles qui seront lances apres toi (ils doivent passer)\n"
            + "\n".join(controles)
        )
        write_work_file(os.path.join(d, "_usine_consigne.md"), consigne)
        args_modele, env_modele, imposes = self.reglages_aider(cfg, d)
        cmd = [
            self.aider,
            *args_modele,
            "--message-file",
            "_usine_consigne.md",
            "--yes-always",
            "--no-auto-commits",
            "--no-check-update",
            "--no-show-model-warnings",
            "--no-gitignore",
            "--add-gitignore-files",
            "--no-pretty",
            "--no-stream",
            "--map-tokens",
            "2048",
            "--no-suggest-shell-commands",
            "--no-dirty-commits",
            "--no-detect-urls",
            "--edit-format",
            self.edit_format,
            *(["--auto-test", "--test-cmd", " && ".join(controles)] if controles else []),
            *fichiers,
        ]
        if cfg["moteur"] == "ollama":
            self.liberer()  # wave-0 protocol: model unloaded before each attempt
        self.liberer_comfy()
        import psutil

        deja = None
        if cfg["moteur"] == "ollama":
            try:
                deja = any(m.get("name") == cfg["modele"] or m.get("model") == cfg["modele"] for m in self.api("/api/ps").get("models", []))
            except Exception:
                pass
        ram_avant = psutil.virtual_memory().used // 2**20
        t0 = time.time()
        m = Mesure(self, cfg, t0)
        m.start()
        code_a, sortie = run_command(
            cmd, d, cfg["delai_s"], env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", **env_modele}, shell=False
        )
        duree = round(time.time() - t0, 1)
        m.stop.set()
        m.join(5)
        res = [(c, *self.sh(c, d, timeout=300)) for c in controles]
        ok = all(r[1] == 0 for r in res)
        exclus = set(tests) | {"_usine_consigne.md", "_banc_reglages.yml"}
        self.sh(
            ["git", "add", "-N", "--", *[x for x in fichiers if os.path.exists(os.path.join(d, x))]], d
        )  # created files counted in the diff
        num = [ln.split("\t") for ln in self.sh("git diff --numstat", d)[1].splitlines() if ln.count("\t") == 2]
        ins = sum(int(a) for a, b, x in num if a.isdigit() and x not in exclus)
        sup = sum(int(b) for a, b, x in num if b.isdigit() and x not in exclus)
        hors = sorted(
            {x for a, b, x in num if x not in exclus and x not in fichiers}
            | {
                x[3:]
                for x in self.sh("git status --porcelain", d)[1].splitlines()
                if x.startswith("??")
                and x[3:].strip() not in exclus
                and x[3:].strip() not in fichiers
                and not x[3:].startswith((".aider", "_usine", "_banc", "node_modules"))
            }
        )
        je, js = FB.aider_tokens(sortie)
        os.makedirs(os.path.join(self.out, "diffs"), exist_ok=True)
        os.makedirs(os.path.join(self.out, "sorties"), exist_ok=True)
        nom = os.path.basename(d)
        open(os.path.join(self.out, "diffs", nom + ".diff"), "w", encoding="utf-8").write(self.sh("git diff", d)[1])
        open(os.path.join(self.out, "sorties", nom + ".txt"), "w", encoding="utf-8").write(
            sortie[-20000:] + "\n\n# CONTROLES\n" + "\n\n".join(f"$ {c}\n[{k}] {o[-2000:]}" for c, k, o in res)
        )
        mes = m.resume(ram_avant)
        charge = mes.get("modele_vu_charge_apres_s")
        ligne = {
            "t": time.strftime("%Y-%m-%d %H:%M:%S"),
            "config": cfg["id"],
            "modele": cfg["modele"],
            "ticket": tid,
            "essai": n,
            "ok": ok,
            "code_aider": code_a,
            "edit_format": self.edit_format,
            "config_complete": {k: cfg.get(k) for k in CHAMPS},
            "parametres_imposes": imposes,
            "moteur_version": serie["moteur_version"],
            "duree_s": duree,
            "temps_inference_estime_s": round(duree - charge, 1) if charge is not None else None,
            "jetons_entree": je,
            "jetons_sortie": js,
            "jetons_s": round(js / duree, 1) if duree and js else None,
            "lignes_ajoutees": ins,
            "lignes_supprimees": sup,
            "hors_perimetre": hors,
            "doublons": doublons(d, fichiers),
            "modele_deja_en_memoire_avant": deja,
            "modele_charge_juste_avant": serie.get("precedent"),
            **{k: v for k, v in serie.items() if k.startswith("chargement")},
            **mes,
            "controles": [{"cmd": c, "code": k} for c, k, o in res],
        }
        serie["precedent"] = cfg["modele"]
        self.noter(ligne)
        self.retirer_copie(d)
        return ligne

    def run(self, cfgs: list[dict], tickets: list[str], essais: int = 1, sans_pause: bool = False) -> list[dict]:
        lignes = []
        try:
            if not sans_pause:
                self.mettre_en_pause()
            for cfg in cfgs:
                serie = {"moteur_version": self.version_moteur(cfg), "precedent": PRECEDENT["modele"], **self.chargements(cfg)}
                print("[banc] serie " + json.dumps({"config": cfg["id"], **serie}, ensure_ascii=False), flush=True)
                for tid in tickets:
                    for n in range(1, essais + 1):
                        try:
                            ln = self.un_essai(cfg, tid.strip(), n, serie)
                        except Exception as e:
                            ln = {
                                "t": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "config": cfg["id"],
                                "modele": cfg["modele"],
                                "ticket": tid,
                                "essai": n,
                                "erreur": str(e)[:500],
                            }
                            self.noter(ln)
                        lignes.append(ln)
                        print("[banc] " + json.dumps(ln, ensure_ascii=False), flush=True)
                if cfg["moteur"] == "ollama":
                    self.liberer()
        finally:
            if not sans_pause:
                self.lever_pause()
            self.liberer()
        return lignes


# ---------------------------------------------------------------- measures
class Mesure(threading.Thread):
    """every 2 s: nvidia-smi (VRAM, GPU compute, temperature, power), system RAM, CPU, and for Ollama the model's GPU/RAM split"""

    def __init__(s, bench, cfg, t0):
        super().__init__(daemon=True)
        s.stop = threading.Event()
        s.bench = bench
        s.cfg = cfg
        s.t0 = t0
        s.vram, s.gpu, s.temp, s.puiss, s.ram, s.cpu = [], [], [], [], [], []
        s.taille = 0
        s.sur_gpu = 0
        s.contexte = None
        s.charge_a = None

    def run(s):
        import psutil

        psutil.cpu_percent(None)
        while not s.stop.wait(2):
            try:
                v = subprocess.run(
                    ["nvidia-smi", "--query-gpu=memory.used,utilization.gpu,temperature.gpu,power.draw", "--format=csv,noheader,nounits"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                ).stdout.split(",")
                s.vram.append(int(float(v[0])))
                s.gpu.append(float(v[1]))
                s.temp.append(float(v[2]))
                try:
                    s.puiss.append(float(v[3]))
                except ValueError:
                    pass
            except Exception:
                pass
            s.ram.append(psutil.virtual_memory().used // 2**20)
            s.cpu.append(psutil.cpu_percent(None))
            if s.cfg["moteur"] == "ollama":
                try:
                    for m in s.bench.api("/api/ps", timeout=5).get("models", []):
                        if s.charge_a is None:
                            s.charge_a = round(time.time() - s.t0, 1)  # probe: model seen in memory
                        s.taille, s.sur_gpu = max(s.taille, m.get("size", 0)), max(s.sur_gpu, m.get("size_vram", 0))
                        s.contexte = m.get("context_length") or s.contexte
                except Exception:
                    pass

    def resume(s, ram_avant):
        def moy(x):
            return round(sum(x) / len(x), 1) if x else None

        deb = (s.taille - s.sur_gpu) if s.taille else None
        return {
            "vram_moy_mo": moy(s.vram),
            "vram_pic_mo": max(s.vram, default=None),
            "gpu_calcul_moy_pct": moy(s.gpu),
            "gpu_calcul_pic_pct": max(s.gpu, default=None),
            "gpu_temp_pic_c": max(s.temp, default=None),
            "gpu_puissance_moy_w": moy(s.puiss),
            "gpu_puissance_pic_w": max(s.puiss, default=None),
            "ram_systeme_avant_mo": ram_avant,
            "ram_systeme_pic_mo": max(s.ram, default=None),
            "ram_ajoutee_pic_mo": (max(s.ram) - ram_avant) if s.ram else None,
            "somme_vram_plus_ram_ajoutee_pic_mo": (max(s.vram, default=0) + max(s.ram) - ram_avant) if s.ram else None,
            "cpu_moy_pct": moy(s.cpu),
            "cpu_pic_pct": max(s.cpu, default=None),
            "modele_go": round(s.taille / 1e9, 2) if s.taille else None,
            "modele_sur_gpu_go": round(s.sur_gpu / 1e9, 2) if s.taille else None,
            "debordement_ram_go": round(deb / 1e9, 2) if deb is not None else None,  # share Ollama had to put in RAM
            "part_gpu": round(s.sur_gpu / s.taille, 2) if s.taille else None,
            "contexte_effectif": s.contexte,
            "modele_vu_charge_apres_s": s.charge_a,
        }


def doublons(d, fichiers) -> int:
    """functions defined several times in a file (U18 defect: module copied 4 times)"""
    n = 0
    for x in fichiers:
        try:
            src = open(os.path.join(d, x), encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        noms = re.findall(r"^(?:def|async def|function|export function|export default function)\s+(\w+)", src, re.M)
        n += len(noms) - len(set(noms))
    return n


def banc_diff(f: Factory, conf: dict) -> tuple[bool, str]:
    """retrospective check of a whole_max_lignes change: the current developer in diff format on 2 real tickets.
    (The old version looked for the configuration in a dict while the file holds a list, so it never found one: fixed.)"""
    b = Bench(f, edit_format="diff")
    m = (conf.get("dev_modeles") or ["gpt-oss:20b"])[0]
    nom = next(
        (c["id"] for c in b.toutes_configs() if isinstance(c, dict) and c.get("modele") == m and c.get("edit_format") in (None, "diff")),
        None,
    )
    if not nom:
        return False, f"aucune configuration du banc pour {m}"
    tickets = f.conf.get("banc_tickets_verif") or ["U180", "U186"]
    R = b.run(b.charger_configs([nom]), tickets, 1)
    n = sum(1 for r in R if r.get("ok"))
    return n >= 1, f"banc {nom} en diff : {n}/{len(R)} tickets réussis"
