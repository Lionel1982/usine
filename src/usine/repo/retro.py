"""NIGHTLY RETROSPECTIVE of the repository factory (port of retro.py, validated by the owner on 11/12): every night the factory
looks at its own attempts and finds what repeats.
  1. Measures: each developer attempt (developer and phase durations, edit format, file size, failure cause, signature)
     -> memoire/retro/mesures.jsonl
  2. Findings: what repeats (very long attempts, same error in a loop, test aimed at the wrong file or language, empty or
     cut answers of a model, repeated refusals, blockings for the same reason) -> memoire/retro/constats.json
  3. Automatic remedy, only for SETTINGS (closed list REGLAGES): checked before (bench or probe), applied, then judged the
     following night on a measured value: kept if better, undone otherwise -> memoire/retro/essais.json
  4. The rest (rule to write in code, role sheet, root cause) goes to memoire/retro/a_remonter.md for the Claude
     supervision, with a local model's hypothesis. The supervision notes what it handled in memoire/retro/traites.txt
     ("id | AAAA-MM-JJ HH:MM | what was done"); a finding that comes back AFTER is reported again.

Adaptation (the old settings were agents/usine/conf.json, committed in the Studio repository): the settings tuned by the
retrospective live in <project home>/reglages.json, laid over the [projects.settings.repo] of usine.toml when the factory
starts and between two tickets. Each change is written to memoire/retro/historique.jsonl (the old git commit) and the
"someone else changed the file" guard compares the file with the fingerprint of the retrospective's last write.
The bench check (bench.banc_diff) replays 2 real tickets with the current developer in diff format.
"""

from __future__ import annotations

import bisect
import collections
import datetime as D
import glob
import hashlib
import json
import os
import re
import statistics
import time
import urllib.request
from collections.abc import Callable

from .. import pause as PM
from .. import routing as ROUT
from .factory import Factory

SEUIL_LONG_S = 900  # a developer attempt over 15 min is "long"
JS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
PYX = (".py",)


def maintenant() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def tps(s: str) -> D.datetime:
    return D.datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")


def il_y_a(h: float) -> str:
    return (D.datetime.now() - D.timedelta(hours=h)).strftime("%Y-%m-%d %H:%M:%S")


def lire_json(f, defaut):
    try:
        return json.load(open(f, encoding="utf-8-sig"))
    except Exception:
        return defaut


def ecrire_json(f, x) -> None:
    json.dump(x, open(f, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def lire_jsonl(f) -> list[dict]:
    R: list[dict] = []
    if not os.path.exists(f):
        return R
    for ln in open(f, encoding="utf-8", errors="replace"):
        try:
            R.append(json.loads(ln))
        except Exception:
            pass
    return R


def ts_ia(a: dict) -> float:
    """time of a line of the model-call log: seconds, or text "AAAA-MM-JJ hh:mm:ss" (old lines)"""
    t = a.get("t")
    if isinstance(t, (int, float)):
        return t
    try:
        return tps(str(t)).timestamp()
    except Exception:
        return 0


def cid(*parts) -> str:
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:8]


def retro_dir(f: Factory) -> str:
    d = str(f.mem_dir / "retro")
    os.makedirs(d, exist_ok=True)
    return d


def F(f: Factory, nom: str) -> str:
    return os.path.join(retro_dir(f), nom)


def f_conf(f: Factory) -> str:
    return str(f.home / "reglages.json")


def journal_complet(f: Factory) -> list[dict]:
    """the factory journal plus the empty-JSON lines of the model-call log (the old factory wrote both in its journal)"""
    E = lire_jsonl(f.journal_path)
    for a in lire_jsonl(f.log_calls):
        if a.get("etape") == "ia_json_vide":
            E.append({**a, "t": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_ia(a)))})
    E.sort(key=lambda e: str(e.get("t", "")))
    return E


# ---------------------------------------------------------------- 1. MEASURES
def tentatives(f: Factory) -> dict[str, list]:
    """{ticket: [(seconds of the day, attempt, failure, sig, excerpt)]} from memoire/<U>/tentatives*.jsonl"""
    R: dict[str, list] = collections.defaultdict(list)
    for p in glob.glob(str(f.mem_dir / "*" / "tentatives*.jsonl")):
        tk = os.path.basename(os.path.dirname(p))
        for e in lire_jsonl(p):
            m = re.search(r"(\d\d):(\d\d):(\d\d)", str(e.get("t", "")))
            if m:
                R[tk].append(
                    (
                        int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]),
                        str(e.get("essai")),
                        e.get("echec"),
                        e.get("sig"),
                        str(e.get("extrait", ""))[-600:],
                    )
                )
    return R


def mesurer(f: Factory, E: list[dict], depuis: str) -> list[dict]:
    """one record per developer attempt: ticket, essai, debut, fin, dev_s, n_dev (mechanical restarts), phases, format,
    lignes_max, resultat (controles / lint / non_regression / relecture / a_valider / bloque / ...), sig, extrait"""
    T = tentatives(f)
    essais: list[dict] = []
    cur: dict[str, dict] = {}
    prec: dict[str, str] = {}
    for e in E:
        tk = e.get("ticket")
        et = e.get("etape")
        if not tk or e.get("t", "") < depuis:
            if tk:
                prec[tk] = e.get("t")
            continue
        if et == "dev":
            c = cur.get(tk)
            if not c or str(c["essai"]) != str(e.get("essai")) or c["clos"]:
                c = {
                    "ticket": tk,
                    "essai": str(e.get("essai")),
                    "debut": e["t"],
                    "fin": e["t"],
                    "dev_s": 0,
                    "n_dev": 0,
                    "phases": {},
                    "format": None,
                    "lignes_max": None,
                    "resultat": None,
                    "clos": False,
                }
                essais.append(c)
                cur[tk] = c
            s = e.get("s")
            if s is None and prec.get(tk):
                s = (tps(e["t"]) - tps(prec[tk])).total_seconds()  # journal before 11/12: estimate
            c["dev_s"] += int(s or 0)
            c["n_dev"] += 1
            c["fin"] = e["t"]
            c["format"] = e.get("format") or c["format"]
            c["lignes_max"] = e.get("lignes_max") or c["lignes_max"]
            c["modele"] = e.get("modele") or c.get("modele")
        elif et == "duree_phase" and tk in cur and str(cur[tk]["essai"]) == str(e.get("essai")):
            ph = str(e.get("phase"))
            cur[tk]["phases"][ph] = cur[tk]["phases"].get(ph, 0) + int(e.get("s") or 0)
        elif tk in cur and not cur[tk]["clos"]:
            c = cur[tk]
            c["fin"] = e["t"]
            if et in ("controles", "lint", "non_regression", "relecture") and e.get("ok") is False:
                c["resultat"] = et
                c["clos"] = True
            elif "statut" in e and not et:
                c["resultat"] = e["statut"]
                c["clos"] = True
        prec[tk] = e.get("t")
    for c in essais:  # detailed cause: the attempt noted at the same moment
        h = tps(c["fin"])
        s0 = h.hour * 3600 + h.minute * 60 + h.second
        cands = [x for x in T.get(c["ticket"], []) if x[1] == c["essai"] and abs(x[0] - s0) <= 180]
        if cands:
            x = min(cands, key=lambda x: abs(x[0] - s0))
            c["echec"], c["sig"], c["extrait"] = x[2], x[3], x[4]
        c.pop("clos", None)
    return essais


# ---------------------------------------------------------------- 2. FINDINGS
def fichiers_test(t: dict) -> list[str]:
    tests: list[str] = []
    for c in t.get("controles", []):
        cmd = c if isinstance(c, str) else c.get("cmd", "")
        tests += re.findall(r"((?:[\w-]+/)*tests/[\w.-]+\.mjs|projets/[\w/-]+/test_\w+\.py)", cmd)
    return tests


def diagnostic_cible(t: dict, extrait: str) -> list[str]:
    """test aimed at the wrong language or at a file outside the ticket (U202: .mjs test on Python code, 7 attempts lost)"""
    Fs = list(t.get("fichiers", []))
    notes = []
    for tc in fichiers_test(t):
        if tc.endswith(".mjs") and Fs and not any(x.endswith(JS) for x in Fs):
            notes.append(f"le test {tc} est en JavaScript mais les fichiers du ticket sont en Python ({', '.join(Fs)})")
        if tc.endswith(".py") and Fs and not any(x.endswith(PYX) for x in Fs):
            notes.append(f"le test {tc} est en Python mais les fichiers du ticket n'en contiennent aucun ({', '.join(Fs)})")
    for m in re.findall(r"(?:module|from|import)\s+['\"](?:\.\./|\./)*([\w./-]+\.(?:m?js|py|jsx))['\"]", extrait or ""):
        if "/" in m and not any(x.endswith(m) or m.endswith(x) for x in Fs):
            notes.append(f"le test importe {m}, qui n'est pas dans les fichiers du ticket ({', '.join(Fs)})")
    return sorted(set(notes))


def normaliser(p) -> str:
    p = str(p).lower()
    p = re.sub(r"[\w./\\-]+\.(?:mjs|js|jsx|py|json|md|css)\b", "FICHIER", p)
    p = re.sub(r"`[^`]{1,80}`|«[^»]{1,80}»|'[^']{1,80}'|\"[^\"]{1,80}\"", "…", p)
    p = re.sub(r"\b[ue]\d{2,4}\b", "ID", p)
    p = re.sub(r"\d+", "N", p)
    return re.sub(r"\s+", " ", p).strip(" .:-")[:110]


def items_probleme(x) -> list[str]:
    if isinstance(x, list):
        return [str(i) for i in x]
    s = str(x or "")
    if s.startswith("["):
        try:
            return [str(i) for i in json.loads(s.replace("'", '"'))]
        except Exception:
            pass
    return [i for i in re.split(r"\s*;\s*|\s+\|\s+|\n+", s) if i.strip()]


def constater(f: Factory, E, essais24, tickets, conf, heures, jours) -> list[dict]:
    C: list[dict] = []
    d24 = il_y_a(heures)
    d7 = il_y_a(jours * 24)

    def dev_s(c):
        return max(c["dev_s"], c["phases"].get("développeur", 0))

    # C1. very long developer attempts
    longs = [c for c in essais24 if dev_s(c) > SEUIL_LONG_S]
    if len(longs) >= 2 or any(dev_s(c) > 20 * 60 for c in longs):
        wh = [c for c in longs if c.get("format") == "whole" and (c.get("lignes_max") or 0) > 0]
        remede = None
        if wh:
            n = max(100, min(c["lignes_max"] for c in wh) - 1)
            if n < conf.get("whole_max_lignes", 300):
                remede = {"cle": "whole_max_lignes", "valeur": n, "metrique": "duree_dev_moyenne_s", "verif": "banc"}
        C.append(
            {
                "dernier": max(str(c.get("debut") or "") for c in longs),
                "type": "essais_longs",
                "cle": "dev",
                "titre": f"{len(longs)} essai(s) du développeur de plus de {SEUIL_LONG_S // 60} min en {heures} h",
                "fois": len(longs),
                "tickets": sorted({c["ticket"] for c in longs}),
                "remede": remede,
                "preuves": [
                    f"{c['ticket']} essai {c['essai']} : {round(dev_s(c) / 60)} min, format {c.get('format') or '?'}, plus gros fichier {c.get('lignes_max') or '?'} lignes"
                    for c in longs[:5]
                ],
            }
        )
    # C2. same error in a loop on a ticket (+ test aimed at the wrong language or file)
    g: dict[tuple, list] = collections.defaultdict(list)
    for c in essais24:
        if c.get("sig"):
            g[(c["ticket"], c["sig"])].append(c)
    for (tk, sig), L in g.items():
        if len(L) < 3:
            continue
        t = tickets.get(tk, {})
        notes = diagnostic_cible(t, L[-1].get("extrait", ""))
        C.append(
            {
                "dernier": max(str(c.get("debut") or "") for c in L),
                "type": "test_mal_cible" if notes else "meme_erreur",
                "cle": f"{tk}:{sig}",
                "fois": len(L),
                "tickets": [tk],
                "remede": None,
                "titre": (
                    f"{tk} : {len(L)} essais perdus sur un test qui vise le mauvais fichier ou langage"
                    if notes
                    else f"{tk} : la même erreur {len(L)} fois de suite"
                ),
                "preuves": notes + [f"échec « {L[-1].get('echec')} » : {L[-1].get('extrait', '')[-300:].strip()}"],
                "piste": (
                    "règle sans IA à ajouter au rédacteur, au planificateur et au juge du test : le test d'acceptation doit importer "
                    "un fichier de « fichiers », dans le même langage"
                )
                if notes
                else "chercher pourquoi le retour d'erreur n'aide pas le développeur",
            }
        )
    # C3. empty or cut answers of a model (not enough tokens)
    vides = collections.Counter(e.get("modele") for e in E if e.get("etape") == "ia_json_vide" and e.get("t", "") >= d24)
    sortie: dict = collections.defaultdict(int)
    for e in E:
        if e.get("etape") == "ia_json_vide" and e.get("t", "") >= d24:
            sortie[e.get("modele")] = max(sortie[e.get("modele")], int(e.get("sortie") or 0))
    lim = time.time() - heures * 3600
    coupees = collections.Counter(
        a.get("modele")
        for a in lire_jsonl(f.log_calls)
        if ts_ia(a) >= lim and a.get("coupee") and str(a.get("qui", "")).startswith("usine")
    )
    for m in set(vides) | set(coupees):
        n = vides[m] + coupees[m]
        if n < 3:
            continue
        actuel = int((conf.get("jetons_min") or {}).get(m, 0) or 0)
        base = max(sortie[m], actuel, 2000)
        C.append(
            {
                "type": "reponses_vides",
                "cle": m,
                "fois": n,
                "tickets": [],
                "titre": f"{m} : {vides[m]} réponses vides et {coupees[m]} réponses coupées en {heures} h",
                "preuves": [f"réponses vides arrêtées à {sortie[m] or '?'} jetons (fin « length » = plus de jetons)"] if vides[m] else [],
                "remede": {"cle": f"jetons_min.{m}", "valeur": min(16000, base * 2), "metrique": "taux_vides_coupees", "verif": "sonde"},
            }
        )
    # C4. repeated refusals (writer, planner, re-split, reviewers): same problem on 3 different items in 7 days
    ref: dict = collections.defaultdict(lambda: {"qui": set(), "n": 0, "ex": ""})
    for e in E:
        et = e.get("etape")
        if e.get("t", "") < d7 or et not in ("redacteur_refus", "planificateur_refus", "redecoupe_refus", "relecture_plan", "relecture"):
            continue
        if et in ("relecture_plan", "relecture") and e.get("ok") is not False:
            continue
        for p in items_probleme(e.get("problemes")):
            k = (et, normaliser(p))
            if len(k[1]) < 8:
                continue
            r = ref[k]
            r["qui"].add(e.get("item") or e.get("ticket"))
            r["n"] += 1
            r["dernier"] = max(r.get("dernier", ""), str(e.get("t", "")))
            r["ex"] = r["ex"] or str(p)[:300]
    top = sorted(((k, r) for k, r in ref.items() if len(r["qui"]) >= 3), key=lambda x: -x[1]["n"])[:5]
    for (et, norm), r in top:
        C.append(
            {
                "dernier": r.get("dernier", ""),
                "type": "refus_repete",
                "cle": f"{et}:{norm}",
                "fois": r["n"],
                "tickets": sorted(x for x in r["qui"] if x)[:8],
                "remede": None,
                "titre": f"{et} : le même refus {r['n']} fois sur {len(r['qui'])} éléments en {jours} jours",
                "preuves": [r["ex"]],
                "piste": "règle sans IA ou consigne plus claire en amont, pour que ce refus n'ait plus lieu",
            }
        )
    # C5. tickets blocked for the same reason
    bl: dict = collections.defaultdict(set)
    vu: dict = {}
    for e in E:
        if e.get("t", "") >= d7 and e.get("statut") == "bloque" and not e.get("etape"):
            bl[str(e.get("raison") or "?")].add(e.get("ticket"))
            vu[str(e.get("raison") or "?")] = max(vu.get(str(e.get("raison") or "?"), ""), str(e.get("t", "")))
    for raison, tks in sorted(bl.items(), key=lambda x: -len(x[1]))[:3]:
        if len(tks) >= 2:
            C.append(
                {
                    "dernier": vu.get(raison, ""),
                    "type": "blocages",
                    "cle": raison,
                    "fois": len(tks),
                    "tickets": sorted(tks),
                    "remede": None,
                    "titre": f"{len(tks)} tickets bloqués pour « {raison} » en {jours} jours",
                    "preuves": [],
                    "piste": "cause commune à chercher",
                }
            )
    for c in C:
        c["id"] = cid(c["type"], c["cle"])
    return C


# ---------------------------------------------------------------- 3. REMEDIES (settings only)
REGLAGES = {"whole_max_lignes": (50, 1000), "jetons_min": (1000, 16000)}  # closed list: nothing else is ever changed alone


def lire_reglage(conf: dict, cle: str):
    if cle.startswith("jetons_min."):
        return int((conf.get("jetons_min") or {}).get(cle.split(".", 1)[1], 0) or 0)
    return conf.get(cle, {"whole_max_lignes": 300}.get(cle))


def poser_reglage(conf: dict, cle: str, v) -> None:
    if cle.startswith("jetons_min."):
        m = cle.split(".", 1)[1]
        conf.setdefault("jetons_min", {})
        if v:
            conf["jetons_min"][m] = v
        else:
            conf["jetons_min"].pop(m, None)
    elif v is None:
        conf.pop(cle, None)
    else:
        conf[cle] = v


def reglage_permis(cle: str, v) -> bool:
    b = REGLAGES.get(cle.split(".", 1)[0])
    return bool(b) and (v is None or b[0] <= int(v) <= b[1])


def metrique(f: Factory, nom: str, cle: str, E, essais, depuis: str):
    """value (smaller = better) and sample size, since `depuis`"""
    if nom == "duree_dev_moyenne_s":
        L = [max(c["dev_s"], c["phases"].get("développeur", 0)) for c in essais if c["debut"] >= depuis]
        return (round(statistics.mean(L)) if L else None), len(L)
    if nom == "taux_vides_coupees":
        m = cle.split(".", 1)[1]
        lim = tps(depuis).timestamp()
        A = [
            a
            for a in lire_jsonl(f.log_calls)
            if a.get("modele") == m and ts_ia(a) >= lim and str(a.get("qui", "")).startswith("usine") and a.get("etape") is None
        ]
        v = sum(1 for e in E if e.get("etape") == "ia_json_vide" and e.get("modele") == m and e.get("t", "") >= depuis) + sum(
            1 for a in A if a.get("coupee")
        )
        return (round(v / len(A), 3) if A else None), len(A)
    return None, 0


def sonde(f: Factory, modele: str, jetons: int) -> tuple[bool, str]:
    """does the model return a non-empty JSON with this token floor? (same mode as the factory: JSON, high thinking for gpt-oss)"""
    p = (
        "Tu es le planificateur d'une usine de développement. Découpe cette demande en 3 incréments courts : « ajouter un bouton "
        'Exporter en CSV à la page Bibliothèque ». Réponds en JSON {"increments": [{"titre": "...", "fichiers": ["..."], "test": "..."}]}.'
    )
    if PM.global_for(f.home):  # 19/12: global pause: no probe loads a model
        return False, f"sonde {modele} : pause globale, sonde remise à plus tard"
    if getattr(f, "studio_occupe", None) and f.studio_occupe():  # 15/12: this probe calls Ollama directly, never next to ComfyUI
        return False, f"sonde {modele} : carte graphique occupée par ComfyUI, sonde remise à plus tard"
    ok = 0
    for _ in range(2):
        body: dict = {
            "model": modele,
            "prompt": p,
            "stream": False,
            "format": "json",
            "keep_alive": "5m",
            "options": {"num_ctx": 16384, "temperature": 0.2, "num_predict": jetons},
        }
        if str(modele).startswith("gpt-oss"):
            body["think"] = "high"
        try:
            r = json.loads(
                urllib.request.urlopen(
                    urllib.request.Request(f.ollama_url + "/api/generate", data=json.dumps(body).encode()), timeout=900
                ).read()
            )
            if (json.loads(r.get("response") or "{}") or {}).get("increments"):
                ok += 1
        except Exception as e:
            print("sonde :", e)
    return ok == 2, f"sonde {modele} à {jetons} jetons : {ok}/2 réponses JSON complètes"


def _banc(f: Factory, conf: dict) -> tuple[bool, str]:
    from .bench import banc_diff

    return banc_diff(f, conf)


BANC: Callable[[Factory, dict], tuple[bool, str]] = _banc  # bench check of a whole_max_lignes change
SONDE: Callable[[Factory, str, int], tuple[bool, str]] = sonde


def _empreinte(p: str) -> str:
    return hashlib.sha256(open(p, "rb").read()).hexdigest() if os.path.exists(p) else ""


def commiter_conf(f: Factory, message: str) -> tuple[bool, str]:
    """the old git commit of conf.json: a line in memoire/retro/historique.jsonl and the fingerprint of the file we wrote"""
    with open(F(f, "historique.jsonl"), "a", encoding="utf-8") as h:
        h.write(json.dumps({"t": maintenant(), "message": message, "reglages": lire_json(f_conf(f), {})}, ensure_ascii=False) + "\n")
    open(F(f, "reglages.sha256"), "w").write(_empreinte(f_conf(f)))
    return True, ""


def appliquer(f: Factory, cle: str, valeur, message: str, sec: bool) -> tuple[bool, str]:
    fc = f_conf(f)
    conf = lire_json(fc, {}) if os.path.exists(fc) else {}
    if conf is None or not isinstance(conf, dict):
        return False, "reglages.json illisible"
    attendu = open(F(f, "reglages.sha256")).read().strip() if os.path.exists(F(f, "reglages.sha256")) else ""
    if os.path.exists(fc) and _empreinte(fc) != attendu:
        return False, "reglages.json a des modifications non commitées (pas les miennes) : je n'y touche pas"
    avant = lire_reglage({**f.conf, **conf}, cle)
    if sec:
        return True, f"(à sec) {cle} : {avant} -> {valeur}"
    if cle.startswith("jetons_min.") and "jetons_min" not in conf:
        conf["jetons_min"] = dict(f.conf.get("jetons_min") or {})
    poser_reglage(conf, cle, valeur)
    ecrire_json(fc, conf)
    ok, o = commiter_conf(f, message)
    if not ok:
        return False, "commit impossible : " + o
    poser_reglage(f.conf, cle, valeur)
    return True, f"{cle} : {avant} -> {valeur}"


def remedier(f: Factory, C, E, essais7, ES, sec, sans_banc) -> list[dict]:
    """tries the remedy of a finding (one trial per setting at a time); returns the findings to report"""
    a_remonter = []
    conf = {**f.conf, **lire_json(f_conf(f), {})}
    for c in C:
        r = c.get("remede")
        if not r:
            a_remonter.append(c)
            continue
        cle = r["cle"]
        if any(x["cle"] == cle and x["statut"] == "en_essai" for x in ES):
            c["note"] = "un essai de ce réglage est déjà en cours"
            continue
        if any(x["cle"] == cle and x["statut"] == "annule" and x.get("fin", "") >= il_y_a(24 * 7) for x in ES):
            c["note"] = "ce réglage a déjà été essayé et annulé cette semaine"
            a_remonter.append(c)
            continue
        if not reglage_permis(cle, r["valeur"]):
            c["note"] = f"{cle} = {r['valeur']} : hors de la liste fermée des réglages permis ou de leurs bornes"
            a_remonter.append(c)
            continue
        if sec:
            c["note"] = f"(à sec) remède proposé : {cle} = {r['valeur']}, vérification par {r['verif']} non lancée"
            continue
        if r["verif"] == "banc":
            if sans_banc:
                c["note"] = "banc non lancé (--sans-banc)"
                a_remonter.append(c)
                continue
            ok, txt = BANC(f, conf)
        else:
            ok, txt = SONDE(f, cle.split(".", 1)[1], r["valeur"])
        c["verification"] = txt
        if not ok:
            c["note"] = "remède refusé par la vérification : " + txt
            a_remonter.append(c)
            continue
        avant = lire_reglage(conf, cle)
        ref, n = metrique(f, r["metrique"], cle, E, essais7, il_y_a(72))
        ok, txt2 = appliquer(
            f,
            cle,
            r["valeur"],
            f"usine (rétrospective) : essai du réglage {cle} = {r['valeur']}\n\nConstat : {c['titre']}\nVérifié avant : {txt}\nMesure de référence ({r['metrique']}, 72 h) : {ref} sur {n}",
            sec,
        )
        c["note"] = txt2
        if not ok:
            a_remonter.append(c)
            continue
        ES.append(
            {
                "id": cid(cle, maintenant()),
                "constat": c["id"],
                "cle": cle,
                "avant": avant,
                "apres": r["valeur"],
                "metrique": r["metrique"],
                "ref": ref,
                "ref_n": n,
                "debut": maintenant(),
                "statut": "en_essai",
                "verification": txt,
            }
        )
    return a_remonter


def juger_essais(f: Factory, E, essais_tous, ES, sec) -> list[str]:
    """the following night: a setting that does not improve its measure is undone; otherwise kept"""
    notes = []
    for x in ES:
        if x["statut"] != "en_essai" or x["debut"] > il_y_a(20):
            continue
        v, n = metrique(f, x["metrique"], x["cle"], E, essais_tous, x["debut"])
        mini = 10 if x["metrique"] == "taux_vides_coupees" else 4
        if n < mini and x["debut"] > il_y_a(72):
            notes.append(f"{x['cle']} : pas encore assez de données ({n})")
            continue
        livres_apres = sum(1 for e in E if e.get("t", "") >= x["debut"] and e.get("statut") in ("a_valider", "fait") and not e.get("etape"))
        h_apres = max(1, (D.datetime.now() - tps(x["debut"])).total_seconds() / 3600)
        livres_avant = sum(
            1
            for e in E
            if il_y_a(h_apres + 72) <= e.get("t", "") < x["debut"] and e.get("statut") in ("a_valider", "fait") and not e.get("etape")
        )
        moins_livre = livres_avant >= 4 and livres_apres / h_apres < 0.5 * livres_avant / 72
        mieux = v is not None and x.get("ref") is not None and v < x["ref"]
        if n >= mini and (moins_livre or not mieux):
            raison = "les livraisons ont chuté de moitié" if moins_livre else f"{x['metrique']} : {v} au lieu de {x['ref']} (pas mieux)"
            if not sec:
                av = x.get("avant")
                fc = f_conf(f)
                conf = lire_json(fc, {})
                poser_reglage(conf, x["cle"], av)
                ecrire_json(fc, conf)
                commiter_conf(f, f"usine (rétrospective) : retour arrière du réglage {x['cle']} ({x['apres']} -> {av})\n\n{raison}")
                poser_reglage(f.conf, x["cle"], av)
                x.update(statut="annule", fin=maintenant(), resultat=raison)
            notes.append(f"↩️ {x['cle']} annulé : {raison}")
        else:
            if not sec:
                x.update(
                    statut="adopte",
                    fin=maintenant(),
                    resultat=f"{x['metrique']} : {v} au lieu de {x['ref']} sur {n}" + (" (peu de données)" if n < mini else ""),
                )
            notes.append(f"✅ {x['cle']} = {x['apres']} gardé : {x['metrique']} {v} au lieu de {x['ref']}")
    return notes


# ---------------------------------------------------------------- 4. REPORT TO THE CLAUDE SUPERVISION
def hypothese_locale(f: Factory, c: dict) -> str:
    """2-3 sentences of a local model: useful for simple cases, often wrong on root causes (said as such)"""
    p = (
        "Tu analyses les échecs d'une usine de développement automatique (agents locaux qui écrivent du code et des tests). "
        f"Problème qui se répète : {c['titre']}.\nPreuves :\n"
        + "\n".join(f"- {x}" for x in c.get("preuves", [])[:4])
        + '\nEn 3 phrases au plus, en français : la cause la plus probable, et la règle automatique (sans IA) qui l\'empêcherait. JSON {"cause": "...", "regle": "..."}.'
    )
    try:
        r = json.loads(f.ollama("qwen3-coder:30b", p, ctx=8192, json_mode=True, max_tokens=600))
        return f"cause : {r.get('cause', '?')} — règle : {r.get('regle', '?')}"
    except Exception as e:
        return f"(modèle local indisponible : {str(e)[:80]})"


def traites(f: Factory) -> dict[str, tuple[str, str]]:
    R = {}
    p = F(f, "traites.txt")
    if os.path.exists(p):
        brut = open(p, "rb").read()
        try:
            texte = brut.decode("utf-8")
        except UnicodeDecodeError:
            texte = brut.decode("cp1252", errors="replace")
        for ln in texte.splitlines():
            q = [x.strip() for x in ln.split("|")]
            if len(q) >= 2 and re.match(r"^[0-9a-f]{8}$", q[0]):
                R[q[0]] = (q[1], q[2] if len(q) > 2 else "")
    return R


def ecrire_remontee(f: Factory, liste, S, sans_ia) -> list[dict]:
    TR = traites(f)
    garder = []
    for c in liste:
        s = S.get(c["id"], {})
        if c["id"] in TR:
            quand = TR[c["id"]][0]
            if s.get("dernier", "") <= quand.replace("T", " ") + ":59":
                continue  # handled, and not back since
            c["revient"] = f"REVIENT malgré la correction du {quand} ({TR[c['id']][1][:120]}) : la règle ajoutée ne suffit pas"
        garder.append(c)
    n_ia = 0
    for c in garder:
        s = S.setdefault(c["id"], {})
        if not sans_ia and n_ia < 4 and (not s.get("hypothese") or s.get("hypothese_fois") != c["fois"]):
            s["hypothese"] = hypothese_locale(f, c)
            s["hypothese_fois"] = c["fois"]
            n_ia += 1
        c["hypothese"] = s.get("hypothese", "")
    garder.sort(key=lambda c: (not c.get("revient"), -c["fois"]))
    L = [
        "# À remonter à la supervision Claude (écrit par la rétrospective de l'usine)",
        "",
        f"Mis à jour le {maintenant()}. Les modèles locaux n'ont pas de remède sûr pour ces points (règle de code, consigne, cause profonde).",
        "Supervision : traite d'abord ceux qui REVIENNENT, puis les plus fréquents ; corrige l'usine à la source (règle sans IA + test,",
        "sinon consigne), vérifie sur le cas réel, commite, puis ajoute une ligne `id | AAAA-MM-JJ HH:MM | ce qui a été fait` dans memoire/retro/traites.txt.",
        "",
    ]
    if not garder:
        L.append("Rien à remonter.")
    for c in garder:
        L += (
            [f"## [{c['id']}] {c['titre']}", ""]
            + ([f"**{c['revient']}**", ""] if c.get("revient") else [])
            + [
                f"- Type : {c['type']} · fois : {c['fois']} · tickets : {', '.join(c.get('tickets', [])) or '-'} · vu de {S.get(c['id'], {}).get('premier', '?')} à {S.get(c['id'], {}).get('dernier', '?')}"
            ]
            + [f"- Preuve : {p}" for p in c.get("preuves", [])[:4]]
            + ([f"- Piste : {c['piste']}"] if c.get("piste") else [])
            + ([f"- Remède automatique : {c['note']}"] if c.get("note") else [])
            + (
                [f"- Hypothèse du modèle local (à vérifier, souvent fausse sur les causes profondes) : {c['hypothese']}"]
                if c.get("hypothese")
                else []
            )
            + [""]
        )
    open(F(f, "a_remonter.md"), "w", encoding="utf-8").write("\n".join(L))
    return garder


# ---------------------------------------------------------------- REPORT
def rapport(f: Factory, essais24, C, notes_essais, remontes, heures, perf=()) -> tuple[str, list[str]]:
    causes = collections.Counter(c.get("resultat") or "en cours" for c in essais24)
    durees = [max(c["dev_s"], c["phases"].get("développeur", 0)) for c in essais24]
    L = [
        f"# Rétrospective de l'usine du {time.strftime('%d/%m/%Y %H:%M')} ({heures} dernières heures)",
        "",
        f"- Essais du développeur : {len(essais24)} sur {len({c['ticket'] for c in essais24})} tickets ; durée médiane {round(statistics.median(durees) / 60, 1) if durees else '-'} min, "
        f"la plus longue {round(max(durees) / 60) if durees else '-'} min",
        "- Issue des essais : " + ", ".join(f"{k} {v}" for k, v in causes.most_common()),
        "",
        "## Ce qui se répète",
        "",
    ]
    L += [f"- [{c['id']}] {c['titre']}" + (f" → {c['note']}" if c.get("note") else "") for c in C] or ["- rien"]
    L += ["", "## Réglages en essai", ""] + ([f"- {n}" for n in notes_essais] or ["- aucun jugement cette nuit"])
    L += ["", "## Réussite des modèles par catégorie (14 jours, sert au routage)", ""] + (list(perf) or ["- pas de mesure"])
    L += ["", f"## Remonté à la supervision Claude : {len(remontes)} point(s), voir a_remonter.md"]
    p = F(f, time.strftime("%Y-%m-%d") + ".md")
    open(p, "w", encoding="utf-8").write("\n".join(L) + "\n")
    return p, L


def performances(f: Factory, essais, tickets, sec) -> list[str]:
    """P2 (11/12): success of each developer model per task category -> table model_performance, read by the routing.
    The model of an attempt comes from the journal or, before, from the Aider call ended at most 15 s before the attempt."""
    ti = sorted((ts_ia(a), str(a.get("modele") or "")) for a in lire_jsonl(f.log_calls) if a.get("profil") == "aider" and ts_ia(a))
    for e in essais:
        if e.get("modele"):
            continue
        x = tps(e["debut"]).timestamp()
        i = bisect.bisect_left(ti, (x - 15, ""))
        m = [mo for (u, mo) in ti[i : i + 6] if abs(u - x) <= 15]
        if m:
            e["modele"] = m[-1].replace("ollama_chat/", "").replace("ollama/", "")
    att = [
        {
            "ticket": e["ticket"],
            "model": e.get("modele"),
            "outcome": e.get("resultat"),
            "seconds": max(e["dev_s"], e["phases"].get("développeur", 0)),
        }
        for e in essais
    ]
    A = ROUT.compute(att, lambda tk: ROUT.category((tickets.get(tk) or {}).get("fichiers")))
    if not sec and A:
        ROUT.record(A, essais[0]["debut"] if essais else "", f.db)
    return [
        f"- {c} · {m} : {ok}/{n} essais réussis ({round(100 * ok / n)} %), {round(s / n / 60, 1)} min en moyenne"
        for (c, m), (n, ok, s) in sorted(A.items())
    ]


def rattraper(f: Factory, age_max_h: float = 20) -> bool:
    """14/12: the nightly Windows task (01:30) never runs when the PC is off at night, and nothing said so. The factory itself
    runs the missed retrospective in the day. Only for a project that already has one; no AI and no bench: a ticket is using the GPU.
    True when it was due (even if it failed: the error goes to the journal and the caller waits before trying again)."""
    p = F(f, "constats.json")
    if not os.path.exists(p) or time.time() - os.path.getmtime(p) < age_max_h * 3600:
        return False
    try:
        run(f, sans_ia=True, sans_banc=True)
    except Exception as e:
        f.j(etape="retrospective_erreur", erreur=str(e)[:300])
    return True


def run(f: Factory, heures: int = 24, jours: int = 7, sans_ia: bool = False, sans_banc: bool = False, sec: bool = False) -> list[str]:
    E = journal_complet(f)
    tickets = {t.get("id"): t for t in f.tickets() if t.get("id")}
    essais7 = mesurer(f, E, il_y_a(jours * 24))
    essais24 = [c for c in essais7 if c["debut"] >= il_y_a(heures)]
    with open(F(f, "mesures.jsonl"), "w", encoding="utf-8") as fh:
        for c in essais7:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    conf = {**f.conf, **lire_json(f_conf(f), {})}
    C = constater(f, E, essais24, tickets, conf, heures, jours)
    S = lire_json(F(f, "constats.json"), {})
    ES = lire_json(F(f, "essais.json"), [])
    for c in C:
        s = S.setdefault(c["id"], {"premier": maintenant(), "type": c["type"], "titre": c["titre"]})
        # 17/12: the date of the run made every handled finding "come back" while its old lines stayed in the 7-day window
        s.update(dernier=c.get("dernier") or maintenant(), fois=c["fois"], titre=c["titre"])
    notes_essais = juger_essais(f, E, essais7, ES, sec)
    a_rem = remedier(f, C, E, essais7, ES, sec, sans_banc)
    remontes = ecrire_remontee(f, a_rem, S, sans_ia)
    if not sec:
        ecrire_json(F(f, "constats.json"), S)
        ecrire_json(F(f, "essais.json"), ES)
    try:
        perf = performances(f, mesurer(f, E, il_y_a(14 * 24)), tickets, sec)
    except Exception as e:
        perf = [f"- (mesure impossible : {e})"]
    _, L = rapport(f, essais24, C, notes_essais, remontes, heures, perf)
    if not sec:
        f.j(etape="retrospective", essais=len(essais24), constats=len(C), remontes=len(remontes), reglages=[n[:80] for n in notes_essais])
        f.discord(
            f"🔎 Rétrospective de nuit : {len(essais24)} essais, {len(C)} problème(s) qui se répète(nt), {len(remontes)} remonté(s) à Claude"
            + "".join(f"\n- {c['titre']}" + (f" → {c['note']}" if c.get("note") else "") for c in C[:6])
            + "".join(f"\n{n}" for n in notes_essais)
        )
    return L
