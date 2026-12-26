"""Writer and planner of the repository factory (port of usine.py: backlog, echecs_red, increment_suivant, item_fini,
deps_ok, a_decouper, rediger, mots_cles, recherche, verifier_plan, a_planifier, relire_plan, planifier).

While the backlog holds validated items, the queue never stays empty: the PLANNER writes a cutting plan
(<home>/plans/<item>.md, "## Incrément n" sections, checked without AI then reviewed by another model), the WRITER turns
the next increment into ONE ticket + its acceptance test that fails today (checked without AI, run, audited by another
model), committed on the ticket's branch. Prompts and refusals are verbatim.

Studio-specific values of the old code became settings with the old values as defaults: backlog, app, exclus,
exemples_tickets, recherche_chemins, fichiers_redacteur, fichiers_planificateur, claude_md.
"""

from __future__ import annotations

import glob
import json
import os
import re
import time
import unicodedata
from collections import Counter

from .. import flows as FL
from ..quality import checks as FB
from ..quality import permissions as PE
from . import guards as G
from . import outillage as OU
from . import writer_lessons as WL
from . import writer_reliability as WR
from .factory import Factory
from .roles import lire
from .workspace import integration, test_sur_branche

PRIO = {"haute": 1, "moyenne": 2, "basse": 3}
WRITER_DEFAULTS = {
    "backlog": r"<WORKDIR>\backlog.json",
    "app": "creation-studio",
    "exclus": [],
    "plan_requis": True,
    "redacteur": True,
    "planificateur": True,
    "planificateur_modele": "qwen3-coder:30b",
    "planificateur_think": "high",
    "relire_plans": True,
    "exemples_tickets": [
        "agents/usine/tickets/U14.json",
        "tests/u14_onglet.mjs",
        "agents/usine/tickets/U13.json",
        "projets/3d/test_style_photo.py",
    ],
    "recherche_chemins": ["src", "projets", "server.js", "config.js", "figurines.js", "docs", "CLAUDE.md"],
    "fichiers_redacteur": r"^(agents/|data/|docs/|node_modules/)|\.(png|jpg|jpeg|webp|glb|fbx|blend|mp4|wav|safetensors)$",
    "fichiers_planificateur": r"^(src/|projets/(3d|comfy|anim|figurines)/[^/]+\.(py|js|json|md)$|tests/|[^/]+\.(js|mjs)$|docs/)",
    "claude_md": "CLAUDE.md",
}


def C(f: Factory, k: str):
    return f.conf.get(k, WRITER_DEFAULTS.get(k))


def red_dir(f: Factory) -> str:
    d = str(f.mem_dir / "_redacteur")
    os.makedirs(d, exist_ok=True)
    return d


def plans_dir(f: Factory) -> str:
    d = str(f.home / "plans")
    os.makedirs(d, exist_ok=True)
    return d


def backlog(f: Factory) -> list[dict]:
    """The shared backlog file, plus what the application sent to the factory itself (usine/flows.py)."""
    home = FL.platform_home(f.home)
    sent = FL.app_items(home, C(f, "app")) if home else []
    try:
        b = json.load(open(C(f, "backlog"), encoding="utf-8-sig"))
        return (b.get("items", []) if isinstance(b, dict) else b) + sent
    except Exception as e:
        f.j(etape="backlog_illisible", erreur=str(e)[:200])
        return sent


def echecs_red(f: Factory) -> dict:
    p = os.path.join(red_dir(f), "echecs.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}


def save_echecs(f: Factory, E: dict) -> None:
    json.dump(E, open(os.path.join(red_dir(f), "echecs.json"), "w", encoding="utf-8"))


def increment_suivant(f: Factory, i: dict, T: list[dict]):
    """Cutting plan (plans/<id>.md, "## Incrément n" sections): (n, text, total, plan) of the next increment, or None."""
    p = os.path.join(plans_dir(f), i["id"] + ".md")
    if not os.path.exists(p):
        return None
    plan = open(p, encoding="utf-8").read()
    incs = {int(n): x for n, x in re.findall(r"(?ms)^## Incrément (\d+)([^\n]*\n.*?)(?=^## |\Z)", plan)}

    def livre(t):
        return t.get("statut") == "fait" or (t.get("statut") == "a_valider" and t.get("integre"))

    # a split ticket counts as ONE increment, delivered when its last sub-ticket is; sub-tickets do not count
    n = (
        len(
            [
                t
                for t in T
                if not t.get("parent")
                and (livre(t) or (t.get("statut") == "decoupe" and any(x["id"] == t["redecoupe"][-1] and livre(x) for x in T)))
            ]
        )
        + 1
    )
    if n in incs and "(Opus)" in incs[n].splitlines()[0]:
        return None  # increment reserved for the supervisor (deployment, GPU check)
    return (n, incs[n], max(incs), plan) if n in incs else None


def item_fini(iid: str, L: list[dict]) -> bool:
    """Backlog item delivered: a "last increment" ticket done or integrated."""
    return any(
        t.get("origine") == iid
        and t.get("fini_item")
        and (t.get("statut") == "fait" or (t.get("statut") == "a_valider" and t.get("integre")))
        for t in L
    )


def deps_ok(i: dict, L: list[dict]) -> bool:
    """The backlog items listed in "apres" are delivered (otherwise not yet)."""
    return all(item_fini(x, L) for x in i.get("apres", []))


def _eligible(f: Factory, i: dict) -> bool:
    return (
        i.get("app") == C(f, "app")
        and i.get("statut") in ("valide", "en_cours")
        and i["id"] not in (C(f, "exclus") or [])
        and i.get("circuit", "legacy") != "platform"  # owned by the platform (backlog bridge): never picked up here
    )


def a_decouper(f: Factory, L: list[dict]) -> list[tuple[dict, list[dict]]]:
    """Validated items of the app, not finished, without a ticket in progress or blocked; highest priority first."""
    E = echecs_red(f)
    out = []
    for i in backlog(f):
        if not _eligible(f, i):
            continue
        if E.get(i["id"], 0) >= 2:
            continue  # two failed writings: the supervisor looks
        if not deps_ok(i, L):
            continue  # one step after the other
        T = [t for t in L if t.get("origine") == i["id"]]
        if any(
            # 13/12 (E173, T042): a last-increment ticket that was ABANDONED closed the item for ever
            (t.get("fini_item") and t.get("statut") != "abandonne")
            or t.get("statut") in ("a_faire", "bloque") or (t.get("statut") == "a_valider" and not t.get("integre"))
            for t in T
        ):
            continue
        if C(f, "plan_requis") and not increment_suivant(f, i, T):
            continue  # no cutting plan (or plan exhausted): a small model does not cut alone
        out.append((PRIO.get(i.get("priorite"), 3), i["id"], i, T))
    out.sort(key=lambda x: (x[0], x[1]))
    return [(i, T) for _, _, i, T in out]


def _exemple_test(f: Factory, di: str, configures: list[str], test_chemin: str, limite: int = 2500) -> str:
    """A VALID test of the repo to show the writer after the same guard refusal twice (16/12). The configured examples
    (`exemples_tests`) come first; otherwise the most recent test of the same language already on the integration branch.
    Returns '' when there is none: the refusal text alone is then all the writer gets, as before."""
    ext = os.path.splitext(test_chemin or "")[1] or ".mjs"
    candidats = [x for x in configures if x.endswith(ext)] or list(configures)
    if not candidats and di:
        try:
            tracked = f.sh("git ls-files", di)[1].splitlines()
        except Exception:
            tracked = []
        candidats = sorted((x for x in tracked if x.endswith(ext) and "test" in os.path.basename(x).lower()), reverse=True)[:1]
    for rel in candidats:
        texte = lire(di or f.root, rel, limite)
        if texte and texte.strip():
            return f"--- {rel} ---\n{texte}"
    return ""


LISTE_MAX_CHARS = 9000
TESTS_MONTRES = 25


def liste_depot(files: list[str]) -> list[str]:
    """The repo listing of the writer's prompt. 16/12 (E078): 700 files, 617 of them tests, made a 23 000 token prompt that
    the model needed ten minutes to read, and every call timed out. The code comes first and whole, then a few of the
    latest tests (names to copy), within a fixed size."""
    tests = [x for x in files if x.startswith("tests/")]
    out = [x for x in files if not x.startswith("tests/")] + tests[-TESTS_MONTRES:]
    size, kept = 0, []
    for x in out:
        size += len(x) + 1
        if size > LISTE_MAX_CHARS:
            break
        kept.append(x)
    return kept


def _load_lessons(path) -> dict:
    """The writer's lessons of this project (a small JSON file), or an empty store. A damaged file is replaced, never fatal."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("causes"), dict) else WL.new_store()
    except (OSError, ValueError):
        return WL.new_store()


def _save_lessons(path, store: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)  # written whole or not at all: a crash never leaves half a file
    except OSError:
        pass  # a lesson lost is a lesson lost, never a failed ticket


def _show_lessons(store: dict, cause: str, shown_by_cause: dict[str, list[str]]) -> str:
    """The lessons of this refusal's cause that were not already shown in this series, as a block for the next try."""
    already = set(shown_by_cause.get(cause, []))
    fresh = [x for x in WL.lessons_for(store, cause, WL.SHOW + len(already)) if x["text"] not in already][: WL.SHOW]
    if not fresh:
        return ""
    WL.mark_shown(store, cause, fresh)
    shown_by_cause.setdefault(cause, []).extend(x["text"] for x in fresh)
    return WL.render(fresh)


def _learn_from_success(f: Factory, store: dict, path, reasons: list[tuple[str, str]], shown_by_cause: dict[str, list[str]], item: str) -> int:
    """A ticket was accepted after refusals: credit the lessons that were shown, learn the new ones, drop the dead ones, save."""
    credited = WL.mark_success(store, shown_by_cause) if shown_by_cause else 0
    at = time.strftime("%Y-%m-%d %H:%M:%S")
    learned = sum(1 for cause, text in WL.lesson_from_refusals(reasons) if WL.learn(store, cause, text, item, at))
    dropped = WL.prune(store)
    if learned or credited or dropped:
        _save_lessons(path, store)
        f.j(etape="redacteur_lecons", item=item, apprises=learned, creditees=credited, retirees=dropped)
    return learned


def rediger(f: Factory, L: list[dict]) -> bool:
    """Writes ONE ticket (spec + acceptance test failing today) for the highest validated item; True if a ticket is ready."""
    Cs = a_decouper(f, L)
    if not Cs:
        return False
    di = integration(f)
    if not di:
        return False
    i, T = Cs[0]
    RED = red_dir(f)
    mod = f.conf.get("redacteur_modele") or f.conf["dev_modeles"][0]
    PY = f.python()
    n_inc, txt_inc, tot_inc, plan = increment_suivant(f, i, T) or (1, "", 1, "")
    test_plan = (re.findall(r"Test : `([^`]+)`", txt_inc) or [""])[0]
    f.phase(f"rédacteur ({i['id']})")
    fl = liste_depot([x for x in f.sh("git ls-files", di)[1].splitlines() if x and not re.search(C(f, "fichiers_redacteur"), x)])
    hist = (
        "\n".join(f"- {t['id']} [{t.get('statut')}] {t['titre']} : {str(t.get('spec'))[:500]}" for t in T)
        or "(aucun : c'est le premier incrément)"
    )
    ex = "\n\n".join(f"--- {n} ---\n{lire(f.root, n, 3500)}" for n in C(f, "exemples_tickets"))
    base = (
        f.consigne("redacteur")
        + f"\n\n# ÉLÉMENT DU BACKLOG À DÉCOUPER\n{i['id']} (priorité {i.get('priorite')}) : {i['titre']}\n{i.get('resume', '')}\n"
        + (f"Critères : {i.get('criteres_acceptation')}\n" if i.get("criteres_acceptation") else "")
        + (
            f"\n# PLAN DE DÉCOUPE (écrit par Opus, fait foi : noms de fichiers, de fonctions et valeurs attendues)\n{plan}\n\n# TU ÉCRIS LE TICKET DE L'INCRÉMENT {n_inc} UNIQUEMENT\n{txt_inc}\n"
            if plan
            else ""
        )
        + f"\n# TICKETS DÉJÀ ÉCRITS POUR CET ÉLÉMENT\n{hist}\n\n# EXEMPLES DE BONS TICKETS (format)\n{ex}\n\n"
        + "# EXTRAIT DE CLAUDE.md\n"
        + lire(f.root, C(f, "claude_md"), 3000)
        + "\n\n# FICHIERS DU DÉPÔT\n"
        + "\n".join(fl)
    )
    # 16/12: the test is filled into a ready skeleton (built by code) instead of written from a blank page
    squelette = OU.modele_test(di, test_plan or C(f, "test_exemple").replace("<nom>", "x").split(" ou ")[0]) if C(f, "modele_test") is not False else ""
    retour = ""
    brut = ""
    causes: list[str] = []  # cause of every refusal of this series of attempts (16/12: an abandon used to say nothing)
    reasons: list[tuple[str, str]] = []  # (cause, exact reason) of every refusal: what a later success will teach (16/12)
    lessons_path = f.mem_dir / "lecons_redacteur.json"
    lessons = _load_lessons(lessons_path)
    shown_by_cause: dict[str, list[str]] = {}  # the lessons shown during THIS series, to credit them when it ends well
    out_tokens = 16000  # answer budget of phase 2: lowered after a cut or looping answer, never raised
    exemples = [str(x) for x in (f.conf.get("exemples_tests") or [])]
    for essai in range(1, 4):
        try:
            an = json.loads(
                f.ollama(
                    mod,
                    base
                    + retour
                    + '\n\nPHASE 1 - ANALYSE ARCHITECTURALE (voir ta fiche) : quels fichiers lire (6 au plus), quel existant réutiliser, quelles étapes, quels risques ? JSON : {"lire": ["chemin", ...], "existant_a_reutiliser": ["..."], "etapes": ["..."], "risques": ["..."]}',
                    ctx=32768,
                    json_mode=True,
                    max_tokens=6000,
                    think="low",
                    schema="red_phase1",
                )
            )
            lus = [x for x in an.get("lire", []) if isinstance(x, str)][:6]
            analyse = (
                "**Existant à réutiliser** :\n"
                + "\n".join(f"- {x}" for x in an.get("existant_a_reutiliser", []))
                + "\n\n**Étapes** :\n"
                + "\n".join(f"{k + 1}. {x}" for k, x in enumerate(an.get("etapes", [])))
                + "\n\n**Risques** :\n"
                + "\n".join(f"- {x}" for x in an.get("risques", []))
            )
            ctx = "\n\n".join(f"--- {x} ---\n{lire(di, x, 9000)}" for x in lus)[:40000]
            consigne2 = (
                '\n\nPHASE 2 - RÉDACTION DU TICKET : écris le ticket. JSON à plat (les clés directement à la racine, pas sous "ticket") : {"faisable": true, "raison": "", "titre": "...", "fichiers": ["..."], "spec": "...", "test_chemin": "'
                + C(f, "test_exemple").replace("<nom>", "x").replace("<dossier>", "dossier")
                + '", "test_contenu": "...", "fini_item": false}'
            )
            head = "\n\n# CONTENU DES FICHIERS LUS\n"
            deja = OU.inventaire(di, lus, 2000)
            outils = (f"\n\n# FONCTIONS DÉJÀ LÀ (liste faite par le code : réutilise-les, teste celles-là)\n{deja}" if deja else "") + (
                f"\n\n# MODÈLE DU TEST (test_contenu = ce squelette, les <...> remplacés ; garde sa forme)\n{squelette}" if squelette else ""
            )
            tail = outils + "\n\n# TON ANALYSE ARCHITECTURALE (PHASE 1)\n" + analyse + retour + consigne2
            # 16/12: the prompt is bounded BEFORE the call (46 refusals « prompt longer than the context »): the listing of the
            # repo sits in `base` and is kept; the files read give the room back; the instructions and the plan are never cut.
            fit = WR.fit_prompt(
                {"fixed": base + head + tail, "files_read": ctx, "repo_files": ""},
                WR.prompt_budget_chars(32768, out_tokens),
            )
            if len(fit["files_read"]) < len(ctx):
                f.j(etape="redacteur_prompt_reduit", item=i["id"], essai=essai, avant=len(ctx), apres=len(fit["files_read"]))
            ctx = fit["files_read"]
            p2 = base + head + ctx + tail
            brut = f.ollama(mod, p2, ctx=32768, json_mode=True, max_tokens=out_tokens, delai=900, schema="red_phase2")
            r = FB.unwrap(json.loads(brut))
            if FB.is_phase1_answer(r):  # 09/12 evening: phase-1 shaped answer -> ask phase 2 again at once (without losing the attempt)
                f.j(etape="redacteur_phase1_redemande", item=i["id"], essai=essai)
                brut = f.ollama(
                    mod,
                    p2
                    + '\n\nATTENTION : la PHASE 1 (lire / etapes / risques) est TERMINÉE. Ne la renvoie pas. Réponds UNIQUEMENT avec le ticket : les clés "titre", "fichiers", "spec", "test_chemin", "test_contenu".',
                    ctx=32768,
                    json_mode=True,
                    max_tokens=out_tokens,
                    delai=900,
                    schema="red_phase2",
                )
                r = FB.unwrap(json.loads(brut))
        except Exception as e:
            cause = WR.refusal_cause(str(e))
            causes.append(cause)
            reasons.append((cause, f"réponse illisible : {str(e)[:160]}"))
            out_tokens = WR.next_max_tokens(out_tokens, cause)  # a bigger budget only lets a looping model loop longer
            conseil = WR.advice_for(cause)
            retour = f"\n\n# ESSAI PRÉCÉDENT : réponse illisible ({e}). " + (conseil or "Réponds en JSON valide, court.")
            retour += _show_lessons(lessons, cause, shown_by_cause)
            f.j(etape="redacteur_refus", item=i["id"], essai=essai, cause=cause, problemes=f"reponse illisible ou coupee : {str(e)[:160]}")
            continue
        if r.get("faisable") is False:
            f.j(etape="redacteur_infaisable", item=i["id"], raison=str(r.get("raison"))[:300])
            break
        tc = str(r.get("test_chemin", "")).strip().replace("\\", "/").lstrip("./")
        tc = test_plan or tc  # test path: imposed by the plan (deterministic, not guessed)
        F = [x.strip().replace("\\", "/").lstrip("./") for x in r.get("fichiers", []) if isinstance(x, str)]
        F = [x for x in F if x != tc]
        tx = str(r.get("test_contenu", ""))
        if not F and FB.plan_files(txt_inc):
            F = FB.plan_files(txt_inc)  # 09/12 (T037: 6 refusals "1 à 4 fichiers" with an empty list): imposed by the plan, like the test
        F = FB.files_matching_plan(
            F, txt_inc
        )  # 09/12 evening (E006, T035): a file beyond the plan is removed instead of refusing the ticket
        pb = []
        if tc.endswith(".py"):
            tx_ = FB.fix_digit_folder_imports(tx)  # 16/12 (E005)
            if tx_ != tx:
                f.j(etape="redacteur_test_repare", item=i["id"], reparations=["import d'un dossier commençant par un chiffre"])
                tx = tx_
        ts_ = FB.static_test(tx, F, tc)
        if ts_:
            pb.append(ts_)
        ml_ = FB.wrong_language_test(tc, tx, F, di)  # 11/12 (U202): node test for Python, or import of a script that runs
        if ml_:
            pb.append(ml_)
        mp_ = FB.missing_packages(tx, di) if di and tc.endswith((".mjs", ".js")) else []  # 11/12 (U194): `supertest`, never installed
        if mp_:
            pb.append(
                "le test importe un module ABSENT du projet ("
                + ", ".join(mp_)
                + ") : il mourra avant de tester quoi que ce soit. N'utilise que node:… (node:assert, node:fs…), fetch, "
                "et pour lancer server.js tests/aide_serveur.mjs (demarrerServeur) ; jamais supertest, jest, mocha, chai"
            )
        hd_ = FB.paths_outside_repo(tx)  # 11/12 (U205): data read outside the repo, deleted one day -> red test nobody can repair
        if hd_:
            pb.append(
                "le test lit des fichiers HORS du dépôt ("
                + ", ".join(hd_[:3])
                + ") : mets la donnée dans tests/fixtures/ (versionnée) et lis-la avec new URL('./fixtures/...', import.meta.url)"
            )
        ex_ = FB.existence_only_test(tx)  # 13/12 (R27-R29): a test that only checks that the card exists passes with no effect at all
        if ex_:
            pb.append(ex_)
        cn_ = FB.component_name_in_html(tx, FB.component_names(di, F))  # 14/12 (U252): the name of a component is never in the page
        if cn_:
            pb.append(cn_)
        py_ = FB.python_imported_by_node_test(tc, tx, F)  # 13/12 (U126, U202): node cannot import a Python module
        if py_:
            pb.append(py_)
        if tc.endswith(".mjs"):
            di_ = FB.dom_or_unexported_import(tc, tx, di) if di else ""  # 13/12 (R04): `scard` imported from a UI file that exports nothing
            if di_:
                pb.append(di_)
        pf_ = FB.fixed_port_test(tx)  # 11/12: shared fixed port = orphan or neighbour server answering instead of the right one
        if pf_:
            pb.append(pf_)
        if tc.endswith(".mjs"):
            pl_ = FB.placeholder_literal_test(tx)  # 16/12 (U260)
            if pl_:
                pb.append(pl_)
            wr_ = FB.test_writes_in_repo(tx)  # 11/12 (U198): temp file written in the repo = out of scope at every attempt
            if wr_:
                pb.append(wr_)
            tx_, mi_ = FB.fix_test_relative_imports(tc, tx, F, di)  # 11/12 (U210): '../outils_jsx.mjs' from tests/
            if tx_ != tx:
                f.j(etape="redacteur_test_repare", item=i["id"], reparations=["import relatif corrigé"])
                tx = tx_
            if mi_:
                pb.append(
                    "le test importe des fichiers qui n'existent pas et ne sont pas dans les fichiers du ticket : "
                    + ", ".join(mi_[:3])
                    + " (chemin relatif au dossier du test : depuis tests/, l'outil JSX est './outils_jsx.mjs' et le code '../src/...')"
                )
        if tc.endswith(".py"):  # 12/12 (U219, U222): data the tested code cannot find, or a real character's data
            dp_ = FB.py_test_data_problem(tx, F)
            if dp_:
                pb.append(dp_)
            ho_ = FB.hollow_py_test(tx)  # 13/12 (U244, U248): `assert callable(f)` or no check at all
            if ho_:
                pb.append(ho_)
        pb += PE.test_refusals(tx)  # P3 (11/12): the test runs on the machine: no secret, no publication, no Internet
        if FB.is_real_service_test(tc, tx):  # 11/12: an acceptance test runs without real services
            pb.append(
                "le test appelle un VRAI service (Ollama 11434, ACE-Step 7860, studio 3100 ou ComfyUI 8188) ou porte un nom de test réel "
                "(_reel, essai_, banc_, sonde_) : un test d'acceptation remplace ces services par un faux serveur local sur le port 0 "
                "(voir tests/workflows_lancer.mjs) et lance server.js avec tests/aide_serveur.mjs"
            )
        pb += FB.spec_inconsistencies(  # 13/12 (U232, U238): a spec that contradicts its own files costs 3 attempts for nothing
            str(r.get("spec", "")), F, tc, tuple(f.conf.get("dossiers_navigateur") or ())
        )
        if not 1 <= len(F) <= 4:
            pb.append("1 à 4 fichiers, pas plus")
        if any("*" in x or f.interdit(x) or ".." in x for x in F):
            pb.append("fichier interdit (" + ", ".join(x for x in F if "*" in x or f.interdit(x) or ".." in x)[:200] + ")")
        if not f.est_test(tc):
            pb.append("test_chemin : " + C(f, "test_exemple"))
        if tc in F:
            pb.append("le test ne doit pas être dans les fichiers du ticket")
        if os.path.exists(os.path.join(di, tc)):
            pb.append(f"{tc} existe déjà : choisis un autre nom")
        elif any(
            tc in " ".join(str(c) for c in x.get("controles", [])) for x in f.tickets() if x.get("statut") not in ("fait", "abandonne")
        ):
            pb.append(
                f"{tc} est déjà le test d'un ticket en cours (sur sa branche) : choisis un autre nom"
            )  # 11/12: pending tests are no longer on the integration
        if txt_inc and any(x not in txt_inc for x in F):
            pb.append("fichiers hors de l'incrément du plan : " + ", ".join(x for x in F if x not in txt_inc))
        if test_plan and tc != test_plan:
            pb.append(f"test_chemin doit être {test_plan} (plan)")
        if len(str(r.get("spec", ""))) < 80 or len(tx) < 80:
            pb.append("spec et test trop courts")
        cmd_t = f"node {tc}" if tc.endswith(".mjs") else f'"{PY}" {tc}'
        ot = ""
        if not pb:
            os.makedirs(os.path.dirname(os.path.join(di, tc)), exist_ok=True)
            open(os.path.join(di, tc), "w", encoding="utf-8").write(tx)
            if tc.endswith(".mjs"):
                rep_ = FB.repair_jsx_test(os.path.join(di, tc), di)
                if rep_:
                    tx = open(os.path.join(di, tc), encoding="utf-8").read()
                    f.j(etape="redacteur_test_repare", item=i["id"], reparations=rep_)
            cs, os_ = f.sh(f"node --check {tc}" if tc.endswith(".mjs") else f'"{PY}" -m py_compile {tc}', di, timeout=60)
            if cs != 0:
                pb.append("le test lui-même ne compile pas :\n" + os_[-800:])
            else:
                ct, ot = f.sh(cmd_t, di, timeout=300, env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
                if ct == 0:
                    pb.append("le test PASSE déjà sans aucun changement : il ne vérifie rien de nouveau")
                elif G.echec_environnement(ot, F):
                    m_ = G.echec_environnement(ot, F)
                    pb.append(
                        f"le test échoue parce que le module « {m_} » n'existe pas dans cet environnement (Python du venv, sans Blender) : il ne passera JAMAIS, même avec la spec faite. "
                        + (
                            "Les scripts de projets/3d qui font `import bpy` ne tournent QUE dans Blender : ne les importe pas ; teste une fonction pure dans un module SANS bpy (la spec doit l'y placer), ou lis le fichier comme texte."
                            if m_.split(".")[0] == "bpy"
                            else "N'importe que des modules installés ou créés par la spec."
                        )
                    )
            if not pb:  # AUDITOR (another model): does the test check the spec and the item?
                try:
                    a = json.loads(
                        f.ollama(
                            f.conf["relecteur_modele"],
                            f.consigne("auditeur_ticket")
                            + "\n\n"
                            + f"Tu audites un ticket écrit par une IA pour l'élément « {i['titre']} ».\n# SPEC\n{r.get('spec')}\n# FICHIERS\n{F}\n# TEST D'ACCEPTATION ({tc})\n{tx}\n# SORTIE DU TEST AUJOURD'HUI\n{ot[-1500:]}\n\n"
                            "IMPORTANT : le code de la spec N'EST PAS ENCORE ÉCRIT. Le test DOIT donc échouer aujourd'hui : c'est NORMAL et VOULU. "
                            "Un module, une fonction, un fichier ou une ligne de code absents aujourd'hui ne sont PAS un problème s'ils sont demandés par la spec.\n"
                            "Question : une fois la spec faite exactement, le test passera-t-il, et vérifie-t-il bien ce que demande l'élément ?\n"
                            'Réponds en JSON {"verdict": "ok" ou "ko", "problemes": ["..."]}. "ko" UNIQUEMENT si : (a) même avec la spec faite, le test échouerait encore (il attend un autre nom de fichier ou de fonction que la spec, une valeur que la spec ne demande pas) ; '
                            '(b) il exige GPU, réseau, ComfyUI, Ollama ou Blender ; (c) il teste autre chose que l\'élément ; (d) la spec recrée quelque chose qui existe déjà. Sinon "ok".',
                            ctx=16384,
                            json_mode=True,
                            schema="verdict",
                        )
                    )
                    if a.get("verdict") == "ko":
                        pb += ["auditeur : " + str(x) for x in a.get("problemes", [])]
                except Exception as e:
                    f.j(etape="redacteur_audit_indispo", erreur=str(e)[:200])
            if pb:
                os.remove(os.path.join(di, tc))
        if pb:
            try:
                open(os.path.join(RED, f"{i['id']}_reponse_{essai}.json"), "w", encoding="utf-8").write(
                    brut
                )  # 09/12: the refused answer is kept to understand
            except OSError:
                pass
            retour = "\n\n# ESSAI PRÉCÉDENT REFUSÉ, corrige :\n- " + "\n- ".join(pb)
            causes_pb = [WR.refusal_cause(p) for p in pb]
            cause = WR.dominant_cause(causes_pb)
            causes.append(cause)
            reasons.extend((WR.refusal_cause(p_), p_) for p_ in pb)
            retour += _show_lessons(lessons, cause, shown_by_cause)
            # 16/12: the same guard refusal twice (205 of 459 refusals were a bad test): the next attempt gets the exact reason
            # and a VALID test of the repo to copy the shape from, instead of the same sentence a third time.
            if WR.repeated_cause(causes):
                exemple = _exemple_test(f, di, exemples, tc)
                if exemple:
                    retour += (
                        f"\n\n# EXEMPLE DE TEST VALIDE DU DÉPÔT (même forme : il est exécuté, il importe le vrai code, il vérifie des VALEURS)\n{exemple}"
                    )
                    f.j(etape="redacteur_exemple_ajoute", item=i["id"], essai=essai, cause=WR.repeated_cause(causes))
            f.j(
                etape="redacteur_refus",
                item=i["id"],
                essai=essai,
                cause=cause,
                test=tc,
                fichiers=",".join(F)[:200],
                problemes=" | ".join(pb)[:600],
                cles=",".join(list(r)[:12]),
            )
            continue
        # ticket accepted: test committed on the ticket's branch, ticket added to the queue
        tid = f.nouvel_id()
        test_sur_branche(
            f,
            tid,
            [tc],
            di,
            f"Test d'acceptation de {tid} pour {i['id']} (rédacteur local {mod})",
            [t["id"] for t in T if t.get("statut") not in ("fait", "abandonne")],
        )
        ctl = [cmd_t] + [f'"{PY}" -m py_compile {x}' for x in F if x.endswith(".py") and x != tc]
        ctl += f.controle_build(tid, F)
        tk = {
            "id": tid,
            "titre": (f"{i['id']}-{n_inc} " if plan else "") + str(r.get("titre", i["titre"]))[:110],
            "priorite": PRIO.get(i.get("priorite"), 3),
            "fusion": "a_valider",
            "statut": "a_faire",
            "essais": 0,
            "apres": [t["id"] for t in T if t.get("statut") not in ("fait", "abandonne")],
            "fichiers": F,
            "spec": avec_contenu_exact(str(r["spec"]), txt_inc),
            "controles": ctl,
            "origine": i["id"],
            "auteur": f"rédacteur {mod}",
            "fini_item": (n_inc == tot_inc) if plan else bool(r.get("fini_item")),
            "increment": n_inc,
            "analyse": analyse,
            **FB.capture_from_plan(txt_inc),
        }
        f.new_ticket(tk)
        E = echecs_red(f)
        E.pop(i["id"], None)
        save_echecs(f, E)
        learned = _learn_from_success(f, lessons, lessons_path, reasons, shown_by_cause, i["id"])
        f.j(etape="redacteur_ticket", item=i["id"], ticket=tid, essai=essai, lecons_apprises=learned, lecons_utilisees=sum(len(v) for v in shown_by_cause.values()))
        f.discord(f"📝 {tid} écrit par le rédacteur local ({i['id']} : {tk['titre'][:70]})")
        return True
    E = echecs_red(f)
    E[i["id"]] = E.get(i["id"], 0) + 1
    save_echecs(f, E)
    if shown_by_cause:
        # lessons shown during a series that ended in an abandon count as shown without a success: after 3 such
        # series a lesson removes itself (WL.prune), so a wrong lesson cannot stay for ever
        WL.prune(lessons)
        _save_lessons(lessons_path, lessons)
    f.j(
        etape="redacteur_abandon",
        item=i["id"],
        echecs=E[i["id"]],
        cause=WR.dominant_cause(causes),  # 16/12: 145 abandons without a reason; now the cause and the count per cause
        causes=dict(Counter(causes)),
    )
    if E[i["id"]] >= 2:
        f.discord(
            f"✋ Rédacteur : pas réussi à découper {i['id']} ({i['titre'][:60]}), mis de côté après 2 séries de 3 essais, Opus regarde"
        )
    return True  # retry at once with the next item


# ---------------------------------------------------------------------------------------------- PLANNER
VIDES = set("pour avec dans depuis plus sans une des les aux par sur que qui est son ses the and from tout faire".split())


def mots_cles(txt: str) -> list[str]:
    return list(dict.fromkeys(w for w in re.findall(r"[A-Za-zÀ-ÿ0-9_]{4,}", txt) if w.lower() not in VIDES))[:10]


def recherche(f: Factory, d: str, mots: list[str]) -> tuple[list[str], dict[str, int]]:
    """Repository files where the item's words appear (git grep), most hit first."""
    score: dict[str, int] = {}
    paths = " ".join(C(f, "recherche_chemins"))
    for m in mots:
        for x in f.sh(f'git grep -I -i -c -F -e "{m}" -- {paths}', d)[1].splitlines():
            fi, _, n = x.rpartition(":")
            if (n.isdigit() and not fi.startswith("projets/persos/")) or fi.endswith("jeu_specs.json"):
                score[fi] = score.get(fi, 0) + int(n or 0)
    return sorted(score, key=lambda x: -score[x])[:30], score


def verifier_plan(f: Factory, plan: str, d: str) -> list[str]:
    """Checks WITHOUT AI: everything called "existing" exists, each increment has its files and a test in the right format."""
    pb: list[str] = []
    if re.search(r"(?m)^# Plan [^\n]*BLOQUÉ", plan):
        return pb
    incs = re.findall(r"(?ms)^## Incrément (\d+)([^\n]*\n.*?)(?=^## |\Z)", plan)
    if not incs:
        pb.append("aucune section « ## Incrément 1 : … »")
    exist = plan.split("## Incrément")[0]
    for c in set(re.findall(r"`([\w./-]+\.(?:py|js|jsx|mjs|json|md|cmd|bat|css))`", exist)):
        if not os.path.exists(os.path.join(d, c)) and not os.path.exists(os.path.join(f.root, c)):
            pb.append(f"« {c} » cité comme existant mais introuvable dans le dépôt")
    for fn in set(re.findall(r"`(\w{3,})\(", exist)):
        if f.sh(f'git grep -q -w -e "{fn}" -- .', d)[0] != 0:
            pb.append(f"fonction « {fn} » citée comme existante mais introuvable dans le dépôt")
    for fn, fi in FB.functions_missing_from_file(exist, d):  # 11/12 (U196): lister() "in workflow_api.py" was not there
        pb.append(
            f"fonction « {fn} » citée dans {fi} mais absente de ce fichier : cite le bon fichier, ou prévois de l'écrire dans un incrément"
        )
    for r_ in set(re.findall(r"(/api/[\w/.-]+)", exist)):
        base_ = re.sub(r"/:?\w*$", "", r_) if ":" in r_ else r_
        if f.sh(f'git grep -q -F -e "{base_}" -- "*.js"', d)[0] != 0:
            pb.append(f"route « {r_} » citée comme existante mais absente du serveur")
    nouveaux: set[str] = set()
    for n, txt in incs:
        lf = re.findall(r"Fichiers\s*:([^\n]*)", txt)
        if not lf:
            pb.append(f"incrément {n} : ligne « Fichiers : » manquante")
            continue
        F = re.findall(r"`([^`]+)`", lf[0])
        if not 1 <= len(F) <= 3:
            pb.append(f"incrément {n} : 1 à 3 fichiers")
        for x in F:
            if f.interdit(x) or x.startswith("projets/persos/"):
                pb.append(f"incrément {n} : fichier interdit {x}")
            elif "nouveau" in lf[0].split(x, 1)[1][:25]:
                nouveaux.add(x)
            elif not os.path.exists(os.path.join(d, x)) and x not in nouveaux:
                pb.append(f"incrément {n} : {x} n'existe pas (ajoute « (nouveau) » s'il est à créer)")
            elif (
                x.endswith(".py")
                and re.search(r"Test\s*:\s*`[^`]+\.py`", txt)
                and all(y.endswith(".py") for y in F)
                and FB.non_importable_script(os.path.join(d, x))
            ):  # 11/12 (E177/U202): tested functions in a script that runs at import
                pb.append(
                    f"incrément {n} : {x} est un script qui s'exécute dès l'import ({FB.non_importable_script(os.path.join(d, x))}) : "
                    "aucun test ne peut importer ses fonctions ; mets-les dans un module à part (nouveau), que le script importe"
                )
        tp = re.findall(r"Test\s*:\s*`([^`]+)`", txt)
        if not tp:
            pb.append(f"incrément {n} : ligne « Test : `chemin` » manquante")
        elif not f.est_test(tp[0]):
            pb.append(f"incrément {n} : test {tp[0]} au mauvais format, attendu : {C(f, 'test_exemple')}")
        elif os.path.exists(os.path.join(d, tp[0])):
            pb.append(f"incrément {n} : {tp[0]} existe déjà, choisis un autre nom")
    return pb


def test_path_for(files: list[str], example: str) -> tuple[str, str] | None:
    """(folder, extension) of the acceptance test of an increment, decided from the files it touches; None when it cannot be told.
    Used when the project allows several test folders (13/12: the Studio's `tests/<name>.mjs or projets/<folder>/test_<name>.py`
    switched every correction off, and the planner proposed 3 invalid paths over and over: 58 + 58 + 43 refusals in one day).
    - every file is Python: `projets/<folder of the first file>` and `.py`, when the example offers a `projets/<folder>` form;
    - no Python file: the first plain folder of the example and `.mjs`;
    - a mix of the two, or nothing recognisable: None, the model chooses as before."""
    options = [o.strip() for o in re.split(r"\s+ou\s+", example) if o.strip()]
    plain = next((o for o in options if "<dossier>" not in o and "/" in o), None)
    nested = next((o for o in options if "<dossier>" in o), None)
    real = [x for x in files if x and "*" not in x]
    py = [x for x in real if x.endswith(".py")]
    other = [x for x in real if not x.endswith(".py")]
    if py and not other and nested:
        folder = os.path.dirname(py[0]).replace("\\", "/")
        if folder.startswith("projets/"):
            return folder, ".py"
        return None
    if other and not py and plain:
        return plain.rsplit("/", 1)[0], os.path.splitext(plain)[1] or ".mjs"
    return None


def corriger_chemins_tests(f: Factory, plan: str) -> str:
    """12/12 (E073 to E076, Règnes): 20 plans in a row refused because the test was in tests/ and not in regnes-deck/tests/,
    with a refusal that did not say where it should be. When the project has ONE test folder, the folder is put right without AI."""
    exemple = C(f, "test_exemple")
    if " ou " in exemple or "<dossier>" in exemple or "/" not in exemple:
        return plan  # several possible folders: the model has to choose
    dossier = exemple.rsplit("/", 1)[0]

    def fix(m: re.Match) -> str:
        bon = dossier + "/" + m.group(2).replace("\\", "/").rsplit("/", 1)[-1]
        return m.group(0) if f.est_test(m.group(2)) or not f.est_test(bon) else m.group(1) + bon + "`"

    return re.sub(r"(Test\s*:\s*`)([^`]+)`", fix, plan)


def deja_livre(f: Factory, plan: str, d: str) -> list[str]:
    """12/12 (E130, Règnes): the planner announced adding `maxCopies` to defaults.js and validate.js, where it already was; the
    writer then wrote a test that could not be red. An increment that says it ADDS a camelCase option (backticks, after
    "ajouter/ajoute/crée/nouveau paramètre") to a file that already contains it is refused, with the file named. Only
    options named in backticks inside the increment's own bullet lines are checked; a bare word never triggers the check."""
    pb: list[str] = []
    incs = re.findall(r"(?ms)^## Incrément (\d+)([^\n]*\n.*?)(?=^## |\Z)", plan)
    for n, txt in incs:
        lf = re.findall(r"Fichiers\s*:([^\n]*)", txt)
        fichiers = re.findall(r"`([^`]+)`", lf[0]) if lf else []
        for ligne in txt.splitlines():
            if not re.search(r"(?i)\b(ajout\w*|cr[ée]+\w*|nouveau(?:x)? param[èe]tre|nouvelle option|introduire?)\b", ligne):
                continue
            # a config option is written `section.option` or `option = value`: a function (`createGame`, `f(x)`) is never one
            opts = []
            for mo in re.finditer(r"`[\w?]+\.([a-z][a-zA-Z0-9]{4,})\b[^`(]*`|`([a-z][a-zA-Z0-9]{4,}) *=[^`=]*`", ligne):
                avant = ligne[max(0, mo.start() - 40) : mo.start()]  # the verb must be right before the option, not elsewhere in the line
                if re.search(r"(?i)(ajout\w*|cr[ée]+\w*|nouveau(?:x)? param[èe]tre|nouvelle option|introduire?)[^`]*$", avant):
                    opts.append(mo.group(1) or mo.group(2))
            for opt in set(opts):
                if not re.search(r"[a-z][A-Z]", opt):
                    continue  # camelCase only: avoids common words
                for x in fichiers:
                    chemin = os.path.join(d, x)
                    if not x.endswith((".js", ".mjs", ".jsx", ".py")) or not os.path.isfile(chemin):
                        continue
                    if re.search(r"(?<![\w])" + re.escape(opt) + r"(?![\w])", open(chemin, encoding="utf-8", errors="ignore").read()):
                        pb.append(
                            f"incrément {n} : « {opt} » existe déjà dans {x} : ne l'ajoute pas, planifie seulement ce qui manque "
                            "(ou écris « Déjà fait : " + x + " » dans « Ce qui existe »)"
                        )
    return sorted(set(pb))


def completer_chemins(f: Factory, plan: str, di: str) -> str:
    """17/12: 103 planner refusals out of 373 in a week were files that DO exist, cited without their folder
    (`Bibliotheque.jsx`) or with the wrong one (`src/espaces/Mobile.jsx`); the "Fichiers :" line then also got « (nouveau) »,
    which asks for a duplicate. When ONE tracked file (archives apart) has that name, its real path is written, without AI.
    A name the plan declares « (nouveau) » and the test paths are left alone; a wrong folder is only corrected in
    « Ce qui existe », never on a "Fichiers :" line, where it may be a file to create."""
    code, sortie = f.sh("git ls-files", di)
    if code != 0:
        return plan
    par_nom: dict[str, list[str]] = {}
    for x in sortie.splitlines():
        if "_archives/" not in x:
            par_nom.setdefault(x.rsplit("/", 1)[-1], []).append(x)
    neufs = {x.rsplit("/", 1)[-1] for x in re.findall(r"`([^`\n]+)`\s*\(nouveau", plan)}
    debut = re.search(r"(?m)^##\s*Incr[ée]ment", plan)
    fin_existant = debut.start() if debut else len(plan)

    def vrai(m: re.Match) -> str:
        x = m.group(1)
        nom = x.rsplit("/", 1)[-1]
        ligne = plan[plan.rfind("\n", 0, m.start()) + 1 : m.start()]
        if (
            nom in neufs
            or len(par_nom.get(nom, [])) != 1
            or re.search(r"Test\s*:", ligne)
            or ("/" in x and m.start() >= fin_existant)
            or os.path.exists(os.path.join(di, x))
            or os.path.exists(os.path.join(f.root, x))
        ):
            return m.group(0)
        return f"`{par_nom[nom][0]}`"

    return re.sub(r"`([\w./-]+\.(?:py|js|jsx|mjs|json|md|cmd|bat|css))`", vrai, plan)


def normaliser_plan(f: Factory, plan: str, di: str, item_id: str = "") -> str:
    """12/12 (E071 to E076, E130, Règnes): 49 plans refused for purely mechanical reasons (test folder, test name already used or
    forbidden, "(nouveau)" forgotten). What has ONE right answer is put right here, without AI, before the check:
    1. the test path gets the project's test folder (corriger_chemins_tests);
    2. a test that already exists, is forbidden (tNN_*) or is used by another increment gets a unique name <item>_inc<n>_<slug>;
    3. a file of the "Fichiers :" line that does not exist yet gets « (nouveau) » (never a forbidden file: it stays refused)."""
    plan = corriger_chemins_tests(f, plan)
    exemple = C(f, "test_exemple")
    plusieurs = " ou " in exemple or "<dossier>" in exemple
    if not plusieurs and "/" not in exemple:
        return plan  # nothing to go by
    dossier, ext = (exemple.rsplit("/", 1)[0], os.path.splitext(exemple)[1] or ".mjs") if not plusieurs else (None, None)
    deja: set[str] = set()
    pieces = re.split(r"(?m)^(?=##\s*Incr[ée]ment\s+\d+)", plan)
    for k, bloc in enumerate(pieces):
        m = re.match(r"##\s*Incr[ée]ment\s+(\d+)\s*:?\s*([^\n]*)", bloc)
        if not m:
            continue
        n, titre = m.group(1), m.group(2)

        def fichiers(ml: re.Match) -> str:
            def un(mf: re.Match) -> str:
                x, reste = mf.group(1), ml.group(0)[mf.end() :][:25]
                if f.interdit(x) or ".." in x or "*" in x or "nouveau" in reste or os.path.exists(os.path.join(di, x)):
                    return mf.group(0)
                return mf.group(0) + " (nouveau)"

            return re.sub(r"`([^`]+)`(?!\s*\(nouveau\))", un, ml.group(0))

        bloc = re.sub(r"(?m)^[^\n]*Fichiers\s*:[^\n]*$", fichiers, bloc, count=1)

        files_of_increment = [
            x for line in re.findall(r"(?m)^[^\n]*Fichiers\s*:[^\n]*$", bloc)[:1] for x in re.findall(r"`([^`]+)`", line)
        ]
        dossier_inc, ext_inc = (dossier, ext) if not plusieurs else (test_path_for(files_of_increment, exemple) or (None, None))

        def test(mt: re.Match) -> str:
            t = mt.group(2)
            if f.est_test(t) and not f.interdit(t) and not os.path.exists(os.path.join(di, t)) and t not in deja:
                deja.add(t)
                return mt.group(0)
            d_, e_ = dossier_inc, ext_inc  # noqa: B023 (callback is consumed by the re.sub of this same iteration)
            if d_ is None and t.startswith("projets/") and t.endswith((".js", ".jsx", ".ts")):
                # 16/12 (retro 0eec1331, 9839dc35): `projets/comfy/test_x.js` has one right answer, the JavaScript test folder.
                # 20/12: narrowed to a test path actually misplaced under projets/ -- it used to fire on ANY .js/.jsx/.ts test
                # name, including one the files genuinely leave ambiguous (mixed python + jsx increment, test outside projets/),
                # overriding the "leave it to the model" rule below for files that were never misplaced in the first place.
                plain = next((o.strip() for o in re.split(r"\s+ou\s+", exemple) if "<dossier>" not in o and "/" in o), None)
                if plain:
                    d_, e_ = plain.rsplit("/", 1)[0], os.path.splitext(plain)[1] or ".mjs"
            if d_ is None:
                return mt.group(0)  # several folders possible and the files do not say which: the model has to choose
            ascii_ = unicodedata.normalize("NFKD", titre or "test").encode("ascii", "ignore").decode()  # noqa: B023 (callback is consumed by the re.sub of this same iteration)
            slug = re.sub(r"[^a-z0-9]+", "_", ascii_.lower()).strip("_")[:30] or "test"
            prefix = "test_" if e_ == ".py" else ""  # the Python pattern of the loop requires test_<name>.py; the .mjs one does not
            base = f"{d_}/{prefix}{(item_id or 'x').lower()}_inc{n}_{slug}"  # noqa: B023 (callback is consumed by the re.sub of this same iteration)
            ext_ = e_
            nom, i = base + ext_, 2
            while os.path.exists(os.path.join(di, nom)) or nom in deja:
                nom, i = f"{base}_{i}{ext_}", i + 1
            if not f.est_test(nom) or f.interdit(nom):
                return mt.group(0)  # no valid name possible: the check will say why
            deja.add(nom)
            return mt.group(1) + nom + "`"

        pieces[k] = re.sub(r"(Test\s*:\s*`)([^`]+)`", test, bloc, count=1)
    return "".join(pieces)


def avec_contenu_exact(spec: str, increment: str) -> str:
    """12/12 (U183): the plan gave the EXACT content of vercel.json, the writer summed it up and the security headers were
    delivered empty, tests green. A code block announced as EXACT in the increment is copied as it is at the end of the spec."""
    blocs = [
        m.group(0)
        for m in re.finditer(r"(?m)^[^\n]*\bEXACTE?S?\b[^\n]*\n+```[^\n]*\n(.*?)\n```", increment or "", re.S | re.M)
        if m.group(1).strip() not in spec
    ]
    return spec + ("\n\nCONTENU IMPOSÉ PAR LE PLAN (à recopier tel quel) :\n" + "\n\n".join(blocs) if blocs else "")


def a_planifier(f: Factory, L: list[dict]) -> list[dict]:
    E = echecs_red(f)
    out = []
    for i in backlog(f):
        if not _eligible(f, i):
            continue
        if os.path.exists(os.path.join(plans_dir(f), i["id"] + ".md")) or E.get("plan_" + i["id"], 0) >= 2:
            continue
        if not deps_ok(i, L):
            continue  # plan on the code of the previous step, not before
        if any(t.get("origine") == i["id"] and t.get("fini_item") and t.get("statut") != "abandonne" for t in L):
            continue  # already delivered
        out.append((PRIO.get(i.get("priorite"), 3), i["id"], i))
    out.sort(key=lambda x: (x[0], x[1]))
    return [i for _, _, i in out]


def relire_plan(f: Factory, i: dict, plan: str, ctx: str) -> tuple[bool, list[str]]:
    """AI review of the plan by ANOTHER model than the planner (after the checks without AI): (ok, problems)."""
    mod = f.conf.get("relecteur_plan_modele") or f.conf["relecteur_modele"]
    p = (
        f.consigne("relecteur_plan")
        + "\n\n"
        + f"Tu relis un plan de découpe écrit par une IA locale pour l'élément « {i['id']} : {i['titre']} ».\n{i.get('resume', '')}\n\n"
        f"# PLAN\n{plan[:14000]}\n\n# EXTRAITS DU CODE QUE LE PLANIFICATEUR A LUS\n{ctx[:16000]}\n\n"
        "Les noms de fichiers, de fonctions et de routes cités comme existants ont DÉJÀ été vérifiés sans IA : ne les recontrôle pas. "
        'Réponds "ko" UNIQUEMENT si : (a) un incrément est trop gros pour un petit modèle (plus d\'une chose à faire, ou plus de 3 fichiers) ; '
        "(b) le test d'un incrément ne vérifie pas ce que l'incrément fait, ou exige GPU, réseau, ComfyUI ou Ollama ; "
        "(c) les incréments ne couvrent pas l'élément, ou sont dans un ordre impossible (un incrément utilise ce qu'un suivant crée) ; "
        '(d) le plan recrée quelque chose qui existe déjà dans les extraits. Sinon "ok". '
        'JSON : {"verdict": "ok" ou "ko", "problemes": ["incrément n : problème — correction"]}'
    )
    try:
        r = json.loads(f.ollama(mod, p, ctx=32768, json_mode=True, max_tokens=1500, schema="verdict"))
    except Exception as e:
        f.j(etape="relecture_plan_indispo", item=i["id"], erreur=str(e)[:200])
        return False, [f"relecture du plan indisponible ({e})"]
    return r.get("verdict") != "ko", [str(x) for x in r.get("problemes", []) if x]


def _regle_tests(f: Factory, di: str, item_id: str) -> str:
    """12/12: the name of each increment's test is IMPOSED by the factory (the model only copies it) and the names already
    taken are listed: the cause of ~150 refusals per day (wrong folder, existing name, forbidden tNN_ name)."""
    exemple = C(f, "test_exemple")
    if " ou " in exemple or "<dossier>" in exemple or "/" not in exemple:
        return ""
    dossier, ext = exemple.rsplit("/", 1)[0], os.path.splitext(exemple)[1] or ".mjs"
    pris = sorted(os.path.basename(x) for x in glob.glob(os.path.join(di, dossier, "*" + ext)))
    return (
        "\n\n# NOMS DE TESTS (imposés)\n"
        f"La ligne « Test : » de l'incrément N est EXACTEMENT `{dossier}/{item_id.lower()}_incN{ext}` "
        f"(ex. `{dossier}/{item_id.lower()}_inc1{ext}`) : ne choisis pas d'autre nom.\n"
        f"Ces tests existent déjà, ne les réutilise pas et ne les modifie pas : {', '.join(pris)[:1500]}\n"
        "Un fichier de la ligne « Fichiers : » qui n'est pas dans la liste du dépôt porte « (nouveau) »."
    )


def planifier(f: Factory, i: dict, mod: str | None = None, sortie: str | None = None) -> bool:
    """Writes plans/<id>.md (or `sortie`); True if a checked plan is written."""
    di = integration(f)
    if not di:
        return False
    mod = mod or C(f, "planificateur_modele")
    think = C(f, "planificateur_think") if mod.startswith("gpt-oss") else None
    f.phase(f"planificateur ({i['id']})")
    mots = mots_cles(i["titre"] + " " + i.get("resume", ""))
    trouves, score = recherche(f, di, mots)
    fl = [x for x in f.sh("git ls-files", di)[1].splitlines() if re.match(C(f, "fichiers_planificateur"), x)][:450]
    ex = "\n\n".join(
        open(x, encoding="utf-8").read()
        for x in sorted(glob.glob(os.path.join(plans_dir(f), "*.md")))
        if "écrit par Opus" in open(x, encoding="utf-8").read(300)
    )[:9000]
    base = (
        f.consigne("planificateur")
        + f"\n\n# EXEMPLE DE BON PLAN (écrit par Opus)\n{ex}\n\n# ÉLÉMENT À PLANIFIER\n{i['id']} (priorité {i.get('priorite')}) : {i['titre']}\n{i.get('resume', '')}\n"
        + "".join(
            f"\n# SPEC DE RÉFÉRENCE ({sp})\n" + lire(di, sp, 14000) + "\n"
            for sp in re.findall(r"Spec complete : ([\w./-]+\.md)", i.get("resume", ""))[:1]
        )
        + "\n# EXTRAIT DE CLAUDE.md\n"
        + lire(f.root, C(f, "claude_md"), 4000)
        + f"\n\n# RECHERCHE DANS LE CODE (mots : {', '.join(mots)}) — fichiers où ils apparaissent, nombre d'occurrences\n"
        + "\n".join(f"{x} ({score[x]})" for x in trouves)
        + "\n\n# FICHIERS DU DÉPÔT\n"
        + "\n".join(fl)
        + _regle_tests(f, di, i["id"])
    )
    retour = ""
    for essai in range(1, 4):
        try:
            lus = json.loads(
                f.ollama(
                    mod,
                    base
                    + retour
                    + '\n\nPremière étape : quels fichiers (8 au plus, parmi la recherche et la liste) dois-tu lire pour écrire ce plan ? JSON : {"lire": ["chemin", ...]}',
                    ctx=32768,
                    json_mode=True,
                    max_tokens=800,
                    think=think,
                    schema="lire",
                )
            ).get("lire", [])[:8]
            ctx = "\n\n".join(f"--- {x} ---\n{lire(di, x, 7000)}" for x in lus if isinstance(x, str))[:42000]
            plan = f.ollama(
                mod,
                base
                + "\n\n# EXTRAITS DES FICHIERS LUS (seule source de ce qui existe)\n"
                + ctx
                + retour
                + "\n\nÉcris maintenant le plan, en markdown, au format imposé, et RIEN d'autre (pas de ``` autour).",
                ctx=32768,
                max_tokens=7000,
                delai=1200,
                think=think,
            ).strip()
        except Exception as e:
            retour = f"\n\n# ESSAI PRÉCÉDENT : erreur ({e})"
            continue
        plan = re.sub(r"^```\w*\n|\n```$", "", plan).strip()
        plan = normaliser_plan(f, completer_chemins(f, plan, di), di, i["id"])
        pb = verifier_plan(f, plan, di)
        pb += deja_livre(f, plan, di)
        if not pb and C(f, "relire_plans"):  # plan reviewer: another model, otherwise a local AI's plan is reviewed by nobody
            okp, pbp = relire_plan(f, i, plan, ctx)
            f.j(etape="relecture_plan", item=i["id"], essai=essai, ok=okp, problemes=" | ".join(pbp)[:600])
            if not okp:
                pb = ["relecteur de plan : " + x for x in (pbp or ["plan refusé sans détail : découpe plus fin, un test par incrément"])]
        if pb:
            retour = "\n\n# PLAN PRÉCÉDENT REFUSÉ PAR LA VÉRIFICATION AUTOMATIQUE, corrige :\n- " + "\n- ".join(pb)
            f.j(etape="planificateur_refus", item=i["id"], essai=essai, modele=mod, problemes=" | ".join(pb)[:600])
            continue
        out = sortie or os.path.join(plans_dir(f), i["id"] + ".md")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        relu = f", relu par {f.conf.get('relecteur_plan_modele') or f.conf['relecteur_modele']}" if C(f, "relire_plans") else ""
        open(out, "w", encoding="utf-8").write(
            plan.replace(
                "\n",
                f"\n<!-- planificateur local {mod}, {time.strftime('%d/%m %H:%M')}, essai {essai}{relu} ; Opus peut le relire, l'usine ne l'attend pas -->\n",
                1,
            )
            + "\n"
        )
        f.j(etape="planificateur_plan", item=i["id"], modele=mod, essai=essai)
        if not sortie:
            f.discord(f"📐 Plan {i['id']} écrit par le planificateur local ({mod}) : {i['titre'][:60]}")
        return True
    if not sortie:
        E = echecs_red(f)
        E["plan_" + i["id"]] = E.get("plan_" + i["id"], 0) + 1
        save_echecs(f, E)
    f.j(etape="planificateur_abandon", item=i["id"], modele=mod)
    return False
