"""The ticket loop of the repository factory (port of usine.py: reparer_rouges, stabiliser_instables, traiter, the
start-up resume, the main loop, veilleur, rapporteur, resume_jour, quotidien).

Order of an attempt (unchanged): resync -> developer (mechanical failures restarted without counting) -> progress
fingerprint -> main repo protected -> out-of-scope files undone -> checks -> missing module twice = TEST_IMPOSSIBLE ->
lint without AI -> non-regression (only delivered tickets block) -> review -> capture -> designer (advisory) ->
verifier without AI -> commit -> proof -> merge into the integration -> lessons -> report.
Failures: same error twice = test judge; 3 times or 3 attempts without code change = simplify, then split, then BLOCKED;
budget = judge, simplify, split, then NEEDS_HUMAN_REVIEW.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable

from .. import drain
from .. import pause as PM
from ..host import CardStopped, ollama_actif, pause_requested
from ..quality import checks as FB
from ..quality import contract as CT
from ..quality import proof as PV
from . import guards as G
from . import ordre as ORD
from . import roles as R
from . import states as ET
from .factory import Factory, cmd_of, sha_of
from .workspace import (
    base_depart,
    copie,
    culprit_of_red_test,
    etat_principal,
    hors_perimetre,
    integration,
    menage,
    noter_reference,
    proteger_principal,
)

_HD_SAID: set[str] = set()  # tests reading data outside the repo already reported since start-up


def reparer_rouges(f: Factory, ref: list, L: list[dict]) -> None:
    """11/12 (the owner): a red test on the integration is no longer just set aside, the factory REPAIRS it first.
    - missing and deliberately deleted in git: removed from the checks of delivered tickets (traced);
    - test of a ticket not yet delivered (acceptance test ahead): that ticket and its blocked prerequisites go first (priority 0);
    - otherwise: one repair ticket (priority 0) per test file, deduplicated; the test judge may fix a stale test there."""
    di = integration(f)
    if not di:
        return
    rouges = []
    for c, st, extrait in ref:
        if st == "introuvable":
            m = FB.TEST_RE.search(c)
            if m and f.sh(f'git log --diff-filter=D --format=%h -1 -- "{m.group(1)}"', di)[1].strip():
                for x in L:
                    cs = x.get("controles", [])
                    if x.get("statut") == "fait" and any(cmd_of(y) == c for y in cs):
                        x["controles"] = [y for y in cs if cmd_of(y) != c]
                        x.setdefault("controles_retires", []).append(
                            {"cmd": c, "raison": "fichier supprimé dans git", "le": time.strftime("%d/%m %H:%M")}
                        )
                        f.sauver(x)
                        f.j(ticket=x["id"], etape="reparation", action="controle_retire", test=c)
            continue
        if st != "echec":
            continue
        if c.strip() == "npm test":
            rouges += [(f"node {p}", extrait) for p in FB.failing_node_tests(extrait)] or [(c, extrait)]
        else:
            rouges.append((c, extrait))
    cree = []
    for c, extrait in rouges:
        ouverts = [
            x for x in L if x.get("statut") in ("a_faire", "bloque", "en_cours") and any(cmd_of(y) == c for y in x.get("controles", []))
        ]
        if ouverts:  # test ahead of an open ticket: THAT ticket will make it pass
            for x in ouverts:
                for y in [x] + [z for z in L if z["id"] in x.get("apres", [])]:
                    if y.get("statut") == "fait":
                        continue
                    chg = y.get("priorite", 5) != 0
                    y["priorite"] = 0
                    if y.get("statut") == "bloque" and str(y.get("raison_blocage", "")).startswith("budget"):
                        if not y.get("analyse_demandee"):  # 11/12 (U217): relaunched with its budget spent, it blocked again at once
                            demander_analyse(
                                f,
                                y,
                                f"budget épuisé ({y.get('raison_blocage')}) ; il doit faire passer {c[-60:]} : à analyser, pas à relancer tel quel",
                            )
                            f.j(ticket=y["id"], etape="reparation", action="budget_epuise_analyse", test=c)
                        if chg:
                            f.sauver(y)
                        continue
                    if y.get("statut") == "bloque" and y.get("etat_final") != "TEST_IMPOSSIBLE" and not y.get("relance_reparation"):
                        for k_ in ("etat_final", "raison_blocage", "test_juge", "relances_mecaniques"):
                            y.pop(k_, None)
                        y.update(
                            statut="a_faire",
                            essais=0,
                            duree_active_s=0,
                            relance_reparation=time.strftime("%d/%m %H:%M"),
                            _edit_format_suivant="whole",
                        )
                        ft = os.path.join(str(f.mem_dir), y["id"], "tentatives.jsonl")
                        if os.path.exists(ft):
                            os.replace(ft, ft.replace(".jsonl", time.strftime("_reparation%d%H%M.jsonl")))
                        chg = True
                    if chg:
                        f.sauver(y)
                        f.j(ticket=y["id"], etape="reparation", action="priorite_0", test=c)
                        cree.append(f"{y['id']} en tête (fait passer {c[-40:]})")
            continue
        if any(x.get("reparation_de") == c and x.get("statut") not in ("fait", "abandonne") for x in L):
            continue
        m = FB.TEST_RE.search(c)
        if not m or not os.path.exists(os.path.join(di, m.group(1))):
            continue
        tc = m.group(1)
        F = R.fichiers_reparation(f, tc, di)
        hd = [
            x for x in FB.paths_outside_repo(open(os.path.join(di, tc), encoding="utf-8", errors="replace").read()) if not os.path.exists(x)
        ]
        if hd:  # 11/12 (U205/U206): the test reads data outside the repo that disappeared; no developer will recreate it by touching code
            if c not in _HD_SAID:
                _HD_SAID.add(c)
                f.j(etape="reparation", action="donnee_hors_depot", test=c, chemins=hd)
                f.discord(
                    f"🧩 {tc} lit une donnée HORS du dépôt qui n'existe plus ({hd[0]}) : à régénérer et versionner dans tests/fixtures/ par le superviseur"
                )
            continue
        ex_ = next((x for c_, _, x in ref if c_ == c), "")
        env_ = G.echec_environnement(ex_, [])
        if env_:  # 11/12 (U212/U214): red because of the factory's environment, no code to repair
            if c not in _HD_SAID:
                _HD_SAID.add(c)
                f.j(etape="reparation", action="environnement", test=c, cause=env_)
                f.discord(
                    f"🧩 {tc} rouge à cause de l'environnement de l'usine ({env_}) : pas de ticket, le superviseur corrige l'environnement"
                )
            continue
        if not F:
            f.j(etape="reparation", action="sans_fichier", test=c, extrait=next((x for c_, _, x in ref if c_ == c), "")[-600:])
            continue
        coupable = culprit_of_red_test(f, di, c)  # 13/12 (U233 to U236): the break may come from a delivered ticket, not from the engine
        if coupable and coupable.get("ticket"):
            if c not in _HD_SAID:
                _HD_SAID.add(c)
                f.j(etape="reparation", action="livraison_en_cause", test=c, commit=coupable["sha"], ticket=coupable["ticket"], sujet=coupable["subject"][:120])
                f.discord(
                    f"🧩 {tc} est rouge à cause de {coupable['ticket']} ({coupable['sha']} : {coupable['subject'][:80]}) : pas de ticket de réparation, "
                    "ce n'est pas le moteur qu'il faut changer mais cette livraison"
                )
            continue
        hist = f.sh(f'git log --format="%h %ad %an : %s" --date=short -4 -- "{tc}" ' + " ".join(f'"{x}"' for x in F), di)[1][-1500:]
        tid = f.nouvel_id()
        tk = f.new_ticket(
            {
                "id": tid,
                "titre": f"Réparer le test rouge {tc}",
                "priorite": 0,
                "fusion": "a_valider",
                "statut": "a_faire",
                "essais": 0,
                "apres": [],
                "fichiers": F,
                "controles": [c],
                "origine": "reparation",
                "reparation_de": c,
                "auteur": "usine (réparation des tests rouges)",
                "spec": (
                    f"Le test {tc} passait et il est ROUGE sur la branche d'intégration : un changement plus récent l'a cassé.\n"
                    f"Sortie du test :\n{extrait[-1200:]}\n\nDerniers changements du test et du code qu'il vérifie :\n{hist}\n\n"
                    "Fais repasser le test en corrigeant le CODE. Ne casse aucune autre fonction. Ne modifie pas le test : s'il est périmé "
                    "(il décrit un comportement que the owner a changé volontairement depuis), le juge du test le corrigera."
                ),
            }
        )
        L.append(tk)
        f.j(ticket=tid, etape="reparation", action="ticket_cree", test=c, fichiers=F)
        cree.append(f"{tid} répare {tc}")
    if cree:
        f.discord("🔧 Tests rouges de l'intégration : " + " ; ".join(cree)[:1500] + " (priorité 0, compte rendu)")


def stabiliser_instables(f: Factory, L: list[dict]) -> None:
    """11/12: a test noted flaky (red then green without change) twice in 7 days -> a stabilisation ticket (priority 1, one
    open per test). It may touch the test itself (flakiness often comes from the test); proof: 5 green runs in a row."""
    di = integration(f)
    if not di:
        return
    depuis: dict[str, str] = {}
    for x in L:
        if x.get("stabilisation_de"):
            depuis[x["stabilisation_de"]] = max(depuis.get(x["stabilisation_de"], ""), x.get("cree_le", ""))
    cree = []
    for c, E in FB.recurring_flaky(str(f.mem_dir / "tests_instables.jsonl"), since=depuis).items():
        if any(x.get("stabilisation_de") == c and x.get("statut") not in ("fait", "abandonne") for x in L):
            continue
        m = FB.TEST_RE.search(c)
        if not m or not os.path.exists(os.path.join(di, m.group(1))):
            continue
        tc = m.group(1)
        try:
            F = [tc] + [x for x in R.fichiers_reparation(f, tc, di) if x != tc][:3]
        except Exception:
            F = [tc]
        tid = f.nouvel_id()
        rouges = "\n---\n".join(str(e.get("sortie_rouge", ""))[-600:] for e in E[-2:])
        tk = f.new_ticket(
            {
                "id": tid,
                "titre": f"Stabiliser le test instable {tc}",
                "priorite": 1,
                "fusion": "a_valider",
                "statut": "a_faire",
                "essais": 0,
                "apres": [],
                "fichiers": F,
                "controles": [c]
                + (
                    [{"cmd": f"node tests/repeter.mjs 5 {tc}", "hors_suite": True, "delai": 1800}]
                    if os.path.isfile(os.path.join(f.root, "tests", "repeter.mjs"))  # Studio tool (Règnes has none)
                    else []
                ),
                "origine": "stabilisation",
                "stabilisation_de": c,
                "cree_le": time.strftime("%Y-%m-%d %H:%M:%S"),
                "auteur": "usine (tests instables)",
                "spec": (
                    f"Le test {tc} est INSTABLE : {len(E)} fois en 7 jours, il a été rouge puis vert au second passage, sans aucun changement de code. "
                    f"Un test instable fait perdre des essais et peut cacher une vraie panne.\nSorties des passages rouges :\n{rouges}\n\n"
                    "Trouve la cause et supprime-la : attente fixe (setTimeout) au lieu d'attendre un état, port fixe (utilise tests/aide_serveur.mjs), "
                    "ordre ou horloge supposés, fichier partagé entre tests, service réel appelé. Tu peux corriger le test lui-même, "
                    "mais sans affaiblir ce qu'il vérifie (mêmes assertions, mêmes valeurs attendues). Preuve exigée : 5 passages verts de suite."
                ),
            }
        )
        L.append(tk)
        f.j(ticket=tid, etape="stabilisation", action="ticket_cree", test=c, fois=len(E))
        cree.append(f"{tid} stabilise {tc} ({len(E)} fois instable)")
    if cree:
        f.discord("🎲 Tests instables : " + " ; ".join(cree)[:1500])


def _run_suite(f: Factory, suite: list[str], d: str) -> list:
    return FB.run_suite(suite, d, f.sh, flaky_log=str(f.mem_dir / "tests_instables.jsonl"))


def demander_analyse(f: Factory, t: dict, note: str) -> None:
    """11/12: what no attempt can fix (an impossible test, a spent budget) goes to the supervision's list, like the
    dashboard's « Envoyer à Claude pour analyse », instead of being relaunched to fail the same way."""
    try:
        with open(f.home / "a_analyser.jsonl", "a", encoding="utf-8") as fh:
            fh.write(
                json.dumps({"ticket": t["id"], "t": time.strftime("%Y-%m-%d %H:%M"), "par": "usine", "note": note}, ensure_ascii=False)
                + "\n"
            )
        t["analyse_demandee"] = time.strftime("%Y-%m-%d %H:%M")
        f.sauver(t)
        f.j(ticket=t["id"], etape="analyse_demandee", par="usine", note=note[:300])
    except Exception as e:
        f.j(ticket=t["id"], etape="analyse_demandee_erreur", erreur=str(e)[:200])


def _blocked(f: Factory, t: dict) -> None:
    with f.lock:
        f.state["bloques"].append(t["id"])


def test_introuvable(t: dict, d: str) -> list[str]:
    """11/12 (U20): the ticket's test file is not in its copy (6 attempts on « can't open file test_fl2v_cli.py »):
    no code can make it pass. A test the ticket itself must write (listed in its files) is not missing."""
    out = []
    for c in t.get("controles", []):
        m = FB.TEST_RE.search(cmd_of(c))
        if m and m.group(1) not in t.get("fichiers", []) and not os.path.exists(os.path.join(d, m.group(1))):
            out.append(m.group(1))
    return out


def test_incoherent(t: dict, d: str) -> list[str]:
    """14/12 (R31, U242): the ticket's JS test imports a project file that does not exist in the copy and is NOT among the
    files the ticket may create: no attempt can make it pass (« un test doit pouvoir passer avec SEULEMENT les fichiers
    du ticket »). Returns the missing imports."""
    fichiers = {str(x).replace("\\", "/") for x in t.get("fichiers", [])}
    out = []
    for c in t.get("controles", []):
        m = FB.TEST_RE.search(cmd_of(c))
        if not m or not m.group(1).endswith((".mjs", ".js", ".jsx")) or m.group(1) in fichiers:
            continue
        for p in FB._local_imports(d, m.group(1)):
            if p not in fichiers and not os.path.exists(os.path.join(d, p)) and p not in out:
                out.append(p)
    return out


def fichiers_ignores_par_git(f: Factory, t: dict, d: str) -> list[str]:
    """14/12 (U244): the ticket's files that .gitignore hides (the loop judges the work with git, so it would see « no change »)."""
    out = []
    for x in t.get("fichiers", []):
        if "*" in x or x.startswith("_usine_"):
            continue
        c, _ = f.sh(f'git check-ignore -q -- "{x}"', d)
        if c == 0:
            out.append(x)
    return out


def rafraichir_tests(f: Factory, t: dict, d: str, suite: list[str]) -> list[str]:
    """11/12 (U216): the ticket's copy is brought up to date with the integration before an attempt, otherwise the
    non-regression judges the ticket against old tests (a test corrected on the integration stayed old in the copy) or
    against old code (12/12: refreshing the test alone made it fail on the copy's older sample_lab_musicien.js).
    When the integration also changed a file being worked on, the work is set aside, the copy merged and the work put
    back; if it does not fit, everything is left as it was. Returns the files brought in."""
    if not integration(f):
        return []
    if f.sh(f"git merge-base --is-ancestor {f.INTEG} HEAD", d)[0] == 0:
        return []  # already up to date
    venus = [x for x in f.sh(f"git -c core.quotepath=false diff --name-only HEAD...{f.INTEG}", d)[1].splitlines() if x.strip()]
    f.sh("git add -N .", d)
    sales = {x for x in f.sh('git -c core.quotepath=false diff --name-only -- . ":(exclude)_usine_*"', d)[1].splitlines() if x.strip()}
    if not venus:
        return []
    f.sh("git reset -q", d)  # a merge refuses an index that differs from HEAD (the « git add -N » marks); the work stays on disk
    mis_de_cote = bool(sales & set(venus))
    if mis_de_cote:  # 12/12 (U216): the integration also changed a file being worked on: set the work aside, merge, put it back
        avant = len(f.sh("git stash list", d)[1].splitlines())
        f.sh('git stash push -q --include-untracked -m "usine : travail mis de côté pour la mise à jour"', d)
        if len(f.sh("git stash list", d)[1].splitlines()) != avant + 1:
            return []  # nothing was set aside: never pop someone else's stash
    c, _ = f.sh(
        f'git -c user.name=Usine -c user.email=usine@local merge -q --no-edit {f.INTEG} -m "Copie remise à jour depuis l\'intégration"', d
    )
    if c != 0:
        f.sh("git merge --abort", d)
        if mis_de_cote:
            f.sh("git stash pop -q", d)
        return []
    if mis_de_cote and f.sh("git stash pop -q", d)[0] != 0:  # the work does not fit on the new version: everything as before
        f.sh("git reset -q --hard ORIG_HEAD", d)
        f.sh("git stash pop -q", d)
        return []
    return venus


def repartir_du_propre(f: Factory, t: dict, d: str, txt: str) -> list[str]:
    """12/12 (U191, U198): the attempt changed nothing and the ticket's file does not even compile (a brace too many left by
    an earlier edit): the model works on wreckage it no longer understands. Once per ticket, its files go back to the
    version of the branch (a new file is removed). Returns the files put back."""
    if t.get("reparti_du_propre") or not re.search(r"SyntaxError|IndentationError|TabError|Transform failed", txt):
        return []
    remis = []
    for x in t.get("fichiers", []):
        if "*" in x or not os.path.exists(os.path.join(d, x)) or os.path.basename(x) not in txt:
            continue
        f.sh(f'git reset -q -- "{x}"', d)
        if f.sh(f'git cat-file -e "HEAD:{x}"', d)[0] == 0:
            ok = f.sh(f'git checkout -q HEAD -- "{x}"', d)[0] == 0
        else:
            os.remove(os.path.join(d, x))
            ok = True
        if ok:
            remis.append(x)
    if remis:
        t["reparti_du_propre"] = True
        t.pop("arbres", None)
    return remis


def traiter(f: Factory, t: dict, L: list[dict]) -> None:
    d, br = copie(f, t)
    manque = test_introuvable(t, d)
    if manque:  # before any token is spent
        t["statut"] = "bloque"
        t["etat_final"] = "TEST_IMPOSSIBLE"
        t["raison_blocage"] = "test introuvable : " + ", ".join(manque)
        f.sauver(t)
        f.j(ticket=t["id"], statut="bloque", raison="test_introuvable", tests=manque)
        f.discord(f"🔴 {t['id']} non lancé : son test {', '.join(manque)} n'existe pas dans sa copie. Confié à la supervision.")
        demander_analyse(f, t, f"test introuvable ({', '.join(manque)}) : l'écrire ou corriger les contrôles, puis relancer")
        _blocked(f, t)
        return
    incoh = test_incoherent(t, d)
    if incoh:  # 14/12: the test needs a file the ticket may not create -> no attempt can succeed
        t["statut"] = "bloque"
        t["etat_final"] = "TEST_IMPOSSIBLE"
        t["raison_blocage"] = "test incohérent avec les fichiers du ticket : il importe " + ", ".join(incoh) + ", absent et non autorisé"
        f.sauver(t)
        f.j(ticket=t["id"], statut="bloque", raison="test_incoherent", fichiers=incoh)
        f.discord(f"🔴 {t['id']} non lancé : son test importe {', '.join(incoh)}, qui n'existe pas et n'est pas dans ses fichiers. Confié à la supervision.")
        demander_analyse(f, t, f"test incohérent : il importe {', '.join(incoh)} ; ajouter ce fichier au ticket ou corriger le test, puis relancer")
        _blocked(f, t)
        return
    ignores = fichiers_ignores_par_git(f, t, d)
    if ignores:  # 14/12 (U244): a file git ignores is never seen as changed: « AUCUN CHANGEMENT » on correct code, then blocked
        t["statut"] = "bloque"
        t["etat_final"] = "TEST_IMPOSSIBLE"
        t["raison_blocage"] = "fichier ignoré par git : " + ", ".join(ignores)
        f.sauver(t)
        f.j(ticket=t["id"], statut="bloque", raison="fichier_ignore_par_git", fichiers=ignores)
        f.discord(f"🔴 {t['id']} non lancé : {', '.join(ignores)} est ignoré par .gitignore, le travail n'y serait jamais vu. Confié à la supervision.")
        demander_analyse(f, t, f"fichier ignoré par git ({', '.join(ignores)}) : ajouter une exception au .gitignore ou déplacer le fichier, puis relancer")
        _blocked(f, t)
        return
    f.j(ticket=t["id"], etape="controle_ticket", ok=True)  # 14/12: the 3 guards passed (test present, coherent, not ignored)
    retour = t.get("dernier_retour", "")
    n0 = t.get("essais", 0)
    debut = time.time()
    suite = [c for c in FB.regression_suite(L, t["id"], f.root) if c not in [cmd_of(x) for x in t.get("controles", [])]]
    if f.conf.get("suite_dossiers"):  # 14/12 (R36)
        propres = [cmd_of(x) for x in t.get("controles", [])]
        suite += [c for c in FB.folder_tests(L, f.conf["suite_dossiers"], f.root, t["id"]) if c not in suite and c not in propres]
    try:
        maj = rafraichir_tests(f, t, d, suite)
        if maj:
            f.j(ticket=t["id"], etape="tests_mis_a_jour", depuis="integration", tests=maj)
    except Exception as e:
        f.j(ticket=t["id"], etape="tests_mis_a_jour_erreur", erreur=str(e)[:300])
    if suite and integration(
        f
    ):  # reference: the suite on the integration; a test already red or missing is set aside and REPORTED (never counted green)
        f.phase("non-régression (référence)", ticket=t["id"])
        ref = _run_suite(f, suite, f.DINT)
        ecart = [(c, st) for c, st, _ in ref if st != "ok"]
        if (
            any(st == "echec" for _, st in ecart) and FB.kill_orphan_servers()
        ):  # an orphan test server distorts the reference: kill it and measure again
            f.j(ticket=t["id"], etape="orphelins_tues")
            ref = _run_suite(f, suite, f.DINT)
            ecart = [(c, st) for c, st, _ in ref if st != "ok"]
        try:
            noter_reference(f, ref, f.DINT)  # 11/12: last-green marker
        except Exception as e:
            f.j(ticket=t["id"], etape="reference_erreur", erreur=str(e)[:300])
        if ecart:
            try:
                reparer_rouges(f, ref, L)
            except Exception as e:
                f.j(ticket=t["id"], etape="reparation_erreur", erreur=str(e)[:300])
            f.j(ticket=t["id"], etape="non_regression_reference", ecartes=[f"{c} [{st}]" for c, st in ecart])
            f.discord(
                f"⚠️ {t['id']} : {len(ecart)} test(s) déjà rouge(s) ou introuvable(s) sur l'intégration, écartés de la suite : "
                + " ; ".join(f"{c[-50:]} [{st}]" for c, st in ecart)[:600]
            )
        suite = [c for c, st, _ in ref if st == "ok"]
        try:
            stabiliser_instables(f, L)  # 11/12: a test re-run green twice in 7 days becomes a ticket
        except Exception as e:
            f.j(ticket=t["id"], etape="stabilisation_erreur", erreur=str(e)[:300])
    k = n0
    maxk = f.conf.get("whole_max_lignes", 300)
    relances = f.conf.get("relances_mecaniques", 2)
    while True:
        if t.get("repare_par_juge"):  # repair ticket: the judge proved the test was stale and the fixed test passes, nothing left to code
            t["statut"] = "fait"
            t["integre"] = True
            f.sauver(t)
            f.j(ticket=t["id"], etape="reparation", action="test_perime_corrige")
            f.discord(f"🔧 {t['id']} : {t.get('reparation_de')} était périmé, corrigé par le juge et vert sur l'intégration")
            return
        raison = FB.budget(t, f.conf)
        if raison:  # G4: stop cleanly rather than deliver something false
            if not t.get("test_juge") and "CONTRÔLES EN ÉCHEC" in retour:  # before blocking: is the test wrong?
                t["test_juge"] = True
                f.sauver(t)
                if R.juger_test(f, t, d, retour):
                    retour = "Le test d'acceptation était faux : il a été corrigé (correction prouvée)."
                    t["essais"] = max(0, t.get("essais", 0) - 2)
                    k = t["essais"]
                    f.sauver(t)
                    continue
            if R.simplifier(f, t, d):  # a second chance with a simpler spec
                k = 0
                retour = ""
                continue
            if R.redecouper(f, t, d, L):
                R.rapport(f, t, "DECOUPE", debut, d)
                return
            t["statut"] = "bloque"
            t["etat_final"] = "NEEDS_HUMAN_REVIEW"
            t["raison_blocage"] = "budget : " + raison
            f.sauver(t)
            f.j(ticket=t["id"], statut="bloque", raison="budget", detail=raison)
            R.rapport(f, t, f"NEEDS_HUMAN_REVIEW (budget : {raison})", debut, d)
            f.discord(
                f"🔴 {t['id']} arrêté : budget atteint ({raison}). Prolongation possible seulement avec justification écrite (champ « prolongation » du ticket)."
            )
            _blocked(f, t)
            return
        if (pause_requested(f.home) or PM.read(f.home)) and k > n0:  # 09/12: the model bench waits 90 min at most; give way between two attempts
            t["dernier_retour"] = retour[-6000:]
            f.sauver(t)
            f.j(ticket=t["id"], etape="pause_banc" if pause_requested(f.home) else "pause_demandee", essais=k)  # stays a_faire: resumed at the same attempt after the pause
            R.rapport(f, t, "PAUSE (banc des modèles)" if pause_requested(f.home) else "PAUSE (demandée)", debut, d)
            return
        k += 1
        t["essais"] = k
        f.sauver(t)
        f.phase("développeur", ticket=t["id"], essai=k)
        ET.attempt_start(t["id"], k, sha_of(f.sh("git rev-parse HEAD", d)[1]), db=f.db)
        f.attendre_studio()
        n_, note_ = FB.resync(d, base_depart(f, t), f.sh)
        if n_ or note_:
            f.j(ticket=t["id"], essai=k, etape="resync", commits=n_, note=note_)
        t0_ = time.time()
        avant = etat_principal(f)
        c, out = 1, ""
        attentes_gpu = 0
        rep = -1
        while rep < relances:  # technical failures: restarted at once, without counting an attempt
            rep += 1
            if t.get("_edit_format_suivant"):
                fs_ = t.pop("_edit_format_suivant")
                if fs_ != "whole" or max([R.nb_lignes(d, x) for x in t.get("fichiers", [])] or [0]) <= maxk:
                    t["_edit_format"] = fs_
            t0_ = time.time()
            c, out = R.developpeur(f, t, d, retour)
            f.j(
                ticket=t["id"],
                essai=k,
                etape="dev",
                code=c,
                fin=out[-300:],
                s=round(time.time() - t0_),
                modele=f.last_model,
                format=t.get("_edit_format") or f.conf.get("edit_format", "diff"),
                lignes_max=max([R.nb_lignes(d, x) for x in t.get("fichiers", [])] or [0]),
            )  # 11/12: measures for the retrospective
            meca = G.echec_mecanique(f, c, out, d)
            if meca == "gpu" and attentes_gpu < 40:  # 15/12 (U192): the card was taken, Aider never ran: wait, then the same attempt
                attentes_gpu += 1
                rep -= 1
                f.j(ticket=t["id"], essai=k, etape="attente_gpu", fois=attentes_gpu, raison=out[-200:])
                f.attendre_studio()
                time.sleep(30)
                f.phase("développeur", ticket=t["id"], essai=k)
                continue
            if not meca or rep == relances:
                break
            f.j(ticket=t["id"], essai=k, etape="relance_mecanique", type=meca, relance=rep + 1)
            t["relances_mecaniques"] = t.get("relances_mecaniques", 0) + 1
            if meca == "reseau":
                f.liberer_gpu()
                time.sleep(f.conf.get("pause_reseau_s", 30))
            elif max([R.nb_lignes(d, x) for x in t.get("fichiers", [])] or [0]) <= maxk:
                t["_edit_format"] = "whole"  # aider cannot write its SEARCH/REPLACE blocks: whole file (short files only)
            # 11/12 (U205): in "whole" on sample_lab_api.js (2005 lines), gpt-oss rewrote 20 000 tokens in 8 min, three times
        t.pop("_edit_format", None)
        ident_ = False
        try:  # P2 (11/12): real progress of the attempt (did the code change?) and tokens used, to stop a silent loop
            ab_ = FB.tree_fingerprint(d, f.sh)
            je_, js_ = FB.aider_tokens(out)
            t["jetons"] = t.get("jetons", 0) + je_ + js_
            t["arbres"] = ((t.get("arbres") or []) + [ab_])[-4:]
            ident_ = bool(ab_) and len(t["arbres"]) >= 2 and t["arbres"][-1] == t["arbres"][-2]
            f.j(ticket=t["id"], essai=k, etape="progres", arbre=ab_[:10], identique=ident_, jetons_essai=je_ + js_, jetons=t["jetons"])
        except Exception as e:
            f.j(ticket=t["id"], essai=k, etape="progres_erreur", erreur=str(e)[:200])
        # 09/12 (U184, 4 attempts): aider applies part of the SEARCH/REPLACE blocks and rejects those that do not match exactly;
        # the code stays half-changed, the attempt is not "mechanical" and the same error comes back. Short files: next attempt rewrites the whole file.
        if any(x in out for x in G.MECA_EDITION[:6]) and all(
            not os.path.exists(os.path.join(d, x)) or R.nb_lignes(d, x) < 300 for x in t.get("fichiers", []) if "*" not in x
        ):
            t["_edit_format_suivant"] = "whole"
            f.j(ticket=t["id"], essai=k, etape="edition_partielle", suite="whole")
        viol = proteger_principal(f, avant, depuis=t0_)
        if viol:
            f.j(ticket=t["id"], essai=k, etape="ALERTE_depot_principal", fichiers=viol)
        if getattr(f, "respectes_principal", None):  # untracked or modified before the attempt began: not touched
            f.j(ticket=t["id"], essai=k, etape="depot_principal_respecte", fichiers=f.respectes_principal)
        hors = hors_perimetre(f, t, d)
        if hors:
            f.j(ticket=t["id"], essai=k, etape="hors_perimetre", fichiers=hors)
        f.phase("contrôles")
        ok, txt = R.controles(f, t, d)
        f.j(ticket=t["id"], essai=k, etape="controles", ok=ok)
        m_env = "" if ok else G.echec_environnement(txt, t.get("fichiers", []))
        absent_projet = (
            bool(m_env) and f"'{m_env}'" in txt and "Cannot find" in txt and bool(FB.missing_packages(f"import '{m_env}'", d))
        )  # 11/12 (U194): a JS package missing from package.json is certain at the first failure
        if m_env and (
            absent_projet or m_env in t.get("module_absent_vu", [])
        ):  # a JS package the project does not have: at once; otherwise twice in a row on the same missing module
            t["statut"] = "bloque"
            t["etat_final"] = "TEST_IMPOSSIBLE"
            t["raison_blocage"] = f"test impossible : module « {m_env} » absent de l'environnement"
            f.sauver(t)
            f.j(ticket=t["id"], statut="bloque", raison="test_impossible", module=m_env)
            R.rapport(f, t, f"BLOCKED (test impossible : module {m_env} absent)", debut, d)
            f.discord(
                f"🔴 {t['id']} arrêté : son test importe « {m_env} », "
                + ("qui n'est pas dans le projet (package.json)" if absent_projet else "absent hors Blender/de l'environnement")
                + ". Il ne pourra jamais passer : test confié à la supervision pour réécriture."
            )
            demander_analyse(
                f, t, f"test impossible : il importe « {m_env} », absent du projet ; réécrire le test sans ce module puis relancer"
            )
            _blocked(f, t)
            return
        if m_env:
            t["module_absent_vu"] = sorted(set(t.get("module_absent_vu", [])) | {m_env})
        if ok and f.conf.get("lint", True):  # before non-regression and review: mechanical errors found without AI, with the exact line
            f.phase("lint")
            ok, txt_l = G.lint(f, t, d)
            if not ok and "already been declared" in txt_l:
                enleves = G.dedoublonner_imports(f, t, d)
                if enleves:  # 11/12 (U217): an import written twice is fixed without spending an attempt
                    f.j(ticket=t["id"], essai=k, etape="lint_correction_auto", import_en_double=enleves)
                    ok, txt_l = G.lint(f, t, d)
            f.j(ticket=t["id"], essai=k, etape="lint", ok=ok, detail=txt_l[:400])
            if not ok:
                txt = txt_l
        Rs: list = []
        if ok and suite:  # non-regression: the tests of tickets already delivered must still pass
            f.phase("non-régression")
            Rs = _run_suite(f, suite, d)
            rouges = [r for r in Rs if r[1] != "ok"]
            f.j(ticket=t["id"], essai=k, etape="non_regression", ok=not rouges, tests=len(Rs), rouges=[r[0] for r in rouges])
            # 09/12 (U185 blocked by U184's wrong test): only tests of "fait" tickets (reviewed) block; a test of a ticket still
            # "a_valider" that turns red is REPORTED (ticket + notification) for the supervisor to decide, but uses no attempt
            nv = set(FB.tests_to_validate(L, t["id"], f.root))
            douteux = [r for r in rouges if r[0] in nv]
            rouges = [r for r in rouges if r[0] not in nv]
            if douteux:
                t["regressions_a_verifier"] = sorted(set(t.get("regressions_a_verifier", [])) | {r[0] for r in douteux})
                f.j(ticket=t["id"], essai=k, etape="regression_non_validee", tests=[r[0] for r in douteux])
            if rouges:
                ok = False
                txt = (
                    "RÉGRESSION : un test d'un ticket déjà livré échoue maintenant. Ne le modifie pas : corrige ton code pour qu'il passe à nouveau.\n\n"
                    + "\n\n".join(f"$ {c_}\n-> {st}\n{x[-1200:]}" for c_, st, x in rouges)
                )
        t["duree_active_s"] = round(t.get("duree_active_s", 0) + time.time() - t0_)
        if ok:
            # 12/12 (U183): a test that leaves files in the copy (tmp-aq79di/, process.exit before its cleaning) had them
            # counted as the developer's: green code refused as « hors périmètre ». The developer's own were removed above.
            restes = hors_perimetre(f, t, d)
            if restes:
                f.j(ticket=t["id"], essai=k, etape="restes_des_tests", fichiers=restes[:10], nombre=len(restes))
            if _deliver(f, t, d, br, k, txt, Rs, debut):
                return
            retour = t.pop("_retour_relecture", "")
        else:
            retour = "CONTRÔLES EN ÉCHEC :\n" + txt + G.detail_echecs(txt, d)
        if viol:
            retour = (
                f"INTERDIT : tu as modifié le dépôt principal {f.root} ({', '.join(viol)}) ; c'est annulé. "
                "Travaille UNIQUEMENT dans le dossier courant avec des chemins RELATIFS (ex. projets/3d/x.py).\n\n"
            ) + retour
        if hors:
            retour = (
                f"ATTENTION : tu as créé ou modifié des fichiers HORS du ticket, ils ont été supprimés : {', '.join(hors)}. "
                f"Les SEULS fichiers autorisés sont : {', '.join(t.get('fichiers', []))}.\n\n"
            ) + retour
        remis = repartir_du_propre(f, t, d, retour) if ident_ else []
        if remis:
            f.j(ticket=t["id"], essai=k, etape="reparti_du_propre", fichiers=remis)
            retour = (
                f"TON CODE NE COMPILAIT PLUS et ton essai n'y a rien changé : {', '.join(remis)} a été REMIS À SA VERSION D'ORIGINE. "
                "Repars de ce fichier propre et refais la spec en entier, en vérifiant les accolades et l'indentation.\n\n"
                "Pour mémoire, l'erreur de l'ancien code :\n"
            ) + retour
        elif ident_:
            retour = (
                "AUCUN CHANGEMENT : ton essai n'a rien modifié au code par rapport à l'essai précédent. Refaire pareil donnera la même erreur : "
                "modifie réellement les fichiers du ticket.\n\n"
            ) + retour
        t["dernier_retour"] = retour[-6000:]
        f.sauver(t)
        sig = G.signature(retour)
        f.noter_tentative(t, essai=k, echec=("controles" if "CONTRÔLES EN ÉCHEC" in retour else "audit"), sig=sig, extrait=retour[-400:])
        if "CONTRÔLES EN ÉCHEC" in retour:  # 14/12 (the owner): tests failed -> rules for the developer, and the plan reviewed
            f.attendre_studio()  # 15/12 (U192): these helpers call a model; refused while ComfyUI works, they failed for nothing
            try:
                R.ameliorer_regles(f, t, d, retour, k)
            except Exception as e:
                f.j(ticket=t["id"], essai=k, etape="regles", ok=False, erreur=str(e)[:200])
            try:
                if R.revue_plan(f, t, d, retour, k):
                    retour = "LE PLAN A ÉTÉ REVU après tes échecs : suis le NOUVEAU plan de l'architecte ci-dessus.\n\n" + retour
                    t["dernier_retour"] = retour[-6000:]
                    f.sauver(t)
            except Exception as e:
                f.j(ticket=t["id"], essai=k, etape="revue_plan", ok=False, erreur=str(e)[:200])
        S = [x.get("sig") for x in f.tentatives(t) if x.get("sig")]
        if (
            len(S) >= 2 and S[-1] == S[-2] and "CONTRÔLES EN ÉCHEC" in retour and not t.get("test_juge")
        ):  # same error twice: is the test wrong?
            t["test_juge"] = True
            f.sauver(t)
            if R.juger_test(f, t, d, retour):
                retour = "Le test d'acceptation était faux : il a été corrigé (correction prouvée). Relance les contrôles ; ne change le code que si c'est encore nécessaire."
                t["dernier_retour"] = retour
                f.sauver(t)
                continue
        A_ = [a for a in (t.get("arbres") or []) if a]
        stagne_ = len(A_) >= 3 and len(set(A_[-3:])) == 1  # P2 (11/12): three attempts without any code change
        if not remis and (
            G.is_looping(S) or stagne_
        ):  # LOOP: the same error three times out of five -> stop, no point starting again identically
            f.attendre_studio()  # 15/12 (U192): simplify / split refused by the GPU gate during a video = blocked for nothing
            if R.simplifier(f, t, d):
                k = 0
                retour = ""
                continue
            if R.redecouper(f, t, d, L):
                R.rapport(f, t, "DECOUPE", debut, d)
                return
            t["statut"] = "bloque"
            t["etat_final"] = "BLOCKED"
            f.sauver(t)
            f.j(ticket=t["id"], statut="bloque", raison="boucle", sig=sig, type="stagnation" if stagne_ else "meme_erreur")
            R.rapport(f, t, "BLOCKED (même erreur 3 fois de suite)", debut, d)
            f.discord(f"🔴 {t['id']} bloqué : la même erreur 3 fois de suite ({str(retour)[-160:]})")
            _blocked(f, t)
            return


def deja_fait(f: Factory, t: dict, d: str, k: int, debut: float) -> bool:
    """15/12 (R34, « R32.2 Mettre à jour l'export de specialPrice ») : the work was already done by the previous sub-ticket.
    Its own test and the whole suite were green, but the developer had nothing to change: the reviewer refused « AUCUN
    CHANGEMENT » three times and the ticket was blocked as a stagnation. Green controls + non-regression with NO change
    in the copy, and nothing of the ticket's files differing from the integration = the ticket is already satisfied:
    closed as done (nothing to merge). Its test, if the integration does not have it, leaves the suite."""
    f.sh("git add -N .", d)
    if f.sh('git diff --quiet -- . ":(exclude)_usine_*"', d)[0] == 0 and t.get("fichiers"):
        fich = [x for x in t.get("fichiers", []) if "*" not in x]
        if not fich or f.sh(f"git diff --quiet {f.INTEG} HEAD -- " + " ".join(f'"{x}"' for x in fich), d)[0] != 0:
            return False  # the ticket's own files differ from the integration: real work to deliver
        ctl = []
        for c in t.get("controles", []):
            c = dict(c) if isinstance(c, dict) else {"cmd": c}
            m = FB.TEST_RE.search(c["cmd"])
            if m and not os.path.exists(os.path.join(f.DINT, m.group(1))):
                c["hors_suite"] = True
            ctl.append(c if len(c) > 1 else c["cmd"])
        t["controles"] = ctl
        t["statut"] = "fait"
        t["etat_final"] = "DEJA_FAIT"
        t["deja_fait"] = f"{time.strftime('%d/%m %H:%M')} : contrôles et non-régression verts sans aucun changement, essai {k}"
        t.pop("dernier_retour", None)
        f.sauver(t)
        f.j(ticket=t["id"], essai=k, etape="deja_fait", statut="fait")
        R.rapport(f, t, "DEJA_FAIT (rien à changer, tout est vert)", debut, d)
        f.discord(f"✅ {t['id']} : déjà fait (ses contrôles et toute la suite sont verts sans rien changer), fermé sans fusion")
        return True
    return False


def _deliver(f: Factory, t: dict, d: str, br: str, k: int, txt: str, Rs: list, debut: float) -> bool:
    """Review -> capture -> designer -> verifier without AI -> commit -> proof -> merge. True when the ticket left the loop;
    False with t["_retour_relecture"] set when the attempt is refused."""
    if deja_fait(f, t, d, k, debut):
        return True
    f.phase("relecture")
    okr, pr = R.relecteur(f, t, d)
    f.j(ticket=t["id"], essai=k, etape="relecture", ok=okr, problemes=pr[:400])
    okd, pd = (True, "")
    if okr:  # LOT 3: real capture (blocking if the page is empty, in error or without the expected texts), then the designer (advisory)
        f.phase("capture")
        okd, pd, rem, png = R.capture_ecran(f, t, d, k)
        page_ = t.pop("_capture_page", "")
        if png:
            f.j(ticket=t["id"], essai=k, etape="capture", ok=okd, png=png, page=page_, problemes=pd[:400], remarques=rem[:300])
        if okd and png:
            f.phase("design")
            okv, pv = R.designer(f, t, d, png)
            f.j(ticket=t["id"], essai=k, etape="design", ok=okv, consultatif=True, problemes=pv[:400])
            if not okv:
                t["remarques_designer"] = pv[:1500]
    chg_ = None
    if (
        okr and okd and f.conf.get("verificateur", True)
    ):  # P1 (11/12): verifier without AI on the real diff, independent of developer and reviewer
        try:
            chg_ = PV.diff_index(d, f.sh)
            pbv_ = PV.verify(d, t.get("fichiers", []), f.sh, chg_)
        except Exception as e:
            pbv_ = []
            f.j(ticket=t["id"], essai=k, etape="verificateur_erreur", erreur=str(e)[:200])
        f.j(ticket=t["id"], essai=k, etape="verificateur", ok=not pbv_, problemes=" | ".join(pbv_)[:400])
        if pbv_:
            okd = False
            pd = (pd + "\n" if pd else "") + "VÉRIFICATEUR SANS IA :\n- " + "\n- ".join(pbv_)
    if not (okr and okd):
        t["_retour_relecture"] = "RELECTURE / DESIGN :\n" + pr + "\n" + pd
        return False
    for f_ in ("_usine_consigne.md", "_usine_ordre.txt"):
        if os.path.exists(os.path.join(d, f_)):
            os.remove(os.path.join(d, f_))
    try:
        chg_ = PV.diff_index(d, f.sh)
    except Exception:
        chg_ = chg_ or ([], "")
    base_ = sha_of(f.sh("git rev-parse HEAD", d)[1])
    f.sh("git add -A", d)
    f.sh("git reset -q -- node_modules", d)
    for f_ in t.get("fichiers", []):  # a folder ignored by .gitignore (projets/*) must not lose the work
        if "*" not in f_ and os.path.exists(os.path.join(d, f_)):
            f.sh(f'git add -f -- "{f_}"', d)
    f.sh(f'git commit -q -m "{t["id"]} {t["titre"]} (usine locale, essai {k})"', d)
    prv_ = None
    try:  # P1 (11/12): proof of delivery (memoire/<id>/preuve.json); nothing is delivered on an agent's word
        lim_ = ([f"remarques du designer (consultatives) : {t['remarques_designer'][:300]}"] if t.get("remarques_designer") else []) + (
            [f"rougit le test de tickets non validés : {', '.join(t['regressions_a_verifier'])}"] if t.get("regressions_a_verifier") else []
        )
        prv_ = PV.write(
            f.memoire(t),
            t,
            CT.contract(t, f.conf, f.local_bins),
            sha_of(f.sh("git rev-parse HEAD", d)[1]),
            base_,
            br,
            chg_,
            {"ok": True, "cmds": [cmd_of(c_) for c_ in t.get("controles", [])], "sortie": txt[-1500:]},
            [{"cmd": c_, "statut": s_, "non_bloquant": c_ in t.get("regressions_a_verifier", [])} for c_, s_, _ in Rs],
            {"ok": True, "actif": f.conf.get("lint", True)},
            {"ok": okr, "remarques": pr[:600]},
            {"ok": okd, "detail": pd[:600]},
            lim_,
        )
        f.j(ticket=t["id"], essai=k, etape="preuve", complete=prv_["complete"], manques=prv_["manques"], commit=(prv_["commit"] or "")[:10])
    except Exception as e:
        f.j(ticket=t["id"], essai=k, etape="preuve_erreur", erreur=str(e)[:200])
    if prv_ and not prv_["complete"]:  # green tests but nothing delivered (empty commit): honest report, no "delivered"
        t["statut"] = "bloque"
        t["etat_final"] = "INCOMPLETE"
        t["raison_blocage"] = "preuve incomplète : " + " ; ".join(prv_["manques"])
        f.sauver(t)
        f.j(ticket=t["id"], statut="bloque", raison="preuve_incomplete", manques=prv_["manques"])
        R.rapport(f, t, "INCOMPLETE (" + " ; ".join(prv_["manques"]) + ")", debut, d)
        f.discord(
            f"🟠 {t['id']} : contrôles verts mais preuve de livraison incomplète ({' ; '.join(prv_['manques'])}). Bloqué pour le superviseur."
        )
        _blocked(f, t)
        return True
    if t.get("fusion") == "auto":
        c2, o2 = f.sh(f"git merge --no-ff --no-edit {br}", f.root)
        if c2 != 0:
            f.sh("git merge --abort", f.root)
            t["statut"] = "a_valider"
            t["dernier_retour"] = "fusion en conflit :\n" + o2[-1500:]
        else:
            t["statut"] = "fait"
    else:
        t["statut"] = "a_valider"
        di = integration(f)
        c3, o3 = f.sh(f"git merge --no-ff --no-edit {br}", di) if di else (1, "pas de branche d'intégration")
        if c3 != 0 and di:
            f.sh("git merge --abort", di)
        t["integre"] = c3 == 0
        if c3 != 0:
            f.j(ticket=t["id"], etape="integration_echec", detail=o3[-600:])
    f.sauver(t)
    f.j(ticket=t["id"], statut=t["statut"], essais=k, integre=t.get("integre"))
    # 17/12 (the owner): a message of its own for every delivery, with where to find it
    f.discord(f"📦 Livré : {t['id']} · {str(t.get('titre', ''))[:90]} · {k} essai(s) · {t['statut']} · http://127.0.0.1:8765/#/code/{f.home.name}/{t['id']}")
    if t.get("regressions_a_verifier"):
        f.discord(
            f"⚠️ {t['id']} livré mais fait rougir le test d'un ticket non validé : {', '.join(t['regressions_a_verifier'])[:300]} — le superviseur tranche (test faux ou vraie régression)"
        )
    try:
        R.apprendre(f, t, d)  # shared memory: what cost attempts here must not cost the next ticket
    except Exception as e:
        f.j(ticket=t["id"], etape="pieges_erreur", erreur=str(e)[:200])
    f.noter_tentative(t, essai=k, echec=None)
    R.rapport(f, t, "SUCCEEDED" if t["statut"] == "fait" else "NEEDS_HUMAN_REVIEW", debut, d)
    with f.lock:
        (f.state["faits"] if t["statut"] == "fait" else f.state["a_valider"]).append(t["id"])
    return True


# ---------------------------------------------------------------------------------------------- start-up, watchers, main loop
def reprendre(f: Factory) -> None:
    """P0: attempts started and never finished (crash, PC reboot) are given back, 3 resumes at most per ticket."""
    for x_ in ET.resume(db=f.db):
        try:
            fp = str(f.tk_dir / (x_["ticket"] + ".json"))
            t_ = json.load(open(fp, encoding="utf-8"))
            t_["_f"] = fp
            rep_ = t_.get("reprises", [])
            if (
                t_.get("statut") == "a_faire" and int(t_.get("essais", 0)) == int(x_["essai"]) > 0 and len(rep_) < 3
            ):  # 3 resumes at most: else the ticket is what crashes
                t_["essais"] = int(x_["essai"]) - 1
                rep_.append({"essai": x_["essai"], "debut": x_["debut"], "le": time.strftime("%d/%m %H:%M")})
                t_["reprises"] = rep_
                f.sauver(t_)
            f.j(
                ticket=x_["ticket"],
                etape="reprise",
                essai=x_["essai"],
                debut=x_["debut"],
                commit_depart=x_.get("commit_depart"),
                essai_rendu=len(rep_) <= 3,
            )
        except Exception as e_:
            f.j(etape="reprise_erreur", ticket=x_.get("ticket"), erreur=str(e_)[:200])


def resume_jour(f: Factory) -> str:
    """Summary of the last 24 h from journal.jsonl: delivered, blocked, split, attempts, restarts, lessons, next work."""
    lim = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 86400))
    E = []
    if f.journal_path.exists():
        for x in open(f.journal_path, encoding="utf-8", errors="ignore"):
            try:
                y = json.loads(x)
            except Exception:
                continue
            if str(y.get("t", "")) >= lim:
                E.append(y)
    T = {t["id"]: t for t in f.tickets()}
    liv = sorted({x["ticket"] for x in E if x.get("statut") in ("fait", "a_valider") and x.get("ticket")})
    blo = sorted({x["ticket"] for x in E if x.get("statut") == "bloque" and x.get("ticket")})
    dec = [f"{x['ticket']} -> {', '.join(x.get('sous_tickets', []))}" for x in E if x.get("statut") == "decoupe"]
    ess = sum(1 for x in E if x.get("etape") == "dev")
    meca = sum(1 for x in E if x.get("etape") == "relance_mecanique")
    retro = sum(1 for x in E if x.get("etape") == "relecture_retrogradee")
    pg = [x.get("piege", "")[:90] for x in E if x.get("etape") in ("piege_ajoute", "piege_propose")]
    plans = sorted({x["item"] for x in E if x.get("etape") == "planificateur_plan"})
    ko_lint = sum(1 for x in E if x.get("etape") == "lint" and not x.get("ok"))
    att = [t["id"] for t in T.values() if t.get("statut") == "a_valider" and not t.get("integre")]
    suiv = ORD.trier(list(T.values()), [t for t in T.values() if f.pret(t, list(T.values()))], f.home)

    def nom(i):
        return f"{i} {str(T.get(i, {}).get('titre', ''))[:45]}"

    L = [
        f"🗓️ **Usine : résumé des dernières 24 h** ({time.strftime('%d/%m %H:%M')})",
        f"✅ Livrés : {len(liv)}" + ("".join(f"\n  • {nom(i)}" for i in liv) if liv else ""),
        f"🔴 Bloqués : {len(blo)}"
        + (
            "".join(f"\n  • {nom(i)} ({T.get(i, {}).get('raison_blocage') or T.get(i, {}).get('etat_final', '')})" for i in blo)
            if blo
            else ""
        ),
        *(["🔪 Redécoupés : " + " ; ".join(dec)] if dec else []),
        *([f"📐 Plans écrits : {', '.join(plans)}"] if plans else []),
        f"🔁 {ess} essais de développement, {meca} relances techniques, {ko_lint} refus du lint, {retro} remarques du relecteur rétrogradées",
        *(["🧠 Nouveaux pièges : " + " | ".join(pg)] if pg else []),
        *([f"👀 À relire par Opus / toi : {', '.join(att)}"] if att else []),
        "➡️ Ensuite : " + (nom(suiv[0]["id"]) if suiv else "rien de prêt (rédacteur / planificateur au prochain tour)"),
    ]
    return "\n".join(L)


def start_watchers(f: Factory, stop: threading.Event) -> None:
    """veilleur (lot 1: a phase unchanged for veille_min minutes = one alert per phase), rapporteur (every rapport_min
    minutes, no AI) and quotidien (at resume_heure: cleaning of copies and archives, then the 24 h summary)."""

    def veilleur():
        deja = None
        while not stop.wait(60):
            with f.lock:
                e = dict(f.state)
            a = FB.watch(e, time.time(), f.conf.get("veille_min", 25) * 60)
            cle = (e.get("ticket"), e.get("phase"), e.get("phase_ts"))
            if a and cle != deja:
                f.discord("⏰ " + a)
                f.j(etape="veille_alerte", detail=a)
                deja = cle

    def rapporteur():
        while not stop.wait(f.conf.get("rapport_min", 15) * 60):
            with f.lock:
                e = dict(f.state)
            f.discord(FB.status_report(e, f.tickets(), time.strftime("%H:%M"), f.conf["max_essais"]))

    def quotidien():
        deja = None
        while not stop.wait(60):
            if time.strftime("%H:%M") != f.conf.get("resume_heure", "08:00") or deja == time.strftime("%Y-%m-%d"):
                continue
            deja = time.strftime("%Y-%m-%d")
            try:
                m = menage(f) if f.conf.get("menage", True) else []
                arch = f.conf.get("archives")
                a = (
                    FB.purge_archives(os.path.join(f.root, arch), f.conf.get("archives_jours", 15), f.root, f.sh) if arch else []
                )  # the owner's decision of 01/12: 15 days
                if a:
                    f.j(etape="archives_purgees", dossiers=a)
                au_ = f.conf.get("menage_audio")  # 11/12: outputs of the audio tasks (the owner did this cleaning by hand)
                if au_ and os.path.exists(au_):
                    ma_ = f.sh(f'"{f.python()}" "{au_}"', os.path.dirname(au_), timeout=600)[1].strip().splitlines()
                    f.j(etape="menage_audio", resultat=(ma_ or [""])[-1][:300])
                else:
                    ma_ = []
                try:
                    from . import courbe

                    c_ = courbe.run(f)[1]
                except Exception as e:
                    c_ = []
                    f.j(etape="courbe_erreur", erreur=str(e)[:200])
                f.discord(
                    resume_jour(f)
                    + (f"\n🧹 Copies de travail supprimées : {', '.join(m)}" if m else "")
                    + (f"\n🗄️ Archives purgées (> {f.conf.get('archives_jours', 15)} j) : {', '.join(a)}" if a else "")
                    + (f"\n📈 Courbe : {c_[-1]}" if c_ else "")
                    + (f"\n🎧 Usine audio : {ma_[-1][12:]}" if ma_ else "")
                    + (
                        f"\n🧪 Leçons en attente de validation : {sum(1 for x in open(f.pieges_proposes, encoding='utf-8') if x.startswith('- '))}"
                        if f.pieges_proposes.exists()
                        else ""
                    )
                )
            except Exception as e:
                f.j(etape="quotidien_erreur", erreur=str(e)[:300])

    def retrospective():  # 14/12: PC off at 01:30 = no retrospective since 12/12
        from . import retro

        attente = 600
        while not stop.wait(attente):
            attente = 6 * 3600 if retro.rattraper(f) else 600

    for fn in (veilleur, rapporteur, quotidien, retrospective):
        threading.Thread(target=fn, daemon=True).start()


def run(
    f: Factory,
    *,
    ticket: str | None = None,
    once: bool = False,
    when_empty: Callable[[Factory, list[dict]], bool] | None = None,
    stop: threading.Event | None = None,
) -> None:
    """Main loop: one ticket at a time (the GPU is shared between code models and ComfyUI). when_empty(f, tickets) is the
    writer/planner hook (lot F): True when it produced work."""
    stop = stop or threading.Event()
    reprendre(f)
    vide = False
    pause_dite = False
    while not stop.is_set():
        if drain.requested.is_set():  # a restart waits: take no other work
            drain.code_busy.clear()
            stop.wait(2)
            continue
        if pause_requested(f.home) or PM.read(f.home):  # PAUSE file (bench) or manual pause: finish the current work, take no other
            if not pause_dite:
                f.phase("en pause (banc)" if pause_requested(f.home) else "en pause (demandée)", ticket=None, essai=0)
                f.liberer_gpu()
                if pause_requested(f.home):
                    f.discord("⏸️ Usine en pause (banc des modèles en cours)")
                pause_dite = "banc" if pause_requested(f.home) else "main"
            stop.wait(20)
            continue
        if pause_dite:
            if pause_dite == "banc":
                f.discord("▶️ Usine : fin de la pause, je reprends")
            pause_dite = False
        f.recharger()
        L = f.tickets()
        cand = [t for t in L if (ticket and t["id"] == ticket) or (not ticket and f.pret(t, L))]
        cand = ORD.trier(L, cand, f.home)  # 14/12: the owner's order of the queue (dashboard), repairs first
        if not cand:
            if not ticket and when_empty:
                drain.code_busy.set()
                produced = _preparer(when_empty, f, L)
                drain.code_busy.clear()
                if produced:
                    continue
            f.phase("attente", ticket=None, essai=0)
            if once or ticket:
                break
            if not vide:
                f.discord(
                    "📭 File vide : plus rien de validé à découper dans le backlog (valide des éléments, ou Opus relit ce qui attend)"
                )
                vide = True
            stop.wait(120)
            continue
        vide = False
        drain.code_busy.set()
        _traiter(f, cand[0], L)
        vider_memoire(f)
        drain.code_busy.clear()
        if once or ticket:
            break
    f.phase("arrêt", ticket=None)


def _preparer(when_empty, f: Factory, L: list[dict]) -> bool:
    """Writer / planner; interrupted for a request of a person, nothing is counted and it is done again later."""
    try:
        return bool(when_empty(f, L))
    except CardStopped as e:
        f.j(etape="carte_cedee", raison=str(e))
        return False


def _traiter(f: Factory, t: dict, L: list[dict]) -> None:
    avant = int(t.get("essais", 0))
    try:
        traiter(f, t, L)
    except CardStopped as e:
        if int(t.get("essais", 0)) > avant:  # the interrupted attempt does not count
            t["essais"] = int(t["essais"]) - 1
            f.sauver(t)
        f.j(ticket=t["id"], etape="carte_arretee", raison=str(e))
        f.phase("attente", ticket=None, essai=0)
    ET.attempt_end(t["id"], "fin_traitement", db=f.db)


def vider_memoire(f: Factory) -> None:
    """16/12 (the owner: the PC out of memory, TRCC crashed): between two tickets the model is unloaded, which gives back its
    memory and the runner's prompt cache (up to 8 GB). Not while a special request is generating."""
    if f.gate is not None and f.conf.get("decharger_entre_tickets", True) and not ollama_actif():
        f.gate.unload_ollama()


def run_partage(
    fs: list[Factory],
    *,
    when_empty: Callable[[Factory, list[dict]], bool] | None = None,
    stop: threading.Event | None = None,
) -> None:
    """12/12 (Règnes, second project): ONE loop for several projects (one GPU, one ticket at a time on the machine). The
    projects take turns: after a ticket of one project, the next one is looked for in the following project first, so that
    a long queue on one side never starves the other. A PAUSE file in any project's home pauses them all (the bench)."""
    if len(fs) == 1:
        return run(fs[0], when_empty=when_empty, stop=stop)
    stop = stop or threading.Event()
    for f in fs:
        reprendre(f)
    tour = 0
    vide = False
    pause_dite = False
    while not stop.is_set():
        if drain.requested.is_set():  # a restart waits: take no other work
            drain.code_busy.clear()
            stop.wait(2)
            continue
        if any(pause_requested(f.home) for f in fs):  # the bench: every project waits
            if not pause_dite:
                for f in fs:
                    f.phase("en pause (banc)", ticket=None, essai=0)
                    f.liberer_gpu()
                fs[0].discord("⏸️ Usine en pause (banc des modèles en cours)")
                pause_dite = True
            stop.wait(20)
            continue
        if pause_dite:
            fs[0].discord("▶️ Usine : fin de la pause, je reprends")
            pause_dite = False
        # 18/12 (the owner): a project paused by hand takes no ticket and no writer / planner / relaunch; the others go on
        actifs = [f for f in fs if not PM.read(f.home)]
        for f in fs:
            if f not in actifs and not str(f.state.get("phase", "")).startswith("en pause"):
                f.phase("en pause (demandée)", ticket=None, essai=0)
                f.liberer_gpu()
        if not actifs:
            stop.wait(20)
            continue
        travail = False
        k = tour % len(actifs)
        tourne = actifs[k:] + actifs[:k]
        files = {}
        for f in tourne:
            f.recharger()
            L = f.tickets()
            files[id(f)] = (L, ORD.trier(L, [t for t in L if f.pret(t, L)], f.home))  # 14/12: the owner's order (dashboard)
        # 14/12: between projects the priority of each one's next ticket decides (0 first); equal priorities take turns
        avec = [f for f in tourne if files[id(f)][1]]
        meilleur = min(avec, key=lambda f: ORD.urgence(files[id(f)][1][0])) if avec else None
        for f in tourne:
            L, cand = files[id(f)]
            if cand and f is not meilleur:
                continue
            if not cand:
                drain.code_busy.set()
                produced = bool(when_empty and _preparer(when_empty, f, L))
                drain.code_busy.clear()
                if produced:
                    travail = True  # the writer / planner produced something: round again (this project first)
                    break
                f.phase("attente", ticket=None, essai=0)
                continue
            for g in actifs:
                if g is not f:
                    g.phase(f"attente (une seule carte : c'est le tour de {f.nom_projet}, {g.nom_projet} passe ensuite)", ticket=None, essai=0)
            drain.code_busy.set()
            _traiter(f, cand[0], L)
            vider_memoire(f)
            drain.code_busy.clear()
            tour = actifs.index(f) + 1
            travail = True
            break
        if travail:
            vide = False
            continue
        if not vide:
            fs[0].discord("📭 File vide sur tous les projets : plus rien de validé à découper dans le backlog")
            vide = True
        stop.wait(120)
    for f in fs:
        f.phase("arrêt", ticket=None)
