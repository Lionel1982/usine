"""Project structure (17/12, the owner): every request is attached to the structure of its project and done in its light.

Seen on two tickets: a video asked about « the same art direction » invented a cyberpunk story that had nothing to do with the
project (the fiche was made from the request text alone), and a 3D redo lost the figurine it was redoing. The factory knew the
project only as a name and a sentence. A project now has a STRUCTURE: rubriques (sections) that are not fixed — a game has
characters, places, rules; a CSV has columns, formats, business rules; an app has screens, conventions — chosen by the factory
from the kind of project (catalogue below, then the language model on the real project), extended by the deliveries and by the
owner.

  * a rubrique has a `role` (context, tech, method, characters, places, art, rules, content, decisions, deliverables, ...): agents
    look for a ROLE, never for a title, so any structure works for any agent;
  * `block()` is given to every language-model call of the factory (llm.ask_model): planner, writer, 3D and video agents, experts;
  * a request is linked to the rubriques it touches (`attach`), and the delivery of a ticket feeds the structure (`absorb_delivery`
    at once, `digest` with the model at the next planning);
  * « Dossier » (project root) and « Contexte (MCP) » (context servers) stay the project's own fields: the structure shows them and
    reads the technologies of the folder, it does not copy them.

Stored in the store's `meta` table (key `structure:<project>`): no schema change, one writer at a time."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any

from .contracts import Artifact, Project, Ticket, now

log = logging.getLogger("usine.structure")

ROLES = ["context", "audience", "tech", "method", "characters", "places", "art", "rules", "content", "decisions", "deliverables", "other"]
CORE = ("context", "tech", "method", "rules")  # always shown to the agents, whatever the request
MAX_ITEMS = 60
BLOCK_CHARS = 3800
_quiet: contextvars.ContextVar[bool] = contextvars.ContextVar("structure_quiet", default=False)
_lock = threading.RLock()

# The catalogue only SUGGESTS: (title, role, what it holds). Kinds are starting points, never a closed list.
GENERIC = [
    ("Contexte global", "context", "À quoi sert le projet, pour qui, dans quel esprit."),
    ("Technologies", "tech", "Langages, moteurs, outils, formats, modèles IA utilisés."),
    ("Méthodes", "method", "Comment on travaille ici : conventions, workflows, choix de fabrication."),
    ("Contraintes et règles", "rules", "Ce qui doit toujours être vrai (ton, limites, règles métier)."),
    ("Décisions", "decisions", "Choix déjà faits par le propriétaire, à ne pas remettre en cause."),
    ("Livrables", "deliverables", "Ce qui a déjà été livré (rempli par l'usine)."),
]
KINDS: dict[str, list[tuple[str, str, str]]] = {
    "jeu": [
        ("Personnages", "characters", "Nom : apparence, personnalité, rôle."),
        ("Univers et lieux", "places", "Décors, époque, ambiance des lieux."),
        ("Direction artistique", "art", "Style visuel, palette, références."),
        ("Mécaniques de jeu", "content", "Règles, progression, inventaire, dialogues."),
    ],
    "donnees": [
        ("Sources et formats", "content", "Fichiers, colonnes, types, séparateurs, encodage."),
        ("Règles de gestion", "rules", "Calculs, validations, cas particuliers."),
    ],
    "application": [
        ("Utilisateurs", "audience", "Qui utilise l'application et pour quoi faire."),
        ("Écrans et fonctions", "content", "Pages, composants, parcours, API."),
        ("Charte graphique", "art", "Couleurs, typographie, composants existants."),
    ],
    "video": [
        ("Personnages", "characters", "Nom : apparence fixe (visage, cheveux, vêtements)."),
        ("Lieux", "places", "Décors récurrents."),
        ("Direction artistique", "art", "Style, palette, lumière, caméra."),
        ("Scénario et ton", "content", "Histoire, registre, durée, format."),
    ],
    "3d": [
        ("Personnages et objets", "characters", "Ce qu'on modélise : description, proportions, pose."),
        ("Direction artistique", "art", "Style (réaliste, cartoon...), niveau de détail, palette."),
        ("Contraintes techniques", "rules", "Nombre de polygones, textures, formats d'export, usage final."),
    ],
}
_KIND_WORDS = {
    "jeu": ("jeu", "game", "scene", "chapitre", "niveau", "personnage", "quete", "dialogue", "joueur", "point and click"),
    "donnees": ("csv", "tableur", "colonne", "donnees", "dataset", "excel", "base de donnees", "export"),
    "application": ("bouton", "ecran", "page", "application", "appli", "site", "api", "interface", "formulaire", "web"),
    "video": ("video", "film", "plan", "storyboard", "clip", "montage", "animation"),
    "3d": ("3d", "sculpture", "figurine", "modele 3d", "mesh", "glb", "blender", "maillage"),
}

# ---------------------------------------------------------------------------- small helpers


def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", norm(title)).strip("-")[:40] or "autre"


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{4,}", norm(text))}


def _key(pid: str) -> str:
    return f"structure:{pid}"


def detect_kind(*texts: str) -> str:
    """The kind of project the words point to (« autre » when nothing does): a starting point for the catalogue."""
    blob = norm(" ".join(texts))
    scores = {k: sum(blob.count(w) for w in ws) for k, ws in _KIND_WORDS.items()}
    best = max(scores, key=lambda k: scores[k])
    return best if scores[best] else "autre"


def _section(title: str, role: str, hint: str = "", sid: str | None = None) -> dict[str, Any]:
    return {"id": sid or slug(title), "title": title.strip()[:60], "role": role if role in ROLES else "other", "hint": hint[:200], "items": []}


# ---------------------------------------------------------------------------- store


def load(store: Any, pid: str) -> dict[str, Any] | None:
    return store.meta_get(_key(pid), None) if pid else None


def save(store: Any, pid: str, st: dict[str, Any]) -> dict[str, Any]:
    st["updated_at"] = now().isoformat()
    store.meta_set(_key(pid), st)
    return st


def detect_tech(root: str) -> list[str]:
    """What the project folder says about its technologies (manifest files): « Dossier » is read, never changed."""
    out: list[str] = []
    if not root or not Path(root).is_dir():
        return out
    r = Path(root)
    pkg = r / "package.json"
    if pkg.is_file():
        try:
            d = json.loads(pkg.read_text(encoding="utf-8"))
            deps = sorted({*(d.get("dependencies") or {}), *(d.get("devDependencies") or {})})[:12]
            out.append("Node/JavaScript" + (f" ({', '.join(deps)})" if deps else ""))
        except (OSError, ValueError):
            out.append("Node/JavaScript")
    for name, label in (("pyproject.toml", "Python"), ("requirements.txt", "Python"), ("Cargo.toml", "Rust"), ("go.mod", "Go"),
                        ("project.godot", "Godot"), ("index.html", "Web statique (HTML)")):
        if (r / name).is_file() and label not in " ".join(out):
            out.append(label)
    if any(r.glob("*.csproj")) or any(r.glob("*.sln")):
        out.append(".NET / C#")
    if (r / "ProjectSettings").is_dir():
        out.append("Unity")
    return out


def ensure(store: Any, project: Project, extra_text: str = "") -> dict[str, Any]:
    """The structure of a project, made on first use from its kind (catalogue), its folder and its delivered requests. The model
    improves it later (`propose`); the owner edits it at any time."""
    with _lock:
        st = load(store, project.id)
        if st:
            return st
        tickets = store.find(Ticket, project_id=project.id)
        kind = detect_kind(project.name, project.description, extra_text, *(f"{t.title} {t.goal}" for t in tickets[-20:]))
        st = {"project": project.id, "kind": kind, "proposed": 0, "sections": [], "links": {}, "pending": [], "digested": []}
        for title, role, hint in [*GENERIC[:3], *KINDS.get(kind, []), *GENERIC[3:]]:
            st["sections"].append(_section(title, role, hint))
        if project.description.strip():
            add_item(st, "context", project.description.strip(), "owner")
        for tech in detect_tech(project.root):
            add_item(st, "tech", tech, "dossier")
        for t in tickets:  # a project that already delivered: its deliveries are the first knowledge
            if str(t.status) == "done" and not t.parent_id:
                _livrable(store, st, t)
                st["pending"].append(t.id)
        return save(store, project.id, st)


def find_section(st: dict[str, Any], ref: str) -> dict[str, Any] | None:
    """By id, by title or by role (the first rubrique of that role)."""
    ref_n = norm(ref).strip()
    for s in st["sections"]:
        if ref_n in (s["id"], norm(s["title"]).strip()):
            return s
    return next((s for s in st["sections"] if s["role"] == ref_n), None)


def add_section(st: dict[str, Any], title: str, role: str = "other", hint: str = "") -> dict[str, Any]:
    have = find_section(st, title)
    if have:
        return have
    s = _section(title, role, hint)
    st["sections"].append(s)
    return s


def add_item(st: dict[str, Any], section: str, text: str, src: str = "owner", ticket: str | None = None) -> dict[str, Any] | None:
    """One line of knowledge. The same line is never added twice; the oldest deduced lines go first when a rubrique is full."""
    text = re.sub(r"\s+", " ", (text or "")).strip()[:600]
    s = find_section(st, section) or add_section(st, section)
    if not text or any(norm(i["text"]) == norm(text) for i in s["items"]):
        return None
    item = {"id": f"{s['id']}-{len(s['items']) + 1}-{abs(hash(text)) % 10000}", "text": text, "src": src, "at": now().isoformat()}
    if ticket:
        item["ticket"] = ticket
    s["items"].append(item)
    while len(s["items"]) > MAX_ITEMS:
        drop = next((i for i in s["items"] if i["src"] not in ("owner",)), s["items"][0])
        s["items"].remove(drop)
    return item


def edit(store: Any, pid: str, body: dict[str, Any]) -> dict[str, Any]:
    """The owner's changes (POST /api/projects/<id>/structure): add_item, remove_item, add_section, remove_section, set_kind."""
    project = store.get(Project, pid)
    if project is None:
        raise ValueError("unknown project")
    with _lock:
        st = ensure(store, project)
        a = body.get("action")
        if a == "add_item":
            if not add_item(st, str(body.get("section") or "autre"), str(body.get("text") or ""), "owner"):
                raise ValueError("nothing to add (empty or already there)")
        elif a == "remove_item":
            for s in st["sections"]:
                s["items"] = [i for i in s["items"] if i["id"] != body.get("item")]
        elif a == "add_section":
            title = str(body.get("title") or "").strip()
            if not title:
                raise ValueError("a rubrique needs a title")
            add_section(st, title, str(body.get("role") or "other"), str(body.get("hint") or ""))
        elif a == "remove_section":
            st["sections"] = [s for s in st["sections"] if s["id"] != body.get("section") or s["items"] or s["role"] in CORE]
        elif a == "set_kind":
            st["kind"] = str(body.get("kind") or "autre")[:30]
        else:
            raise ValueError(f"unknown action {a!r}")
        return save(store, pid, st)


# ---------------------------------------------------------------------------- reading it: the block every agent receives


def _recent_ticket(store: Any, ticket_id: str) -> Ticket | None:
    return store.get(Ticket, ticket_id) if ticket_id else None


def attach(store: Any, pid: str, ticket_id: str, text: str) -> list[str]:
    """Link a request to the rubriques it touches (words in common with the rubrique and its lines). Stored, so the screen and the
    agents show what each request is attached to. The core rubriques need no link: they are always given."""
    st = load(store, pid)
    if not st or not ticket_id:
        return []
    w = _words(text)
    scored = []
    for s in st["sections"]:
        if s["role"] in ("deliverables",):
            continue
        pool = _words(" ".join([s["title"], s["hint"], *(i["text"] for i in s["items"][-30:])]))
        score = len(w & pool)
        if score:
            scored.append((score, s["id"]))
    linked = [sid for _, sid in sorted(scored, reverse=True)[:4]]
    with _lock:
        st = load(store, pid) or st
        if st["links"].get(ticket_id) != linked:
            st["links"][ticket_id] = linked
            if len(st["links"]) > 300:
                st["links"] = dict(list(st["links"].items())[-200:])
            save(store, pid, st)
    return linked


def _line(i: dict[str, Any], cap: int = 420) -> str:
    return f"- {i['text'][:cap]}" + (" (à confirmer)" if i["src"] == "deduced" else "")


def render(
    store: Any, project: Project, ticket_id: str = "", text: str = "", budget: int = BLOCK_CHARS, include_deduced: bool = True
) -> str:
    """The structure as the agents read it: the rubriques linked to the request first, then the core ones, then the rest."""
    st = load(store, project.id)
    if not st or not any(s["items"] for s in st["sections"]):
        return ""
    linked = (st["links"].get(ticket_id) or []) if ticket_id else []
    if text and not linked:
        w = _words(text)
        linked = [s["id"] for s in st["sections"] if w & _words(" ".join([s["title"], *(i["text"] for i in s["items"])])) and s["role"] != "deliverables"][:4]
    order = sorted(st["sections"], key=lambda s: (s["id"] not in linked, s["role"] not in CORE, s["role"] == "deliverables"))
    head = [
        f"PROJECT STRUCTURE — « {project.name} » ({st['kind']}). This is what the project already is. Do the request in line with it: reuse the "
        "characters, names, style, technologies and rules written here, do not invent what is already defined, do not start from nothing. "
        "If the request contradicts a line, the request wins and you say so. Lines marked (à confirmer) are unverified hypotheses "
        "proposed by a model, not project facts: never treat them as fixed truth.",
    ]
    if project.root:
        head.append(f"Dossier: {project.root}")
    if project.mcp_servers:
        head.append("Contexte (MCP): " + ", ".join(project.mcp_servers))
    out, used = list(head), sum(len(x) for x in head)
    for s in order:
        pool = [i for i in s["items"] if include_deduced or i.get("src") != "deduced"]
        items = pool[-(3 if s["role"] == "deliverables" else 10):]
        if not items:
            continue
        chunk = f"\n[{s['title']}]" + (" ← this request is about this" if s["id"] in linked else "") + "\n" + "\n".join(_line(i, 160 if s["role"] == "deliverables" else 420) for i in items)
        if used + len(chunk) > budget:
            chunk = chunk[: max(0, budget - used)].rsplit("\n", 1)[0]
            if len(chunk) < 40:
                break
        out.append(chunk)
        used += len(chunk)
    return "\n".join(out)


def _project_of(ctx: Any) -> tuple[Any, Project | None, str]:
    store = ctx.artifacts.store
    tid = getattr(ctx.task, "ticket_id", "") or ""
    t = _recent_ticket(store, tid)
    pid = (t.project_id if t else None) or ctx.inputs.get("project_id")
    return store, (store.get(Project, pid) if pid else None), tid


def block(ctx: Any) -> str:
    """What llm.ask_model puts before the prompt of a step of a project that has a structure; never fails a step."""
    if _quiet.get():
        return ""
    try:
        store, project, tid = _project_of(ctx)
        if project is None:
            return ""
        t = _recent_ticket(store, tid)
        return render(store, project, tid, f"{t.title} {t.goal}" if t else "", include_deduced=False)
    except Exception:  # a broken structure must never stop the work it is meant to help
        log.exception("structure block")
        return ""


def facts(ctx: Any, role: str, cap: int = 600) -> str:
    """The lines of the rubriques with this role, for a step that wants only that (the art direction of an image, for example).
    23/12 (B02A06): only what the owner wrote, or what THIS request itself produced. What another request of the project made
    (a jellyfish's palette deduced from a delivery) is that request's subject, not the project's style: it used to be written into
    the prompt of every later picture of the project, and a cat came out with a jellyfish."""
    try:
        store, project, tid = _project_of(ctx)
        st = load(store, project.id) if project else None
        if not st:
            return ""
        lines = [i["text"] for s in st["sections"] if s["role"] == role for i in s["items"] if i["src"] == "owner" or (tid and i.get("ticket") == tid)]
        return " ".join(lines[-6:])[:cap]
    except Exception:
        return ""


def confirmed(store: Any, project_id: str) -> bool:
    """True when the owner wrote the art direction, the characters or the places of the project: only then is one fiche shared by
    every video of the project. Without it, each request is its own production (a bench or a catch-all project holds unrelated ones)."""
    st = load(store, project_id) if project_id else None
    return bool(st) and any(i["src"] == "owner" for s in st["sections"] if s["role"] in ("art", "characters", "places") for i in s["items"])


# ---------------------------------------------------------------------------- feeding it: deliveries, the video fiche, the model


def _livrable(store: Any, st: dict[str, Any], t: Ticket) -> None:
    names = sorted({a.name.split("/")[-1] for a in store.find(Artifact, ticket_id=t.id) if a.name.startswith("result") or a.name.startswith("app/")})[:6]
    what = (t.spec or t.goal or "").strip().replace("\n", " ")[:220]
    add_item(st, "deliverables", f"{t.title} — {what}" + (f" [{', '.join(names)}]" if names else ""), "delivery", t.id)


def absorb_delivery(store: Any, ticket_id: str) -> None:
    """A ticket was delivered: it enters the project's deliverables now and waits for the model to read it (next planning)."""
    t = store.get(Ticket, ticket_id)
    if t is None or not t.project_id or t.parent_id:
        return
    project = store.get(Project, t.project_id)
    if project is None:
        return
    with _lock:
        st = load(store, project.id)
        if st is None:
            ensure(store, project)  # first use: reads every delivered request, this one included
            return
        _livrable(store, st, t)
        if t.id not in st["pending"] and t.id not in st["digested"]:
            st["pending"].append(t.id)
        save(store, project.id, st)


def subscribe(u: Any) -> Any:
    """Event bus subscriber: the structure learns from each delivery. Fast and local: no model here."""

    def on_event(ev: Any) -> None:
        if ev.type == "ticket.status" and str(ev.data.get("to")) == "done" and ev.ticket_id:
            try:
                absorb_delivery(u.store, ev.ticket_id)
            except Exception:
                log.exception("structure absorb %s", ev.ticket_id)

    return u.bus.subscribe(on_event, "ticket.status")


def record_bible(store: Any, project_id: str, bible: dict[str, Any], ticket_id: str, deduced: bool) -> None:
    """The video fiche (style, palette, characters, places) is also the project's knowledge. Lines the writer invented are marked
    « à confirmer »: they never silently become the project's truth."""
    project = store.get(Project, project_id) if project_id else None
    if project is None:
        return
    with _lock:
        st = ensure(store, project)
        src = "deduced" if deduced else "video"
        style = " ".join(x for x in (str(bible.get("style") or ""), str(bible.get("palette") or "")) if x).strip()
        if style:
            add_item(st, "art", style, src, ticket_id)
        for c in bible.get("characters") or []:
            add_item(st, "characters", f"{c['name']} : {c['description']}", src, ticket_id)
        for p in bible.get("places") or []:
            add_item(st, "places", f"{p['name']} : {p['description']}", src, ticket_id)
        save(store, project_id, st)


def bible_seed(store: Any, project_id: str, owner_only: bool = False) -> dict[str, Any] | None:
    """What the structure already says about art, characters and places, as the start of a video fiche (None when it says nothing).
    Only « Nom : description » lines make characters and places; the other lines are style."""
    st = load(store, project_id) if project_id else None
    if not st:
        return None
    def pairs(role: str) -> list[dict[str, str]]:
        out = []
        for s in st["sections"]:
            for i in s["items"] if s["role"] == role else []:
                if i["src"] == "deduced" or (owner_only and i["src"] != "owner"):
                    continue
                name, sep, desc = i["text"].partition(" : ")
                if sep and 0 < len(name) <= 40:
                    out.append({"name": name.strip(), "description": desc.strip()})
        return out

    art = [i["text"] for s in st["sections"] if s["role"] == "art" for i in s["items"] if i["src"] != "deduced" and (i["src"] == "owner" or not owner_only)]
    chars, places = pairs("characters"), pairs("places")
    if not (art or chars or places):
        return None
    return {"style": " ".join(art)[:400], "characters": chars, "places": places}


_SCHEMA_PROPOSE = {
    "type": "object",
    "required": ["kind", "sections"],
    "properties": {
        "kind": {"type": "string"},
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["title", "role"],
                "properties": {"title": {"type": "string"}, "role": {"type": "string", "enum": ROLES}, "hint": {"type": "string"}},
            },
        },
    },
}
_SCHEMA_DIGEST = {
    "type": "object",
    "required": ["items"],
    "properties": {
        "items": {
            "type": "array",
            "items": {"type": "object", "required": ["section", "text"], "properties": {"section": {"type": "string"}, "text": {"type": "string"}}},
        },
        "new_sections": _SCHEMA_PROPOSE["properties"]["sections"],
    },
}


def _llm_on(ctx: Any) -> bool:
    return bool(getattr(getattr(ctx.settings, "llm", None), "structure", True))


def propose(ctx: Any, project: Project, st: dict[str, Any], request: str) -> None:
    """The factory chooses the rubriques of THIS project (twice at most): what a project of this kind needs to remember, given
    what it is and what is asked. It only adds: the catalogue and the owner's rubriques stay."""
    from .builtins.llm import ask_json

    if st.get("proposed", 0) >= 2 or not _llm_on(ctx):
        return
    st["proposed"] = st.get("proposed", 0) + 1
    token = _quiet.set(True)
    try:
        have = ", ".join(f"{s['title']} ({s['role']})" for s in st["sections"])
        ans = ask_json(
            ctx, "writer",
            f"PROJECT: {project.name} — {project.description}\nCURRENT REQUEST: {request[:600]}\nKIND GUESSED: {st['kind']}\n"
            f"RUBRIQUES ALREADY THERE: {have}\n\nA project keeps a structure of rubriques that every future request is done in line with. "
            "Say the kind of project (game, data file, web app, video, 3D, ...) and add the rubriques THIS project still needs "
            "(0 to 5, titles in French, a short hint on what goes in, a role from the list). Do not repeat existing ones. "
            "A game needs characters, places, rules; a CSV needs columns and business rules; an application needs screens and conventions.",
            _SCHEMA_PROPOSE,
        )
    except Exception as e:
        log.info("structure proposal failed: %s", e)
        return
    finally:
        _quiet.reset(token)
    st["kind"] = (ans.get("kind") or st["kind"]).strip().lower()[:30] or st["kind"]
    for s in ans.get("sections", [])[:5]:
        if len(st["sections"]) < 14 and not find_section(st, s["title"]):
            add_section(st, s["title"], s["role"], s.get("hint", ""))
    st["proposed"] = 2


def digest(ctx: Any, project: Project, st: dict[str, Any], limit: int = 2) -> int:
    """The delivered requests that nobody read yet: the model extracts what the project must remember (characters, tone, technical
    choices, formats, rules), one line each, into the right rubriques. At most `limit` per call, two tries per request."""
    from .builtins.llm import ask_json

    done = 0
    for tid in list(st["pending"])[:limit] if _llm_on(ctx) else []:
        t = ctx.artifacts.store.get(Ticket, tid)
        tries = st.setdefault("tries", {})
        if t is None or tries.get(tid, 0) >= 2:
            st["pending"].remove(tid)
            continue
        tries[tid] = tries.get(tid, 0) + 1
        have = ", ".join(f"{s['id']} ({s['title']})" for s in st["sections"])
        token = _quiet.set(True)
        try:
            ans = ask_json(
                ctx, "writer",
                f"DELIVERED REQUEST: {t.title}\nGOAL: {t.goal[:2500]}\nSPECIFICATION: {t.spec[:2500]}\n\nRUBRIQUES OF THE PROJECT: {have}\n\n"
                "Extract what the project must REMEMBER for its future requests, as short lines (one fact per line, 300 characters at most, "
                "in the language of the request): decisions, tone and rules, characters (« Name : fixed description »), places, style, "
                "technologies, formats, methods. Put each line in the best rubrique (its id). Only facts written above: never invent. "
                "If nothing is worth remembering, return no items. A new rubrique only if none fits.",
                _SCHEMA_DIGEST,
            )
        except Exception as e:
            log.info("structure digest of %s failed: %s", tid, e)
            continue
        finally:
            _quiet.reset(token)
        for s in ans.get("new_sections", [])[:2]:
            if len(st["sections"]) < 14:
                add_section(st, s["title"], s["role"], s.get("hint", ""))
        for it in ans.get("items", [])[:25]:
            add_item(st, it["section"], it["text"], "delivery", tid)
        st["pending"].remove(tid)
        st["digested"] = [*st["digested"], tid][-300:]
        done += 1
    return done


def prepare(ctx: Any, request: str = "") -> None:
    """Called when a request is planned: the project has a structure (made, proposed, fed), and the request is attached to it.
    Never fatal: a project without structure is planned as before."""
    try:
        store, project, tid = _project_of(ctx)
        if project is None:
            return
        with _lock:
            st = ensure(store, project, request)
            before = json.dumps(st, sort_keys=True, default=str)
            propose(ctx, project, st, request)
            digest(ctx, project, st)
            if json.dumps(st, sort_keys=True, default=str) != before:
                save(store, project.id, st)
        t = _recent_ticket(store, tid)
        attach(store, project.id, tid, f"{request} {t.title if t else ''}")
    except Exception:
        log.exception("structure prepare")


def for_repo(factory_home: Path | str, project: str, text: str = "", budget: int = 2500) -> str:
    """The structure of a project, for the code factory (`usine repo run <project>`), which has no store of its own: it reads the
    platform's database. The structure is made on first use (kind, technologies read from the project's folder). Never fails."""
    try:
        from .store import Store

        db = Path(factory_home).parents[1] / "usine.db"  # <home>/repos/<project> -> <home>/usine.db
        if not db.is_file() or not project:
            return ""
        store = Store(db)
        try:
            p = store.get(Project, project)
            return render(store, p, "", text, budget, include_deduced=False) if p is not None and ensure(store, p) else ""
        finally:
            store.close()
    except Exception:
        log.exception("structure for repo %s", project)
        return ""
