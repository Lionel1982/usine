"""Permission levels of the commands the factory runs for an agent (ticket checks, tests).

Port of the old factory's permissions.py (P3, 11/12). Regex lists and the
French messages are kept verbatim: they are what the models were tuned on.

vert   : read, code, test (node, python, npm test, read-only git...) -> allowed
orange : install dependencies, change configuration, reach the network ->
         allowed only by a preset rule (REGLES_ORANGE or caller rules)
rouge  : delete data, touch secrets, deploy, publish -> always refused
A red or unauthorised orange check makes the ticket contract invalid.

Old names: bins_locaux -> local_bins, niveau -> level, refus -> refusals,
refus_test -> test_refusals.
"""

import os
import re

ROUGE = [
    (r"(^|[\s;&|(])(rm|rmdir|rd|del|erase|shred)\s", "suppression de fichiers"),
    (r"Remove-Item|\bri\s+-|Clear-Content|\bformat\s+[a-z]:", "suppression de fichiers"),
    (r"\bgit\s+(push|clean|filter-branch|update-ref\s+-d|reflog\s+expire|gc\s+--prune)", "git destructif ou publication"),
    (r"\bgit\s+reset\s+--hard|\bgit\s+branch\s+-D|\bgit\s+checkout\s+(--\s+)?\.(\s|$)|\bgit\s+stash\s+(drop|clear)", "git destructif"),
    (
        r"\b(npm|yarn|pnpm)\s+publish|\btwine\s+upload|\bgh\s+release|\bdocker\s+push|\bvercel\b|\bnetlify\s+deploy|\bfirebase\s+deploy",
        "publication ou déploiement",
    ),
    (r"\b(scp|sftp|rsync|ssh)\s", "envoi vers une autre machine"),
    (
        r"\.env\b|\bsecrets?\b|credentials|id_rsa|\.pem\b|\.key\b|\bprintenv\b|Get-ChildItem\s+env:|\$env:[A-Z_]*(KEY|TOKEN|SECRET|PASS)",
        "secrets",
    ),
    (
        r"\b(taskkill|Stop-Process|kill|pkill|killall)\b|\bshutdown\b|\breg\s+(add|delete)\b|\bsc\s+(delete|stop|config)\b",
        "arrêt de processus ou système",
    ),
    (
        r"(curl|wget|Invoke-WebRequest|Invoke-RestMethod|iwr|irm)\b.*(\s-X\s*(POST|PUT|DELETE|PATCH)|\s-d\s|--data|\s-T\s|\s-F\s|--upload|-Method\s+(Post|Put|Delete))",
        "envoi de données sur le réseau",
    ),
]
ORANGE = [
    (
        r"\b(npm|pnpm)\s+(install|i|ci|add|update|uninstall)\b|\byarn\s+(add|install|remove)\b|\bpip3?\s+(install|uninstall)\b|python\S*\s+-m\s+pip\s+(install|uninstall)|\b(choco|winget|scoop|apt|apt-get|brew)\s",
        "installation de dépendances",
    ),
    (r"\bnpx\s", "npx peut télécharger un paquet"),
    (
        r"\b(curl|wget|Invoke-WebRequest|Invoke-RestMethod|iwr|irm)\b(?![^|;&]*(127\.0\.0\.1|localhost))|https?://(?!(127\.0\.0\.1|localhost)[:/])",
        "accès au réseau",
    ),
    (r"\bgit\s+(fetch|pull|clone|remote|config|submodule)\b", "git réseau ou configuration"),
    (
        r"\b(setx|npm\s+config|git\s+config|Set-ItemProperty|New-ItemProperty)\b|>\s*\S*(package\.json|conf\.json|\.npmrc|tsconfig\.json)",
        "modification de configuration",
    ),
]
# règles préétablies : réinstaller EXACTEMENT les dépendances déjà déclarées (npm ci) ; rien d'autre par défaut
REGLES_ORANGE = [r"^\s*npm\s+ci(\s+--(silent|no-audit|no-fund|prefer-offline))*\s*$"]


def local_bins(root):
    """outils déjà installés dans node_modules/.bin : « npx vite » les lance sans rien télécharger"""
    d = os.path.join(root, "node_modules", ".bin")
    return {os.path.splitext(f)[0].lower() for f in os.listdir(d)} if os.path.isdir(d) else set()


def level(cmd, rules=None, local=()):
    """(niveau, raison) d'une commande : vert, orange (non autorisé par une règle) ou rouge ; orange autorisé -> vert avec raison"""
    c = str(cmd or "")
    for rx, r in ROUGE:
        if re.search(rx, c, re.I):
            return "rouge", r
    npx = [m.lower() for m in re.findall(r"\bnpx\s+(?:--no-install\s+|-y\s+)?([@\w./-]+)", c)]
    if npx and all(m in local for m in npx):
        c = re.sub(r"\bnpx\s", "", c)  # outil local : pas de téléchargement
    for rx, r in ORANGE:
        if re.search(rx, c, re.I):
            if any(re.search(x, c, re.I) for x in (REGLES_ORANGE + list(rules or []))):
                return "vert", f"{r} (autorisé par règle)"
            return "orange", r
    return "vert", ""


def refusals(cmds, rules=None, local=()):
    """messages de refus pour une liste de commandes (vide = tout est permis)"""
    pb = []
    for c in cmds:
        n, r = level(c, rules, local)
        if n == "rouge":
            pb.append(
                f"commande ROUGE refusée ({r}) : {c[:160]} — supprimer des données, toucher aux secrets, déployer ou publier exige l'accord de the owner"
            )
        elif n == "orange":
            pb.append(
                f"commande ORANGE sans règle préétablie ({r}) : {c[:160]} — un contrôle ne fait que tester, il n'installe rien et ne va pas sur le réseau"
            )
    return pb


# code d'un test d'acceptation écrit par un modèle : il s'exécute sur la machine, il ne doit ni publier, ni lire de secret, ni sortir sur Internet
TEST_ROUGE = [
    (r"\bgit\s+(push|reset\s+--hard|clean)|\bnpm\s+publish|\bdocker\s+push", "publie ou détruit l'historique"),
    (
        r"['\"`][^'\"`]*\.env['\"`]|\bid_rsa\b|credentials\.json|process\.env\.[A-Z_]*(KEY|TOKEN|SECRET|PASS)|os\.environ\[?\.?(get\()?['\"][A-Z_]*(KEY|TOKEN|SECRET|PASS)",
        "lit un secret",
    ),
    (r"\b(taskkill|Stop-Process|pkill|killall)\b|process\.kill\(\s*\d", "arrête des processus de la machine"),
]
TEST_ORANGE = [
    (
        r"(fetch|axios(\.\w+)?|https?\.(get|request)|urlopen|requests\.\w+|urllib\.request\.Request)\(\s*['\"`]https?://(?!(127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\])[:/'\"`])",
        "va sur Internet",
    ),
    (r"\b(npm|pnpm|yarn)\s+(install|add|i)\b|\bpip3?\s+install\b", "installe des dépendances"),
]


def test_refusals(content):
    """problèmes de permission dans le code d'un test (vide = permis)"""
    pb = []
    for L, niv in ((TEST_ROUGE, "ROUGE"), (TEST_ORANGE, "ORANGE")):
        for rx, r in L:
            m = re.search(rx, str(content or ""), re.I)
            if m:
                pb.append(
                    f"test {niv} : il {r} (« {m.group(0)[:60]} ») — un test d'acceptation reste sur la machine, sur des données jetables"
                )
    return pb
