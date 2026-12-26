"""Guards without AI of the ticket loop (port of usine.py: signature, lint, echec_mecanique, echec_environnement,
_ecarts_code, detail_echecs, _echecs_test, _assertions, _echoue). Messages to the models are verbatim."""

from __future__ import annotations

import ast
import difflib
import fnmatch
import hashlib
import os
import re

from ..quality import checks as FB
from .factory import Factory, cmd_of

MECA_RESEAU = (
    "APIConnectionError",
    "Connection refused",
    "ConnectionResetError",
    "Remote end closed",
    "ollama_chatException",
    "délai dépassé",
)
MECA_EDITION = (
    "Expected `=======`",
    "Expected `>>>>>>> REPLACE`",
    "SearchReplaceNoExactMatch",
    "did not match",
    "failed to match",
    "malformed",
    "to the chat",
    "add the file",
    "add these files",
    "contenu exact",
    "je dois connaître",
)  # 09/12 (U188): the model asks for the file instead of editing it: attempt lost, restarted


def signature(txt: str) -> str:
    """Fingerprint of an error, blind to numbers, temporary paths and timestamps: two identical failures = same fingerprint."""
    n = re.sub(r"[0-9]+", "#", re.sub(r"[A-Za-z]:\\[^\s'\"]*", "<chemin>", txt))[-1200:]
    return hashlib.sha1(n.encode("utf-8", "replace")).hexdigest()[:10]


def is_looping(signatures: list[str]) -> bool:
    """The last error came 3 times among the last 5 attempts: in a row, or with others in between (ping-pong where fixing
    one thing breaks the other). From OpenHands' stuck detector; before 16/12 only 3 identical in a row counted."""
    return len(signatures) >= 3 and signatures[-5:].count(signatures[-1]) >= 3


_CITED_FILE = re.compile(r"(?<![\w.])[\w-]+(?:\.[\w-]+)*\.(?:js|mjs|cjs|jsx|ts|tsx|py|json|toml|css|html|ps1|cmd|bat|md)\b")
_LIBRARY_NAMES = {"node.js", "three.js", "vue.js", "next.js", "react.js", "express.js", "chart.js", "d3.js", "p5.js"}


def cited_files(text: str) -> set[str]:
    """File names written in a text (base name, lower case); library names such as Three.js are not files."""
    return {m.lower() for m in _CITED_FILE.findall(text)} - _LIBRARY_NAMES


def lessons_for(lessons: list[str], ticket_text: str, limit: int) -> list[str]:
    """The lessons this ticket needs (OpenHands « path rules »): the general ones, plus those naming a file the ticket
    names. The others took a small model's attention and pushed older general lessons past the limit."""
    named = cited_files(ticket_text)
    return [x for x in lessons if not (c := cited_files(x)) or c & named][:limit]


def echec_mecanique(f: Factory, c: int, out: str, d: str) -> str | None:
    """Attempt lost for a technical reason (Ollama cut, aider not applying its edits) AND no file changed:
    "reseau", "edition", "gpu" or None. An attempt that changed code is never mechanical.
    15/12 (U192): "gpu" = the developer never ran because the card was taken (the factory was making a video in ComfyUI):
    the attempt was counted, the tree « did not change », and the ticket was blocked as a stagnation. Checked first: Aider
    did not start, so nothing in the copy comes from this attempt."""
    if c != 0 and re.search(r"^aider : GPU réservé", out[:600], re.M):
        return "gpu"
    f.sh("git add -N .", d)
    if f.sh('git diff --quiet -- . ":(exclude)_usine_*" ":(exclude).gitignore"', d)[0] != 0:
        return None
    if c == 124 or any(x in out for x in MECA_RESEAU):
        return "reseau"
    if any(x in out for x in MECA_EDITION):
        return "edition"
    return None


def echec_environnement(sortie: str, fichiers_ticket: list[str]) -> str:
    """09/12 (U191): a test failing because a module is MISSING from the environment (bpy outside Blender, package not
    installed) can never pass, whatever the code. Returns the module name, or "" if the failure comes from elsewhere."""
    if re.search(r"browserType\.launch: Executable doesn't exist|npx playwright install", sortie or ""):
        return "navigateur Playwright"  # 11/12 (U212/U214)
    for m in re.findall(
        r"No module named '([\w\.]+)'|Cannot find package '([^']+)'|Cannot find module '([^'./\\\\][^':\\\\/]*)'", sortie or ""
    ):
        m = next(x for x in m if x)
        racine = m.split(".")[0]
        # 16/12 (T021): « projets.diagnostic.evenements_windows » IS the ticket file, seen through its dotted path
        if any(os.path.splitext(x)[0].replace("\\", "/").replace("/", ".") == m for x in fichiers_ticket):
            continue
        if any(os.path.splitext(os.path.basename(x))[0] == racine for x in fichiers_ticket):
            continue  # module the ticket must create: normal
        return m
    return ""


def _esbuild(f: Factory) -> str | None:
    for name in ("esbuild.cmd", "esbuild"):
        p = os.path.join(f.root, "node_modules", ".bin", name)
        if os.path.exists(p):
            return p
    return None


def dedoublonner_imports(f: Factory, t: dict, d: str) -> list[str]:
    """11/12 (U217): the same single-line JS import written twice is removed mechanically (no attempt spent on it);
    returns the lines removed, as « file : import ... »."""
    f.sh("git add -N .", d)
    chg = [x for x in f.sh('git diff --name-only -- . ":(exclude)_usine_*"', d)[1].splitlines() if x.strip()]
    out = []
    for x in chg:
        if not x.endswith((".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")) or not any(fnmatch.fnmatch(x, p) for p in t.get("fichiers", [])):
            continue
        p_ = os.path.join(d, x)
        if not os.path.isfile(p_):
            continue
        raw = open(p_, "rb").read()
        bom = raw.startswith(b"\xef\xbb\xbf")
        src = raw.decode("utf-8-sig", errors="replace")
        new, removed = FB.dedupe_identical_imports(src)
        if removed:
            with open(p_, "wb") as fh:
                fh.write((b"\xef\xbb\xbf" if bom else b"") + new.encode("utf-8"))
            out += [f"{x} : {r}" for r in removed]
    return out


def lint(f: Factory, t: dict, d: str) -> tuple[bool, str]:
    """Automatic checks WITHOUT AI, before the review: syntax and duplicate declarations (esbuild for JS/JSX, ast for
    Python), on the ticket's changed files; returns (ok, text with exact file:line)."""
    f.sh("git add -N .", d)
    chg = [x for x in f.sh('git diff --name-only -- . ":(exclude)_usine_*"', d)[1].splitlines() if x.strip()]
    chg = [x for x in chg if any(fnmatch.fnmatch(x, p) for p in t.get("fichiers", [])) and os.path.isfile(os.path.join(d, x))]
    esb = _esbuild(f)
    tmp = os.path.join(os.environ.get("TEMP", d), "usine-lint.js")
    pb = []
    for x in chg:
        if x.endswith((".js", ".mjs", ".cjs", ".jsx")) and esb:
            # 09/12 evening (U184): --bundle resolves relative imports ("./ui/composants.js" missing passed lint and build)
            c, o = f.sh(
                f'"{esb}" "{x}" --bundle --packages=external --platform=node --log-level=error --color=false --outfile="{tmp}"'
                + (" --loader:.js=jsx" if x.endswith(".js") else "")
                + (" --format=esm" if x.endswith(".mjs") else ""),
                d,
                timeout=120,
            )
            if c != 0:
                pb.append(
                    f"{x} :\n"
                    + o.strip()[-2000:]
                    + (
                        "\n(chemin d'import faux : un fichier de src/espaces importe l'interface par « ../ui/composants.js »)"
                        if "Could not resolve" in o
                        else ""
                    )
                )
            if x.startswith(tuple(f.conf.get("dossiers_navigateur") or ())):  # 12/12 (U198): fs in a module the screen loads
                for n_, nom in FB.node_imports(open(os.path.join(d, x), encoding="utf-8-sig", errors="replace").read()):
                    pb.append(
                        f"{x}:{n_} — `{nom}` n'existe pas dans le navigateur et ce fichier est chargé par l'interface — "
                        "mets cette fonction dans un module du serveur (racine du dépôt), l'écran reçoit le résultat par la route /api"
                    )
            if x.endswith((".jsx", ".js")):  # 09/12 evening (U186): unknown React setter (onChoisir={setChoisir}) -> the screen crashes
                for n_, nom in FB.undeclared_setters(open(os.path.join(d, x), encoding="utf-8-sig", errors="replace").read()):
                    pb.append(
                        f"{x}:{n_} — `{nom}` n'est déclaré nulle part (faute de frappe ?) — utilise le setter déclaré par useState dans ce fichier"
                    )
        elif x.endswith(".py"):
            src = open(os.path.join(d, x), encoding="utf-8-sig", errors="replace").read()
            try:
                tree = ast.parse(src, x)
            except SyntaxError as e:
                pb.append(f"{x}:{e.lineno} — erreur de syntaxe : {e.msg}")
                continue
            for n in ast.walk(tree):  # two functions or classes with the same name at the same level: the first is silently overwritten
                seen: dict[str, int] = {}
                for y in getattr(n, "body", []) if isinstance(getattr(n, "body", None), list) else []:
                    if isinstance(y, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        if y.name in seen:
                            pb.append(
                                f"{x}:{y.lineno} — `{y.name}` déjà défini ligne {seen[y.name]} — garde une seule définition (modifie l'existante)"
                            )
                        else:
                            seen[y.name] = y.lineno
            for n_, nom in FB.duplicate_imports(src):  # 09/12 (U187): import block pasted again at the end of the file
                pb.append(
                    f"{x}:{n_} — import `{nom}` en double (déjà importé plus haut) — supprime ce bloc recollé, ne garde que les imports du début"
                )
    # 11/12 (U209): repairing a red test by ONLY deleting code (Sample Lab removed from the navigation) = breaking a feature
    # for a stale test. Forbidden: the existing feature is wanted, it is the test that must be updated (test judge).
    if t.get("reparation_de") and chg:
        ns_ = [
            x.split("\t") for x in f.sh("git diff --numstat -- " + " ".join(f'"{y}"' for y in chg), d)[1].splitlines() if x.count("\t") >= 2
        ]
        aj_ = sum(int(x[0]) for x in ns_ if x[0].isdigit())
        su_ = sum(int(x[1]) for x in ns_ if x[1].isdigit())
        if su_ and not aj_:
            pb.append(
                f"réparation par SUPPRESSION pure ({su_} ligne(s) retirée(s), aucune ajoutée) : on ne retire jamais une fonction existante pour faire passer un test rouge ; si le code existant est voulu, le test est périmé (c'est le juge du test qui le corrige)"
            )
    # 09/12 (U184): a string required by the acceptance test present ONLY in a comment = cheating to pass the test
    tests_ = [m.group(1) for c in t.get("controles", []) for m in [FB.TEST_RE.search(cmd_of(c))] if m]
    srcs = {x: open(os.path.join(d, x), encoding="utf-8-sig", errors="replace").read() for x in chg}
    for tc in tests_:
        if os.path.isfile(os.path.join(d, tc)):
            avant_ = {x: f.sh(f'git show HEAD:"{x}"', d)[1] for x in srcs}
            for x in FB.comment_cheat(open(os.path.join(d, tc), encoding="utf-8", errors="replace").read(), srcs, avant_):
                pb.append(
                    f"{x} — cette chaîne exigée par le test n'est écrite QUE dans un commentaire : le test doit passer grâce au vrai code (élément réellement rendu, vraie valeur), jamais grâce à un commentaire"
                )
    if pb:
        return False, (
            "CONTRÔLES AUTOMATIQUES (sans IA) EN ÉCHEC. Corrige EXACTEMENT ces lignes ; pour une variable « already been declared », "
            "ne la redéclare pas : réutilise ou modifie celle qui existe.\n\n" + "\n\n".join(pb)
        )
    return True, f"lint ok ({len(chg)} fichier(s))"


def _ecarts_code(R: list[str], d: str) -> list[str]:
    """09/12 (U184, 10 attempts): the local model does not SEE the gap between « 200 lignes écrites par Claude. » and
    « 200 par Claude. »; it rewrites the same line (SEARCH == REPLACE). Show it, word by word, the line of its code
    closest to the expected text and what to change."""
    lignes = []
    for rac, ds, fs in os.walk(d):
        ds[:] = [x for x in ds if x not in ("node_modules", ".git", "dist", "tests")]
        for x in fs:
            if x.endswith((".js", ".jsx", ".mjs", ".py")) and not x.startswith("_usine"):
                try:
                    lignes += [
                        (os.path.relpath(os.path.join(rac, x), d), y.strip())
                        for y in open(os.path.join(rac, x), encoding="utf-8").read().splitlines()
                        if 10 < len(y.strip()) < 600
                    ]
                except Exception:
                    pass
    if len(lignes) > 40000:
        return []
    out = []

    def nrm(x):
        return re.sub(r"\$\{[^}]*\}", "N", x)

    def pr(w):
        return w.strip("`'\";?:)(")

    for r in R:
        for att in re.findall(r"includes\(\s*([\"'`])(.{6,300}?)\1\s*\)", r):
            att = att[1]
            att_n = re.sub(r"\d[\d   ,.]*\d|\d", "N", att)

            def note(x, att_n=att_n):
                return difflib.SequenceMatcher(None, att_n, re.sub(r"\d[\d   ,.]*\d|\d", "N", nrm(x[1]))).ratio()

            best = max(lignes, key=note, default=None)
            if not best or note(best) < 0.45:
                continue
            a_ = [pr(w) for w in nrm(best[1]).split() if pr(w)]
            b_ = [pr(w) for w in att_n.split() if pr(w)]
            ops = []
            while a_ and b_ and a_[0] != b_[0] and b_[0] in a_:
                a_.pop(0)  # code prefix (const x = `): ignored
            for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a_, b_).get_opcodes():
                if tag == "replace":
                    ops.append(f"remplacer « {' '.join(a_[i1:i2])} » par « {' '.join(b_[j1:j2])} »")
                elif tag == "delete":
                    ops.append(f"SUPPRIMER « {' '.join(a_[i1:i2])} »")
                elif tag == "insert":
                    ops.append(f"ajouter « {' '.join(b_[j1:j2])} »")
            out.append(
                f"  ÉCART : texte attendu « {att} »\n    ligne la plus proche dans {best[0]} : {best[1][:300]}\n    à faire : "
                + " ; ".join(ops)[:600]
                + "\n    (une valeur ${...} peut rester si elle produit le bon nombre ; un mot en trop ou manquant doit être corrigé)"
            )
    return out


def detail_echecs(sortie: str, d: str) -> str:
    """09/12 (U184 blocked 3 times on « phrase des lignes »): a test often prints only the NAME of the failed assertion; the
    developer does not see the exact expected text. Find in the tests the source line of each failed assertion and show it."""
    noms = [x[2:].strip() for x in (sortie or "").splitlines() if x.startswith("- ") and 3 <= len(x) < 200]
    if not noms:
        return ""
    vus, R = set(), []
    for rac, _, fs in os.walk(os.path.join(d, "tests")):
        for x in fs:
            if not x.endswith((".mjs", ".js", ".py")):
                continue
            try:
                L = open(os.path.join(rac, x), encoding="utf-8").read().splitlines()
            except Exception:
                continue
            for n in noms:
                if n in vus:
                    continue
                for y in L:
                    if (f"'{n}'" in y or f'"{n}"' in y or f"`{n}`" in y) and len(y) < 1500:
                        R.append(f"- « {n} » ({x}) : {y.strip()}")
                        vus.add(n)
                        break
    if not R:
        return "" + indice_export_manquant(sortie, d)
    R += _ecarts_code(R, d)
    return (
        "\n\nASSERTIONS RATÉES, telles qu'écrites dans le test (le texte attendu est à reproduire EXACTEMENT, caractère pour caractère) :\n"
        + "\n".join(R)
        + indice_export_manquant(sortie, d)
    )


def indice_export_manquant(sortie: str, d: str) -> str:
    """22/12 (U273, retro 6156c459): when a test asserts typeof m.X === 'function' and gets 'undefined',
    check if the export keyword is missing in the source file and tell the developer exactly what to do."""
    if "'undefined'" not in sortie or "'function'" not in sortie:
        return ""
    fm = re.search(r"at (?:file:///)?(.*?\.m?js):(\d+)", sortie)
    if not fm:
        return ""
    tf = fm.group(1).replace("/", os.sep)
    if not os.path.isabs(tf):
        tf = os.path.join(d, tf)
    try:
        lignes = open(tf, encoding="utf-8").read().splitlines()
    except Exception:
        return ""
    noms, imports = [], {}
    for ln in lignes:
        tm = re.search(r"typeof\s+(\w+)\.(\w+)", ln)
        if tm:
            noms.append((tm.group(1), tm.group(2)))
        im = re.search(r"(?:const|let|var)\s+(\w+)\s*=\s*await\s+import\(\s*['\"]([^'\"]+)['\"]\s*\)", ln)
        if im:
            imports[im.group(1)] = im.group(2)
    if not noms:
        return ""
    hints = []
    for var, fn in noms:
        mod = imports.get(var)
        if not mod:
            continue
        chemin = os.path.normpath(os.path.join(os.path.dirname(tf), mod))
        if not os.path.isfile(chemin):
            for ext in (".js", ".mjs", ".jsx"):
                if os.path.isfile(chemin + ext):
                    chemin += ext
                    break
        if not os.path.isfile(chemin):
            hints.append(
                f"  - « {fn} » : le fichier « {os.path.relpath(chemin, d)} » n'existe pas. "
                f"Crée-le avec « export function {fn}(...) {{ ... }} »."
            )
            continue
        try:
            src = open(chemin, encoding="utf-8").read()
        except Exception:
            continue
        has_export = bool(re.search(rf"export\s+[^;]*?\b{re.escape(fn)}\b", src))
        if has_export:
            continue
        has_def = bool(re.search(rf"(?:function|const|let|var)\s+{re.escape(fn)}\b", src))
        rel = os.path.relpath(chemin, d)
        if has_def:
            hints.append(
                f"  - « {fn} » existe dans « {rel} » MAIS sans « export ». "
                f"Ajoute « export » devant la déclaration."
            )
        else:
            hints.append(
                f"  - « {fn} » n'existe pas dans « {rel} ». "
                f"Crée « export function {fn}(...) {{ ... }} »."
            )
    if not hints:
        return ""
    return (
        "\n\nEXPORT(S) MANQUANT(S) — le test attend des fonctions exportées qui ne le sont pas :\n"
        + "\n".join(hints)
    )


def echecs_test(sortie: str) -> set[str]:
    return {x[2:].strip() for x in sortie.splitlines() if x.startswith("- ")}


def assertions(texte: str) -> tuple[list[str], list[str]]:
    """Assertion lines of a test (« ok(... ») and the rest of the test, cleaned lines."""
    L = [x.strip() for x in texte.splitlines() if x.strip()]
    return [x for x in L if x.startswith("ok(")], [x for x in L if not x.startswith("ok(")]


def echoue(ligne: str, echecs: set[str]) -> bool:
    """Is assertion `ligne` among the failures? (literal start of its message, at least 8 characters)"""
    m = [x.strip() for x in re.findall(r"[`'\"]([^`'\"$]{8,})", ligne) if len(x.strip()) >= 8]
    return any(x in e for x in m for e in echecs)
