"""AI roles of the ticket loop (port of usine.py: architecte, rapport, apprendre, exemple_accepte, etat_fichier,
developpeur, controles, relecteur, capture_ecran, designer, simplifier, redecouper, garde_fous_juge, juger_test,
_fichiers_reparation). Prompts are verbatim: they are what the local models were tuned on between 25/11 and 11/12."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.request

from .. import pause as PM
from .. import routing as ROUT
from ..host import CardStopped, run_command
from ..host import job as card_job
from ..quality import checks as FB
from ..quality import permissions as PE
from ..quality import proof as PV
from . import guards as G
from . import outillage as OU
from .factory import DEFAULTS_DIR, Factory, cmd_of, spec_text
from .workspace import integration, test_sur_branche, write_work_file


def lire(d: str, f: str, n: int) -> str:
    q = os.path.join(d, f)
    return open(q, encoding="utf-8", errors="replace").read()[:n] if os.path.isfile(q) else "(absent)"


def nb_lignes(d: str, f: str) -> int:
    try:
        return sum(1 for _ in open(os.path.join(d, f), encoding="utf-8", errors="replace"))
    except OSError:
        return 0


# ---------------------------------------------------------------------------------------------- plan and report
def architecte(f: Factory, t: dict, d: str) -> str:
    """ARCHITECT (local AI): reads the ticket and the files concerned, writes the plan BEFORE any code (memoire/<id>/plan.md)."""
    fp = os.path.join(f.memoire(t), "plan.md")
    if os.path.exists(fp):
        return open(fp, encoding="utf-8").read()
    spec = spec_text(t)
    ctx = []
    for p_ in t.get("fichiers", []) + t.get("lire", []):
        q = os.path.join(d, p_)
        if "*" not in p_ and os.path.isfile(q):
            ctx.append(f"--- {p_} ---\n" + open(q, encoding="utf-8", errors="replace").read()[:6000])
    for c_ in t.get("controles", []):
        for p_ in re.findall(r"([\w/\\.-]+\.(?:py|mjs|js))", cmd_of(c_)):
            q = os.path.join(d, p_)
            if os.path.isfile(q) and p_ not in t.get("fichiers", []):
                ctx.append(
                    f"--- {p_} (test d'acceptation, ne pas modifier) ---\n" + open(q, encoding="utf-8", errors="replace").read()[:4000]
                )
    mod = f.conf.get("architecte_modele") or f.conf["dev_modeles"][0]
    p = (
        f.consigne("redacteur")
        + "\n\nPHASE 1 SEULEMENT (ancien ticket écrit sans analyse) : analyse architecturale du ticket ci-dessous."
        + f"\n\n# TICKET {t['id']} — {t['titre']}\n{spec}\n\n# Fichiers autorisés\n"
        + "\n".join(t.get("fichiers", []))
        + "\n\n# Contenu actuel\n"
        + "\n\n".join(ctx)[:30000]
        + '\n\nRéponds en JSON : {"comprehension": "...", "existant_a_reutiliser": ["fonction ou module existant"], "etapes": ["..."], "criteres": ["..."], "risques": ["..."]}'
    )
    try:
        r = json.loads(f.ollama(mod, p, json_mode=True, web=True))
    except Exception as e:
        f.j(ticket=t["id"], etape="architecte", erreur=str(e)[:200])
        return ""
    md = (
        f"# Plan {t['id']} (architecte, {mod})\n\n**Compréhension** : {r.get('comprehension', '')}\n\n"
        "**Existant à réutiliser** :\n"
        + "\n".join(f"- {x}" for x in r.get("existant_a_reutiliser", []))
        + "\n\n**Étapes** :\n"
        + "\n".join(f"{i + 1}. {x}" for i, x in enumerate(r.get("etapes", [])))
        + "\n\n**Critères d'acceptation** :\n"
        + "\n".join(f"- {x}" for x in r.get("criteres", []))
        + "\n\n**Risques** :\n"
        + "\n".join(f"- {x}" for x in r.get("risques", []))
    )
    open(fp, "w", encoding="utf-8").write(md)
    f.j(ticket=t["id"], etape="architecte", etapes=len(r.get("etapes", [])))
    return md


def rapport(f: Factory, t: dict, etat_final: str, debut: float, d: str) -> None:
    """Delivery report (memoire/<id>/rapport.md): nothing is declared successful on an agent's word."""
    T = f.tentatives(t)
    stat = f.sh("git show --stat --format= HEAD", d)[1][-1500:] if os.path.isdir(d) else ""
    plan = os.path.join(f.memoire(t), "plan.md")
    L = [
        f"# Rapport {t['id']} — {t['titre']}",
        "",
        f"**État final : {etat_final}**  ",
        f"Durée : {round((time.time() - debut) / 60)} min · essais : {t.get('essais')}  ",
        f"Modèles : développeur {', '.join(f.conf['dev_modeles'])} (harnais {f.conf.get('harnais', 'aider')}), architecte {f.conf.get('architecte_modele')}, auditeur {f.conf['relecteur_modele']}",
        "",
        "## Ticket",
        "",
        spec_text(t),
        "",
        "## Plan",
        "",
        (open(plan, encoding="utf-8").read() if os.path.exists(plan) else "(aucun)"),
        "",
        "## Tentatives",
        "",
        "| Essai | Étape en échec | Empreinte | Extrait |",
        "|---|---|---|---|",
    ]
    for x in T:
        L.append(
            f"| {x.get('essai')} | {x.get('echec', 'aucun')} | {x.get('sig', '')} | {str(x.get('extrait', '')).replace(chr(10), ' ')[:160]} |"
        )
    L += ["", "## Fichiers modifiés", "", "```", stat, "```", "", "## Contrôles", ""] + [f"- `{cmd_of(c)}`" for c in t.get("controles", [])]
    pp_ = os.path.join(f.memoire(t), "preuve.json")  # P1 (11/12): proof of delivery and its limits, in the report
    if etat_final.startswith(("SUCCEEDED", "NEEDS_HUMAN_REVIEW", "INCOMPLETE")) and os.path.exists(pp_):
        try:
            L += [""] + PV.summary_md(json.load(open(pp_, encoding="utf-8")))
        except Exception:
            pass
    open(os.path.join(f.memoire(t), "rapport.md"), "w", encoding="utf-8").write("\n".join(L))


def apprendre(f: Factory, t: dict, d: str) -> None:
    """Ticket succeeded AFTER at least one failure: a model draws 0 to 2 general lessons (not specific to the ticket)."""
    E = [x for x in f.tentatives(t) if x.get("echec")]
    if not E or not f.conf.get("pieges", True):
        return
    diff = f.sh('git show --stat --patch HEAD -- . ":(exclude)tests/*"', d)[1][:12000]
    p = (
        f.consigne("memoire_pieges")
        + "\n\n"
        + f"Le ticket {t['id']} « {t['titre']} » a réussi après {len(E)} essai(s) raté(s).\n# ÉCHECS\n"
        + "\n".join(f"- essai {x.get('essai')} : {x.get('echec')} : {str(x.get('extrait', ''))[:500]}" for x in E[-6:])
        + f"\n# CODE QUI A FINALEMENT MARCHÉ\n{diff}\n\n# PIÈGES DÉJÀ CONNUS (ne les répète pas)\n"
        + "\n".join(f"- {x}" for x in f.lire_pieges(40))
        + "\n\nQuelles leçons GÉNÉRALES (valables pour d'autres tickets de ce dépôt) un petit modèle de code doit-il retenir pour éviter ces échecs ? "
        "0 à 2 leçons, une phrase chacune, impérative et concrète (ex. « Dans server.js, ajoute les routes avant app.get('*') sinon elles ne répondent jamais »). "
        'Rien de propre à ce ticket, rien de déjà connu ; si rien de général, liste vide. JSON : {"lecons": ["..."]}'
    )
    try:
        r = json.loads(
            f.ollama(f.conf.get("redacteur_modele") or f.conf["dev_modeles"][0], p, json_mode=True, max_tokens=800, schema="lecons")
        )
    except Exception as e:
        f.j(ticket=t["id"], etape="pieges_indispo", erreur=str(e)[:200])
        return
    for x in r.get("lecons", [])[:2]:
        f.ajouter_piege(x, t["id"])


# ---------------------------------------------------------------------------------------------- developer
def exemple_accepte(f: Factory, t: dict) -> str:
    """Lot 4 (01/12): for a screen, a file WRITTEN AND ACCEPTED (reference) shows the exact use of the shared components;
    the night of 30/11, 3 screens passed their test without being usable (Carte misused, invented classes)."""
    for pref, ex in (f.conf.get("exemples") or {}).items():
        if any(str(x).startswith(pref) for x in t.get("fichiers", [])) and os.path.exists(os.path.join(f.root, ex)):
            return (
                f"\n\n# EXEMPLE DE CODE ACCEPTÉ ({ex}) : SUIS CE STYLE (composants Bouton, Carte, Etat de ../ui/composants.js ; "
                "Carte prend titre et enfants ; Etat prend etat ; Bouton prend principal, enfants, onClick)\n```jsx\n"
                + open(os.path.join(f.root, ex), encoding="utf-8").read()[:4000]
                + "\n```"
            )
    return ""


def etat_fichier(d: str, f_: str) -> str:
    """09/12 (U184 sent back: the spec said « Créer le fichier », the file already existed -> a 2nd `VueGain` added at every
    attempt): a file of the ticket that already exists is flagged « to MODIFY », with the definitions it already holds."""
    q = os.path.join(d, f_)
    if "*" in f_ or not os.path.isfile(q) or os.path.getsize(q) == 0:
        return f"{f_} (nouveau)"
    s_ = open(q, encoding="utf-8-sig", errors="replace").read()
    noms = re.findall(
        r"(?m)^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function\*?|class|const|let)\s+([A-Za-z_$][\w$]*)|^def\s+(\w+)|^class\s+(\w+)",
        s_,
    )
    noms = list(dict.fromkeys(x for g_ in noms for x in g_ if x))[:15]
    return (
        f"{f_} (EXISTE DÉJÀ, {s_.count(chr(10)) + 1} lignes : MODIFIE-LE, ne recrée pas ce qui y est"
        + (" ; déjà défini : " + ", ".join(f"`{x}`" for x in noms) if noms else "")
        + ")"
    )


def modele_du_developpeur(f: Factory, t: dict) -> str:
    """Alternating models: sequence (sequence_dev, e.g. 4 x gpt-oss then 2 x qwen) or alternation of dev_modeles; P2 routing."""
    from ..models import model_for_attempt

    mods = t.get("modeles_dev") or f.conf["dev_modeles"]
    modele = (None if t.get("modeles_dev") else model_for_attempt(t.get("essais", 1), f.conf.get("sequence_dev"))) or mods[
        (t.get("essais", 1) - 1) % len(mods)
    ]
    if not t.get("modeles_dev") and f.conf.get("routage", True) and modele == ((f.conf.get("sequence_dev") or [[mods[0]]])[0][0]):
        try:  # P2 (11/12): best measured model for this category, if the gap is clear
            r_ = ROUT.choose(ROUT.category(t.get("fichiers")), f.conf["dev_modeles"], modele, str(f.mem_dir / "usine.db"))
        except Exception:
            r_ = None
        if r_:
            modele = r_
    return modele


def deja_la(f: Factory, t: dict, d: str) -> str:
    """16/12: the functions around the ticket's files, listed by code, so that the developer calls them."""
    if not f.conf.get("inventaire", True):
        return ""
    liste = OU.inventaire(d, list(t.get("fichiers", [])) + list(t.get("lire", [])))
    return f"\n\n# FONCTIONS DÉJÀ LÀ (liste faite par le code : appelle-les, ne les réécris pas)\n{liste}" if liste else ""


def prompt_developpeur(f: Factory, t: dict, d: str, retour: str) -> str:
    T = f.tentatives(t)
    pieges = f.lessons_for_ticket(t)
    return (
        f.consigne("developpeur")
        + f"\n\n# TICKET {t['id']} — {t['titre']}\n\n{spec_text(t)}"
        + exemple_accepte(f, t)
        + "\n\n# Fichiers que tu peux créer ou modifier\n"
        + "\n".join(etat_fichier(d, f_) for f_ in t.get("fichiers", []))
        + deja_la(f, t, d)
        + "\n\n# Contrôles qui seront lancés après toi (ils doivent passer)\n"
        + "\n".join(
            (("[GPU — lancé par l'usine après toi, NE LE LANCE PAS] " if c.get("gpu") else "") + c["cmd"]) if isinstance(c, dict) else c
            for c in t.get("controles", [])
        )
        + (
            f"\n\n# ANALYSE ARCHITECTURALE DU RÉDACTEUR (phase 1, à suivre)\n{t['analyse']}"
            if t.get("analyse") and not t.get("plan_revise")
            else (f"\n\n# PLAN DE L'ARCHITECTE (à suivre)\n{architecte(f, t, d)}" if f.conf.get("architecte", True) or t.get("plan_revise") else "")
        )
        + (
            ("\n\n# RÈGLES APPRISES SUR CE TICKET (tirées de tes essais ratés : respecte-les toutes)\n" + "\n".join(f"- {x}" for x in t["regles"]))
            if t.get("regles")
            else ""
        )
        + (
            ("\n\n# PIÈGES CONNUS DE CE DÉPÔT (appris sur les tickets précédents : respecte-les)\n" + "\n".join(f"- {x}" for x in pieges))
            if pieges and f.conf.get("pieges", True)
            else ""
        )
        + (
            (
                "\n\n# HISTORIQUE DES TENTATIVES (tu es le CORRECTEUR : ne refais PAS une correction qui a déjà échoué, change d'approche si la même erreur revient)\n"
                + "\n".join(
                    f"- essai {x['essai']} : échec {x.get('echec')} [empreinte {x.get('sig')}] {str(x.get('extrait', ''))[:300]}"
                    for x in T[-6:]
                )
            )
            if T
            else ""
        )
        + (
            f"\n\n# ESSAI PRÉCÉDENT : ÉCHEC. Corrige exactement ceci (extraits des contrôles et de l'audit) :\n{retour[-6000:]}"
            if retour
            else ""
        )
    )


ORDRE = (
    "Ta mission est dans le fichier _usine_consigne.md : lis-le d'abord ENTIÈREMENT avec l'outil Read. Ensuite AGIS avec les outils : "
    "crée les fichiers demandés avec Write (aux chemins EXACTS indiqués dans la section « Fichiers »), modifie avec Edit, lance les contrôles avec Bash. "
    "Ne décris pas ce que tu ferais : fais-le. N'invente aucun autre fichier. Tu n'as fini que lorsque les contrôles listés passent."
)


def developpeur(f: Factory, t: dict, d: str, retour: str) -> tuple[int, str]:
    if PM.global_for(f.home):  # 19/12: global pause: no attempt starts (the interrupted attempt is not counted)
        raise CardStopped("pause globale")
    p = prompt_developpeur(f, t, d, retour)
    write_work_file(os.path.join(d, "_usine_consigne.md"), p)
    modele = modele_du_developpeur(f, t)
    f.last_model = modele
    # SHORT order on stdin (local models follow a long brief badly); the detail is in the file
    write_work_file(os.path.join(d, "_usine_ordre.txt"), ORDRE)
    # GUARD: during development, NO ComfyUI generation (the code model already holds the memory); any job the agent would
    # send to ComfyUI is cancelled at once, and the next attempt knows it
    stop = threading.Event()
    annulees: list[str] = []
    comfy = getattr(f.gate, "comfy_url", None)

    def garde():
        while comfy and not stop.wait(5):
            try:
                q = json.loads(urllib.request.urlopen(comfy + "/queue", timeout=5).read())
                if q.get("queue_running") or q.get("queue_pending"):
                    h = {"Content-Type": "application/json"}
                    urllib.request.urlopen(
                        urllib.request.Request(comfy + "/queue", data=json.dumps({"clear": True}).encode(), headers=h), timeout=10
                    )
                    urllib.request.urlopen(urllib.request.Request(comfy + "/interrupt", data=b"{}", headers=h), timeout=10)
                    annulees.append(time.strftime("%H:%M:%S"))
            except Exception:
                pass

    harnais = f.conf.get("harnais", "aider")
    if harnais == "claude":  # with Aider the agent runs no free command: no guard (it would cancel the Studio's generations)
        threading.Thread(target=garde, daemon=True).start()
    if harnais == "aider":
        # --edit-format diff: in "whole", gpt-oss rewrote App.jsx entirely on 27/11 (400 lines lost)
        # Aider (bench of 25/11: gpt-oss 5/5 in 15 s): short brief, repo map, diff edits, tests re-run automatically
        tests = [c_["cmd"] for c_ in (x if isinstance(x, dict) else {"cmd": x} for x in t.get("controles", [])) if not c_.get("gpu")]
        for f_ in t.get("fichiers", []):
            if "*" not in f_ and not os.path.exists(os.path.join(d, f_)):
                os.makedirs(os.path.dirname(os.path.join(d, f_)) or d, exist_ok=True)
                open(os.path.join(d, f_), "w").close()
        cmd = [
            f.conf.get("aider") or "aider",
            "--model",
            f"ollama_chat/{modele}",
            "--message-file",
            "_usine_consigne.md",
            "--yes-always",
            "--no-auto-commits",
            "--no-check-update",
            "--no-show-model-warnings",
            "--no-gitignore",
            "--add-gitignore-files",  # 13/12 (U243, U244): projets/* is git-ignored, Aider threw away 15 answers in a row without a word
            "--no-pretty",
            "--no-stream",
            "--map-tokens",
            "2048",
            "--no-suggest-shell-commands",
            "--no-detect-urls",
            "--edit-format",
            t.get("_edit_format") or f.conf.get("edit_format", "diff"),
            *(["--auto-test", "--test-cmd", " && ".join(tests)] if tests else []),
            *[f_ for f_ in t.get("fichiers", []) if "*" not in f_],
        ]
        envA = {**os.environ, "OLLAMA_API_BASE": f.ollama_url, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        verrous = (
            FB.lock_out_of_scope(d, list(t.get("fichiers", [])), f.sh) if f.conf.get("verrou_perimetre", True) else []
        )  # lot 4: U40 changed server.js every attempt
        try:
            hold = f.gate.hold(f"développeur {t['id']}") if f.gate is not None else None
            if hold is not None:
                with card_job(project=f.nom_projet, role="développeur", ticket=t["id"], title=t.get("titre"), model=modele):
                    hold.__enter__()
            try:
                c, out = run_command(cmd, d, f.conf.get("delai_dev_s", 2700), env=envA, shell=False)
            finally:
                if hold is not None:
                    hold.__exit__(None, None, None)
        except FileNotFoundError:
            c, out = 127, f"aider introuvable ({cmd[0]}) : installe Aider ou règle « aider » dans la configuration du dépôt"
        except Exception as e:
            c, out = 1, f"aider : {e}"
        finally:
            FB.unlock(verrous)
        je, js = FB.aider_tokens(out)
        from ..models import log_call

        log_call(
            f.log_calls,
            {
                "qui": f"usine:développeur {t['id']}",
                "modele": modele,
                "profil": "aider",
                "ok": c == 0,
                "erreur": None if c == 0 else f"code {c}",
                "entree": je,
                "sortie": js,
                "fin": "aider",
            },
        )
        for f_ in (".gitignore",):  # Aider adds it: not part of the ticket's work
            if f.sh(f"git diff --quiet -- {f_}", d)[0] != 0:
                f.sh(f"git checkout -- {f_}", d)
    else:
        env = {
            **os.environ,
            "ANTHROPIC_BASE_URL": f.ollama_url,
            "ANTHROPIC_AUTH_TOKEN": "ollama",
            "ANTHROPIC_API_KEY": "",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "PYTHONIOENCODING": "utf-8",
        }
        c, out = f.sh(
            f'claude -p --model {modele} --permission-mode acceptEdits --allowedTools "Read,Edit,Write,Glob,Grep,Bash" --output-format text < _usine_ordre.txt',
            d,
            timeout=f.conf.get("delai_dev_s", 2700),
            env=env,
        )
    stop.set()
    if annulees:
        f.j(ticket=t["id"], etape="garde_comfy", annulees=len(annulees))
        out += (
            f"\n[USINE] {len(annulees)} génération(s) ComfyUI lancée(s) par l'agent ont été ANNULÉES : interdit pendant le développement. "
            "Les tests GPU sont lancés par l'usine elle-même, après toi."
        )
    out = f"[modèle {modele}]\n" + out
    (f.out_dir / f"{t['id']}_essai{t.get('essais', 0)}.txt").write_text(out, encoding="utf-8")
    out = "\n".join(
        x for x in out.splitlines() if "context window" not in x and "unrecognized_model" not in x and "connectors are disabled" not in x
    )
    return c, out


# ---------------------------------------------------------------------------------------------- checks and review
def controles(f: Factory, t: dict, d: str) -> tuple[bool, str]:
    """Each check: {"cmd": "...", "gpu": false, "delai": 900}; returns (ok, text)."""
    txt, ok = [], True
    tues = FB.kill_orphan_servers()  # 11/12: an orphan test server must not answer in place of the ticket's own
    if tues:
        f.j(ticket=t["id"], etape="orphelins_tues", ports=[p for p, _ in tues])
    for c in t.get("controles", []):
        c = c if isinstance(c, dict) else {"cmd": c}
        if c.get("gpu"):
            if PM.global_for(f.home):  # 19/12: global pause: a GPU check does not start (nor count as failed)
                raise CardStopped("pause globale")
            f.liberer_gpu()
            if not f.assurer_comfy():
                txt.append("ComfyUI ne démarre pas")
                ok = False
                break
        pe_ = PE.refusals(
            [c["cmd"]], f.conf.get("permissions_orange"), f.local_bins
        )  # P3 (11/12): never a red command, nor orange without a preset rule
        if pe_:
            txt.append("PERMISSION : " + pe_[0])
            ok = False
            f.j(ticket=t["id"], etape="permission_refusee", cmd=c["cmd"][:200], detail=pe_[0][:200])
            break
        code, out = f.sh(
            c["cmd"],
            d,
            timeout=c.get("delai", 900),
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "USINE_COPIE": d},
        )
        if c.get("gpu"):
            f.liberer_comfy()
        txt.append(f"$ {c['cmd']}\n-> code {code}\n{out[-2500:]}")
        if code != 0:
            ok = False
            break
    return ok, "\n\n".join(txt)


def relecteur(f: Factory, t: dict, d: str) -> tuple[bool, str]:
    import fnmatch

    f.sh("git add -N .", d)
    diff = f.sh('git diff -- . ":(exclude)_usine_*"', d)[1]
    if not diff.strip():
        return False, "AUCUN CHANGEMENT : le développeur n'a rien modifié."
    hors = [x for x in re.findall(r"^diff --git a/(\S+)", diff, re.M) if not any(fnmatch.fnmatch(x, p) for p in t.get("fichiers", []))]
    p = (
        f.consigne("relecteur") + f"\n\n# SPEC DU TICKET\n{spec_text(t)}\n\n# DIFF\n{diff[:30000]}\n\n"
        'Les tests d\'acceptation PASSENT déjà. La syntaxe et les déclarations en double ont DÉJÀ été vérifiées sans IA (esbuild / ast) : ne les signale pas. Cite toujours fichier:ligne et le nom exact entre ` `. Réponds en JSON : {"problemes": [{"gravite": "bloquant" ou "mineur", "detail": "fichier:ligne — problème — correction"}]}. '
        '"bloquant" UNIQUEMENT pour : bug réel, spec non respectée, code existant supprimé ou dupliqué, donnée écrasée, faille de sécurité. Le style, les commentaires, les noms, le confort : "mineur".'
    )
    # FIXED GUARD (no AI): existing code deleted en masse = blocking, whatever the tests say
    sup = []
    for x in f.sh('git diff --numstat -- . ":(exclude)_usine_*"', d)[1].splitlines():
        a_, s_, f_ = (x.split("\t") + ["", "", ""])[:3]
        if (
            a_.isdigit()
            and s_.isdigit()
            and int(s_) > f.conf.get("suppression_max", 40)
            and int(s_) > 2 * int(a_)
            and not t.get("suppression_autorisee")
        ):
            sup.append(
                f"{f_} : {s_} lignes existantes supprimées pour {a_} ajoutées. Remets tout le code existant et ne change QUE ce que la spec demande (modification ciblée, pas de réécriture du fichier)."
            )
    if sup:
        return False, "\n".join(sup)
    faux = FB.simulated_result(diff, f.est_test)
    if faux:  # 12/12 (U222): no need of a model when the code admits it
        f.j(ticket=t["id"], etape="resultat_simule", lignes=faux[:5])
        return False, (
            "RÉSULTAT SIMULÉ : le code fabrique un faux résultat pour faire passer le test au lieu de faire le travail demandé. "
            "Écris le vrai traitement (appelle l'existant cité dans la spec) et retire :\n" + "\n".join(faux[:5])
        )
    gardes = [] if t.get("suppression_autorisee") else FB.removed_guards(diff, spec_text(t), f.est_test)
    if gardes:  # 14/12 (R36): the turn check and the copy of the state removed to please a test
        f.j(ticket=t["id"], etape="garde_supprimee", lignes=gardes[:5])
        return False, (
            "PROTECTION SUPPRIMÉE : ton essai retire un contrôle ou une copie que la spec ne demande pas de retirer. Remets ces lignes "
            "telles quelles et fais le travail demandé autrement :\n" + "\n".join(gardes[:5])
        )

    def lire_(x: str) -> str:
        try:
            return open(os.path.join(d, x), encoding="utf-8", errors="replace").read()
        except OSError:
            return ""

    texte_ = FB.component_as_text(diff, lire_, f.est_test)
    if texte_:  # 14/12 (U252): the component's name written on the screen instead of the component
        f.j(ticket=t["id"], etape="resultat_simule", lignes=texte_[:5])
        return False, "RÉSULTAT SIMULÉ : le nom d'un composant est écrit comme un texte à l'écran au lieu du composant :\n" + "\n".join(texte_[:5])
    r = None
    for tour in (1, 2):  # 27/11: auditor out of time when Ollama is busy -> free the card and retry the AUDIT, not the development
        try:
            r = json.loads(f.ollama(f.conf["relecteur_modele"], p, ctx=16384, json_mode=True, max_tokens=1500))
            break
        except Exception as e:
            f.j(ticket=t["id"], etape="audit_indisponible", tour=tour, erreur=str(e)[:200])
            if tour == 1:
                f.liberer_gpu()
                continue
            return False, f"AUDIT INDISPONIBLE ({e}) : rien n'est accepté sans audit, nouvel essai."
    P = [x if isinstance(x, dict) else {"gravite": "mineur", "detail": str(x)} for x in (r or {}).get("problemes", [])]
    # FIXED GUARD (lot 4, 01/12): a "bloquant" is kept only if VERIFIABLE in the code (file:line + name present);
    # empty or invented remarks -> minor (U35: « problème - correction »; 24 refusals the night of 30/11)
    for x in FB.downgrade_remarks(P, lambda det: FB.remark_is_verifiable(det, d)):
        f.j(ticket=t["id"], etape="relecture_retrogradee", detail=str(x["detail"])[:300])
    bloq = [x["detail"] for x in P if x.get("gravite") == "bloquant"] + [f"fichier hors périmètre modifié : {x}" for x in hors]
    mineurs = [x["detail"] for x in P if x.get("gravite") != "bloquant"]
    if mineurs:
        f.j(ticket=t["id"], etape="audit_mineurs", remarques=" | ".join(mineurs)[:600])
    return (not bloq), "\n".join(bloq)


def capture_ecran(f: Factory, t: dict, d: str, k: int):
    """LOT 3: REAL Playwright capture if the ticket touches a screen -> (ok, blocking problems, remarks, png); deterministic judgement."""
    fichiers_ = [str(x).replace("\\", "/") for x in t.get("fichiers", [])]
    # 14/12: static pages of a project (Règnes: regnes-deck/ui/index.html), never captured before: { "prefix/" = "page.html" }
    # a value may be { page = "index.html", build = "node x/build.mjs {sortie}" }: the page is built first, then served from {sortie}
    st_ = next((v for pref, v in (f.conf.get("ecran_statique") or {}).items() if any(x.startswith(pref) for x in fichiers_)), None)
    statique = (st_.get("page") if isinstance(st_, dict) else st_) or ""
    racine = d
    if not statique and not FB.touches_screen(fichiers_) and not t.get("capture"):
        return True, "", "", None
    if isinstance(st_, dict) and st_.get("build"):
        racine = tempfile.mkdtemp(prefix=f"usine-ecran-{t['id']}-")
        try:
            cb_, ob_ = run_command(str(st_["build"]).replace("{sortie}", racine), d, 300)[:2]
        except Exception as e:
            cb_, ob_ = 1, str(e)
        if cb_ != 0:
            return False, "construction de la page impossible avant la capture :\n" + str(ob_)[-800:], "", None
    cap = t.get("capture") or ({"page": statique} if statique else {})
    if not isinstance(cap, dict):  # some tickets carry « capture »: "nouveau/creer" (a bare page) or a sentence
        cap = {"page": cap.strip("/ ")} if isinstance(cap, str) and re.fullmatch(r"/?[\w./?=&-]+", cap.strip()) else {}
    page = cap.get("page") or ("web/index.html" if any(str(x).startswith("web/") for x in t.get("fichiers", [])) else "")
    devinee = ""
    if not page:  # 14/12: « / » for every ticket = the same /mobile picture for 60 tickets; find the page that shows the files
        try:
            page = FB.page_for_files(d, t.get("fichiers", []), f.conf) or ""
        except Exception:
            page = ""
        devinee = (
            f"page choisie d'après les fichiers du ticket : {page}"
            if page
            else "aucune page connue n'affiche les fichiers du ticket : capture de la page par défaut, elle ne montre pas forcément le changement"
        )
        page = page or f.conf.get("page_ecran_defaut", "/")
    t["_capture_page"] = page
    png = os.path.join(f.memoire(t), f"capture-essai-{k}.png")
    # the script runs FROM the working copy so that `import 'playwright'` resolves in the project's node_modules (the old
    # capture.mjs lived in the Studio repository); removed right after, never committed
    script = os.path.join(d, ".usine-capture.mjs")
    shutil.copyfile(DEFAULTS_DIR / "capture.mjs", script)
    cmd = [
        "node",
        script,
        "--racine",
        racine,
        "--page",
        page,
        "--sortie",
        png,
        "--taille",
        cap.get("taille", "390x844"),
        "--textes",
        "|".join(cap.get("textes", [])),
    ] + (["--mode", "statique"] if statique and page == statique else [])
    try:
        out = run_command(cmd, d, 240, shell=False)[1]
    except Exception as e:
        out = str(e)
    finally:
        try:
            os.remove(script)
        except OSError:
            pass
        if racine != d:
            shutil.rmtree(racine, ignore_errors=True)
    res = None
    for x in reversed(out.strip().splitlines()):
        try:
            res = json.loads(x)
            break
        except ValueError:
            continue
    ok, pb, rem = FB.judge_capture(res, png)
    if devinee:
        rem = [devinee] + rem
    return ok, "\n".join(pb), "\n".join(rem), (png if os.path.exists(png) else None)


def designer(f: Factory, t: dict, d: str, png: str | None = None) -> tuple[bool, str]:
    """Visual verdict of the designer (vision model) on the REAL capture: advisory only, never blocking alone (adjustment B)."""
    if not png:
        return True, ""
    p = (
        f.consigne("designer")
        + "\n\n# CE QUE L'ÉCRAN DOIT MONTRER\n"
        + t.get("attendu_visuel", "")
        + '\n\nRéponds en JSON : {"verdict": "ok" ou "ko", "problemes": ["..."]}'
    )
    try:
        r = json.loads(
            f.ollama(f.conf["designer_modele"], p, images=[base64.b64encode(open(png, "rb").read()).decode()], ctx=8192, json_mode=True)
        )
    except Exception as e:
        return True, f"(designer indisponible : {e})"
    return r.get("verdict") == "ok", "\n".join(r.get("problemes", []))


# ---------------------------------------------------------------------------------------------- feedback loops (14/12)
# the owner, 14/12: « un échec aux tests du ticket passe par une amélioration des règles, qui renvoie au développeur, et par une
# revue de plan, qui renvoie au plan ». Before, the plan was written once (plan.md cached) and never revisited; the only
# lessons were drawn AFTER a success (apprendre) and waited in quarantine: the next attempt learnt nothing but the raw error.
def _test_du_ticket(f: Factory, t: dict, d: str) -> tuple[str, str]:
    tc = next((m.group(1) for c in t.get("controles", []) for m in [re.search(f"({f.test_re()})", cmd_of(c))] if m), "")
    return tc, (lire(d, tc, 5000) if tc else "(pas de test)")


def ameliorer_regles(f: Factory, t: dict, d: str, retour: str, k: int) -> list[str]:
    """Tests of the ticket failed: 1 to 3 concrete rules for THIS ticket, read by the developer at the next attempt
    (« # RÈGLES APPRISES SUR CE TICKET »). Kept in the ticket (max 8, no duplicate); never blocking."""
    if not f.conf.get("ameliorer_regles", True):
        return []
    f.phase("amélioration des règles", ticket=t["id"], essai=k)
    tc, test = _test_du_ticket(f, t, d)
    deja = t.get("regles") or []
    p = (
        f.consigne("memoire_pieges")
        + f"\n\n# MISSION DU MOMENT : RÈGLES POUR LE PROCHAIN ESSAI DU TICKET {t['id']} « {t['titre']} »\n"
        + f"L'essai {k} du développeur a échoué aux tests du ticket.\n# SPEC\n{spec_text(t)[:3000]}\n"
        + f"# TEST D'ACCEPTATION ({tc}), il ne change pas\n{test}\n# ÉCHEC\n{retour[-3500:]}\n"
        + "# RÈGLES DÉJÀ DONNÉES (ne les répète pas)\n"
        + ("\n".join(f"- {x}" for x in deja) or "(aucune)")
        + "\n\nDonne 1 à 3 règles que le développeur doit respecter au prochain essai pour ne PAS refaire cette erreur. "
        "Une phrase impérative chacune, concrète et vérifiable (nom de fonction, valeur attendue par le test, fichier), sans code. "
        'JSON : {"regles": ["..."]}'
    )
    try:
        r = json.loads(f.ollama(f.conf.get("redacteur_modele") or f.conf["dev_modeles"][0], p, json_mode=True, max_tokens=700))
    except Exception as e:
        f.j(ticket=t["id"], essai=k, etape="regles", ok=False, erreur=str(e)[:200])
        return []
    vues = {x.strip().lower() for x in deja}
    nouv = [str(x).strip() for x in r.get("regles", []) if str(x).strip() and str(x).strip().lower() not in vues][:3]
    t["regles"] = (deja + nouv)[-8:]
    f.sauver(t)
    f.j(ticket=t["id"], essai=k, etape="regles", ok=True, ajoutees=len(nouv), regles=" | ".join(nouv)[:600])
    return nouv


def revue_plan(f: Factory, t: dict, d: str, retour: str, k: int) -> bool:
    """Tests failed twice since the plan was written (or last reviewed): the architect re-reads ITS plan against the test
    and the failures. If the plan is the cause, plan.md is rewritten (old one kept as plan-v<n>.md) and the developer
    follows the new one at the next attempt. At most `revues_plan_max` (2) reviews per ticket. True if the plan changed."""
    n = t.get("revues_plan", 0)
    if not f.conf.get("revue_plan", True) or n >= f.conf.get("revues_plan_max", 2):
        return False
    E = [x for x in f.tentatives(t) if x.get("echec") == "controles" and int(x.get("essai") or 0) > t.get("revue_plan_essai", 0)]
    if len(E) < 2:
        return False
    f.phase("revue de plan", ticket=t["id"], essai=k)
    fp = os.path.join(f.memoire(t), "plan.md")
    plan = open(fp, encoding="utf-8").read() if os.path.exists(fp) else (t.get("analyse") or "(aucun plan écrit)")
    tc, test = _test_du_ticket(f, t, d)
    hist = "\n".join(f"- essai {x.get('essai')} : {str(x.get('extrait', ''))[:400]}" for x in E[-4:])
    fic = "\n\n".join(f"--- {x} (état actuel) ---\n{lire(d, x, 5000)}" for x in t.get("fichiers", []) if "*" not in x)[:16000]
    mod = f.conf.get("architecte_modele") or f.conf["dev_modeles"][0]
    p = (
        f.consigne("redacteur")
        + f"\n\n# MISSION DU MOMENT : REVUE DU PLAN DU TICKET {t['id']} « {t['titre']} »\n"
        + f"Le développeur a suivi ce plan et a échoué {len(E)} fois aux tests du ticket.\n# SPEC\n{spec_text(t)[:3000]}\n"
        + f"# PLAN SUIVI\n{plan[:5000]}\n# TEST D'ACCEPTATION ({tc}), il ne change pas\n{test}\n# ÉCHECS\n{hist}\n"
        + f"# FICHIERS DU TICKET\n{fic}\n\n"
        "Le plan est-il en cause (mauvaise compréhension, étape manquante, fonction ou format différent de ce que le test attend, "
        "fichier oublié) ? Si oui, réécris-le entièrement pour que le test passe. Si le plan est juste et que c'est l'exécution qui pèche, "
        "dis-le. Si le test demande un fichier qui n'est pas dans les fichiers du ticket, dis-le dans « fichier_manquant ». "
        'JSON : {"plan_en_cause": true|false, "raison": "...", "fichier_manquant": "", "comprehension": "...", '
        '"existant_a_reutiliser": ["..."], "etapes": ["..."], "criteres": ["..."], "risques": ["..."]}'
    )
    t["revues_plan"] = n + 1
    t["revue_plan_essai"] = k
    f.sauver(t)
    try:
        r = json.loads(f.ollama(mod, p, json_mode=True, max_tokens=3000))
    except Exception as e:
        f.j(ticket=t["id"], essai=k, etape="revue_plan", ok=False, erreur=str(e)[:200])
        return False
    change = bool(r.get("plan_en_cause")) and bool(r.get("etapes"))
    if change:
        if os.path.exists(fp):
            shutil.copyfile(fp, os.path.join(f.memoire(t), f"plan-v{n + 1}.md"))
        md = (
            f"# Plan {t['id']} (architecte, {mod}, revu après l'essai {k})\n\n**Pourquoi il a changé** : {r.get('raison', '')}\n\n"
            f"**Compréhension** : {r.get('comprehension', '')}\n\n**Existant à réutiliser** :\n"
            + "\n".join(f"- {x}" for x in r.get("existant_a_reutiliser", []))
            + "\n\n**Étapes** :\n"
            + "\n".join(f"{i + 1}. {x}" for i, x in enumerate(r.get("etapes", [])))
            + "\n\n**Critères d'acceptation** :\n"
            + "\n".join(f"- {x}" for x in r.get("criteres", []))
            + "\n\n**Risques** :\n"
            + "\n".join(f"- {x}" for x in r.get("risques", []))
        )
        open(fp, "w", encoding="utf-8").write(md)
        t["plan_revise"] = True  # the developer now follows plan.md, even when the writer gave an « analyse »
        f.sauver(t)
    f.j(
        ticket=t["id"],
        essai=k,
        etape="revue_plan",
        ok=True,
        revise=change,
        raison=str(r.get("raison", ""))[:500],
        fichier_manquant=str(r.get("fichier_manquant", ""))[:200],
    )
    return change


# ---------------------------------------------------------------------------------------------- simplify and split
def simplifier(f: Factory, t: dict, d: str) -> bool:
    """Failed ticket (budget or loop): the writer rewrites a simpler spec ONCE, the acceptance test stays; True if it restarts."""
    if t.get("spec_simplifiee") or not f.conf.get("simplifier", True):
        return False
    f.phase("simplification de la spec", ticket=t["id"])
    hist = "\n".join(f"- essai {x.get('essai')} : échec {x.get('echec')} : {str(x.get('extrait', ''))[:400]}" for x in f.tentatives(t)[-6:])
    tc = next(
        (m.group(1) for c in t.get("controles", []) for m in [re.search(f"({f.test_re()})", cmd_of(c))] if m),
        "",
    )
    test = lire(d, tc, 6000) if tc else "(pas de test)"
    fic = "\n\n".join(f"--- {x} (état actuel) ---\n{lire(d, x, 6000)}" for x in t.get("fichiers", []))[:20000]
    p = (
        f.consigne("redacteur")
        + "\n\n# MISSION DU MOMENT : SIMPLIFIER UNE SPEC (le test ne change pas)\n"
        + f"Un modèle de code local a raté {t.get('essais')} fois le ticket {t['id']} « {t['titre']} ».\n# SPEC ACTUELLE\n{t['spec']}\n"
        f"# TEST D'ACCEPTATION ({tc}) — il NE CHANGE PAS, la nouvelle spec doit le faire passer\n{test}\n# ÉCHECS\n{hist}\n"
        f"# DERNIER RETOUR\n{str(t.get('dernier_retour', ''))[-2500:]}\n# FICHIERS DU TICKET\n{fic}\n\n"
        "Réécris la spec pour un petit modèle : plus courte, des étapes numérotées très concrètes, le code minimal qui fait passer le test, rien de plus. "
        "Nomme les pièges vus dans les échecs (ex. « ne redéclare pas une variable déjà déclarée : modifie-la »). Garde les mêmes fichiers. "
        'JSON : {"spec": "...", "pieges": ["..."]}'
    )
    try:
        r = json.loads(f.ollama(f.conf.get("redacteur_modele") or f.conf["dev_modeles"][0], p, json_mode=True, max_tokens=3000))
    except Exception as e:
        f.j(ticket=t["id"], etape="simplification_echec", erreur=str(e)[:200])
        return False
    spec = str(r.get("spec", "")).strip()
    if len(spec) < 80:
        f.j(ticket=t["id"], etape="simplification_echec", erreur="spec trop courte")
        return False
    pg = [str(x) for x in r.get("pieges", []) if x]
    t["spec_initiale"] = t["spec"]
    t["spec"] = spec + ("\n\nPIÈGES DÉJÀ RENCONTRÉS :\n- " + "\n- ".join(pg) if pg else "")
    for x in pg[:2]:
        f.ajouter_piege(x, t["id"] + " (simplification)")
    t["spec_simplifiee"] = True
    t["essais"] = 0
    t["duree_active_s"] = 0
    t.pop("dernier_retour", None)
    t.pop("analyse", None)
    t.pop("arbres", None)  # 12/12 (U219): the states before the simplification counted as attempts without change: blocked at the 2nd
    fp = os.path.join(f.memoire(t), "tentatives.jsonl")
    if os.path.exists(fp):
        os.replace(fp, os.path.join(f.memoire(t), "tentatives_avant_simplification.jsonl"))
    f.sauver(t)
    f.j(ticket=t["id"], etape="spec_simplifiee", spec=spec[:400])
    f.discord(f"✂️ {t['id']} : spec simplifiée après échecs, nouvelle série d'essais")
    return True


def parent_tests(f: Factory, t: dict, di: str) -> dict[str, str]:
    """Acceptance tests of a ticket that are NOT on the integration: since 11/12 they live on the ticket's branch until delivery.
    13/12 (U242, R34): the split gave the last sub-ticket the parent's checks without the file they run, so EVERY split ended
    « test introuvable »; and the model wrote the sub-tests without ever seeing the parent's test (U244: `assert callable`)."""
    out: dict[str, str] = {}
    for c in t.get("controles", []):
        m = FB.TEST_RE.search(cmd_of(c))
        tc = m.group(1) if m else ""
        if not tc or tc in out or os.path.exists(os.path.join(di, tc)):
            continue
        p = os.path.join(str(f.work_dir), t["id"], tc)
        if os.path.isfile(p):
            out[tc] = open(p, encoding="utf-8", errors="replace").read()
            continue
        code, txt = f.sh(f'git show "{f.conf["branche_prefixe"]}{t["id"]}:{tc}"', f.root)
        if code == 0 and txt.strip():
            out[tc] = txt
    return out


def redecouper(f: Factory, t: dict, d: str, L: list[dict]) -> bool:
    """Ticket failed even after simplification: the writer cuts it in 2 or 3 chained sub-tickets (each with a test that
    fails today); the original goes "decoupe". Once only, never on a sub-ticket. True if the sub-tickets are created."""
    if not f.conf.get("redecouper", True) or t.get("parent") or t.get("redecoupe"):
        return False
    di = integration(f)
    if not di:
        return False
    f.phase("redécoupage", ticket=t["id"])
    mod = f.conf.get("redacteur_modele") or f.conf["dev_modeles"][0]
    PY = f.python()
    hist = "\n".join(f"- essai {x.get('essai')} : {x.get('echec')} : {str(x.get('extrait', ''))[:300]}" for x in f.tentatives(t)[-6:])
    fic = "\n\n".join(f"--- {x} (état sur l'intégration) ---\n{lire(di, x, 6000)}" for x in t.get("fichiers", []))[:20000]
    # 09/12 (U184): the test model is the original ticket's acceptance test (it really runs the code), not an unrelated example
    tp = next((m.group(1) for c in t.get("controles", []) for m in [FB.TEST_RE.search(cmd_of(c))] if m), "")
    py_ = tp.endswith(".py") or all(
        x.endswith(".py") for x in t.get("fichiers", [])
    )  # 11/12 (U202): Python ticket -> Python sub-tests, not node
    du_parent = parent_tests(f, t, di)
    ex = (
        (
            f"(test du ticket d'origine {tp} : garde sa façon d'exécuter le code et de vérifier les valeurs ; chaque sous-test en vérifie une partie)\n"
            + (du_parent[tp][:5000] if tp in du_parent else lire(di, tp, 5000))
        )
        if tp and (tp in du_parent or os.path.isfile(os.path.join(di, tp)))
        else lire(f.root, "tests/u14_onglet.mjs", 2500)
    )
    dossier = os.path.dirname(t["fichiers"][0]) if t.get("fichiers") else "projets"
    base = (
        f.consigne("redacteur")
        + "\n\n# MISSION DU MOMENT : REDÉCOUPER UN TICKET EN SOUS-TICKETS\n"
        + f"Le ticket {t['id']} « {t['titre']} » est trop gros pour un petit modèle de code : raté même après simplification.\n# SPEC\n{t.get('spec_initiale') or t['spec']}\n"
        f"# ÉCHECS\n{hist}\n# FICHIERS DU TICKET\n{fic}\n# EXEMPLE DE TEST\n{ex}\n\n"
        "Coupe-le en 2 ou 3 sous-tickets qui s'enchaînent ; chacun : une seule chose, 1 ou 2 fichiers parmi ceux du ticket, une spec courte en étapes numérotées, "
        + (
            f"et un test d'acceptation PYTHON (lancé par le Python du venv, sans GPU ni réseau, chemin {dossier}/test_<nom>.py) "
            if py_
            else "et un test d'acceptation (node, sans GPU ni réseau) "
        )
        + "qui ÉCHOUE aujourd'hui et passera quand le sous-ticket est fait. Ensemble, ils font tout le ticket. "
        + (
            'JSON : {"sous_tickets": [{"titre": "...", "fichiers": ["..."], "spec": "...", "test_chemin": "%s", "test_contenu": "..."}]}'
            % (f"{dossier}/test_<nom>.py" if py_ else "tests/<nom>.mjs")
        )
    )
    retour = ""
    for essai in range(1, 3):
        try:
            r = json.loads(f.ollama(mod, base + retour, json_mode=True, max_tokens=6000, delai=900))
        except Exception as e:
            retour = f"\n\n# ESSAI PRÉCÉDENT : réponse illisible ({e}). JSON valide, court."
            continue
        S = [x for x in r.get("sous_tickets", []) if isinstance(x, dict)]
        pb: list[str] = []
        ecrits: list[tuple[str, dict, list[str]]] = []
        if not 2 <= len(S) <= 3:
            pb.append("2 ou 3 sous-tickets")
        for n_, x in enumerate(S, 1):
            F = [str(y).strip().replace("\\", "/").lstrip("./") for y in x.get("fichiers", [])]
            tc = str(x.get("test_chemin", "")).strip().replace("\\", "/").lstrip("./")
            if not F or any(y not in t.get("fichiers", []) for y in F):
                pb.append(f"sous-ticket {n_} : fichiers à prendre parmi {t.get('fichiers')}")
            if (
                not (f.est_test(tc) and tc.endswith(".py") == bool(py_))
                or os.path.exists(os.path.join(di, tc))
                or tc in [e_[0] for e_ in ecrits]
            ):
                pb.append(f"sous-ticket {n_} : test_chemin nouveau, au format " + f.conf.get("test_exemple", ""))
                continue
            if len(str(x.get("spec", ""))) < 60 or len(str(x.get("test_contenu", ""))) < 60:
                pb.append(f"sous-ticket {n_} : spec et test trop courts")
                continue
            ts_ = FB.static_test(x.get("test_contenu", ""), F, tc) or FB.wrong_language_test(tc, x.get("test_contenu", ""), F, di)
            if not ts_ and not py_:  # 13/12 (R04, R28, R29 came from here): existence-only test, DOM or unexported import
                ts_ = (
                    FB.existence_only_test(x.get("test_contenu", ""))
                    or FB.dom_or_unexported_import(tc, x.get("test_contenu", ""), di)
                    or FB.component_name_in_html(x.get("test_contenu", ""), FB.component_names(di, F))  # 14/12 (U252 came from here)
                )
            if py_ and not ts_:  # 12/12 (U219 came from here)
                ts_ = FB.py_test_data_problem(x.get("test_contenu", ""), F) or FB.hollow_py_test(x.get("test_contenu", ""))  # U244 to U246
            if ts_:
                pb.append(f"sous-ticket {n_} : {ts_}")
                continue
            if not py_:  # 11/12 (U198, U210 came from here): temp file in the repo, wrong relative import
                wr_ = FB.placeholder_literal_test(x.get("test_contenu", "")) or FB.test_writes_in_repo(x.get("test_contenu", ""))
                tx_, mi_ = FB.fix_test_relative_imports(tc, str(x.get("test_contenu", "")), F, di)
                x["test_contenu"] = tx_
                if wr_ or mi_:
                    pb.append(
                        f"sous-ticket {n_} : "
                        + (wr_ or "import introuvable " + ", ".join(mi_[:3]) + " (depuis tests/ : './outils_jsx.mjs', '../src/...')")
                    )
                    continue
            os.makedirs(os.path.dirname(os.path.join(di, tc)), exist_ok=True)
            open(os.path.join(di, tc), "w", encoding="utf-8").write(str(x["test_contenu"]))
            ecrits.append((tc, x, F))
            run_ = f"node {tc}" if not py_ else f'"{PY}" {tc}'
            if f.sh(f"node --check {tc}" if not py_ else f'"{PY}" -m py_compile {tc}', di, timeout=60)[0] != 0:
                pb.append(f"sous-ticket {n_} : le test ne compile pas")
            else:
                c_, o_ = f.sh(run_, di, timeout=300, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                if c_ == 0:
                    pb.append(f"sous-ticket {n_} : le test PASSE déjà, il ne vérifie rien")
                elif G.echec_environnement(o_, F):
                    pb.append(
                        f"sous-ticket {n_} : le test échoue sur un module absent ({G.echec_environnement(o_, F)}), il ne passera jamais"
                    )
        if pb:
            for tc, _, _ in ecrits:
                os.remove(os.path.join(di, tc))
            retour = "\n\n# ESSAI PRÉCÉDENT REFUSÉ, corrige :\n- " + "\n- ".join(pb)
            f.j(ticket=t["id"], etape="redecoupe_refus", essai=essai, problemes=" | ".join(pb)[:600])
            continue
        n = f.num_max()
        ids: list[str] = []
        prec = list(t.get("apres", []))
        for k_, (tc, x, F) in enumerate(ecrits):
            n += 1
            tid = f.id_ticket(n)
            ids.append(tid)
            herites = []
            if k_ == len(ecrits) - 1:  # the last one is also judged by the parent's test: it must be on its branch
                for tc_, txt_ in du_parent.items():
                    os.makedirs(os.path.dirname(os.path.join(di, tc_)) or di, exist_ok=True)
                    open(os.path.join(di, tc_), "w", encoding="utf-8", newline="\n").write(txt_)
                    herites.append(tc_)
            test_sur_branche(
                f, tid, [tc, *herites], di, f"Test du sous-ticket {tid} de {t['id']} (redécoupage, {mod})"
            )  # 11/12: on the sub-ticket's branch
            ctl = [f"node {tc}" if not py_ else f'"{PY}" {tc}'] + f.controle_build(tid, F)
            if k_ == len(ecrits) - 1:  # the last sub-ticket must also pass the original's checks (else U57: green sub-tests, broken screen)
                ctl += [c for c in t.get("controles", []) if c not in ctl and "vite build" not in cmd_of(c)]
            f.new_ticket(
                {
                    "id": tid,
                    "titre": f"{t['id']}.{k_ + 1} " + str(x.get("titre", ""))[:100],
                    "priorite": t.get("priorite", 3),
                    "fusion": t.get("fusion", "a_valider"),
                    "statut": "a_faire",
                    "essais": 0,
                    "apres": prec,
                    "fichiers": F,
                    "spec": str(x["spec"]),
                    "controles": ctl,
                    "origine": t.get("origine"),
                    "parent": t["id"],
                    "auteur": f"redécoupage {mod}",
                    "fini_item": bool(t.get("fini_item")) and k_ == len(ecrits) - 1,
                    "increment": t.get("increment"),
                }
            )
            prec = [tid]
        for x in f.tickets():  # re-read from disk; those waiting for the original now wait for the last sub-ticket
            if t["id"] in x.get("apres", []) and x["id"] not in ids:
                x["apres"] = [ids[-1] if a == t["id"] else a for a in x["apres"]]
                f.sauver(x)
        t["statut"] = "decoupe"
        t["redecoupe"] = ids
        t["fini_item"] = False
        f.sauver(t)
        f.j(ticket=t["id"], statut="decoupe", sous_tickets=ids)
        f.discord(f"🔪 {t['id']} redécoupé en {', '.join(ids)} après échecs")
        return True
    f.j(ticket=t["id"], etape="redecoupe_abandon")
    return False


# ---------------------------------------------------------------------------------------------- TEST JUDGE (09/12, the owner's request)
# Root cause of the U188/U189 blocks: the acceptance test is written by a local AI and is NEVER checked against a correct
# implementation (we only check that it fails today). When it is wrong, the developer cannot succeed. As soon as the same
# check error comes back twice, ANOTHER model confronts each failing assertion with the spec and the plan; if it judges the
# test wrong, it corrects it, and the correction is adopted only if PROVED without AI:
#   (1) it compiles; (2) it still fails on the integration (it still tests the feature); (3) it keeps at least as many
#   assertions; (4) on the ticket's code, its failures are a STRICT subset of the failures before.
def garde_fous_juge(f: Factory, test: str, nouveau: str, avant: set[str], t: dict) -> tuple[list[str], list[tuple[str, str]]]:
    """09/12 (the owner: « attention à ne pas devenir trop permissif »): the judge's correction may only touch assertions that
    were failing. Returns (refusals, changes[(old, new)])."""
    ok0, reste0 = G.assertions(test)
    ok1, reste1 = G.assertions(nouveau)
    refus = []
    if reste0 != reste1:
        refus.append("a modifié autre chose que des assertions (données, rendu, imports) : interdit")
    if len(ok1) != len(ok0):
        refus.append(f"{len(ok0)} assertions avant, {len(ok1)} après : il faut garder exactement les mêmes")
    ch = [(x, y) for x, y in zip(ok0, ok1, strict=False) if x != y]
    for x, _ in ch:
        if not G.echoue(x, avant):
            refus.append("a modifié une assertion qui passait : " + x[:120])
    if len(ch) > max(1, len(avant)):
        refus.append("plus d'assertions modifiées que d'assertions en échec")
    if ch and not refus:  # third opinion, other model: does each changed assertion still require what the spec asks?
        q = (
            f"# SPEC\n{t.get('spec', '')[:5000]}\n\n# ASSERTIONS MODIFIÉES (avant -> après)\n"
            + "\n".join(f"- AVANT : {x}\n  APRÈS : {y}" for x, y in ch)
            + "\n\nPour chaque assertion : la version APRÈS vérifie-t-elle toujours une exigence de la spec, aussi fort qu'avant (pas plus vague, pas supprimée) ? "
            'JSON : {"fidele": true | false, "pourquoi": "..."}'
        )
        try:
            v = json.loads(f.ollama(f.conf.get("relecteur_modele", "qwen2.5-coder:14b"), q, json_mode=True, max_tokens=800))
            if v.get("fidele") is not True:
                refus.append("relecteur : correction pas fidèle à la spec (" + str(v.get("pourquoi", ""))[:200] + ")")
        except Exception as e:
            refus.append(f"relecteur indisponible ({e}) : par prudence, correction refusée")
    return refus, ch


def juger_test(f: Factory, t: dict, d: str, retour: str) -> bool:
    tests = [cmd_of(c) for c in t.get("controles", [])]
    tests = [c.split()[1] for c in tests if c.startswith("node tests/") and len(c.split()) == 2]
    di = integration(f)
    if not tests or not di:
        return False
    mod = f.conf.get("juge_test_modele", "qwen3-coder:30b")
    f.phase("juge du test", ticket=t["id"])
    plan = ""
    plan_f = f.home / "plans" / f"{t.get('origine')}.md"
    if t.get("origine") and plan_f.exists():
        plan = plan_f.read_text(encoding="utf-8")[:9000]
    for tc in tests:
        fp = os.path.join(d, tc)
        if not os.path.exists(fp):
            continue
        c0, o0 = f.sh(f"node {tc}", d, timeout=300)
        if c0 == 0:
            continue
        avant = G.echecs_test(o0)
        test = open(fp, encoding="utf-8").read()
        diff = f.sh("git diff HEAD -- " + " ".join(t.get("fichiers", [])), d)[1][-9000:]
        contexte = (
            (
                "Ce test PASSAIT ; il est rouge sur l'intégration depuis un changement. Historique du test et du code :\n"
                + f.sh(
                    f'git log --format="%h %ad %an : %s" --date=short -6 -- "{tc}" ' + " ".join(f'"{x}"' for x in t.get("fichiers", [])), di
                )[1][-1500:]
                + "\nSi the owner (ou un ticket livré) a changé volontairement le comportement APRÈS le test, le test est périmé : corrige seulement les valeurs attendues devenues fausses.\n"
            )
            if t.get("reparation_de")
            else "Ce test n'a JAMAIS été vérifié contre une implémentation correcte.\n"
        )
        p = (
            f"Un test d'acceptation échoue, et le développeur n'arrive pas à le faire passer. {contexte}"
            "Ton travail : dire, pour CHAQUE assertion en échec, si c'est le TEST qui est faux ou le CODE.\n"
            "Une assertion du test est fausse si : elle contredit la spec ou le plan ; elle est impossible à satisfaire (ex. un attribut `style` écrit comme l'objet JSX alors que React rend `font-size:48px;...`, un ordre d'attributs imposé) ; "
            "elle oublie des données que le test fournit lui-même (un élément du jeu de données absent de la liste attendue) ; elle exige un état sans l'avoir créé (bouton « principal » alors que le filtre est vide).\n\n"
            f"# SPEC DU TICKET {t['id']}\n{t.get('spec', '')[:6000]}\n\n# PLAN\n{plan}\n\n# TEST ({tc})\n{test[:12000]}\n\n# SORTIE DU TEST SUR LE CODE DU TICKET\n{o0[-3000:]}\n\n# CODE DU TICKET (diff)\n{diff}\n\n"
            'JSON : {"coupable": "test" | "code" | "les_deux", "raisons": ["assertion « ... » : pourquoi"], "test_corrige": "contenu COMPLET du test, en corrigeant SEULEMENT les assertions fausses (vide si coupable = code)"}'
        )
        try:
            r = json.loads(f.ollama(mod, p, ctx=32768, json_mode=True, max_tokens=12000, delai=1200))
        except Exception as e:
            f.j(ticket=t["id"], etape="juge_test_erreur", erreur=str(e)[:200])
            continue
        verdict = r.get("coupable")
        raisons = [str(x) for x in r.get("raisons", [])][:8]
        nouveau = str(r.get("test_corrige") or "")
        f.j(ticket=t["id"], etape="juge_test", test=tc, modele=mod, verdict=verdict, raisons=" | ".join(raisons)[:800])
        if verdict not in ("test", "les_deux") or len(nouveau) < 80:
            continue
        preuve: list[str] = []
        changements: list[tuple[str, str]] = []
        apres: set[str] = set()
        c1 = 1
        tmp = os.path.join(di, tc + ".juge.mjs")
        open(tmp, "w", encoding="utf-8").write(nouveau)
        try:
            if f.sh(f"node --check {tc}.juge.mjs", di, timeout=60)[0] != 0:
                preuve.append("ne compile pas")
            elif t.get(
                "reparation_de"
            ):  # red test of the integration: stale only if the code changed AFTER the test, and the corrected test passes on the integration as is
                if f.sh(f"node {tc}.juge.mjs", di, timeout=300)[0] != 0:
                    preuve.append("le test corrigé échoue encore sur l'intégration")

                def dt(*fs):
                    return int(f.sh("git log -1 --format=%ct -- " + " ".join(f'"{x}"' for x in fs), di)[1].strip() or "0")

                # 11/12 (U209): code and test changed in the SAME human commit (the owner updated only part of the test) = test possibly stale
                meme_ = dt(*t.get("fichiers", [])) == dt(tc) and not re.search(
                    r"(?i)usine|redacteur|rédacteur", f.sh("git log -1 --format=%s -- " + f'"{tc}"', di)[1]
                )
                if dt(*t.get("fichiers", [])) < dt(tc) or (dt(*t.get("fichiers", [])) == dt(tc) and not meme_):
                    preuve.append("le code n'a pas changé depuis le test : c'est le code qu'il faut réparer")
            elif f.sh(f"node {tc}.juge.mjs", di, timeout=300)[0] == 0:
                preuve.append("passe sur l'intégration sans le ticket : ne teste plus la fonction")
            if nouveau.count("ok(") < test.count("ok("):
                preuve.append("moins d'assertions qu'avant")
            gf, changements = garde_fous_juge(f, test, nouveau, avant, t)
            preuve += gf
            open(os.path.join(d, tc + ".juge.mjs"), "w", encoding="utf-8").write(nouveau)
            c1, o1 = f.sh(f"node {tc}.juge.mjs", d, timeout=300)
            os.remove(os.path.join(d, tc + ".juge.mjs"))
            apres = set() if c1 == 0 else G.echecs_test(o1)
            if c1 != 0 and not (apres < avant):
                preuve.append("sur le code du ticket, ses échecs ne sont pas un sous-ensemble strict des échecs d'avant")
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        if preuve:
            t["test_suspect"] = {"test": tc, "verdict": verdict, "raisons": raisons, "correction_refusee": preuve}
            f.sauver(t)
            f.j(ticket=t["id"], etape="juge_test_non_prouve", test=tc, refus=preuve)
            f.discord(
                f"🧑‍⚖️ {t['id']} : le juge pense que le test {tc} est faux ({'; '.join(raisons)[:300]}), correction non prouvée ({'; '.join(preuve)}) : le superviseur tranche"
            )
            continue
        # adopted: integration (commit) or the ticket's branch; lesson added to the writer's sheet
        msg = f"{t['id']} : test {tc} corrigé par le juge du test ({mod}), correction prouvée"
        if f.sh(f'git ls-files --error-unmatch "{tc}"', di)[0] == 0:  # test already on the integration (repair ticket): corrected there
            open(os.path.join(di, tc), "w", encoding="utf-8").write(nouveau)
            f.sh(f'git add -- "{tc}"', di)
            f.sh(f'git commit -q -m "{msg}" -- "{tc}"', di)
        else:  # 11/12: test of a ticket not yet delivered: it lives on the ticket's branch, corrected there (the integration stays green)
            open(os.path.join(d, tc), "w", encoding="utf-8").write(nouveau)
            f.sh(f'git add -- "{tc}"', d)
            f.sh(f'git commit -q -m "{msg}" -- "{tc}"', d)
        with open(f.mem_dir / "tests_corriges.md", "a", encoding="utf-8") as fa:  # audit trail: every test changed, line by line
            fa.write(
                f"\n## {time.strftime('%d/%m %H:%M')} {t['id']} — {tc} (juge {mod}, commit d'intégration)\nRaisons : "
                + " ; ".join(raisons)[:800]
                + "\n"
                + "".join(f"- avant : `{x}`\n  après : `{y}`\n" for x, y in changements)
            )
        t["test_corrige_par_juge"] = {"test": tc, "changements": [[x, y] for x, y in changements], "raisons": raisons}
        f.sauver(t)
        red = f.consignes_dir / "redacteur.md"
        if red.exists() and str(red).startswith(str(f.home)):  # the lesson goes to the project's own sheets, never to the shipped defaults
            with open(red, "a", encoding="utf-8") as fc:
                fc.write(
                    f"\n- {time.strftime('%d/%m')} test faux de {t['id']} ({tc}), corrigé par le juge : " + " ; ".join(raisons)[:600] + "\n"
                )
        f.j(ticket=t["id"], etape="juge_test_corrige", test=tc, echecs_avant=len(avant), echecs_apres=len(apres))
        f.discord(
            f"🧑‍⚖️ {t['id']} : test {tc} faux, corrigé et prouvé par le juge ({len(avant)} → {len(apres)} échec(s) sur le code du ticket)"
        )
        if t.get("reparation_de") and c1 == 0:
            t["repare_par_juge"] = True
            f.sauver(t)
        return True
    return False


def fichiers_reparation(f: Factory, tc: str, di: str) -> list[str]:
    """Code files a repair ticket may touch for test `tc`: what it imports; for a test that goes through server.js, the modules declaring its /api routes."""
    txt = open(os.path.join(di, tc), encoding="utf-8").read()
    F = FB.files_of_test(tc, txt, di)
    for r in sorted(set(re.findall(r"/api/([\w-]+)", txt)))[:6]:
        for x in f.sh(f'git grep -l -e "/api/{r}" -- "*.js"', di)[1].split():
            x = x.strip().replace("\\", "/")
            if "/" not in x and x not in F and x != "server.js":
                F.append(x)
    return F
