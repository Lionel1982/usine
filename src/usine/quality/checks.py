"""Pure checks of fiabilite.py (lots 1-4, rules of 09/12 and 11/12). Old name -> new name:

est_test_reel -> is_real_service_test        suite_non_regression -> regression_suite   tests_npm -> npm_test_files
lancer_suite -> run_suite                    noter_instable -> note_flaky               instables_recurrents -> recurring_flaky
resync -> resync                             budget -> budget                           arbre -> tree_fingerprint
veille -> watch                              jetons_aider -> aider_tokens               rapport -> status_report
touche_ecran -> touches_screen               capture_vide -> blank_capture              juger_capture -> judge_capture
capture_du_plan -> capture_from_plan         retrograder_remarques -> downgrade_remarks
verrouiller_hors_perimetre / deverrouiller -> lock_out_of_scope / unlock
proposer_lecon -> propose_lesson             test_statique -> static_test               test_port_fixe -> fixed_port_test
_litteraux -> literals                       sans_commentaires -> strip_comments        triche_commentaire -> comment_cheat
setters_non_declares -> undeclared_setters   reponse_phase1 -> is_phase1_answer         fichiers_conformes_plan -> files_matching_plan
imports_en_double -> duplicate_imports       tests_a_valider -> tests_to_validate       deballer -> unwrap
fichiers_du_plan -> plan_files               purger_archives -> purge_archives          reparer_test_jsx -> repair_jsx_test
fichiers_du_test -> files_of_test            sous_tests_npm -> failing_node_tests       nettoyer_orphelins -> kill_orphan_servers
script_non_importable -> non_importable_script   test_mauvaise_langue -> wrong_language_test
chemins_hors_depot -> paths_outside_repo     fonctions_hors_fichier -> functions_missing_from_file
regles_communes_usine -> common_rules
(lier_enfants, executer, pause_demandee are in usine.host.)
"""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import time
from collections.abc import Callable

from . import permissions as PE

Sh = Callable[..., tuple[int, str]]

TEST_RE = re.compile(r"((?:[\w-]+/)*tests/[\w.-]+\.mjs|projets/[\w/-]+/test_\w+\.py)")  # 08/12: keeps the folder before tests/
REAL_SERVICES = re.compile(r"(?:127\.0\.0\.1|localhost):(11434|7860|3100|8188)\b")  # Ollama, ACE-Step, running studio, ComfyUI
REAL_NAME = re.compile(r"(?:^|/)(?:[\w.-]*_reel(?:le)?|essai_[\w.-]+|banc_[\w.-]+|etape\d[\w.-]*|sonde_[\w.-]+)\.mjs$")


def is_real_service_test(path: str, content: str | None = None, root: str = ".") -> bool:
    """11/12: a test that talks to a real Ollama, ACE-Step, studio on 3100 or ComfyUI is not a regression test
    (slow, machine-dependent, red when the service sleeps). Known by its name or a real address in the code."""
    if REAL_NAME.search(str(path).replace("\\", "/")):
        return True
    if content is None:
        try:
            content = open(os.path.join(root, path), encoding="utf-8", errors="replace").read()
        except OSError:
            return False
    return bool(REAL_SERVICES.search(str(content)))


def npm_test_files(root: str) -> list[str]:
    """Files of the `npm test` script, one command each: one red file no longer removes the others (U208).
    Adapted for any repository: no package.json, or no test script, means no npm test at all."""
    pj = os.path.join(root, "package.json")
    if not os.path.isfile(pj):
        return []
    try:
        if "test" not in (json.load(open(pj, encoding="utf-8")).get("scripts") or {}):
            return []
    except Exception:
        return ["npm test"]
    try:
        sc = json.load(open(os.path.join(root, "package.json"), encoding="utf-8"))["scripts"]["test"]
        files = re.findall(r"(?<!\S)(tests/[\w./-]+\.m?js)", sc)
        return [f"node {f}" for f in files] or ["npm test"]
    except Exception:
        return ["npm test"]


def regression_suite(tickets: list[dict], except_id: str | None = None, root: str = ".") -> list[str]:
    """npm test (per file) + every non-GPU test control of delivered tickets (done, or to-validate and integrated);
    only green-permission commands; real-service tests excluded (11/12)."""
    cmds = npm_test_files(root)
    local = PE.local_bins(root)
    for t in tickets:
        if t["id"] == except_id or not (t.get("statut") == "fait" or (t.get("statut") == "a_valider" and t.get("integre"))):
            continue
        for c in t.get("controles", []):
            c = c if isinstance(c, dict) else {"cmd": c}
            if c.get("gpu") or c.get("hors_suite") or "npm test" in c["cmd"] or not TEST_RE.search(c["cmd"]):
                continue
            if is_real_service_test(TEST_RE.search(c["cmd"]).group(1), root=root):
                continue
            if PE.level(c["cmd"], None, local)[0] != "vert":
                continue
            if c["cmd"] not in cmds:
                cmds.append(c["cmd"])
    return cmds


def folder_tests(tickets: list[dict], folders: list[str], d: str, except_id: str | None = None) -> list[str]:
    """14/12 (R36): every test file of the project's own test folders, whoever delivered it. The Règnes suite only held the R* tickets'
    tests: t13, t18 and t19, delivered by Studio tickets, were never run and R36 broke the game with « 41 tests, 0 rouge ».
    Files starting with `_` are tools; the test of a ticket not delivered yet (or given up) is left out: it is red by nature."""
    delivered: set[str] = set()
    pending: set[str] = set()
    for t in tickets:
        done = t["id"] != except_id and (t.get("statut") == "fait" or (t.get("statut") == "a_valider" and t.get("integre")))
        for c in t.get("controles", []):
            m = TEST_RE.search(c if isinstance(c, str) else c["cmd"])
            if m:
                (delivered if done else pending).add(m.group(1).replace("\\", "/"))
    out = []
    for folder in folders:
        folder = folder.strip("/")
        try:
            names = sorted(os.listdir(os.path.join(d, folder)))
        except OSError:
            continue
        for n in names:
            p = f"{folder}/{n}"
            if not n.endswith(".mjs") or n.startswith("_") or (p in pending and p not in delivered) or is_real_service_test(p, root=d):
                continue
            out.append(f"node {p}")
    return out


def run_suite(
    cmds: list[str], d: str, sh: Sh, timeout: int = 600, flaky_log: str | None = None, cleanup: Callable | None = None
) -> list[tuple[str, str, str]]:
    """[(cmd, status, excerpt)], status ok | echec | introuvable. A missing test is NEVER ok; a red test is run once more
    after cleaning orphans; red then green = INSTABLE, noted, never hidden (11/12)."""
    out = []
    cleanup = cleanup or kill_orphan_servers
    cleanup()
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    for c in cmds:
        m = TEST_RE.search(c)
        if m and not os.path.exists(os.path.join(d, m.group(1))):
            out.append((c, "introuvable", m.group(1)))
            continue
        code, o = sh(c, d, timeout=timeout, env=env)
        if code != 0:
            cleanup()
            code2, o2 = sh(c, d, timeout=timeout, env=env)
            if code2 == 0:
                note_flaky(c, d, o, flaky_log)
                out.append((c, "ok", "[INSTABLE : rouge puis vert au second passage, noté dans tests_instables.jsonl]\n" + o[-1200:]))
                continue
        out.append((c, "ok" if code == 0 else "echec", o[-1500:]))
    return out


def note_flaky(cmd: str, d: str, output: str, log: str | None) -> None:
    if not log:
        return
    try:
        os.makedirs(os.path.dirname(log) or ".", exist_ok=True)
        with open(log, "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "cmd": cmd, "dossier": d, "sortie_rouge": (output or "")[-1500:]},
                    ensure_ascii=False,
                )
                + "\n"
            )
    except OSError:
        pass


def recurring_flaky(log: str, days: int = 7, threshold: int = 2, since: dict | None = None) -> dict[str, list[dict]]:
    """{command: entries} of tests noted flaky at least `threshold` times in `days` days, only entries newer than
    since[command] (after a stabilisation ticket was created). A flaky test becomes work, never ignored (11/12)."""
    if not os.path.exists(log):
        return {}
    limit = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - days * 86400))
    out: dict[str, list[dict]] = {}
    for line in open(log, encoding="utf-8", errors="replace"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        c = e.get("cmd")
        if c and e.get("t", "") >= max(limit, (since or {}).get(c, "")):
            out.setdefault(c, []).append(e)
    return {c: v for c, v in out.items() if len(v) >= threshold}


def resync(d: str, branch: str, sh: Sh) -> tuple[int, str]:
    """Bring the commits of `branch` into the copy `d`, keeping the uncommitted work of the previous attempt.
    (n_commits, note); note non-empty if the previous work had to be dropped (conflict: integration wins).
    `git add -N` breaks stash/merge: the index is emptied first, files stay on disk (U24, 28/11)."""
    n = sh(f"git rev-list --count HEAD..{branch}", d)[1].strip()
    if not n.isdigit() or n == "0":
        return 0, ""
    dirty = sh("git status --porcelain", d)[1].strip() != ""
    if dirty:
        sh("git reset -q", d)
        sh("git stash push -u -q -m usine-resync", d)
    c, o = sh(f"git merge -q --no-edit {branch}", d)
    if c != 0:
        sh("git merge --abort", d)
        if dirty:
            sh("git stash pop -q", d)
        return 0, "fusion impossible avec l'intégration : " + o[-300:]
    note = ""
    if dirty:
        c2, _ = sh("git stash pop -q", d)
        if c2 != 0:
            sh("git reset -q --hard", d)
            sh("git stash drop -q", d)
            note = "travail de l'essai précédent abandonné (conflit avec l'intégration)"
    return int(n), note


def budget(t: dict, conf: dict) -> str | None:
    """G4: None if the ticket may have one more attempt, else why it stops. 6 attempts or 45 active minutes; an extension
    only if written (justification + author), capped (4 attempts / 45 min), never automatic; token budget 1.2 M (P2)."""
    attempts, minutes = conf.get("max_essais", 6), conf.get("budget_min", 45)
    p = t.get("prolongation") or {}
    if str(p.get("justification", "")).strip() and str(p.get("par", "")).strip():
        attempts += min(int(p.get("essais", 0)), conf.get("prolongation_max_essais", 4))
        minutes += min(float(p.get("minutes", 0)), conf.get("prolongation_max_min", 45))
    if t.get("essais", 0) >= attempts:
        return f"{t.get('essais', 0)} essais faits (budget {attempts})"
    if t.get("duree_active_s", 0) >= minutes * 60:
        return f"{round(t.get('duree_active_s', 0) / 60)} min de travail actif (budget {minutes:g} min)"
    tokens = conf.get("budget_jetons", 1_200_000)
    if tokens and str(p.get("justification", "")).strip() and str(p.get("par", "")).strip():  # 17/12: tokens can be extended the same way
        tokens += min(int(p.get("jetons", 0)), conf.get("prolongation_max_jetons", 1_200_000))
    if tokens and t.get("jetons", 0) >= tokens:
        return f"{t.get('jetons', 0) // 1000} k jetons consommés (budget {tokens // 1000} k)"
    return None


def tree_fingerprint(d: str, sh: Sh) -> str:
    """P2: git write-tree of the current work, factory files excluded; two attempts with the same fingerprint changed nothing."""
    sh('git add -A -- . ":(exclude)_usine_*"', d)
    try:
        o = sh("git write-tree", d)[1]
    finally:
        sh("git reset -q", d)
    m = re.search(r"\b[0-9a-f]{40}\b", o)
    return m.group(0) if m else ""


def watch(state: dict, now: float, threshold_s: float) -> str | None:
    """Alert text if a working phase lasts longer than threshold_s (waiting and pauses excluded)."""
    ph = str(state.get("phase", ""))
    if not ph or ph.startswith(("attente", "en pause", "arr", "waiting", "paused")):
        return None
    dt = now - state.get("phase_ts", now)
    if dt <= threshold_s:
        return None
    return f"{state.get('ticket') or ''} bloqué en phase « {ph} » depuis {round(dt / 60)} min".strip()


def aider_tokens(output: str) -> tuple[int, int]:
    """(in, out) tokens from Aider's lines "Tokens: 9.6k sent, 11k received"."""
    e = s = 0.0
    for a, ka, b, kb in re.findall(r"Tokens: ([\d.]+)(k?) sent, ([\d.]+)(k?) received", output):
        e += float(a) * (1000 if ka else 1)
        s += float(b) * (1000 if kb else 1)
    return int(e), int(s)


def status_report(state: dict, tickets: list[dict], hour: str, max_attempts: int) -> str:
    """15-minute Discord report from the current state and the tickets on disk (never a counter reset)."""
    by: dict = {}
    for t in tickets:
        by.setdefault(t.get("statut"), []).append(t["id"])
    ph = str(state.get("phase") or "")
    if ph.startswith("en pause"):
        current = "⏸️ en pause : banc des modèles en cours (reprise automatique à la fin)"
    elif state.get("ticket"):
        tk = next((t for t in tickets if t.get("id") == state["ticket"]), {})
        since = f" depuis {int((time.time() - state['phase_ts']) // 60)} min" if state.get("phase_ts") else ""
        series = " (2ᵉ série d'essais, spec simplifiée)" if tk.get("spec_simplifiee") else ""
        current = f"{state['ticket']} · {ph}{since} · essai {state.get('essai')}/{max_attempts}{series}"
    elif ph.startswith("rédacteur"):
        current = ph
    elif by.get("a_faire"):
        current = f"en attente de reprise : {', '.join(by['a_faire'][-4:])} à faire"
    elif by.get("a_valider"):
        current = f"en attente : {', '.join(by['a_valider'][-4:])} livré(s), relecture par Claude"
    else:
        current = "rien en cours : plus aucun élément validé à découper (valide des éléments du backlog)"

    def n(k, m=3):
        return f"{len(by.get(k, []))}" + (f" ({', '.join(by[k][-m:])})" if by.get(k) else "")

    return f"🏭 {hour} — {current}\n✅ faits : {n('fait')} · 🔧 à faire : {n('a_faire')} · 🟡 à valider : {n('a_valider')} · 🔴 bloqués : {n('bloque')}"


SCREEN_RE = re.compile(r"^(src/|web/|index\.html$)")


def dependency_delivered(tid: str, tickets: list[dict]) -> bool:
    """Is the ticket `tid` delivered, for a ticket listing it in "apres"? A split ticket ("decoupe") never becomes "fait"
    itself: it is delivered once its sub-tickets are (the abandoned ones set aside). 12/12: U192 and U193 waited for ever
    for U171 and U177, split, all of whose sub-tickets were done."""
    t = next((x for x in tickets if x["id"] == tid), None)
    if not t:
        return False
    if t.get("statut") == "decoupe":
        by_id = {x["id"]: x for x in tickets}
        subs = [i for i in t.get("redecoupe") or [] if by_id.get(i, {}).get("statut") != "abandonne"]
        return bool(subs) and all(i != tid and dependency_delivered(i, tickets) for i in subs)
    return t.get("statut") == "fait" or (t.get("statut") == "a_valider" and bool(t.get("integre")))


def touches_screen(files: list[str]) -> bool:
    return any(SCREEN_RE.match(str(f).replace("\\", "/")) for f in files)


def blank_capture(png: str) -> bool:
    """Uniform image (blank or black page): grey-level standard deviation < 2."""
    from PIL import Image, ImageStat

    return ImageStat.Stat(Image.open(png).convert("L")).stddev[0] < 2


def judge_capture(res: dict | None, png: str) -> tuple[bool, list[str], list[str]]:
    """(ok, blocking problems, remarks) from capture.mjs output; deterministic, no AI."""
    if not res or not res.get("ok"):
        return False, ["capture impossible : " + str((res or {}).get("erreur", "aucune sortie"))[:600]], []
    if not os.path.exists(png):
        return False, [f"capture absente : {png}"], []
    pb = []
    rem = []
    try:
        if blank_capture(png):
            pb.append("la page capturee est vide (uniforme)")
    except ImportError:  # Pillow is optional (extra "ecrans"): without it the blank-page check is skipped, and said
        rem.append("contrôle de page vide non fait : Pillow absent (pip install usine[ecrans])")
    pb += [f"erreur JavaScript dans la page : {e}" for e in res.get("erreurs_page", [])[:5]]
    pb += [f"texte attendu absent de l'ecran : « {t} »" for t in res.get("textes_manquants", [])]
    return not pb, pb, rem + [f"console : {e}" for e in res.get("erreurs_console", [])[:5]]


# real imports only: a static one at the start of a line, or `await import('./x')` / `= import('./x')`; not the text of a test
# that LOOKS for an import (src.includes("import X from './X.jsx'"), 14/12)
_IMPORT_RE = re.compile(
    r"""(?m)(?:^\s*(?:import|export)\s+(?:[^'";]*?\s+from\s+)?|(?:\bawait|=)\s*import\s*\(\s*)['"](\.{1,2}/[^'"]+)['"]"""
)


def _local_imports(root: str, rel: str) -> list[str]:
    """Relative imports (./x, ../x) of a JS/JSX file, as paths relative to root (extension added when missing)."""
    try:
        txt = open(os.path.join(root, rel), encoding="utf-8-sig", errors="replace").read()
    except OSError:
        return []
    out = []
    for m in _IMPORT_RE.finditer(txt):
        p = os.path.normpath(os.path.join(os.path.dirname(rel), m.group(1))).replace("\\", "/")
        if not os.path.splitext(p)[1]:
            p = next((p + e for e in (".jsx", ".js", ".mjs", ".tsx", ".ts") if os.path.isfile(os.path.join(root, p + e))), p)
        out.append(p)
    return out


def screen_pages(root: str, conf: dict) -> dict[str, str]:
    """Pages of the app that can be captured -> their entry file. Two sources, both in the project's settings:
    `pages_ecran = { "nouveau/creer" = "src/espaces/Creer.jsx", ... }`, and `routeur_ecran = { fichier = "...", page = "nouveau/{id}" }`
    read from a router file written as `cur.id === 'creer' ? <Creer />` with `import Creer from '../espaces/Creer.jsx'`."""
    pages = dict(conf.get("pages_ecran") or {})
    r = conf.get("routeur_ecran") or {}
    if r.get("fichier"):
        try:
            txt = open(os.path.join(root, r["fichier"]), encoding="utf-8-sig", errors="replace").read()
        except OSError:
            txt = ""
        comps = {m.group(1): m.group(2) for m in re.finditer(r"import\s+(\w+)\s+from\s+['\"](\.{1,2}/[^'\"]+)['\"]", txt)}
        for m in re.finditer(r"===\s*['\"]([\w-]+)['\"]\s*\?\s*<(\w+)", txt):
            if m.group(2) in comps:
                p = os.path.normpath(os.path.join(os.path.dirname(r["fichier"]), comps[m.group(2)])).replace("\\", "/")
                pages.setdefault(str(r.get("page", "{id}")).replace("{id}", m.group(1)), p)
    return pages


def page_for_files(root: str, files: list[str], conf: dict) -> str | None:
    """14/12: the page that SHOWS the ticket's files. Before, a ticket without « capture.page » was captured on « / », which at
    390 px redirects to /mobile: the same picture (byte for byte) for 60 tickets. The page whose entry file reaches a file of
    the ticket in the fewest imports wins; None if no page reaches it."""
    want = {str(f).replace("\\", "/") for f in files if "*" not in str(f)}
    best: tuple[int, str] | None = None
    for page, entry in screen_pages(root, conf).items():
        seen, front, depth = {entry}, [entry], 0
        while front and depth <= 6 and (best is None or depth < best[0]):
            if want & set(front):
                best = (depth, page)
                break
            nxt = []
            for x in front:
                for y in _local_imports(root, x):
                    if y not in seen:
                        seen.add(y)
                        nxt.append(y)
            front, depth = nxt, depth + 1
    return best[1] if best else None


def capture_from_plan(text: str) -> dict:
    """Increment line "Capture : `page` textes : a | b [taille 390x844]" -> {"capture": {...}} (or {})."""
    m = re.search(r"Capture : `([^`]+)`(?:\s*textes\s*:\s*([^\n\[]+))?(?:\[taille (\d+x\d+)\])?", text or "")
    if not m:
        return {}
    c = {"page": m.group(1).strip(), "textes": [x.strip() for x in (m.group(2) or "").split("|") if x.strip()]}
    if m.group(3):
        c["taille"] = m.group(3)
    return {"capture": c}


def downgrade_remarks(problems: list[dict], verifiable: Callable[[str], bool | None]) -> list[dict]:
    """Reviewer: a "bloquant" stays blocking only if verifiable in the code (file:line exists and the cited name is
    there). Empty or invented remarks -> minor (U35: "probleme - correction"). Changes in place, returns the downgraded."""
    out = []
    for x in problems:
        if x.get("gravite") == "bloquant" and verifiable(x.get("detail", "")) is not True:
            x["gravite"] = "mineur"
            x["detail"] = "[non vérifié, rétrogradé] " + str(x.get("detail", ""))
            out.append(x)
    return out


def remark_is_verifiable(detail: str, d: str) -> bool | None:
    """The old usine.py remarque_verifiable: is a "file:line — ... `name` ..." remark true? False if the file or the line
    does not exist, or no cited name appears within ±3 lines; None if the remark cites nothing verifiable."""
    m = re.match(r"\s*([\w./\\-]+\.\w+):(\d+)", str(detail))
    if not m:
        return None
    f = os.path.join(d, m.group(1))
    n = int(m.group(2))
    if not os.path.isfile(f):
        return False
    lines = open(f, encoding="utf-8-sig", errors="replace").read().split("\n")
    if n < 1 or n > len(lines):
        return False
    if re.search(r"R[ÉE]SULTAT\s+SIMUL", str(detail), re.I):
        return True  # 12/12 (U222): the cited name is what the code should have CALLED, so it is never found near the line
    names = [x for x in re.findall(r"`([^`]{2,60})`", str(detail)) if re.match(r"^[\w$.]+$", x)]
    if not names:
        return None
    zone = "\n".join(lines[max(0, n - 4) : n + 3])
    return any(re.search(r"(?<![\w$])" + re.escape(x) + r"(?![\w$])", zone) for x in names)


SIMULATED_RE = re.compile(
    r"satisf\w+\s+(?:le|les|aux?)\s+tests?\b|(?:faire\s+)?passer\s+(?:le|les)\s+tests?\b|\bimages?\s+(?:de\s+test|factices?|fictives?)\b"
    r"|\b(?:r[ée]sultats?|donn[ée]es?|valeurs?)\s+(?:factices?|fictives?|simul[ée]e?s?)\b|\bto\s+(?:make|satisfy)\s+the\s+tests?\b"
    # 14/12 (U250): « on affiche la figurine fictive », [{ id: 'dummy', vignette: '/dummy.png' }] shown to the owner when the list is empty
    r"|\b(?:affich\w+|montr\w+|rend\w*|renvo\w+|utilis\w+)\b[^\n]{0,40}\b(?:fictif|fictive|factice)s?\b|\b(?:id|nom|name)\s*:\s*['\"](?:dummy|fake)['\"]"
    # 16/12 (U263, U266): empty files « pour simuler l'image », `const mockParties = [...]` shown on screen
    r"|\bpour\s+simuler\b|\bfichiers?\b[^\n]{0,20}\b(?:fictifs?|factices?)\b|\bpour\s+le\s+test\b"
    r"|\b(?:const|let|var)\s+(?:mock|fake|dummy)(?-i:[A-Z_])\w*\s*="
    # 16/12 (U264): `return "9750...1111"`, the hash the test expects
    r"|\breturn\s+['\"][0-9a-f]{32,}['\"]",
    re.I,
)


def simulated_result(diff: str, is_test: Callable[[str], bool] = lambda p: False) -> list[str]:
    """12/12 (U222): the delivered code said it itself (« Crée deux images de test [...] afin de satisfaire les tests »):
    two grey squares instead of the renders, all checks green. "file:line — text" of every ADDED line of a code file (not
    a test) that admits a fake result."""
    out: list[str] = []
    path, n = "", 0
    for line in str(diff).splitlines():
        if line.startswith("+++ "):
            path = re.sub(r"^b/", "", line[4:].strip())
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            n = int(m.group(1)) if m else 0
        elif line.startswith("+"):
            if path.endswith(CODE_EXT) and not is_test(path) and SIMULATED_RE.search(line):
                out.append(f"{path}:{n} — {line[1:].strip()[:160]}")
            n += 1
        elif not line.startswith(("-", "\\")):
            n += 1
    return out


_GUARD_RE = {
    "refus d'une action interdite": re.compile(r"\bthrow\s+(?:new\s+)?\w|^\s*raise\s+\w|:\s*raise\s+\w"),
    "copie de protection": re.compile(r"\bstructuredClone\s*\(|\bdeepcopy\s*\("),
}


def removed_guards(diff: str, spec: str = "", is_test: Callable[[str], bool] = lambda p: False) -> list[str]:
    """14/12 (R36): asked to add sounds, the developer removed « Ce n'est pas votre tour » and structuredClone(state) from the engine,
    because the test read the input state. Per file and per kind: fewer guards after than before = the removed lines. A moved or reworded
    guard keeps the count. Left alone when the spec itself talks about it (the guard's message, or the function name)."""
    out: list[str] = []
    removed: dict[tuple[str, str], list[str]] = {}
    added: dict[tuple[str, str], int] = {}
    path = old = ""
    for line in str(diff).splitlines():
        if line.startswith("--- "):
            old = re.sub(r"^a/", "", line[4:].strip())
        elif line.startswith("+++ "):
            path = re.sub(r"^b/", "", line[4:].strip())
            path = old if path == "/dev/null" else path
        elif line[:1] in "+-" and line[:1] and path.endswith(CODE_EXT) and not is_test(path):
            code = re.sub(r"(?:^|\s)(?://|#).*$", "", line[1:])
            for kind, rx in _GUARD_RE.items():
                if rx.search(code):
                    if line[0] == "+":
                        added[(path, kind)] = added.get((path, kind), 0) + 1
                    else:
                        removed.setdefault((path, kind), []).append(code.strip())
    low = str(spec).lower()
    for (p, kind), lines in removed.items():
        if len(lines) <= added.get((p, kind), 0):
            continue
        for ln in lines:
            quoted = [a or b or c for a, b, c in re.findall(r"'([^']{8,})'|\"([^\"]{8,})\"|`([^`]{8,})`", ln)]
            if any(q.lower() in low for q in quoted) or any(w in low for w in ("structuredclone", "deepcopy") if w in ln.lower()):
                continue
            out.append(f"{p} : {kind} supprimé(e) — {ln[:160]}")
    return out


def component_as_text(diff: str, read: Callable[[str], str], is_test: Callable[[str], bool] = lambda p: False) -> list[str]:
    """14/12 (U252): the test looked for « Visionneuse3D » in the HTML, so the developer wrote <div>Visionneuse3D</div> on the screen instead
    of rendering the component; delivered, merged. An ADDED JSX text that is exactly the name of a component imported by the file."""
    out: list[str] = []
    path = ""
    for line in str(diff).splitlines():
        if line.startswith("+++ "):
            path = re.sub(r"^b/", "", line[4:].strip())
        elif line.startswith("+") and path.endswith((".jsx", ".tsx")) and not is_test(path):
            for name in re.findall(r">\s*([A-Z][A-Za-z0-9]+)\s*</", line):
                if re.search(r"(?m)^\s*import\b[^;\n]*\b" + re.escape(name) + r"\b[^;\n]*\bfrom\b", read(path)):
                    out.append(f"{path} — {line[1:].strip()[:120]} (écris <{name} … />, pas son nom)")
    return out


def component_name_in_html(test: str, components: set[str]) -> str:
    """14/12 (U252): a rendered page never holds the NAME of a component; a test that looks for it can only be passed by writing that name
    on the screen. Refusal message, or ''."""
    for name in re.findall(r"\.includes\(\s*['\"`]<?([A-Z][A-Za-z0-9]+)['\"`]", str(test)):
        if name in components and re.search(r"\brendre\s*\(|renderTo\w+\s*\(", str(test)) and re.search(
            r"(?:html|h|rendu|sortie|out)\w*\.includes\(\s*['\"`]<?" + re.escape(name) + r"['\"`]", str(test), re.I
        ):
            return (
                f"le test cherche « {name} » dans le HTML rendu : c'est le NOM d'un composant, il n'apparaît jamais dans une page. "
                "Le seul moyen de passer serait d'écrire ce nom à l'écran. Cherche ce que le composant AFFICHE (une classe, un texte, un bouton)"
            )
    return ""


def component_names(d: str, files: list[str] | None = None) -> set[str]:
    """Names of the components of the project: the .jsx / .tsx files of src/, plus those of the ticket."""
    names = {os.path.splitext(os.path.basename(x))[0] for x in files or [] if x.endswith((".jsx", ".tsx"))}
    for _base, _dirs, fs in os.walk(os.path.join(d or ".", "src")):
        names |= {os.path.splitext(x)[0] for x in fs if x.endswith((".jsx", ".tsx"))}
    return names


def lock_out_of_scope(d: str, patterns: list[str], sh: Sh) -> list[str]:
    """During development: tracked files OUTSIDE the ticket are read-only (U40: server.js modified at every attempt)."""
    locked = []
    for f in sh("git ls-files", d)[1].splitlines():
        f = f.strip()
        if not f or any(fnmatch.fnmatch(f, m) for m in patterns):
            continue
        q = os.path.join(d, f)
        if os.path.isfile(q):
            try:
                os.chmod(q, stat.S_IREAD)
                locked.append(q)
            except OSError:
                pass
    return locked


def unlock(locked: list[str]) -> None:
    for q in locked:
        try:
            os.chmod(q, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass


def unlock_copy(d: str, sh: Sh) -> int:
    """Lift the read-only attribute from every tracked file of a ticket's working copy. lock_out_of_scope sets it for the duration
    of a development attempt and unlock() lifts it in a `finally`, but a process that dies in between (the loop crashing, the
    factory restarted, power cut) never runs that `finally`: 13/12, U233 and R26 kept 399 and 400 locked files, and the next
    attempt could not rewrite its own brief. Returns how many files were unlocked. Untracked files are left alone."""
    n = 0
    for f in sh("git ls-files", d)[1].splitlines():
        f = f.strip()
        q = os.path.join(d, f) if f else ""
        if q and os.path.isfile(q) and not os.access(q, os.W_OK):
            try:
                os.chmod(q, stat.S_IREAD | stat.S_IWRITE)
                n += 1
            except OSError:
                pass
    return n


# ---------------------------------------------------------------------------------------------- spec coherence (13/12)
# A ticket whose spec contradicts its own limits cannot be done: the model does what the spec says and the factory refuses it, attempt
# after attempt (U232: the spec asks for src/ui/theme.js, the ticket only allows src/espaces/Backlog.jsx; U238: a function that reads a
# file inside an interface component). 18 % of the failed tickets of the Studio had the first defect. Both are visible in the text.

_PATH_RE = re.compile(r"(?<![\w./-])`?((?:[\w.-]+/)+[\w.-]+\.(?:jsx?|mjs|cjs|tsx?|py|css|json|md))`?")
_CREATE_RE = re.compile(
    r"\b(?:cr[ée]{1,2}(?:r|e|s|z)?|ajoute(?:r|z)?\s+(?:un|une|le|la)\s+(?:nouveau|nouvelle)|nouveau\s+(?:module|fichier)|"
    r"(?:d[ée]place|extrais|extraire|met(?:s|tre)?)\b[^.\n]{0,60}\b(?:dans|vers))\b",
    re.I,
)
# paths that are never "a file to create in the ticket": the plan, the acceptance test (the ticket's own, written apart), notes
_NOT_A_TICKET_FILE = re.compile(r"(?:^|/)(?:agents/usine/plans/|docs/)|\.md$")
_NODE_FS_RE = re.compile(r"\b(?:fs\.(?:promises\.)?\w+\(|import\s+fs\b|from\s+['\"](?:node:)?fs(?:/promises)?['\"]|(?:read|stat|readdir)FileSync\()")
_READS_FILE_RE = re.compile(r"\b(?:lit|lire|lecture\s+de|read(?:s|File)?|charge)\b[^.\n]{0,40}?(?:le\s+)?fichier\s+`?([\w./-]+\.[a-z]{2,4})`?", re.I)


_EDIT_IN_RE = re.compile(
    r"^[\s\d.)*-]*Dans\s+(?:le\s+fichier\s+)?`?((?:[\w.-]+/)*[\w-][\w.-]*\.(?:jsx?|mjs|cjs|tsx?|py|css))`?\s*[,:]\s*"
    r"(?:modifi|ajout|remplac|cr[ée]{1,2}|supprim|branch|impl[ée]ment|retir)",
    re.I,
)


def spec_inconsistencies(spec: str, files: list[str], test_path: str = "", browser_dirs: tuple[str, ...] = ()) -> list[str]:
    """Refusals found in the TEXT of a ticket spec, without running anything. Pure.
    1. a file the spec asks to CREATE or to move code into that is not among the ticket's files (nor its test);
    2. a function the spec places in a file loaded by the browser (`browser_dirs`, or any .jsx) and asks to READ a file from disk:
       the build passes and the function can never work there."""
    out: list[str] = []
    allowed = {x for x in files if "*" not in x} | ({test_path} if test_path else set())
    base = {x.rsplit("/", 1)[-1] for x in allowed}  # a spec often cites the file by its short name
    for line in str(spec).splitlines():
        if re.match(r"\s*(?:Test|Tests|Fichiers?|Increment|Incr[ée]ment|PI[EÈ]GES)\b", line, re.I):
            continue
        if re.search(r"\b(?:ne\s+(?:pas\s+)?(?:cr[ée]{1,2}\w*|modifie\w*)|sans\s+cr[ée]er|n['’]en\s+cr[ée]e\w*\s+pas)\b", line, re.I):
            continue
        cm = _CREATE_RE.search(line)
        if not cm:
            continue
        # only the file the verb is about: the FIRST path after it (« Créer src/Mobile.jsx : … public/sw.js » cites sw.js as a reference)
        first = next(_PATH_RE.finditer(line, cm.end()), None) if cm else None
        for m in ([first] if first else []):
            path = m.group(1)
            if m.start() > 0 and line[m.start() - 1] in "./" or path.startswith((".", "/")):
                continue  # « ./x.js » or « ../ui/x.css » is an import written in the spec, not a file to create
            if line[max(0, m.start() - 3) : m.start()].strip("` ").endswith("."):
                continue
            if path in allowed or any(a.endswith("/" + path) for a in allowed) or _NOT_A_TICKET_FILE.search(path):
                continue
            # a bare short name (« gpu_bail.js ») is the ticket's file; a DIFFERENT folder with the same name (« tests/gpu_bail.js ») is not
            if "/" not in path and path in base:
                continue
            if re.search(r"\b(?:supprime|retire|ne\s+(?:cr[ée]e|modifie)\s+pas|sans\s+cr[ée]er)\b", line, re.I):
                continue
            out.append(
                f"la spec demande de créer ou d'utiliser `{path}`, qui n'est pas dans les fichiers du ticket ({', '.join(sorted(allowed - {test_path})) or 'aucun'}) : "
                "ajoute-le aux fichiers du ticket, ou n'y touche pas dans la spec"
            )
    for line in str(spec).splitlines():  # 13/12 (U247): « Dans workflows.js, modifier setupWorkflows », workflows.js not in the ticket
        m = _EDIT_IN_RE.match(line)
        if not m or _NOT_A_TICKET_FILE.search(m.group(1)) or re.search(r"\bne\s+(?:pas\s+)?(?:modifie|touche)\w*", line[: m.end()], re.I):
            continue
        path = m.group(1).removeprefix("./")
        if path in allowed or any(a.endswith("/" + path) for a in allowed) or any(f"`{path}`" in o for o in out):
            continue
        out.append(
            f"la spec demande de modifier `{path}`, qui n'est pas dans les fichiers du ticket ({', '.join(sorted(allowed - {test_path})) or 'aucun'}) : "
            "le développeur n'a pas le droit d'y toucher, la moitié du ticket ne serait jamais faite. Ajoute-le aux fichiers du ticket, ou retire cette étape"
        )
    in_browser = [x for x in files if x.endswith((".jsx", ".tsx")) or (browser_dirs and x.startswith(tuple(browser_dirs)))]
    if in_browser and not out and _NODE_FS_RE.search(str(spec)):
        # U197, U198: the plan itself writes « import fs » / fs.statSync in a file the screen loads: the build passes, it can never run there
        out.append(
            f"la spec utilise un module Node (fs, node:fs) dans {', '.join(in_browser)}, chargé par le navigateur : "
            "une page n'a pas accès au disque. Mets cette fonction dans un module du serveur et fais-la appeler par une route /api"
        )
    if in_browser:
        for m in _READS_FILE_RE.finditer(str(spec)):
            if any("module Node" in o for o in out):
                break
            out.append(
                f"la spec demande de LIRE le fichier {m.group(1)} depuis {', '.join(in_browser)}, chargé par le navigateur : "
                "une page ne lit pas le disque. Mets la lecture dans un module du serveur et fais-la appeler par une route /api"
            )
            break
    return out


_PY_IMPORT_RE = re.compile(r"""(?:from\s+['"][^'"]*\.py['"]|import\s*\(\s*['"][^'"]*\.py['"]|require\s*\(\s*['"][^'"]*\.py['"])""")
_SPAWN_RE = re.compile(r"spawnSync|execFileSync|execSync|\bspawn\(|\bexecFile\(|\bexec\(|child_process")


def python_imported_by_node_test(test_path: str, test_text: str, files: list[str]) -> str:
    """A `.mjs` test cannot import a Python module: node answers ERR_UNKNOWN_FILE_EXTENSION (U126, U127, U128) or the test imports a `.js`
    that does not exist (U202, U203). When every file of the ticket is Python, the test must RUN it (spawnSync of the interpreter), as the
    delivered U125 does. Returns the refusal, or ''."""
    if not test_path.endswith(".mjs") or not files or not all(f.endswith(".py") for f in files):
        return ""
    if _SPAWN_RE.search(test_text):
        return ""
    stems = {os.path.splitext(os.path.basename(f))[0] for f in files}
    for m in re.finditer(r"""from\s+['"]([^'"]+)['"]""", test_text):
        spec = m.group(1)
        base = os.path.splitext(os.path.basename(spec))[0]
        if spec.endswith(".py") or (spec.endswith(".js") and base in stems):
            return (
                f"les fichiers du ticket sont du Python ({', '.join(files)}) et le test importe « {spec} » : node ne sait pas importer du Python. "
                "Le test doit LANCER le script avec l'interpréteur (child_process.spawnSync), ou être un test Python"
            )
    return ""


def propose_lesson(text: str, source: str, validated: str, proposed: str) -> bool | str:
    """A lesson learnt automatically goes to QUARANTINE in `proposed`; refused if > 60 % of its words are shared with a
    validated lesson. True if added.
    16/12 (nobody was validating them): the proof that a lesson is right is that ANOTHER ticket learns it again. It
    then leaves the quarantine for `validated`, and the answer is "promoted"."""
    text = re.sub(r"\s+", " ", str(text)).strip()[:300]
    if len(text) < 20:
        return False

    def words(x):
        return set(re.findall(r"\w{4,}", x.lower()))

    def same(x):
        a, b = words(x), words(text)
        return bool(a and b) and len(a & b) / len(a | b) > 0.6

    def read(f):
        return open(f, encoding="utf-8").read().splitlines() if os.path.exists(f) else []

    if any(same(line[2:]) for line in read(validated) if line.startswith("- ")):
        return False
    waiting = read(proposed)
    for n, line in enumerate(waiting):
        body, _, origin = line[2:].rpartition(" (")
        if not (line.startswith("- ") and same(body or line[2:])):
            continue
        if not origin or not source or origin.split()[0].rstrip(",)") == source.split()[0]:
            return False  # the same ticket saying it twice proves nothing
        kept = read(validated) or ["# Pièges connus de l'usine (validés)", ""]
        kept.append(f"{line[:-1]}, {source})" if line.endswith(")") else line)
        open(validated, "w", encoding="utf-8").write("\n".join(kept) + "\n")
        open(proposed, "w", encoding="utf-8").write("\n".join(waiting[:n] + waiting[n + 1 :]) + "\n")
        return "promoted"
    os.makedirs(os.path.dirname(proposed) or ".", exist_ok=True)
    lines = (
        open(proposed, encoding="utf-8").read().splitlines()
        if os.path.exists(proposed)
        else [
            "# Lecons proposees par l'usine (quarantaine) : Opus les relit ; une lecon juste est deplacee dans pieges.md, une fausse est supprimee",
            "",
        ]
    )
    lines.append(f"- {text} ({source}, {time.strftime('%d/%m')})")
    open(proposed, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    return True


CODE_EXT = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".py")
EXECUTE_JS = re.compile(
    r"\bimport\s*\(|^\s*import\s[^;]*\bfrom\s+['\"]\.{1,2}/|\bbuild\s*\(|\bspawn(Sync)?\s*\(|\bexec(File)?(Sync)?\s*\(|\bfetch\s*\(|\bfork\s*\(",
    re.M,
)
STDLIB_PY = r"(?:os|io|re|sys|json|pathlib|struct|tempfile|shutil|subprocess|unittest|glob|time|math|ast|textwrap|hashlib)"
EXECUTE_PY = re.compile(
    r"^\s*(?:from\s+(?!" + STDLIB_PY + r"\b)[\w.]+\s+import|import\s+(?!" + STDLIB_PY + r"\b)\w+)|\bsubprocess\.|importlib", re.M
)


def _py_imports(c: str) -> set[str]:
    imp = set(re.findall(r"(?m)^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))", c))
    return {x.split(".")[-1] for g in imp for x in g if x}


def static_test(content: str, files: list[str], test_path: str = "") -> str:
    """Does the acceptance test only READ the text of the ticket's code files (readFileSync / open + regex) without
    running them? U184/U185: an empty table and a class written in a comment passed. Refusal message, or ""."""
    code = [f for f in files if f.endswith(CODE_EXT)]
    c = str(content)
    if not code or not re.search(r"readFileSync|readFile\s*\(|\bopen\s*\(|read_text\s*\(", c):
        return ""
    if str(test_path).endswith(".py"):
        mods = {os.path.splitext(os.path.basename(f))[0] for f in code if f.endswith(".py")}
        if _py_imports(c) & mods or re.search(r"\bsubprocess\.|importlib|runpy", c):
            return ""
    elif EXECUTE_JS.search(c):
        return ""
    return (
        "le test ne fait que LIRE le texte des fichiers (" + ", ".join(code) + ") avec des regex : il doit EXÉCUTER le code "
        "(import du module, ou build esbuild + renderToString pour un .jsx, comme tests/ui_gain_claude.mjs) et vérifier les VALEURS produites, "
        "sinon un code vide ou un mot écrit dans un commentaire le fait passer"
    )


# An assertion is one of three kinds:
#  - PRESENCE: it only checks that something is there or of some type (`!== undefined`, `typeof`, `.includes(`, `.length > 0`);
#  - CONSTANT: it compares a plain property read to a literal (`s.icon === 'x'`), a value copied from the code under test;
#  - VALUE: anything else (a call on the left, an arithmetic expression, a comparison between two computed values).
_ASSERT_LINE = re.compile(r"\bassert\w*\s*(?:\.\w+)?\s*\(|\bexpect\s*\(")
_PRESENCE = re.compile(
    r"!==\s*undefined|===\s*undefined|!=\s*null|!==\s*null|\btypeof\s|Array\.isArray|\bin\s+\w+|\.includes\(|\.has\(|"
    r"\.length\s*>\s*0"
)
_CONSTANT_EQ = re.compile(r"""(?:\bassert\w*\s*(?:\.\w+)?\s*\(|\bexpect\s*\()\s*([\w$.\[\]'"]+?)\s*===\s*['"`\d]""")
_IMPORTED_NAMES = re.compile(r"import\s*\{([^}]*)\}\s*from\s*['\"](\.[^'\"]*)['\"]")


def _assertion_kind(line: str) -> str:
    if _PRESENCE.search(line):
        return "presence"
    m = _CONSTANT_EQ.search(line)
    if m and "(" not in m.group(1):
        return "constant"
    return "value"


def _calls_tested_code(content: str) -> bool:
    """Does the test CALL something it imported from the project (relative import)? `applyAction(s, a)` or `createGame(...)`
    produces a value by running the code; `SPECIALS.find(...)` only reads data."""
    names: set[str] = set()
    for grp, _spec in _IMPORTED_NAMES.findall(content):
        names |= {x.split(" as ")[-1].strip() for x in grp.split(",") if x.strip()}
    names -= {"test", "assert", "fin", "describe", "it", "expect"}
    body = _IMPORTED_NAMES.sub("", content)
    return any(re.search(r"\b" + re.escape(n) + r"\s*\(", body) for n in names if n[:1].islower())


def existence_only_test(content: str) -> str:
    """Refusal when the test proves nothing about behaviour (R27 to R29, R13 on 13/12). It passes as soon as the line is
    written, with no effect, no cost and no rule behind it. Two cases, in this order:
      1. at least one VALUE assertion: accepted, always;
      2. otherwise, every assertion is PRESENCE or CONSTANT. Constants count as proof only when the test also CALLS the
         project's code (the value then comes from running it); presence checks never do, even after a call (`typeof r`)."""
    lines = [ln for ln in str(content).splitlines() if _ASSERT_LINE.search(ln)]
    if not lines:
        return ""
    kinds = [_assertion_kind(ln) for ln in lines]
    if "value" in kinds:
        return ""
    if "constant" in kinds and _calls_tested_code(str(content)):
        return ""
    return (
        "le test ne vérifie que l'EXISTENCE, le type ou une constante recopiée : il passerait avec une carte sans effet. "
        "Fais-lui JOUER le comportement : appelle la fonction ou l'action du moteur, puis vérifie une VALEUR calculée "
        "(points, main, état) qui serait fausse sans le code du ticket"
    )


def hollow_py_test(content: str) -> str:
    """Python twin of existence_only_test (13/12). U244 to U246 only held `assert callable(P.f)`: an empty function passes. U248 called
    the function under test after replacing what it calls by a lambda, and compared nothing: « no exception » was the whole proof.
    Refusal when no comparison, no unittest assertion and no assertion other than callable / isinstance / hasattr / is not None is found."""
    try:
        tree = ast.parse(str(content))
    except SyntaxError:
        return ""  # judged elsewhere (py_compile)

    def presence(n: ast.AST) -> bool:
        if isinstance(n, ast.Constant):
            return True  # 16/12 (U269, U270): `assert True` after mocking everything
        if isinstance(n, ast.BoolOp):
            return all(presence(v) for v in n.values)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return presence(n.operand)
        if isinstance(n, ast.Call):
            return isinstance(n.func, ast.Name) and n.func.id in ("callable", "isinstance", "hasattr")
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            right = n.comparators[0]
            if isinstance(right, ast.Constant) and right.value is None:
                return True
            if isinstance(n.left, ast.Name) and n.left.id == "__name__":
                return True
            is_len = isinstance(n.left, ast.Call) and isinstance(n.left.func, ast.Name) and n.left.func.id == "len"
            return is_len and isinstance(n.ops[0], ast.GtE) and isinstance(right, ast.Constant) and right.value == 0  # always true
        return False

    for n in ast.walk(tree):
        if isinstance(n, ast.Compare) and not presence(n):
            return ""
        if isinstance(n, ast.Assert) and not presence(n.test):
            return ""
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and re.match(r"assert|check_call$", n.func.attr):
            return ""
    return (
        "le test Python ne vérifie aucune VALEUR (seulement callable, isinstance, hasattr, ou « pas d'erreur ») : une fonction vide le passerait. "
        "Prépare de petites données (dossier temporaire donné en paramètre), appelle la fonction et compare son résultat exact avec assert"
    )


_DOM_TOP = re.compile(r"^(?:[^\s/*].*?\b(?:document|window)\.|(?:const|let|var)\s+\w+\s*=.*\b(?:document\.(?:getElementById|querySelector)|localStorage)\b)", re.M)
_IMPORT_SPEC = re.compile(r"""(?:\bfrom\s+|\bimport\s*\(\s*)['"]([^'"]+)['"]""")
_NAMED_IMPORT = re.compile(r"""import\s*\{([^}]*)\}\s*from\s*['"]([^'"]+)['"]""")
_UI_PATH = re.compile(r"(?:^|/)(?:ui|interface|espaces|coquille)/|\.jsx$|(?:^|/)app\.js$")


def _exports(src: str) -> set[str]:
    out = set(re.findall(r"(?m)^export\s+(?:async\s+)?(?:function\*?|const|let|var|class)\s+(\w+)", src))
    for grp in re.findall(r"(?m)^export\s*\{([^}]*)\}", src):
        out |= {x.split(" as ")[-1].strip() for x in grp.split(",") if x.strip()}
    return out


def dom_or_unexported_import(test_path: str, content: str, d: str) -> str:
    """Refusal for a node test (.mjs) that imports (1) an interface file that touches the DOM when it loads (no `document`
    under node: the test dies before asserting anything), or (2) a name the file does not export (R04, 13/12: `scard`
    in ui/app.js, which exports nothing). Tests that bring a DOM (jsdom, happy-dom) are left alone."""
    c = str(content)
    if not str(test_path).endswith(".mjs") or re.search(r"jsdom|happy-dom", c):
        return ""
    base = os.path.dirname(os.path.join(d, str(test_path)))
    for names, spec in _NAMED_IMPORT.findall(c):
        if not spec.startswith("."):
            continue
        tgt = os.path.normpath(os.path.join(base, spec))
        if not os.path.isfile(tgt) or not tgt.endswith((".js", ".mjs", ".jsx")):
            continue
        src = open(tgt, encoding="utf-8", errors="replace").read()
        wanted = {x.split(" as ")[0].strip() for x in names.split(",") if x.strip()}
        missing = sorted(w for w in wanted if w not in _exports(src))
        if missing and not _UI_PATH.search(spec.replace("\\", "/")):
            return f"le test importe {', '.join(missing)} depuis {spec}, qui ne l'exporte pas : ajoute l'export dans les fichiers du ticket"
    for spec in _IMPORT_SPEC.findall(c):
        if not spec.startswith(".") or not _UI_PATH.search(spec.replace("\\", "/")):
            continue
        tgt = os.path.normpath(os.path.join(base, spec))
        if not os.path.isfile(tgt):
            continue
        src = open(tgt, encoding="utf-8", errors="replace").read()
        if _DOM_TOP.search(src) and not _exports(src):
            return (
                f"le test importe {spec}, un fichier d'INTERFACE qui touche le DOM dès son chargement et n'exporte rien : "
                "sous node il meurt avant d'asserter quoi que ce soit. Mets la logique à tester dans un module à part "
                "(src/…, exporté, sans DOM) que l'interface importe, et teste ce module"
            )
    return ""


def fixed_port_test(content: str) -> str:
    """11/12: a NEW test starting server.js on a fixed port is refused (9 ports shared by several tests: a server left
    running answered instead of the right one, workflows_reglages_champs 10-11/12)."""
    c = str(content)
    if "aide_serveur" in c or not re.search(r"server\.js", c):
        return ""
    if re.search(r"PORT\s*[:=]\s*['\"`]?\d{4}|127\.0\.0\.1:\d{4}|localhost:\d{4}", c):
        return (
            "le test lance server.js sur un PORT FIXE : utilise `const { base, arreter } = await demarrerServeur({ STUDIO_DATA_DIR: ... })` "
            "de tests/aide_serveur.mjs (port libre choisi par le système, serveur arrêté si le test meurt), puis `fetch(base + '/api/...')` et `await arreter()` à la fin"
        )
    return ""


WRITE_RE = re.compile(r"\b(?:writeFileSync|appendFileSync|writeFile|appendFile|mkdirSync|copyFileSync|createWriteStream)\s*\(")


def test_writes_in_repo(content: str) -> str:
    """11/12 (U198, analysis asked by the owner): a test that writes its temporary files INSIDE the repo (tests/tmpfile1.txt)
    has them removed as out-of-scope after every attempt of the developer, who cannot change the test: 3 identical
    refusals then blocked. A .mjs test that writes files must write them under os.tmpdir()."""
    c = strip_comments(str(content))
    if not WRITE_RE.search(c) or re.search(r"\btmpdir\s*\(", c):
        return ""
    return (
        "le test écrit des fichiers DANS le dépôt (writeFileSync, mkdirSync...) : ils sont pris pour des fichiers hors du ticket et supprimés à chaque essai. "
        "Écris-les dans un dossier temporaire : `const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'test-'))` (import os from 'node:os'), puis path.join(tmp, 'a.txt')"
    )


PLACEHOLDER_RE = re.compile(
    r"""\.includes\(\s*(['"`])\s*(?:message (?:d\\?['’]erreur|de confirmation|de succ[eè]s)|texte d\\?['’]erreur|error message)\s*\1""",
    re.IGNORECASE,
)


def placeholder_literal_test(content: str) -> str:
    """16/12 (U260): the spec said « show an error message » and the test looked for the words « message d'erreur »
    themselves: the developer could only write that literal in the code (a fake result). Refusal message, or ""."""
    if not PLACEHOLDER_RE.search(strip_comments(str(content))):
        return ""
    return (
        "le test cherche les mots « message d'erreur » eux-mêmes : c'est la DESCRIPTION d'un texte, pas un texte. "
        "Donne dans la spec la phrase exacte que l'utilisateur lira (ex. « Aucun modèle 3D pour ce personnage ») et teste cette phrase"
    )


def py_test_data_problem(content: str, files: list[str]) -> str:
    """Python acceptance test, two defects that no code can repair (12/12). (a) U219: the test writes its data in a temporary
    folder and never tells the tested code where it is (no argument, no environment variable, no chdir, no module
    attribute): 8 attempts for nothing. (b) U222: the test runs on the REAL data of a character (projets/persos/alex)
    and writes there. Refusal message, or ""."""
    c = str(content)
    faux = [h for h in re.findall(r"['\"]([0-9a-f]{32,})['\"]", c) if re.search(r"([0-9a-f])\1{11}", h) and len(set(h)) > 1]
    if faux:  # 16/12 (U264): an invented SHA256, the code could only copy it
        return (
            "le test attend une empreinte INVENTÉE (" + faux[0][:24] + "…) : calcule la valeur attendue dans le test "
            "(hashlib.sha256 sur les mêmes données), ne l'écris jamais à la main"
        )
    try:
        tree = ast.parse(c)
    except SyntaxError:
        return ""
    has_tmp = bool(re.search(r"\b(?:TemporaryDirectory|mkdtemp)\s*\(", c))
    if not has_tmp and re.search(r"projets[/\\]+persos[/\\]+(?!_)\w", c):
        return (
            "le test travaille sur les VRAIES données d'un perso (projets/persos/<perso>) : crée un faux perso dans un dossier temporaire "
            "(tempfile.TemporaryDirectory) et donne ce dossier à la fonction testée par un paramètre"
        )
    if not has_tmp:
        return ""
    mods = {os.path.splitext(os.path.basename(x))[0] for x in files if x.endswith(".py")}
    tested: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[-1] in mods:
            tested |= {a.asname or a.name for a in n.names}
        elif isinstance(n, ast.Import):
            tested |= {(a.asname or a.name).split(".")[0] for a in n.names if a.name.split(".")[-1] in mods}
    if not tested:
        return ""  # run another way (subprocess, importlib): not judged here

    def names(n: ast.AST) -> set[str]:
        return {x.id for x in ast.walk(n) if isinstance(x, ast.Name)}

    def is_tmp(n: ast.AST) -> bool:
        return bool(re.search(r"TemporaryDirectory|mkdtemp", ast.dump(n))) or bool(names(n) & tmp)

    tmp: set[str] = set()
    for _ in range(5):  # names that hold the folder or a path made from it
        before = len(tmp)
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and is_tmp(n.value):
                tmp |= {x.id for g in n.targets for x in ast.walk(g) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)}
            elif isinstance(n, ast.withitem) and n.optional_vars is not None and is_tmp(n.context_expr):
                tmp |= names(n.optional_vars)
            elif isinstance(n, ast.For) and is_tmp(n.iter):
                tmp |= names(n.target)
        if len(tmp) == before:
            break
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and is_tmp(n.value) and any(isinstance(g, (ast.Attribute, ast.Subscript)) for g in n.targets):
            return ""  # module.ROOT = tmp, os.environ["X"] = tmp
        if isinstance(n, ast.Call):
            fn = ast.unparse(n.func)
            args = list(n.args) + [k.value for k in n.keywords]
            if any(is_tmp(a) for a in args) and (
                fn.split(".")[0] in tested or re.search(r"chdir|environ|putenv|setattr|patch|subprocess|sys\.path|\brun$", fn)
            ):
                if not fn.startswith("sys.path"):
                    return ""
    return (
        "le test écrit ses données dans un dossier temporaire mais ne donne JAMAIS ce dossier au code testé ("
        + ", ".join(sorted(tested)[:3])
        + ") : aucun code ne peut le faire passer. Passe le dossier en paramètre (ex. `lire_votes('E1', racine=tmpdir)`) et décris ce paramètre dans la spec"
    )


IMPORT_REL_RE = re.compile(r"""(?:\bfrom\s+|\bimport\s*\(\s*|^\s*import\s+)['"](\.\.?/[^'"]+)['"]""", re.M)


DIGIT_IMPORT_RE = re.compile(
    r"^([ \t]*)(?:from[ \t]+((?:\w+\.)*\d\w*(?:\.\w+)*)[ \t]+import[ \t]+([^\r\n(\\]+)|import[ \t]+((?:\w+\.)*\d\w*(?:\.\w+)*)\.(\w+)([ \t]+as[ \t]+\w+))[ \t]*$",
    re.M,
)


def fix_digit_folder_imports(content: str) -> str:
    """16/12 (E005): `from projets.3d.vues_grises import f` is a SyntaxError (a folder starting with a digit is not a Python name):
    3 attempts lost each time. Without AI: the folder goes on sys.path (tests run from the repository root) and the module is
    imported by its own name."""

    def fix(m: re.Match) -> str:
        indent, dotted = m.group(1), m.group(2)
        if dotted:
            folder, _, module = dotted.rpartition(".")
            line = f"from {module} import {m.group(3).strip()}"
            if not folder or not any(p[0].isdigit() for p in folder.split(".")) or module[0].isdigit():
                return m.group(0)  # `from projets.3d import x`: handled below
        else:
            folder, line = m.group(4), f"import {m.group(5)}{m.group(6)}"
        path = folder.replace(".", "/")
        return f'{indent}__import__("sys").path.insert(0, "{path}")\n{indent}{line}'

    out = DIGIT_IMPORT_RE.sub(fix, str(content))
    # `from projets.3d import vues_grises`: the whole dotted name is the folder
    return re.sub(
        r"^([ \t]*)from[ \t]+((?:\w+\.)*\d\w*)[ \t]+import[ \t]+(\w+(?:[ \t]+as[ \t]+\w+)?)[ \t]*$",
        lambda m: f'{m[1]}__import__("sys").path.insert(0, "{m[2].replace(".", "/")}")\n{m[1]}import {m[3]}',
        out,
        flags=re.M,
    )


def fix_test_relative_imports(test_path: str, content: str, files: list[str], root: str) -> tuple[str, list[str]]:
    """11/12 (U210, analysis asked by the owner): a test in tests/ imported '../outils_jsx.mjs' (repo root) instead of
    './outils_jsx.mjs': ERR_MODULE_NOT_FOUND, then the developer created a fake outils_jsx.mjs at the root, removed as
    out-of-scope, 5 attempts burnt. Without AI: a relative import that resolves to nothing (and is not a file of the
    ticket) is rewritten when ONE file of that name exists in tests/ or in the files of the ticket; otherwise reported.
    Returns (new content, unresolved imports)."""
    base = os.path.dirname(test_path.replace("\\", "/"))
    wanted = {x.replace("\\", "/") for x in files}
    missing: list[str] = []

    def target(spec: str) -> str:
        return os.path.normpath(os.path.join(base, spec)).replace("\\", "/")

    def fix(m: re.Match) -> str:
        spec = m.group(1)
        t = target(spec)
        if t.startswith("..") or os.path.exists(os.path.join(root, t)) or t in wanted:
            return m.group(0)
        name = os.path.basename(t)
        cands = [x for x in wanted if os.path.basename(x) == name]
        if not cands and os.path.isfile(os.path.join(root, "tests", name)):
            cands = ["tests/" + name]
        if len(cands) == 1:
            rel = os.path.relpath(cands[0], base or ".").replace("\\", "/")
            rel = rel if rel.startswith(".") else "./" + rel
            return m.group(0).replace(spec, rel)
        missing.append(spec)
        return m.group(0)

    return IMPORT_REL_RE.sub(fix, str(content)), missing


def literals(test: str) -> set[str]:
    """Strings and regexes of a test (>= 6 chars, with a letter), unescaped."""
    found = re.findall(
        r"'((?:[^'\\\n]|\\.){6,200})'|\"((?:[^\"\\\n]|\\.){6,200})\"|`([^`\n]{6,200})`|(?<![\w)\]])/((?:[^/\\\n]|\\.){6,200})/[gimsuy]*",
        str(test),
    )
    out = set()
    for g in found:
        x = next(v for v in g if v)
        x = re.sub(r"\\s[+*]?|\\b", " ", x)
        x = re.sub(r"\\(.)", r"\1", x).strip()
        if len(x) >= 6 and re.search(r"[A-Za-zÀ-ÿ]", x) and not re.search(r"[\[\]()|^$+*?{}]", x):
            out.add(x)
    return out


def strip_comments(src: str, py: bool = False) -> str:
    """Remove comments (# for Python; // and /* */ for JS, without touching // inside strings or URLs)."""
    if py:
        return re.sub(r"(?m)(^|\s)#.*$", r"\1", src)
    # 12/12 (U217): a scanner that skips strings; the regex took accept="audio/*" for the start of a comment and erased
    # 100 lines of real JSX up to the next */, so a real data-testid was reported as « only in a comment »
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c in "'\"`":
            j = i + 1
            while j < n and src[j] != c and not (c != "`" and src[j] == "\n"):
                j += 2 if src[j] == "\\" else 1
            out.append(src[i : j + 1])
            i = j + 1
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            out.append(" ")
            i = n if j < 0 else j + 2
        elif src.startswith("//", i) and (i == 0 or src[i - 1] in " \t\n;{}(,"):
            j = src.find("\n", i)
            i = n if j < 0 else j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def comment_cheat(test: str, sources: dict[str, str], before: dict[str, str] | None = None) -> list[str]:
    """A string required by the test appears ONLY in a comment of the delivered code (U184: // className="ui-table");
    a comment that was already there BEFORE the ticket is not cheating (U208). ["path : `string`"]."""
    lits = literals(test)
    out = []
    for f, s in sources.items():
        bare = strip_comments(s, f.endswith(".py"))
        for x in sorted(lits):
            if x in s and x not in bare and x not in (before or {}).get(f, ""):
                out.append(f"{f} : `{x}`")
    return out


JS_GLOBALS = {"setTimeout", "setInterval", "setImmediate"}


NODE_IMPORT_RE = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)['"]((?:node:[\w/]+)|fs|path|os|child_process|http|https|crypto|url)['"]"""
)


def node_imports(src: str) -> list[tuple[int, str]]:
    """(line, module) of every Node module imported by a file meant for the browser. 12/12 (U198): « import fs from 'node:fs' »
    in src/espaces/bibliotheque_logique.js, loaded by the Library screen: the build passes, the function can never work."""
    return [
        (n, m.group(1)) for n, line in enumerate(strip_comments(str(src)).split("\n"), 1) for m in [NODE_IMPORT_RE.search(line)] if m
    ]


def undeclared_setters(src: str) -> list[tuple[int, str]]:
    """JSX: a React setter `setX` passed or called but never declared (U186: onChoisir={setChoisir} instead of
    setChoisi; esbuild does not see unknown names, the screen crashes on open). Simple rule without false positives:
    the name appears ONCE in the file and it is a use. A line commented with // is ignored."""
    out = []
    for m in re.finditer(r"(?:=\{\s*|(?<![\w.$]))(set[A-Z]\w*)(?=\s*\}|\s*\()", src):
        name = m.group(1)
        if name in JS_GLOBALS or "//" in src[src.rfind("\n", 0, m.start()) + 1 : m.start()]:
            continue
        if len(re.findall(r"(?<![\w.$])" + name + r"(?![\w$])", src)) == 1:
            out.append((src[: m.start()].count("\n") + 1, name))
    return out


def is_phase1_answer(r) -> bool:
    """The writer answered PHASE 2 with the PHASE 1 JSON (09/12 evening: 16 of 16 refusals had this shape)."""
    return (
        isinstance(r, dict)
        and not r.get("spec")
        and not r.get("test_contenu")
        and any(k in r for k in ("lire", "etapes", "existant_a_reutiliser", "risques"))
    )


def plan_files(increment_text: str) -> list[str]:
    """ "Fichiers : `a`, `b`" line of a plan increment (deterministic: the writer need not guess it, T037)."""
    m = re.search(r"(?m)^Fichiers\s*:\s*(.+)$", str(increment_text or ""))
    return [f.strip().replace("\\", "/") for f in re.findall(r"`([^`]+)`", m.group(1))] if m else []


def files_matching_plan(files: list[str], increment_text: str) -> list[str]:
    """Keep the ticket's files the plan increment cites; if none is left, take the plan's (09/12 evening: E006 and
    T035 refused for ONE file more than the plan, while the plan is authoritative)."""
    plan = plan_files(increment_text)
    if not increment_text or not plan:
        return files
    return [f for f in files if f in increment_text] or plan


def duplicate_imports(src: str) -> list[tuple[int, str]]:
    """Python: a module-level import repeated below (U187: import block pasted again at the end of the file)."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    seen, out = set(), []
    for n in tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                key = ((getattr(n, "module", None) or "") + ":" + a.name, a.asname)
                if key in seen:
                    out.append((n.lineno, a.asname or a.name))
                else:
                    seen.add(key)
    return out


def tests_to_validate(tickets: list[dict], except_id: str | None = None, root: str = ".") -> list[str]:
    """Test controls of integrated "a_valider" tickets that are NOT also tests of "fait" tickets: if they go red it is
    reported, not blocking (09/12: U184's wrong test burnt 6 attempts of U185)."""
    done = set(regression_suite([t for t in tickets if t.get("statut") == "fait"], except_id, root))
    return [c for c in regression_suite(tickets, except_id, root) if c not in done]


def unwrap(r, keys=("spec", "fichiers", "test_contenu")) -> dict:
    """A JSON answer nested under a key ({"ticket": {...}}) or given as a list [{...}]: return the dict that carries
    the expected fields (09/12: 6 to 20 refusals per item with empty fields)."""
    if isinstance(r, list):
        r = next((x for x in r if isinstance(x, dict)), {})
    if not isinstance(r, dict):
        return {}
    if any(r.get(k) for k in keys):
        return r
    for v in r.values():
        if isinstance(v, dict) and any(v.get(k) for k in keys):
            return {**{k: x for k, x in r.items() if not isinstance(x, dict)}, **v}
        if isinstance(v, list) and v and isinstance(v[0], dict) and any(v[0].get(k) for k in keys):
            return v[0]
    return r


def purge_archives(folder: str, days: int, repo: str, sh: Sh) -> list[str]:
    """Delete archive sub-folders older than `days` whose whole content is tracked and clean in git (nothing lost).
    the owner's decision of 01/12: 15 days."""
    if not os.path.isdir(folder):
        return []
    limit, purged = time.time() - days * 86400, []
    for n in sorted(os.listdir(folder)):
        q = os.path.join(folder, n)
        if not os.path.isdir(q):
            continue
        files = [os.path.join(r, f) for r, _, fs in os.walk(q) for f in fs]
        if not files or max(os.path.getmtime(f) for f in files + [q]) > limit:
            continue
        rel = os.path.relpath(q, repo).replace("\\", "/")
        tracked = {x.strip() for x in sh(f'git ls-files -- "{rel}"', repo)[1].splitlines() if x.strip()}
        if len(tracked) < len(files):
            continue
        if sh(f'git status --porcelain -- "{rel}"', repo)[1].strip():
            continue
        shutil.rmtree(q, ignore_errors=True)
        purged.append(n)
    return purged


def repair_jsx_test(path: str, root: str) -> list[str]:
    """09/12 (E121, E123: more than 10 refusals "Unexpected token '<'" despite the role sheet): repair WITHOUT AI a .mjs
    test that imports a .jsx directly or writes JSX tags: import -> importerJsx (tests/outils_jsx.mjs), tags -> esbuild."""
    tx = open(path, encoding="utf-8").read()
    done = []

    def rep(m):
        names, target = m.group(1).strip(), m.group(2)
        rel = os.path.normpath(os.path.join("tests", target)).replace("\\", "/")
        if not names.startswith("{"):
            names = "{ default: " + names + " }"
        return f"const {names} = await importerJsx('{rel}');"

    tx2 = re.sub(r"(?m)^import\s+(\{[^}]*\}|\w+)\s+from\s+['\"](\.\.?/[^'\"]+\.jsx)['\"];?", rep, tx)
    if tx2 != tx:
        if "outils_jsx.mjs" not in tx2:
            tx2 = "import { importerJsx, rendre } from './outils_jsx.mjs';\n" + tx2
        done.append("import .jsx -> importerJsx")
        open(path, "w", encoding="utf-8").write(tx2)
    r = subprocess.run(["node", "--check", path], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 and "Unexpected token '<'" in (r.stderr + r.stdout):
        js = (
            "const {transformSync}=require('esbuild');const fs=require('fs');const f=process.argv[1];"
            "fs.writeFileSync(f,transformSync(fs.readFileSync(f,'utf8'),{loader:'jsx',jsx:'automatic',format:'esm'}).code)"
        )
        t = subprocess.run(["node", "-e", js, path], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if t.returncode == 0:
            done.append("balises JSX -> esbuild")
    return done


FILE_RE = re.compile(r"""['"`]((?:\.\.?/)*(?:[\w-]+/)*[\w.-]+\.(?:jsx?|mjs|cjs|css|py|html))['"`]""")
JOIN_RE = re.compile(r"""path\.join\(\s*\w+\s*,\s*((?:['"][\w.-]+['"]\s*,\s*)*['"][\w.-]+\.(?:jsx?|mjs|cjs|css|html)['"])\s*\)""")
PIECES_RE = re.compile(r"""(?:['"][\w.-]+['"]\s*,\s*)+['"][\w.-]+\.(?:jsx?|mjs|cjs|css|py|html)['"]""")


def files_of_test(test: str, text: str, d: str) -> list[str]:
    """Code files (outside tests/) the test reads or imports, relative to the repo root `d` and existing."""
    base = os.path.dirname(test)
    seen: list[str] = []
    cands = [m.group(1) for m in FILE_RE.finditer(text)]
    cands += ["/".join(x.strip().strip("'\"") for x in m.group(1).split(",")) for m in JOIN_RE.finditer(text)]
    # 12/12 (sample_lab_apparence): lire('src', 'espaces', 'Console.jsx'), the path in pieces given to the test's own function
    cands += ["/".join(re.findall(r"['\"]([\w.-]+)['\"]", m.group(0))) for m in PIECES_RE.finditer(text)]
    for c in cands:
        for p in (os.path.normpath(os.path.join(base, c)), os.path.normpath(c)):
            p = p.replace("\\", "/")
            if p.startswith("..") or "/tests/" in "/" + p or "node_modules" in p:
                continue
            if os.path.isfile(os.path.join(d, p)) and p not in seen:
                seen.append(p)
                break
    return seen


def failing_node_tests(output: str) -> list[str]:
    """Failing test files in `node --test` output (lines "✖ tests\\x.mjs (12ms)")."""
    out: list[str] = []
    for m in re.finditer(r"✖ ((?:[\w-]+[\\/])*tests[\\/][\w.-]+\.mjs)", output or ""):
        p = m.group(1).replace("\\", "/")
        if p not in out:
            out.append(p)
    return out


def kill_orphan_servers(keep=(3100, 8188, 11434, 47231, 47232), low: int = 3101, high: int = 3999) -> list[tuple[int, int]]:
    """Node test servers still listening while their parent is dead (factory killed during a test): they answer in
    place of the next test's server (11/12: an orphan server.js on 3200 since the day before). Windows only."""
    if os.name != "nt":
        return []
    ps = (
        (
            "$r=@(); Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -ge LOW -and $_.LocalPort -le HIGH } | "
            "ForEach-Object { $p=Get-CimInstance Win32_Process -Filter \"ProcessId=$($_.OwningProcess)\"; if ($p -and $p.Name -eq 'node.exe' -and -not (Get-Process -Id $p.ParentProcessId -ErrorAction SilentlyContinue)) "
            "{ $r += @{port=$_.LocalPort; pid=$p.ProcessId} } }; ConvertTo-Json -Compress @($r)"
        )
        .replace("LOW", str(int(low)))
        .replace("HIGH", str(int(high)))
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
        found = json.loads(out) if out else []
        if isinstance(found, dict):
            found = [found]
    except Exception:
        return []
    killed = []
    for x in found:
        if x.get("port") in keep:
            continue
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(x["pid"])], capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        killed.append((x["port"], x["pid"]))
    return killed


def non_importable_script(path: str) -> str:
    """A .py that RUNS the script on import (sys.exit / sys.argv / network call at module level, outside `if __name__`):
    a test importing it dies before calling the function (modele_3d.py, U202). Reason or ''."""
    try:
        tree = ast.parse(open(path, encoding="utf-8-sig").read())
    except Exception:
        return ""
    for n in tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(n, ast.If) and "__name__" in ast.dump(n.test):
            continue
        s = ast.dump(n)
        for pattern, reason in (
            ("attr='exit'", "sys.exit"),
            ("attr='argv'", "sys.argv"),
            ("urlopen", "un appel réseau"),
            ("attr='run'", "un sous-processus"),
            ("id='input'", "input()"),
        ):
            if pattern in s:
                return f"{reason} au niveau du module (ligne {n.lineno})"
    return ""


def wrong_language_test(test_path: str, content: str, files: list[str], d: str) -> str:
    """Refusal: a .mjs test for Python files (U202, 7 attempts going round), or a .py test importing a non-importable script."""
    c = str(content)
    py = [f for f in files if f.endswith(".py")]
    if str(test_path).endswith(".mjs") and py and not any(f.endswith(CODE_EXT) and not f.endswith(".py") for f in files):
        if not re.search(r"spawn|execFile|execSync|child_process", c):
            return (
                "les fichiers du ticket sont en PYTHON ("
                + ", ".join(py)
                + ") : un test node ne peut pas les importer (le .js n'existe pas). "
                "Écris le test en Python : projets/<dossier>/test_<nom>.py, lancé par le Python du venv, qui importe le module et vérifie les valeurs"
            )
    if str(test_path).endswith(".py"):
        imp = _py_imports(c)
        for f in py:
            if os.path.splitext(os.path.basename(f))[0] in imp and os.path.isfile(os.path.join(d, f)):
                r = non_importable_script(os.path.join(d, f))
                if r:
                    return (
                        f"{f} est un SCRIPT qui s'exécute dès l'import ({r}) : un test qui l'importe meurt avant d'appeler la fonction. "
                        f"Mets les nouvelles fonctions dans un petit module à part (ex. {os.path.dirname(f)}/<nom>_outils.py), importé par {os.path.basename(f)} et par le test"
                    )
    return ""


def paths_outside_repo(text: str) -> list[str]:
    """Absolute Windows paths written in a test (U205/U206: data that can vanish at any time; the test goes red without
    any code change). Interpreters and temporary folders are not test data."""
    out: list[str] = []
    for m in re.finditer(r"""['"`]([A-Za-z]:[\\/]{1,2}[^'"`\n]+)['"`]""", str(text)):
        p = m.group(1)
        if re.search(r"(?i)comfyui[\\/]venv|python\.exe|node\.exe|\\\\temp|/temp/|tmp", p):
            continue
        if p not in out:
            out.append(p)
    return out


def functions_missing_from_file(existing: str, d: str) -> list[tuple[str, str]]:
    """In a plan's "what exists" part, a line citing ONE code file and functions `f(`: each function must appear in
    THAT file (U196/T042: `lister()` passed because it exists elsewhere, and `lister = None` was delivered)."""
    out: list[tuple[str, str]] = []
    for line in str(existing).splitlines():
        fs = re.findall(r"`([\w./-]+\.(?:py|js|jsx|mjs))`", line)
        fns = re.findall(r"`(\w{3,})\(", line)
        if len(set(fs)) != 1 or not fns:
            continue
        p = os.path.join(d, fs[0])
        if not os.path.isfile(p):
            continue  # missing file: reported by the plan check
        try:
            src = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for fn in fns:
            if not re.search(r"\b" + re.escape(fn) + r"\b", src) and (fn, fs[0]) not in out:
                out.append((fn, fs[0]))
    return out


def common_rules(path: str, heading: str = "## Usine de développement") -> str:
    """The "## Usine de développement" section of a project's common rules file (REGLES-COMMUNES.md), '' if absent."""
    try:
        t = open(path, encoding="utf-8-sig").read()
    except OSError:
        return ""
    i = t.find(heading)
    if i < 0:
        return ""
    j = t.find("\n## ", i + 5)
    return ("# Règles communes de l'usine (agents/REGLES-COMMUNES.md)\n" + t[i : j if j > 0 else len(t)].split("\n", 1)[1]).strip()


def agents_file(root: str, limit: int = 4000) -> str:
    """The AGENTS.md of the target repository (16/12: the convention other coding agents read), '' if absent. Bounded."""
    try:
        t = open(os.path.join(root, "AGENTS.md"), encoding="utf-8-sig").read().strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return "# AGENTS.md\n" + t[:limit] if t else ""


# ------------------------------------------------------------------ 11/12 (U194): packages a JS test imports

NODE_BUILTINS = set(
    "assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain events fs "
    "http http2 https inspector module net os path perf_hooks process punycode querystring readline repl stream "
    "string_decoder sys test timers tls trace_events tty url util v8 vm wasi worker_threads zlib".split()
)
_JS_IMPORT = re.compile(
    r"""(?:\bimport\s+(?:[\w*{}\s,$]+?\s+from\s+)?|\bimport\s*\(\s*|\brequire\s*\(\s*|\bexport\s+[\w*{}\s,$]+?\s+from\s+)['"]([^'"\n]+)['"]"""
)


def package_name(spec: str) -> str:
    return "/".join(spec.split("/")[:2]) if spec.startswith("@") else spec.split("/")[0]


def project_packages(d: str) -> set[str] | None:
    """Packages a file of the project may import: package.json dependencies (all kinds) and what is installed at the top of
    node_modules. None when the folder is not a node project (nothing can be said)."""
    pj = os.path.join(d, "package.json")
    nm = os.path.join(d, "node_modules")
    if not os.path.isfile(pj) and not os.path.isdir(nm):
        return None
    out: set[str] = set()
    try:
        j = json.load(open(pj, encoding="utf-8-sig"))
        for k in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
            out |= set((j.get(k) or {}).keys())
    except Exception:
        pass
    return out


def missing_packages(content: str, d: str) -> list[str]:
    """Bare imports of a JS test that the project does not have (U194: `supertest`, never installed: the test died before
    testing anything and 286 k tokens went into code that could not be judged)."""
    known = project_packages(d)
    if known is None:
        return []
    out: list[str] = []
    for spec in _JS_IMPORT.findall(str(content)):
        if spec.startswith((".", "/", "node:", "file:", "data:", "http:", "https:")) or re.match(r"^[A-Za-z]:[\\/]", spec):
            continue
        p = package_name(spec)
        if p in NODE_BUILTINS or p in known or os.path.isdir(os.path.join(d, "node_modules", p)):
            continue
        if p not in out:
            out.append(p)
    return out


def dedupe_identical_imports(src: str) -> tuple[str, list[str]]:
    """JS: the SAME single-line import written twice (U217: `import SampleLabSeparation from './SampleLabSeparation.jsx';`
    added again by the model, the lint refused it, the ticket ran out of budget). Removing the exact repeat is mechanical."""
    seen: set[str] = set()
    out, removed = [], []
    for line in src.splitlines(keepends=True):
        k = line.strip()
        if re.match(r"^import\s+[^;]+\s+from\s+['\"][^'\"]+['\"];?$", k) or re.match(r"^import\s+['\"][^'\"]+['\"];?$", k):
            k = k.rstrip(";")
            if k in seen:
                removed.append(line.strip())
                continue
            seen.add(k)
        out.append(line)
    return "".join(out), removed
