"""Proof of delivery (P1, 11/12): checks of a delivery without AI.

Port of the old factory's preuve.py; messages and the preuve.json keys are verbatim.
No ticket is declared delivered on an agent's word: before the commit, verify() reads the real diff (conflict
markers, secrets, big files, deletions outside the scope, new ruff errors); after the commit, write() drops
<folder>/preuve.json (contract, commit, diff, checks, non-regression, review, limits) and missing() says whether that
proof is enough. An incomplete proof gives an honest report, not a "delivered".

Old names: verifier -> verify, ruff -> ruff_cmd, ruff_nouveau -> ruff_new, ecrire -> write, manques -> missing,
resume_md -> summary_md, TAILLE_MAX -> MAX_SIZE, CONFLIT -> CONFLICT, IGNORER -> IGNORED.
"""

import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

MAX_SIZE = 1_000_000
CONFLICT = re.compile(r"^\+(<<<<<<< |>>>>>>> |=======\s*$)")
SECRETS = [
    (re.compile(r"AKIA[0-9A-Z]{16}"), "clé AWS"),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}"), "clé d'API (sk-…)"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "jeton GitHub"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"), "jeton Slack"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "clé privée"),
    (
        re.compile(r"(?i)\b(api[_-]?key|secret|password|passwd|token)\b\s*[:=]\s*['\"][^'\"\s]{12,}['\"]"),
        "mot de passe ou jeton écrit en dur",
    ),
]
IGNORED = ("_usine_",)


def _in(f, patterns):
    return any(fnmatch.fnmatch(f, m) or f == m for m in patterns)


def diff_index(d, sh):
    """(liste [(statut, fichier)], texte du diff) de tout le travail non commité, sans rien laisser indexé"""
    sh("git add -A", d)
    try:
        ns = sh("git diff --cached --name-status --no-renames", d)[1]
        txt = sh("git diff --cached -U0 --no-color --no-renames", d)[1]
    finally:
        sh("git reset -q", d)
    L = []
    for ln in ns.splitlines():
        p = ln.split("\t")
        if len(p) >= 2 and not any(p[-1].startswith(x) for x in IGNORED):
            L.append((p[0][:1], p[-1].replace("\\", "/")))
    return L, txt


def verify(d, files, sh, chg=None):
    """problèmes bloquants trouvés sans IA dans le diff ; chg = diff_index(d, sh) déjà calculé"""
    L, txt = chg or diff_index(d, sh)
    pb, courant = [], None
    for ln in txt.splitlines():
        if ln.startswith("+++ "):
            courant = ln[6:] if ln.startswith("+++ b/") else None
            continue
        if not courant or any(courant.startswith(x) for x in IGNORED) or not ln.startswith("+"):
            continue
        if CONFLICT.match(ln):
            pb.append(f"{courant} : marqueurs de conflit Git (<<<<<<< ======= >>>>>>>) laissés dans le code — résous le conflit")
        for rx, nom in SECRETS:
            if rx.search(ln):
                pb.append(f"{courant} : {nom} écrit dans le code — lis-le depuis l'environnement, ne l'écris jamais en dur")
                break
    for st, f in L:
        p = os.path.join(d, f)
        if st in "AM" and os.path.isfile(p) and os.path.getsize(p) > MAX_SIZE:
            pb.append(f"{f} : fichier de {os.path.getsize(p) // 1000} ko ajouté — trop gros pour le dépôt (limite {MAX_SIZE // 1000} ko)")
        if st == "D" and not _in(f, files):
            pb.append(f"{f} : fichier supprimé hors du ticket — restaure-le (git checkout -- {f})")
    try:
        pb += ruff_new(d, L, sh)
    except Exception:
        pass  # ruff absent ou en panne : les autres vérifications restent
    vus = set()
    return [x for x in pb if not (x in vus or vus.add(x))][:20]


RUFF_RULES = "E9,F63,F7,F82,F811"  # erreurs sûres : syntaxe, nom indéfini, redéfinition, comparaison ou return impossibles
_RUFF = []


def ruff_cmd():
    """commande qui lance ruff (installé le 11/12 dans le Python 3.13 de the owner), [] si absent"""
    if not _RUFF:
        for c in (["ruff"], ["py", "-3.13", "-m", "ruff"], [sys.executable, "-m", "ruff"]):
            try:
                if subprocess.run(c + ["--version"], capture_output=True, timeout=30).returncode == 0:
                    _RUFF.append(c)
                    break
            except Exception:
                pass
        else:
            _RUFF.append(None)
    return _RUFF[0] or []


def _ruff_errors(path, cwd):
    p = subprocess.run(
        ruff_cmd() + ["check", "--no-cache", "--select", RUFF_RULES, "--output-format", "json", "--exit-zero", path],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    return [(e.get("code"), e.get("message"), (e.get("location") or {}).get("row")) for e in json.loads(p.stdout or "[]")]


def ruff_new(d, L, sh, base="HEAD"):
    """erreurs ruff apparues dans les .py modifiés, par rapport à leur version de base (les anciennes ne sont pas imputées au ticket)"""
    if not ruff_cmd():
        return []
    pb = []
    for st, f in L:
        if st not in "AM" or not f.endswith(".py") or not os.path.isfile(os.path.join(d, f)):
            continue
        apres = _ruff_errors(f, d)
        avant = []
        if st == "M":
            c, o = sh(f'git show "{base}:{f}"', d)
            if c == 0:
                tmp = os.path.join(tempfile.mkdtemp(prefix="ruff_"), os.path.basename(f))
                open(tmp, "w", encoding="utf-8").write(o)
                avant = _ruff_errors(tmp, os.path.dirname(tmp))
                shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
        reste = [(c, m) for c, m, _ in avant]
        for c, m, ln in apres:
            if (c, m) in reste:
                reste.remove((c, m))
                continue
            pb.append(f"{f}:{ln} — {c} {m} (ruff)")
    return pb


def write(folder, t, contrat, commit, base, branche, chg, controles, non_regression, lint, relecture, capture, limites):
    """dépose dossier/preuve.json et renvoie la preuve"""
    L, _ = chg
    p = {
        "ticket": t.get("id"),
        "titre": t.get("titre"),
        "essai": t.get("essais"),
        "date": time.strftime("%Y-%m-%d %H:%M:%S"),
        "contrat": contrat,
        "commit": commit,
        "base": base,
        "branche": branche,
        "diff": [{"statut": s, "fichier": f} for s, f in L],
        "controles": controles,
        "non_regression": non_regression,
        "lint": lint,
        "relecture": relecture,
        "capture": capture,
        "limites": [x for x in limites if x],
    }
    p["manques"] = missing(p)
    p["complete"] = not p["manques"]
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, "preuve.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p, f, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(folder, "preuve.json"))
    return p


def missing(p):
    """ce qui manque pour que la preuve suffise (liste vide = livraison prouvée)"""
    m = []
    if not p.get("commit") or p.get("commit") == p.get("base"):
        m.append("aucun commit nouveau sur la branche du ticket")
    if not p.get("diff"):
        m.append("diff vide : rien n'a été livré")
    c = p.get("controles") or {}
    if not c.get("ok"):
        m.append("contrôles du ticket non verts")
    if not c.get("cmds"):
        m.append("aucun test d'acceptation lancé")
    if any(r.get("statut") != "ok" and not r.get("non_bloquant") for r in p.get("non_regression") or []):
        m.append("non-régression rouge")
    if (p.get("relecture") or {}).get("ok") is False:
        m.append("relecture refusée")
    return m


def summary_md(p):
    """section « Preuve » du rapport de livraison"""
    if not p:
        return []
    L = [
        "## Preuve de livraison",
        "",
        f"Commit `{(p.get('commit') or '?')[:10]}` sur `{p.get('branche')}` (base `{(p.get('base') or '?')[:10]}`) · "
        + ("**preuve complète**" if p.get("complete") else "**PREUVE INCOMPLÈTE : " + " ; ".join(p.get("manques", [])) + "**"),
        "",
        "| Vérification | Résultat |",
        "|---|---|",
        f"| Contrôles du ticket ({len((p.get('controles') or {}).get('cmds', []))}) | {'vert' if (p.get('controles') or {}).get('ok') else 'rouge'} |",
        f"| Lint sans IA | {'vert' if (p.get('lint') or {}).get('ok', True) else 'rouge'} |",
        f"| Non-régression ({len(p.get('non_regression') or [])} tests) | {sum(1 for r in p.get('non_regression') or [] if r.get('statut') == 'ok')} verts |",
        f"| Relecture indépendante | {'acceptée' if (p.get('relecture') or {}).get('ok') else 'refusée'} |",
        f"| Diff | {len(p.get('diff') or [])} fichier(s) |",
        "",
    ]
    if p.get("limites"):
        L += ["## Limites connues", ""] + [f"- {x}" for x in p["limites"]] + [""]
    return L
