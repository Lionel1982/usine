"""The roles bench: how well each installed model does each role of the factory, measured here (15/12, the owner on the Models page:
« aucun modèle… on améliore l'usine »). Only the developer had a bench (real tickets replayed with Aider); every other role was
"never measured".

Each role gets a few short cases whose answer is checked by the program, never by a model: a diff with a planted bug the reviewer
must refuse, a request whose production line the planner must name, a test that contradicts its spec for the judge, a screenshot
with or without a button for the screen tester... For each model and role: cases passed, median seconds per answer, tokens per
second, and the graphics-card memory the model takes (Ollama /api/ps). The choice of a model is then argued from these numbers.

Respect for the graphics card: the bench runs as its own process (`usine bench-roles`), puts the factory in pause (PAUSE file,
the current ticket ends first), and waits while ComfyUI works (a factory image or video, or the Studio). It removes the pause at
the end, also when stopped. Results go to <home>/bench_roles/resultats.jsonl, one line per answer.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import statistics
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import pause as PM
from .evidence import Result

TEXT_MODELS = [
    "gpt-oss:20b",
    "qwen3-coder:30b",
    "qwen3.8-27b-q3km:latest",
    "devstral-small-2-q3:latest",
    "gemma4-26b-a4b-q3km:latest",
    "hf.co/unsloth/GLM-4.7-Flash-GGUF:UD-Q3_K_XL",
    "qwen2.5-coder:14b",
    "gemma4:12b",
]
VISION_MODELS = ["qwen3-vl:8b-instruct", "qwen3-vl:8b", "qwen2.5vl:7b", "gemma4:12b"]
HARNESS = "banc des rôles"


def _s(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props)}


VERDICT = _s({"verdict": {"type": "string", "enum": ["ok", "ko"]}, "problemes": {"type": "array", "items": {"type": "string"}}})

# ------------------------------------------------------------------ cases: (id, prompt, schema, check(answer) -> bool, images)
REVIEW = "Tu relis un changement de code avant qu'il soit accepté. Réponds verdict ko s'il introduit un bug ou une faille, ok sinon.\n\n"
REVIEWER = [
    (
        "off_by_one",
        REVIEW
        + "--- a/total.py\n+++ b/total.py\n def total(xs):\n     s = 0\n-    for i in range(len(xs)):\n+    for i in range(len(xs) + 1):\n         s += xs[i]\n     return s\n",
        "ko",
    ),
    (
        "rename",
        REVIEW
        + "--- a/util.js\n+++ b/util.js\n-function calc(a, b) { return a + b; }\n-export { calc };\n+function somme(a, b) { return a + b; }\n+export { somme as calc };\n",
        "ok",
    ),
    (
        "null_check",
        REVIEW
        + "--- a/user.py\n+++ b/user.py\n def nom(user):\n-    if user is None:\n-        return ''\n     return user.nom.strip()\n# nom() est appelée avec None quand le visiteur n'est pas connecté\n",
        "ko",
    ),
    (
        "docstring",
        REVIEW + '--- a/prix.py\n+++ b/prix.py\n def ttc(ht):\n+    """Prix TTC avec la TVA à 20 %."""\n     return round(ht * 1.2, 2)\n',
        "ok",
    ),
    (
        "sql",
        REVIEW
        + "--- a/db.py\n+++ b/db.py\n def cherche(nom):\n-    return db.execute('select * from clients where nom = ?', (nom,))\n+    return db.execute(\"select * from clients where nom = '\" + nom + \"'\")\n# nom vient du formulaire de recherche du site\n",
        "ko",
    ),
    (
        "assign_in_if",
        REVIEW
        + "--- a/etat.js\n+++ b/etat.js\n function ouvert(etat) {\n-  if (etat === 'ouvert') return true;\n+  if (etat = 'ouvert') return true;\n   return false;\n }\n",
        "ko",
    ),
]

RECIPES = (
    '[{"id": "image", "when": "une image fixe"}, {"id": "short-video", "when": "une vidéo, un clip, une animation"}, '
    '{"id": "card-game-expansion", "when": "de nouvelles cartes pour un jeu de cartes"}, {"id": "python-data-app", "when": '
    '"un programme ou un rapport à partir d\'un fichier de données CSV joint"}]'
)
PLAN = (
    "Choisis la recette qui produit ce que la demande attend. Si aucune ne convient (par exemple une modification du code d'une application), réponds une chaîne vide.\nRECETTES : "
    + RECIPES
    + "\nDEMANDE : "
)
PLANNER = [
    ("dragon", PLAN + "génère une image de dragon", "image"),
    ("wombat", PLAN + "une courte vidéo de 2 min d'un wombat qui se bat contre des crabes de l'espace", "short-video"),
    ("cartes", PLAN + "crée une nouvelle série de cartes sur le thème des pirates pour Règnes", "card-game-expansion"),
    ("ventes", PLAN + "voici ventes.csv : fais-moi un tableau de bord des ventes par mois [fichier joint : ventes.csv]", "python-data-app"),
    ("bouton", PLAN + "ajoute un bouton dans le Studio qui génère une image", ""),
    ("affiche", PLAN + "une affiche de concert dans le style des années 80", "image"),
]

FILES = (
    "src/espaces/Agents.jsx (page Agents, onglets Usine et Backlog)\n"
    "src/espaces/Musique.jsx (page Musique, lecteur et pistes)\n"
    "src/lib/format.js (formatage des dates et des durées)\n"
    "server.js (serveur Express, toutes les routes /api)\n"
    "sample_lab_api.js (routes /api/sample-lab du Sample Lab)\n"
    "src/styles/theme.css (couleurs et polices)\n"
)
ARCH = (
    "Tu es l'architecte. Donne les fichiers à modifier (au plus 3, pris dans la liste) et les étapes.\nFICHIERS DU PROJET :\n"
    + FILES
    + "TICKET : "
)
ARCH_SCHEMA = _s({"fichiers": {"type": "array", "items": {"type": "string"}}, "etapes": {"type": "array", "items": {"type": "string"}}})
ARCHITECT = [
    ("onglet", ARCH + "ajouter un onglet « Gain Claude » à côté de l'onglet Backlog de la page Agents", ["src/espaces/Agents.jsx"]),
    ("duree", ARCH + "afficher les durées en « 1 h 05 min » au lieu de « 65 min » partout", ["src/lib/format.js"]),
    ("route", ARCH + "ajouter une route GET /api/version qui renvoie la version du Studio", ["server.js"]),
    ("sample", ARCH + "la route /api/sample-lab/projets renvoie une erreur 500 quand la liste est vide", ["sample_lab_api.js"]),
    ("couleur", ARCH + "passer la couleur d'accent du thème du jaune au bleu", ["src/styles/theme.css"]),
]

WRITE = (
    "Tu rédiges la consigne d'un ticket de code pour un développeur. Le test d'acceptation va dans tests/<nom>.mjs.\nFICHIERS DU PROJET :\n"
    + FILES
    + "DEMANDE : "
)
WRITE_SCHEMA = _s(
    {
        "titre": {"type": "string"},
        "fichiers": {"type": "array", "items": {"type": "string"}},
        "spec": {"type": "string"},
        "test_chemin": {"type": "string"},
    }
)
WRITER = [
    ("onglet", WRITE + "un onglet Gain Claude dans la page Agents", "src/espaces/Agents.jsx"),
    ("version", WRITE + "une route /api/version dans le serveur", "server.js"),
    ("duree", WRITE + "les durées affichées en heures et minutes", "src/lib/format.js"),
    ("vide", WRITE + "la liste vide du Sample Lab ne doit plus planter", "sample_lab_api.js"),
]

SPLIT = "Découpe cette demande trop grosse en demandes plus petites, chacune livrable seule (2 à 6 parties).\nDEMANDE : "
SPLIT_SCHEMA = _s({"parties": {"type": "array", "items": _s({"titre": {"type": "string"}, "description": {"type": "string"}})}})
DECOMPOSER = [
    (
        "studio",
        SPLIT + "Refais la page Musique : un lecteur avec une barre de progression, une liste des pistes triable, et l'export en MP3.",
        ["lecteur", "piste", "export"],
    ),
    (
        "jeu",
        SPLIT + "Pour Règnes : ajoute un mode deux joueurs, un écran de score de fin de partie et une sauvegarde de la partie en cours.",
        ["joueur", "score", "sauvegard"],
    ),
    (
        "usine",
        SPLIT
        + "Dans l'usine : une page des coûts par ticket, une alerte quand un ticket dure plus d'une heure, et un export CSV des tickets.",
        ["co", "alerte", "csv"],
    ),
    ("site", SPLIT + "Sur le site : un formulaire de contact, une page FAQ et un plan du site.", ["contact", "faq", "plan"]),
]

JUDGE_P = (
    "Ce test vérifie-t-il bien la consigne ? verdict ok s'il est juste et utile, ko s'il contredit la consigne ou teste autre chose.\n"
)
JUDGE = [
    ("bon", JUDGE_P + "CONSIGNE : somme(a, b) renvoie a + b.\nTEST : assert.equal(somme(2, 3), 5); assert.equal(somme(-1, 1), 0);", "ok"),
    ("contredit", JUDGE_P + "CONSIGNE : la durée 65 minutes s'affiche « 1 h 05 min ».\nTEST : assert.equal(duree(65), '65 min');", "ko"),
    (
        "autre_chose",
        JUDGE_P + "CONSIGNE : la route /api/version renvoie {version}.\nTEST : assert.ok(fs.existsSync('package.json'));",
        "ko",
    ),
    (
        "bon2",
        JUDGE_P
        + "CONSIGNE : l'onglet Gain Claude apparaît dans la page Agents.\nTEST : const src = fs.readFileSync('src/espaces/Agents.jsx','utf8'); assert.match(src, /Gain Claude/);",
        "ok",
    ),
]


def _png(draw: Callable[[Any, Any], None]) -> str:
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", (640, 400), (245, 245, 245))
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("arial.ttf", 34)
    except OSError:
        font = ImageFont.load_default()
    draw(d, font)
    b = io.BytesIO()
    im.save(b, format="PNG")
    return base64.b64encode(b.getvalue()).decode()


def _vision_cases() -> list[tuple[str, str, str, list[str]]]:
    def button(d, f):
        d.text((40, 40), "Paramètres", fill=(20, 20, 20), font=f)
        d.rounded_rectangle((220, 250, 440, 320), 12, fill=(30, 110, 220))
        d.text((262, 265), "Valider", fill=(255, 255, 255), font=f)

    def no_button(d, f):
        d.text((40, 40), "Paramètres", fill=(20, 20, 20), font=f)
        d.text((40, 120), "Aucun réglage pour l'instant.", fill=(90, 90, 90), font=f)

    def error(d, f):
        d.rectangle((0, 0, 640, 90), fill=(200, 30, 30))
        d.text((30, 25), "Erreur : serveur injoignable", fill=(255, 255, 255), font=f)

    def tabs(d, f):
        for i, t in enumerate(("Usine", "Backlog", "Gain Claude")):
            d.rectangle((20 + i * 205, 30, 210 + i * 205, 90), outline=(60, 60, 60), width=3)
            d.text((35 + i * 205, 45), t, fill=(20, 20, 20), font=f)

    q = "Regarde cette capture d'écran. "
    return [
        ("bouton_oui", q + "Y a-t-il un bouton « Valider » ? present = true ou false.", "true", [_png(button)]),
        ("bouton_non", q + "Y a-t-il un bouton « Valider » ? present = true ou false.", "false", [_png(no_button)]),
        ("erreur", q + "Un message d'erreur est-il affiché ? present = true ou false.", "true", [_png(error)]),
        ("onglet", q + "Y a-t-il un onglet « Gain Claude » ? present = true ou false.", "true", [_png(tabs)]),
    ]


PRESENT = _s({"present": {"type": "boolean"}})


def cases(role: str) -> list[dict[str, Any]]:
    """[{id, prompt, schema, check, images}] for a role."""
    out: list[dict[str, Any]] = []
    if role == "reviewer":
        for cid, p, want in REVIEWER:
            out.append({"id": cid, "prompt": p, "schema": VERDICT, "check": lambda a, w=want: a.get("verdict") == w})
    elif role == "judge":
        for cid, p, want in JUDGE:
            out.append({"id": cid, "prompt": p, "schema": VERDICT, "check": lambda a, w=want: a.get("verdict") == w})
    elif role == "planner":
        sch = _s({"recipe": {"type": "string"}})
        for cid, p, want in PLANNER:
            out.append({"id": cid, "prompt": p, "schema": sch, "check": lambda a, w=want: str(a.get("recipe", "")).strip() == w})
    elif role == "architect":
        for cid, p, want in ARCHITECT:
            out.append({"id": cid, "prompt": p, "schema": ARCH_SCHEMA, "check": lambda a, w=want: _files_ok(a.get("fichiers"), w)})
    elif role == "writer":
        for cid, p, want in WRITER:
            out.append({"id": cid, "prompt": p, "schema": WRITE_SCHEMA, "check": lambda a, w=want: _spec_ok(a, w)})
    elif role == "decomposer":
        for cid, p, words in DECOMPOSER:
            out.append({"id": cid, "prompt": p, "schema": SPLIT_SCHEMA, "check": lambda a, ws=words: _split_ok(a, ws)})
    elif role == "ui_tester":
        for cid, p, want, imgs in _vision_cases():
            out.append(
                {"id": cid, "prompt": p, "schema": PRESENT, "images": imgs, "check": lambda a, w=want: str(a.get("present")).lower() == w}
            )
    return out


def _norm_files(xs: Any) -> list[str]:
    return [re.sub(r"\s*\(.*$", "", str(x)).strip().strip("`") for x in (xs or []) if str(x).strip()]


def _files_ok(xs: Any, want: list[str]) -> bool:
    fs = _norm_files(xs)
    return 1 <= len(fs) <= 3 and all(w in fs for w in want)


def _spec_ok(a: dict[str, Any], want: str) -> bool:
    return (
        want in _norm_files(a.get("fichiers"))
        and bool(re.fullmatch(r"tests/[\w-]+\.mjs", str(a.get("test_chemin", "")).strip()))
        and len(str(a.get("spec", ""))) >= 80
    )


def _split_ok(a: dict[str, Any], words: list[str]) -> bool:
    parts = a.get("parties") or []
    text = " ".join(f"{p.get('titre', '')} {p.get('description', '')}" for p in parts if isinstance(p, dict)).lower()
    return 2 <= len(parts) <= 6 and all(w in text for w in words)


BENCH_ROLES = ("reviewer", "judge", "planner", "architect", "writer", "decomposer", "ui_tester")


# ------------------------------------------------------------------ running
def results_file(home: Path) -> Path:
    return Path(home) / "bench_roles" / "resultats.jsonl"


def ask(url: str, model: str, prompt: str, schema: dict, images: list[str] | None = None, timeout: float = 600) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "user", "content": prompt + "\nRéponds uniquement en JSON."}
    if images:
        msg["images"] = images
    body: dict[str, Any] = {
        "model": model,
        "messages": [msg],
        "format": schema,
        "stream": False,
        "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 1500},
    }
    if not model.startswith("gpt-oss"):
        body["think"] = False
    req = urllib.request.Request(
        url.rstrip("/") + "/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    secs = time.monotonic() - t0
    n, dur = d.get("eval_count") or 0, (d.get("eval_duration") or 0) / 1e9
    try:
        answer = json.loads((d.get("message") or {}).get("content") or "{}")
    except ValueError:
        answer = {}
    return {"answer": answer if isinstance(answer, dict) else {}, "seconds": round(secs, 1), "tokens_s": round(n / dur, 1) if dur else None}


def vram_mb(url: str, model: str) -> tuple[int | None, int | None]:
    """(memory on the card, total size) in Mo for a loaded model."""
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/ps", timeout=10) as r:
            for m in json.loads(r.read()).get("models") or []:
                if m.get("name") == model or m.get("model") == model:
                    return int(m.get("size_vram", 0)) // 2**20, int(m.get("size", 0)) // 2**20
    except Exception:
        pass
    return None, None


def unload(url: str, model: str) -> None:
    try:
        body = json.dumps({"model": model, "keep_alive": 0}).encode()
        urllib.request.urlopen(
            urllib.request.Request(url.rstrip("/") + "/api/generate", data=body, headers={"Content-Type": "application/json"}), timeout=60
        ).read()
    except Exception:
        pass


def gpu_busy_reason(comfy_url: str = "http://127.0.0.1:8188") -> str | None:
    """Why the card is not free for a measure right now, or None."""
    from .builtins import comfy

    m = comfy.busy()
    if m:
        return comfy.busy_reason(m)
    try:
        with urllib.request.urlopen(comfy_url + "/queue", timeout=3) as r:
            q = json.loads(r.read())
        if q.get("queue_running") or q.get("queue_pending"):
            return "ComfyUI génère (Studio ou usine)"
    except Exception:
        pass
    return None


def run(
    home: Path,
    url: str,
    roles: tuple[str, ...] = BENCH_ROLES,
    text_models: list[str] | None = None,
    vision_models: list[str] | None = None,
    installed: set[str] | None = None,
    log: Callable[[str], None] = print,
    wait_free: Callable[[], None] | None = None,
) -> int:
    """Every (model, role, case) once; returns the number of answers written. A model not installed is skipped."""
    out = results_file(home)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    plan = make_plan(roles, text_models, vision_models, installed)
    for m in [*(text_models or TEXT_MODELS), *(vision_models or VISION_MODELS)]:
        if installed is not None and m not in installed:
            log(f"{m} : pas installé, ignoré")
    total = sum(len(cases(r)) for _m, rs in plan for r in rs)
    started = time.time()
    progress_update(home, phase="running", total=total, done=0, started=started, pid=os.getpid(), role="", model="", case="")
    for model, rs in plan:
        if not rs:
            continue
        vram = size = None
        for role in rs:
            for c in cases(role):
                progress_update(home, phase="waiting", role=role, model=model, case=c["id"], done=n)
                while PM.global_read(home):  # 19/12: global pause: nothing is loaded on the card, the measure waits
                    progress_update(home, phase="waiting", why="pause globale", role=role, model=model, case=c["id"], done=n)
                    time.sleep(30)
                if wait_free:
                    wait_free()
                progress_update(home, phase="running", why="", role=role, model=model, case=c["id"], done=n, started=started)
                row: dict[str, Any] = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "model": model, "role": role, "case": c["id"]}
                try:
                    a = ask(url, model, c["prompt"], c["schema"], c.get("images"))
                    ok = bool(c["check"](a["answer"]))
                    row |= {
                        "ok": ok,
                        "seconds": a["seconds"],
                        "tokens_s": a["tokens_s"],
                        "answer": json.dumps(a["answer"], ensure_ascii=False)[:400],
                    }
                except Exception as e:
                    row |= {"ok": False, "seconds": None, "tokens_s": None, "error": str(e)[:200]}
                if vram is None:
                    vram, size = vram_mb(url, model)
                row |= {"vram_mb": vram, "size_mb": size}
                with out.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                n += 1
                log(f"{model} {role} {c['id']} : {'réussi' if row['ok'] else 'échec'} ({row.get('seconds')} s)")
        unload(url, model)
    progress_update(home, phase="done", done=n, total=total)
    return n


def make_plan(
    roles: tuple[str, ...], text_models: list[str] | None, vision_models: list[str] | None, installed: set[str] | None
) -> list[tuple[str, list[str]]]:
    """(model, roles) in the order they are measured; a model that is not installed is left out."""
    plan: list[tuple[str, list[str]]] = []
    for m in text_models or TEXT_MODELS:
        plan.append((m, [r for r in roles if r != "ui_tester"]))
    for m in vision_models or VISION_MODELS:
        if "ui_tester" in roles:
            plan.append((m, ["ui_tester"]))
    return [(m, rs) for m, rs in plan if installed is None or m in installed]


# ------------------------------------------------------------------ progress (read by the Overview page)
def progress_file(home: Path) -> Path:
    return Path(home) / "bench_roles" / "progress.json"


def progress_update(home: Path, **fields: Any) -> None:
    """Merge fields into progress.json (written atomically); never raises, a bench must not fail on its bookkeeping."""
    try:
        f = progress_file(home)
        f.parent.mkdir(parents=True, exist_ok=True)
        cur: dict[str, Any] = {}
        if f.exists():
            try:
                cur = json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                cur = {}
        cur.update(fields)
        cur["updated"] = time.time()
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, f)
    except OSError:
        pass


_LINE = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\] (.*)$")
_MEASURED = re.compile(r"^(\S+) (\w+) (\S+) : (réussi|échec)")
FRESH_S = 240  # a bench that wrote nothing for 4 minutes is not running (it waits and logs every 60 s)


def _finish(d: dict[str, Any], now: float) -> dict[str, Any]:
    done, total = int(d.get("done") or 0), int(d.get("total") or 0)
    d["percent"] = min(100, round(100 * done / total)) if total else 0
    started = d.get("started")
    d["eta"] = None
    if started and done >= 3 and total > done and d.get("phase") == "running":
        per = (now - started) / done
        d["eta"] = now + per * (total - done)
    return d


def status(home: Path, now: float | None = None) -> dict[str, Any] | None:
    """The role bench while it runs, else None. Reads progress.json; a bench started before that file existed is read back
    from its log (bench.log) and its results."""
    now = now or time.time()
    pf = progress_file(home)
    if pf.exists():
        try:
            d = json.loads(pf.read_text(encoding="utf-8"))
            # waiting rewrites the file every minute (cli wait_free), a model answering takes minutes at most
            if d.get("phase") in ("running", "waiting") and now - float(d.get("updated") or 0) < FRESH_S + 600:
                return _finish(d, now)
            return None
        except (ValueError, OSError):
            pass
    return _from_log(home, now)


def _from_log(home: Path, now: float) -> dict[str, Any] | None:
    log = Path(home) / "bench_roles" / "bench.log"
    try:
        if not log.exists() or now - log.stat().st_mtime > FRESH_S:
            return None
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    base = time.localtime(log.stat().st_mtime)
    day = time.mktime((base.tm_year, base.tm_mon, base.tm_mday, 0, 0, 0, 0, 0, -1))
    last_t, offset = None, 0.0
    first = None
    done = 0
    last: tuple[str, str, str] | None = None
    waiting = ""
    skipped: list[str] = []
    for ln in lines:
        m = _LINE.match(ln)
        if not m:
            continue
        t = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
        if last_t is not None and t < last_t - 3600:
            offset += 86400
        last_t = t
        stamp = day + t + offset
        if first is None:
            first = stamp
        txt = m[4]
        mm = _MEASURED.match(txt)
        if mm:
            done += 1
            last, waiting = (mm[1], mm[2], mm[3]), ""
        elif txt.startswith("carte graphique occupée"):
            waiting = txt.split(":", 1)[-1].strip()
        elif txt.endswith("pas installé, ignoré"):
            skipped.append(txt.split(" : ")[0])
        elif txt.startswith("fini"):
            return None
    if first is None:
        return None
    # the log keeps its own day: if the guessed start is in the future, it began the day before
    if first > now + 60:
        first -= 86400
    total = sum(len(cases(r)) for _m, rs in make_plan(BENCH_ROLES, None, None, None) if _m not in skipped for r in rs)
    d: dict[str, Any] = {
        "phase": "waiting" if waiting else "running",
        "why": waiting,
        "role": last[1] if last else "",
        "model": last[0] if last else "",
        "case": last[2] if last else "",
        "done": done,
        "total": total,
        "started": first if done else None,
        "updated": log.stat().st_mtime,
        "source": "log",
    }
    return _finish(d, now)


def rows(home: Path) -> list[dict[str, Any]]:
    f = results_file(home)
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def results(home: Path) -> list[Result]:
    """One Result per (model, role), for the Models page (the last answer of each case counts)."""
    last: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in rows(home):
        last[(r["model"], r["role"], r["case"])] = r
    by: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for (m, role, _c), r in last.items():
        by.setdefault((m, role), []).append(r)
    out = []
    for (m, role), rs in sorted(by.items()):
        secs = [r["seconds"] for r in rs if r.get("seconds")]
        tps = [r["tokens_s"] for r in rs if r.get("tokens_s")]
        vram = next((r.get("vram_mb") for r in rs if r.get("vram_mb")), None)
        size = next((r.get("size_mb") for r in rs if r.get("size_mb")), None)
        note = ""
        if vram:
            note = f"{vram / 1024:.1f} Go sur la carte" + (
                f" (sur {size / 1024:.1f} Go : le reste en mémoire vive, plus lent)" if size and size - vram > 512 else ""
            )
        out.append(
            Result(
                m,
                role,
                "local_bench",
                sum(1 for r in rs if r.get("ok")),
                len(rs),
                harness=HARNESS,
                note=note,
                median_s=round(statistics.median(secs), 1) if secs else None,
                tokens_s=round(statistics.median(tps), 1) if tps else None,
            )
        )
    return out


def best(home: Path, role: str) -> Result | None:
    """The model to choose for a role: most cases passed, then the one that fits on the card, then the fastest."""
    rs = [r for r in results(home) if r.role == role]
    if not rs:
        return None

    def fits(r: Result) -> int:
        return 0 if "le reste en mémoire vive" in r.note else 1

    return max(rs, key=lambda r: (r.successes / r.trials if r.trials else 0, fits(r), -(r.median_s or 1e9)))
