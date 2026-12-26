"""Command line. Every command works on the home folder ($USINE_HOME or ~/.usine).

usine init                       create the home folder and a commented usine.toml
usine doctor                     check components, adapters and resources
usine components [--check]       list the capability catalogue
usine start                      THE command: dashboard + orchestrator + the ticket loop of every project + taskbar icon
usine project check [ID] [--json] check the application contract of projects (exit 1 if not connected)
usine request "text" [-p proj]   record a free-form request
usine ticket new "title" [...]   create a ticket (optionally from a request)
usine task add TICKET CAP TITLE  add a task (--after TASK, --input k=v, --hint COMPONENT)
usine status [TICKET]            tickets, tasks and open decisions
usine decide DECISION N          answer a decision with option N
usine events [-f]                print events (follow with -f)
usine lineage ID [--json]        walk up from a run, task, ticket or artifact to the initial need
usine tree REQUEST_ID [--json]   the whole tree of a request, with the status of each node
usine run [--once]               run the orchestrator (until idle with --once)
usine serve                      web dashboard + orchestrator (+ Discord when enabled)
usine repo run PROJECT           the old factory's ticket loop on a project's git repository
                                 ([--ticket ID] [--once]; tickets in <home>/repos/PROJECT/tickets)
usine repo status PROJECT        tickets of the repository factory, by status
usine repo mutations PROJECT     deliberate regressions: does the suite catch a broken feature?
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__
from .app import Usine, build
from .config import init_home, load
from .contracts import Decision, DecisionStatus, Task, Ticket


def _app(args) -> Usine:
    return build(load(args.home))


def cmd_init(args) -> None:
    h = init_home(args.home)
    print(f"Usine home: {h}\nEdit {h / 'usine.toml'} then run `usine doctor`.")


def cmd_doctor(args) -> None:
    u = _app(args)
    s = u.settings
    print(f"home        {s.home}\ndatabase    {s.db_path}\nartifacts   {s.artifacts_dir}")
    print(f"resources   GPU {s.resources.gpu_vram_mb} MB, {s.resources.cpu_slots} CPU slots, {s.resources.max_parallel_runs} parallel runs")
    print(f"adapters    {', '.join(sorted(u.registry.adapters))}")
    print(f"components  {len(u.registry.components)}")
    for cid in sorted(u.registry.components):
        a = u.registry.availability(cid, force=True)
        print(f"  {'ok ' if a.ok else 'NO '} {cid:32} {a.detail}")
    _print_projects(u, u.settings.projects)
    u.close()


def _print_projects(u: Usine, projects) -> list:
    """One line per project (its state), then one line per check. Returns the statuses."""
    from .connection import check_project

    statuses = []
    print(f"projects    {len(projects)}")
    for p in projects:
        st = check_project(u, p)
        statuses.append(st)
        print(f"  {st.state:13} {p.id}")
        for c in st.checks:
            mark = "ok " if c.ok else ("-- " if c.detail == "skipped" else "NO ")
            print(f"      {mark} {c.name:32} {c.detail}")
    return statuses


def cmd_project_check(args) -> None:
    """Check the application contract of one project (or all); exit 1 when one is not connected."""
    from .connection import check_project

    u = _app(args)
    try:
        projects = list(u.settings.projects)
        if args.project:
            projects = [p for p in projects if p.id == args.project]
            if not projects:
                print(f"project {args.project!r} is not configured in usine.toml ([[projects]])", file=sys.stderr)
                sys.exit(2)
        if args.json:
            statuses = [check_project(u, p) for p in projects]
            print(json.dumps([st.model_dump(mode="json") for st in statuses], indent=2, sort_keys=True, ensure_ascii=False))
        else:
            statuses = _print_projects(u, projects)
    finally:
        u.close()
    sys.exit(1 if any(st.state == "not_connected" for st in statuses) else 0)


def cmd_components(args) -> None:
    u = _app(args)
    for c in u.registry.describe():
        if args.check:
            a = u.registry.availability(c["id"], force=True)
            c["available"], c["availability"] = a.ok, a.detail
        caps = ", ".join(x["name"] for x in c["capabilities"])
        state = "on " if c["enabled"] else "off"
        print(f"{state} {c['id']:32} {c['kind']:10} {caps}  [{c['availability']}]")
    u.close()


def cmd_experience(args) -> None:
    """The two explicit acts of the orchestrator's craft: consolidate the graded missions, or bring an earlier version back."""
    import json

    from . import experience

    u = _app(args)
    try:
        if args.action == "consolidate":
            out = experience.consolidate(u.store, args.reason or "consolidation (cli)")
        else:
            out = experience.rollback(u.store, int(args.version), args.reason or "")
        print(json.dumps(out, ensure_ascii=False, indent=1))
    finally:
        u.close()


def cmd_skills(args) -> None:
    from . import skills
    from .builtins.planner import load_recipes

    u = _app(args)
    cat = skills.catalogue(u.registry, u.store, load_recipes(u.settings), u.settings.home)
    for name, s in cat["skills"].items():
        who = ", ".join(f"{p['component']} {p['successes']}/{p['runs']}" + ("" if p["usable"] else f" ({p['why_not']})") for p in s["providers"])
        print(f"{s['state']:12} {name:22} {who or '-'}" + (f"  could come from: {', '.join(s['sources'])}" if s["sources"] else ""))
    for h in cat["know_how"]:
        print(f"know-how {h['id']:20} " + ("ready" if h["ready"] else f"lacks {', '.join(h['lacking'])}"))
    u.close()


def cmd_research(args) -> None:
    """Technical research (GitHub, Hugging Face, PyPI): sourced comparison with licenses read and hardware checked."""
    from . import techresearch
    from .config import load as load_settings

    s = load_settings(args.home)
    rep = techresearch.run(args.need, home=s.home, capability=args.capability, names=args.name or None, language=args.language,
                           kinds=tuple(args.kind) if args.kind else ("github", "huggingface", "pypi"), pipeline_tag=args.pipeline, limit=args.limit)
    print(json.dumps(rep.as_dict(), ensure_ascii=False, indent=1, default=str) if args.json else techresearch.render_markdown(rep))
    print(f"report saved: {rep.path}")


def cmd_capabilities(args) -> None:
    """Capability Engine: resolve a request, list the skill registry, acquire a capability, show the jobs."""
    from . import capability_engine, capability_registry, capability_resolver

    u = _app(args)
    try:
        sk = capability_registry.SkillRegistry(u.store)
        if args.sub in ("notices", "undo", "allow"):
            from . import capability_notices

            if args.sub == "undo":
                n = capability_notices.undo(u.store, u.registry, u.settings.home, args.notice)
                u.engine.bus.emit("capability.undone" if n["undone_at"] else "capability.undo_requested", f"{n['capability']}: {n['package']}",
                                  data={"notice": n})
                if not n["undone_at"]:
                    print(f"une étape utilise {n['package']} : il sera retiré dès qu'elle se termine")
                else:
                    print(f"{n['package']} retiré" + (f", version précédente restaurée ({n['restored']})" if n.get("restored") else ""))
            elif args.sub == "allow":
                capability_notices.allow(u.store, args.capability, args.package)
                print(f"{args.package} de nouveau autorisé pour {args.capability}")
            else:
                for n in capability_notices.all_notices(u.store):
                    print(f"{n['id']:5} {n['at'][:16]} {n['package']:24} {n['capability']:22} {'annulé' if n['undone_at'] else ''}\n      {n['why']}")
            return
        if args.sub in ("search", "contract"):
            from . import capability_search

            allc = capability_search.contracts(u.registry, u.store, {}, u.settings.home, probe=False)
            if args.sub == "contract":
                c = allc.get(args.name)
                print(json.dumps(c, ensure_ascii=False, indent=1) if c else f"capability {args.name!r} unknown")
                return
            found = capability_search.search(args.query, allc, limit=args.limit, ready_only=not args.all)
            if args.json:
                print(json.dumps(found, ensure_ascii=False, indent=1))
            for c in found if not args.json else []:
                print(f"{c['score']:5.1f}  {c['id']:42} [{c['status']}] {c['engine'] or '-':10} {c['brief']}")
            if not found and not args.json:
                print("no capability fits; `usine capabilities acquire <capability>` can look for one")
            return
        if args.sub == "resolve":
            r = capability_resolver.Resolver(u.registry, u.store, sk, u.settings.home).resolve(args.request)
            if args.json:
                print(json.dumps(r.as_dict(), ensure_ascii=False, indent=1, default=str))
            else:
                for n in r.needs:
                    print(f"{n.state:12} {n.capability:24} {'MANDATORY ' if n.mandatory else '          '}{n.reason}")
                print("chain:", " -> ".join(r.chain), "| breaks:", r.breaks or "none", "| ready:", r.ready())
        elif args.sub == "registry":
            for rec in sorted(sk.all().values(), key=lambda x: x["id"]):
                p = rec["production"]
                print(f"{rec['state']:10} {rec['id']:46} v{rec['current']} reliability {rec['reliability']:.2f} uses {p['uses']} ok {p['ok']} fail {p['fail']}")
            print(json.dumps(sk.summary()))
        elif args.sub == "acquire":
            out = capability_engine.acquirer_for(u.settings.home, u.store, u.registry, u.engine.bus, u.settings).acquire(args.capability, exclude=set(args.exclude or []))
            for st in out.steps:
                print(("ok " if st.ok else "KO ") + st.name, st.detail[:200])
            print(json.dumps({"ok": out.ok, "skill": out.skill_id, "package": out.package, "report": out.report_path, "error": out.error}, ensure_ascii=False))
        elif args.sub == "jobs":
            print(json.dumps(u.store.meta_get(capability_engine.JOBS_KEY, {}), ensure_ascii=False, indent=1))
    finally:
        u.close()


def cmd_method(args) -> None:
    """The method lab: question how a delivered result was made, try another way on a COPY, keep it only if proved."""
    from . import method_lab
    from .artifacts import ArtifactStore
    from .config import load as load_settings
    from .store import Store

    s = load_settings(args.home)
    if args.sub == "list":
        for m in method_lab.methods(s.home):
            print(f"{m['status']:9} {m['id']}  [{m.get('dimension', '')}] {m.get('rule', '')}")
        return
    if args.sub == "revoke":
        method_lab.revoke(s.home, args.id, args.why)
        print(f"{args.id}: revoked (no longer offered to the planner)")
        return
    lab_dir = Path(args.out) if args.out else s.home / method_lab.LAB_DIR / args.ticket
    lab_dir.mkdir(parents=True, exist_ok=True)
    snap = method_lab.snapshot_store(s.home, lab_dir / "snapshot.db")  # the live database is only read, through a copy
    store = Store(snap)
    arts = ArtifactStore(store, s.artifacts_dir)
    caps: list[str] = []
    if args.catalogue:
        try:
            from . import skills as skills_mod
            from .builtins.planner import load_recipes

            u = _app(args)
            cat = skills_mod.catalogue(u.registry, u.store, load_recipes(u.settings), u.settings.home)
            caps = [f"{n} ({'usable' if any(p['usable'] for p in sk['providers']) else 'no usable provider'})" for n, sk in cat["skills"].items()]
            u.close()
        except Exception as e:  # the catalogue only helps the diagnosis
            print(f"catalogue unavailable: {e}")
    lab = method_lab.Lab(s.home, url=s.ollama.url, text_model=args.model, code_model=args.model, vision_model=args.vision_model)
    report = method_lab.reflect(store, arts, args.ticket, lab, out_dir=lab_dir, capabilities=caps,
                                max_steps=args.steps, max_experiments=args.experiments,
                                log=lambda m: print(f"[method] {m}"))
    for t in report["trials"]:
        m = t["measure"]
        print(f"{m['verdict']:9} {t['experiment']['change'][:110]}\n          {m.get('explanation', '')[:200]}")
    print(f"report: {lab_dir / 'report.json'}")


def cmd_skill_source(args) -> None:
    """Ask an MCP server what it offers and remember it as a way to get skills (nothing is installed)."""
    from . import skills

    u = _app(args)
    give = dict(x.split("=", 1) for x in args.give)
    file = skills.draft_from_mcp(u.settings.home, args.id, args.title or args.id, args.run, give)
    print(f"known source written: {file}")
    u.close()


def cmd_metrics(args) -> None:
    """Read-only production measures; --out writes latest.json, latest.md and a daily snapshot."""
    from . import production_metrics

    u = _app(args)
    try:
        if args.out:
            paths = production_metrics.export(u.store, args.out, since_days=args.days, home=u.settings.home)
            print(f"metrics {paths['json']}\n         {paths['markdown']}\n         {paths['snapshot']}")
        else:
            report = production_metrics.collect(u.store, since_days=args.days, home=u.settings.home)
            print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else production_metrics.render_markdown(report))
    finally:
        u.close()


def cmd_reconcile(args) -> None:
    """Re-read a ticket's Blueprint and recompute its Goal/Progress Ledger; no task is run."""
    from . import meta

    u = _app(args)
    try:
        out = meta.reconcile_ticket(u, args.ticket)
        counts = (out.get("progress") or {}).get("counts") or {}
        print(f"{args.ticket}: ledger reconciled; " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    finally:
        u.close()


def cmd_conformance(args) -> None:
    """PLAN-005: read the proof-backed conformity report of a ticket, per criterion and domain."""
    import json as _json

    from . import conformance, meta

    u = _app(args)
    try:
        progress = meta.load_progress(u.store, args.ticket) or {}
        if not progress.get("conformance"):
            # Older ledgers predate the per-criterion rule: recompute from the stored facts,
            # never from a model. No task is run.
            progress = (meta.reconcile_ticket(u, args.ticket) or {}).get("progress") or {}
        summary = progress.get("conformance") or {}
        if args.json:
            print(_json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(conformance.render_markdown({"summary": summary}))
    finally:
        u.close()


def cmd_why(args) -> None:
    """ORCH-005: read-only explanation of the chosen pattern, agents, tools, steps and order."""
    from . import explain

    u = _app(args)
    try:
        out = explain.ticket_explanation(u.store, args.ticket, str(u.settings.home))
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
            return
        print(f"{out['title']} — {out['status']}")
        print(f"Pattern : {out['pattern']['id']} — {out['pattern']['why']}")
        for agent in out["agents"]:
            print(f"Agent : {agent['agent_id']} ({agent.get('profession') or 'sans profession'}, v{agent.get('revision')}, {agent.get('status')})")
        for step in out["steps"]:
            deps = ", ".join(step["depends_on"]) or "—"
            print(f"- [{step['status']}] {step['title']} | outil {step['capability']} | agent {step['agent_id'] or '—'} | après {deps}")
            print(f"  pourquoi : {step['why']}")
    finally:
        u.close()


def cmd_proof(args) -> None:
    """Emit one read-only proof dossier for a ticket (verification, evidence, costs, attempts)."""
    from . import proof

    u = _app(args)
    try:
        out = proof.ticket_proof(u.store, args.ticket, str(u.settings.home))
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
            return
        v = out.get("verification") or {}
        print(f"{out.get('title')} — {out.get('status')} — verified_done={v.get('verified_done')}")
        print(f"critères {v.get('criteria_required_satisfied')}/{v.get('criteria_required_total')}, "
              f"revue {v.get('review_decision')}, blocs {v.get('upheld_blocks')}")
        for warning in out.get("warnings") or []:
            print(f"- avertissement : {warning}")
        print(f"artefacts : {len(out.get('artifacts') or [])}, étapes : {len(out.get('steps') or [])}")
    finally:
        u.close()


def cmd_attempts(args) -> None:
    """ORCH-009: print the durable transcript of every attempt for a ticket."""
    from . import attempts

    u = _app(args)
    try:
        out = attempts.transcript(u.store, args.ticket, str(u.settings.home))
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
            return
        print(f"{out['attempt_count']} essai(s) sur {out['task_count']} tâche(s)")
        for row in out["attempts"]:
            tokens = int(row.get("prompt_tokens") or 0) + int(row.get("output_tokens") or 0)
            print(f"{row['task_title']} · essai {row['attempt']} · {row['status']} · {row['component_id']} · {tokens} tokens")
            if row.get("error"):
                print(f"  erreur : {str(row['error']).splitlines()[0][:300]}")
    finally:
        u.close()


def cmd_nano_setup(args) -> None:
    """Installe à part l'outil NVIDIA nanolize (dépôt épinglé, licence Apache vérifiée, roues seulement) et la compétence nano-coding."""
    from . import simplify, skill_docs

    u = _app(args)
    try:
        print(json.dumps(simplify.setup_tool(u.settings.home), ensure_ascii=False, indent=2))
        lib = skill_docs.library(u.settings.home)
        for name in ("nano-coding", "simplifier-un-projet"):
            src = Path(__file__).resolve().parents[2] / "examples" / "skills" / name / "SKILL.md"
            if src.exists() and not (lib / name / "SKILL.md").exists():
                (lib / name).mkdir(parents=True, exist_ok=True)
                (lib / name / "SKILL.md").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
                print(f"compétence {name} ajoutée à la bibliothèque")
    finally:
        u.close()


def cmd_simplify(args) -> None:
    """Mesurer, trier, simplifier (copie isolée + vérification NVIDIA), lister ou jeter les simplifications."""
    from . import simplify

    u = _app(args)
    home = u.settings.home
    try:
        if args.action == "measure":
            m = simplify.measure(args.path, home, args.scope or None)
            m.pop("per_file")
            print(json.dumps({**m, "interet": simplify.worth_it(m) or "aucun intérêt mesurable"}, ensure_ascii=False, indent=2))
        elif args.action == "triage":
            print(json.dumps(simplify.triage(args.path, home), ensure_ascii=False, indent=2))
        elif args.action == "lessons":
            print(json.dumps(simplify.lessons(home), ensure_ascii=False, indent=2))
        elif args.action == "discard":
            simplify.discard(home, args.path)
            print(f"{args.path} jetée")
        elif args.action == "open":
            job = simplify.open_job(home, args.path, args.scope, [simplify.parse_check(c) for c in args.check] or None)
            print(json.dumps({k: job[k] for k in ("id", "dir", "branch", "checks", "baseline_failed")}, ensure_ascii=False, indent=2) + f"\nÉcrire le candidat dans {job['dir']}/cand puis : usine simplify close {job['id']}")
        elif args.action == "close":
            print(simplify.render(simplify.close_job(home, args.path)))
    finally:
        u.close()


def cmd_skill_history(args) -> None:
    """SKILL-007: list, compare or roll back an approved skill without deleting its history."""
    from . import skill_docs

    u = _app(args)
    try:
        home = str(u.settings.home)
        if args.rollback is not None:
            doc = skill_docs.rollback(home, args.name, args.rollback, args.by)
            print(f"{doc.name}: version {doc.version} restaurée depuis {args.rollback}")
            return
        if args.compare:
            print(json.dumps(skill_docs.compare_versions(home, args.name, int(args.compare[0]), int(args.compare[1])), ensure_ascii=False, indent=2))
            return
        for doc in skill_docs.versions(home, args.name):
            print(f"v{doc.version} — {doc.description} — approved_by {doc.approved_by or '—'}")
    finally:
        u.close()


def cmd_config_history(args) -> None:
    """ORCH-010: inspect configuration revisions or compare one with the current usine.toml."""
    from . import config_revisions
    from .config import load as load_settings

    path = Path(load_settings(args.home).home) / "usine.toml"
    if args.compare:
        print(json.dumps(config_revisions.compare(path, args.compare), ensure_ascii=False, indent=2))
        return
    for row in config_revisions.history(path):
        print(f"{row['id']}  {row['at']}  {row['by']}  {row['reason']}  {row['sha256'][:12]}")


def cmd_config_snapshot(args) -> None:
    """ORCH-010: capture the current usine.toml, including budgets and project connector choices."""
    from . import config_revisions
    from .config import load as load_settings

    path = Path(load_settings(args.home).home) / "usine.toml"
    row = config_revisions.record(path, reason=args.reason or "snapshot manuel", by=args.by)
    print(f"{row['id']} enregistrée" if row else "configuration inchangée depuis la dernière révision")


def cmd_config_restore(args) -> None:
    from . import config_revisions
    from .config import load as load_settings

    path = Path(load_settings(args.home).home) / "usine.toml"
    out = config_revisions.restore(path, args.revision, by=args.by)
    print(f"{out['restored']} restaurée ; nouvelle révision {out['revision']['id'] if out['revision'] else 'inchangée'}")


def cmd_request(args) -> None:
    u = _app(args)
    try:
        ids = [u.artifacts.put_file(f"inputs/{Path(f).name}", f).id for f in args.attach or []]
        res = u.engine.create_request_and_intake(
            args.text,
            project_id=args.project,
            source="cli",
            attachments=ids,
            force=bool(getattr(args, "force", False)),
            priority=args.priority,
        )
        if res["duplicate"]:
            print(f"demande active identique : ticket {res['ticket'].id} (utilise --force pour en créer une autre)")
            return
        print(f"request {res['request'].id}\nticket  {res['ticket'].id}")
    finally:
        u.close()


def cmd_evolve(args) -> None:
    import tempfile

    from . import evolutif

    cible = Path(args.project)
    if cible.is_dir():
        root, project_id = cible, getattr(args, "into", None)
        u = _app(args) if project_id and not args.dry_run and not args.check else None
    else:
        u = _app(args)
        proj = next((p for p in u.settings.projects if p.id == args.project), None)
        if proj is None or not proj.root:
            u.close()
            print(f"projet {args.project!r} sans dossier racine dans usine.toml ([[projects]])", file=sys.stderr)
            raise SystemExit(2)
        root, project_id = Path(proj.root), proj.id
    try:
        g = evolutif.garde(root)
        print(f"garde-fou avant : {'vert' if g['ok'] else 'ROUGE'}")
        if args.check or not g["ok"]:
            if not g["ok"]:
                print(g["sortie"], file=sys.stderr)
            raise SystemExit(0 if g["ok"] else 1)
        if not args.text:
            print("texte de la demande manquant", file=sys.stderr)
            raise SystemExit(2)
        d = evolutif.demande(root, args.text, args.genre or "")
        if args.dry_run or u is None:
            print(f"[{d['genre']}]\n{d['texte']}\n\n{d['contexte']}")
            return
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "projet-evolutif.md"
            f.write_text(d["contexte"], encoding="utf-8")
            ids = [u.artifacts.put_file("inputs/projet-evolutif.md", str(f)).id]
        res = u.engine.create_request_and_intake(d["texte"], project_id=project_id, source="cli", attachments=ids, force=args.force, priority=args.priority)
        if res["duplicate"]:
            print(f"demande active identique : ticket {res['ticket'].id}")
            return
        print(f"ajout ({d['genre']}) : request {res['request'].id}\nticket  {res['ticket'].id}")
    finally:
        if u:
            u.close()


def cmd_ticket_new(args) -> None:
    u = _app(args)
    t = u.engine.create_ticket(args.title, request_id=args.request, project_id=args.project, goal=args.goal or "", priority=args.priority)
    if not args.draft:
        u.engine.activate(t.id)
    print(t.id)
    u.close()


def _parse_kv(items: list[str]) -> dict:
    out = {}
    for it in items or []:
        k, _, v = it.partition("=")
        try:
            out[k] = json.loads(v)
        except json.JSONDecodeError:
            out[k] = v
    return out


def cmd_task_add(args) -> None:
    u = _app(args)
    t = Task(
        ticket_id=args.ticket,
        title=args.title,
        capability=args.capability,
        depends_on=args.after or [],
        inputs=_parse_kv(args.input),
        params=_parse_kv(args.param),
        component_hint=args.hint,
        created_by="human",
    )
    u.engine.add_tasks(args.ticket, [t], created_by="human")
    print(t.id)
    u.close()


ICON = {
    "pending": "·",
    "ready": "○",
    "running": "▶",
    "waiting_decision": "?",
    "succeeded": "✓",
    "failed": "✗",
    "blocked": "⊘",
    "cancelled": "–",
}


def cmd_bench_roles(args) -> None:
    """15/12: the roles bench (role_bench.py). Pauses the code loops (PAUSE file, the current ticket ends first), waits while
    ComfyUI works, measures, unpauses (also when stopped)."""
    import json as _json
    import urllib.request

    from . import role_bench as RB

    settings = load(args.home)
    from . import pause as PM

    PM.set_global_home(settings.home)
    home = Path(settings.home)
    url = settings.ollama.url
    pause_files = [home / "repos" / p.id / "PAUSE" for p in settings.projects if (p.settings or {}).get("repo")]
    created = [f for f in pause_files if f.parent.is_dir() and not f.exists()]
    for f in created:
        f.write_text("banc des rôles " + time.strftime("%Y-%m-%d %H:%M"), encoding="utf-8")

    def say(m: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)

    def loops_paused() -> bool:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8765/api/overview", timeout=10) as r:
                code = _json.loads(r.read()).get("code") or []
        except Exception:
            return True  # no dashboard: nothing to wait for
        return all(not c.get("alive") or "pause" in str(c.get("phase", "")) for c in code)

    def wait_free() -> None:
        while True:
            why = RB.gpu_busy_reason(settings.host.comfy_url)
            if not why and loops_paused():
                return
            reason = why or "le ticket de code en cours se termine"
            say("carte graphique occupée, j'attends : " + reason)
            RB.progress_update(home, phase="waiting", why=reason)
            time.sleep(60)

    try:
        installed = None
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=10) as r:
                installed = {m["name"] for m in _json.loads(r.read()).get("models", [])}
        except Exception:
            pass
        roles = tuple(args.role) if args.role else RB.BENCH_ROLES
        n = RB.run(home, url, roles, args.model or None, args.vision or None, installed, say, wait_free)
        say(f"fini : {n} réponse(s) mesurée(s), dans {RB.results_file(home)}")
        for role in roles:
            b = RB.best(home, role)
            if b:
                say(f"meilleur pour {role} : {b.model} ({b.successes}/{b.trials}, {b.median_s} s, {b.note})")
    finally:
        for f in created:
            f.unlink(missing_ok=True)


def cmd_route(args) -> None:
    """15/12: which production line a request would take, without producing anything (no model, no GPU)."""
    from . import lines
    from .builtins.planner import load_recipes
    from .builtins.studio_media import list_workflows

    texts = args.text or [
        "génère une image de dragon",
        "génère une courte vidéo de 2min d'un wombat contre des extraterrestres",
        "enlève le fond de cette photo [image jointe]",
        "anime cette image [image jointe]",
        "fais une figurine 3D de ce personnage [image jointe]",
        "une figurine de wombat guerrier",
        "lance minimax_fl2v sur cette image [image jointe]",
        "ajoute un bouton dans le Studio qui génère une image",
    ]
    recipes, wfs = load_recipes(None), list_workflows()
    for text in texts:
        att = [{"name": "piece.png"}] if args.image or "[image jointe]" in text else []
        r = lines.choose(text.replace("[image jointe]", ""), att, recipes, wfs)
        print(f"« {text} »\n   -> {r.summary()}{'' if r.sure else '  [le modèle de planification décide]'}")


def cmd_mission(args) -> None:
    """Scheduled and recurring missions: they become ordinary tickets at the right time."""
    from . import missions

    u = _app(args)
    try:
        if args.sub == "add":
            m = missions.add(u.store, text=args.text, name=args.name or "", project_id=args.project, at=args.at or "", every_s=args.every or 0,
                             daily=args.daily or "", priority=args.priority, after=args.after or "", retries=args.retries, max_runs=args.max_runs)
            print(f"{m['id']}  prochaine : {m['next_at'] or '-'}  « {m['name']} »")
        elif args.sub == "list":
            for m in missions.lst(u.store):
                print(f"{m['id']}  [{'actif' if m['enabled'] else 'arrêté'}] prochaine {m['next_at'] or '-':32} lancées {m['runs']}  dernier ticket {m['last_ticket'] or '-'}  « {m['name']} »")
        elif args.sub == "pause":
            missions.update(u.store, args.mission, enabled=False)
        elif args.sub == "resume":
            missions.update(u.store, args.mission, enabled=True)
        elif args.sub == "remove":
            missions.remove(u.store, args.mission)
    except (ValueError, KeyError) as e:
        print(f"erreur : {e}")
    finally:
        u.close()


def cmd_mcp(args) -> None:
    """MCP servers already on the machine: list them (nothing is started) or connect one explicitly."""
    from . import mcp_discovery

    u = _app(args)
    try:
        if args.sub == "discover":
            for c in mcp_discovery.candidates(u.settings.home, u.registry):
                how = " ".join(c.get("command") or [c.get("url", "")])[:70]
                print(f"{c['id']:28} {'seul ok' if c['adoptable'] else 'explicite':9} {how}  ({c['why']})")
        else:
            info = mcp_discovery.connect(u.orchestrator, args.server)
            print(f"connecté : {info['id']} ({len(info['introspection'].get('tools', []))} outil(s))")
    except (ValueError, KeyError) as e:
        print(f"erreur : {e}")
    finally:
        u.close()


def cmd_state(args) -> None:
    """The pinned state of a mission, as a resumed agent or a compacted context would read it."""
    from . import mission_state

    u = _app(args)
    try:
        pack = mission_state.build(u.store, args.ticket)
        if args.json:
            print(json.dumps(pack, ensure_ascii=False, indent=1, default=str))
        else:
            text, lost = mission_state.render(pack, max_chars=args.chars)
            print(text + (f"\n[cut: {', '.join(lost)}]" if lost else ""))
    except KeyError:
        print(f"ticket {args.ticket} introuvable")
    finally:
        u.close()


def cmd_status(args) -> None:
    u = _app(args)
    tickets = [u.store.require(Ticket, args.ticket)] if args.ticket else u.store.find(Ticket, order="id DESC", limit=20)
    for t in tickets:
        print(f"{t.id}  [{t.status}] p{t.priority} r{t.revision}  {t.title}")
        for task in u.store.find(Task, ticket_id=t.id):
            print(f"   {ICON.get(task.status, ' ')} {task.id}  {task.capability:20} {task.title}  — {task.status_reason}")
    for d in u.store.find(Decision, status=DecisionStatus.OPEN):
        opts = " | ".join(f"{i}: {o.label}" for i, o in enumerate(d.options))
        print(f"? {d.id}  {d.question}  ({opts})")
    u.close()


def cmd_decide(args) -> None:
    u = _app(args)
    u.engine.answer_decision(args.decision, args.choice, text=args.text or "", by=args.by, source="cli")
    print("ok")
    u.close()


def cmd_events(args) -> None:
    u = _app(args)
    after = 0 if not args.follow else max(0, u.store.last_event_id() - 20)
    while True:
        for e in u.store.events(after=after, ticket_id=args.ticket):
            print(f"{e.id:>6} {e.ts:%H:%M:%S} {e.type:18} {e.summary}")
            after = e.id or after
        if not args.follow:
            break
        time.sleep(1)
    u.close()


def cmd_lineage(args) -> None:
    """Chain from any id (run, task, ticket, artifact) up to the need: run > step > story > epic > need."""
    u = _app(args)
    try:
        chain = u.engine.lineage(args.id)
    except KeyError as e:
        u.close()
        sys.exit(f"not found: {e.args[0] if e.args else args.id}")
    u.close()
    if args.json:
        print(json.dumps(chain, ensure_ascii=False, indent=2, default=str))
        return
    for n in reversed(chain):  # the need first, the given object last
        level = "need" if n["level"] == "request" else n["level"]
        extra = f"  ({n['role']}{', ' + n['model'] if n.get('model') and n['model'] != n['role'] else ''})" if n["level"] in ("step", "run") else ""
        status = f" [{n['status']}]" if n.get("status") else ""
        print(f"{level:8} {n['id']}{status}  {n['title']}{extra}")


def _print_tree(n: dict, indent: int = 0) -> None:
    pad = "  " * indent
    level = "need" if n["level"] == "request" else n["level"]
    print(f"{pad}{level} {n['id']} [{n.get('status') or '-'}]  {n['title']}")
    for s in n.get("steps", []):
        print(f"{pad}  step {s['id']} [{s.get('status') or '-'}] {s['role']}  {s['title']}  runs={s.get('runs', 0)}")
    for c in n.get("children", []):
        _print_tree(c, indent + 1)


def cmd_tree(args) -> None:
    """Request > epics > stories > steps, with the status of each node."""
    u = _app(args)
    try:
        root = u.engine.tree(args.request_id)
    except KeyError as e:
        u.close()
        sys.exit(f"not found: {e.args[0] if e.args else args.request_id}")
    u.close()
    if args.json:
        print(json.dumps(root, ensure_ascii=False, indent=2, default=str))
    else:
        _print_tree(root)


ALREADY_RUNNING = 3  # the launcher script stops instead of restarting
QUIT_REQUESTED = 4  # the owner chose "Quitter": the launcher script stops too (exit code 0 means "restart me", see repo/relaunch.py)
RESTART_REQUESTED = 42  # the owner chose "Redémarrer" on the dashboard: the launcher script starts the factory again at once, no 60 s wait


def _claim_machine(settings):
    """One factory loop per machine; its child processes die with it (old factory: port 47231 + job object)."""
    from .host import SingleInstance, bind_children

    lock = SingleInstance(settings.host.instance_port)
    if not lock.ok:
        print(
            f"another Usine loop is already running on this machine (port {settings.host.instance_port}): this one stops", file=sys.stderr
        )
        sys.exit(ALREADY_RUNNING)
    bind_children()
    return lock


def _startup_connection_check(u) -> None:
    """Check every project that has a contract once at start-up (connection.check_at_startup)."""
    if not u.settings.connection.check_at_startup:
        return
    from .connection import check_managed_projects

    try:
        for pid, st in check_managed_projects(u).items():
            first = st.first_failure
            print(f"project {pid}: {st.state}" + (f" ({first.name}: {first.detail})" if first else ""), file=sys.stderr)
    except Exception as e:  # never prevent the factory from starting
        print(f"project connection check failed: {e}", file=sys.stderr)


def cmd_run(args) -> None:
    u = _app(args)
    _lock = _claim_machine(u.settings)  # noqa: F841 (held for the life of the process)
    _startup_connection_check(u)
    try:
        if args.once:
            u.orchestrator.run_until_idle(args.timeout)
        else:
            print("orchestrator running, Ctrl+C to stop")
            u.orchestrator.run_forever(u.settings.poll_interval_s)
    except KeyboardInterrupt:
        pass
    finally:
        u.close()


def cmd_serve(args) -> None:
    from .web import serve

    settings = load(args.home)
    _lock = _claim_machine(settings) if not args.no_run and not args.demo else None  # noqa: F841
    serve(settings, host=args.host, port=args.port, orchestrate=not args.no_run, demo=args.demo)


def _repo_factory(args, project: str | None = None):
    from .host import GpuGate
    from .repo.factory import Factory

    settings = load(args.home)
    from . import pause as PM

    PM.set_global_home(settings.home)
    project = project or args.project
    proj = next((p for p in settings.projects if p.id == project), None)
    if proj is None or not proj.root:
        print(f"project {project!r} is not configured with a root folder in usine.toml ([[projects]])", file=sys.stderr)
        sys.exit(2)
    h = settings.host
    gate = GpuGate(settings.ollama.url, h.comfy_url if h.yield_to_studio else None, h.gpu_lease_dir)
    home = settings.home / "repos" / proj.id
    log = home / "notifications.log"

    def notify(text: str) -> None:
        print(text, flush=True)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text.replace("\n", "\n    ") + "\n")

    home.mkdir(parents=True, exist_ok=True)
    f = Factory(proj.root, home, proj.settings.get("repo") or {}, ollama_url=settings.ollama.url, gate=gate, notify=notify)

    def conf_loader() -> dict:
        p2 = next(p for p in load(args.home).projects if p.id == proj.id)
        return p2.settings.get("repo") or {}

    f.conf_loader = conf_loader

    def web_policy():
        from .websearch import WebPolicy

        w = load(args.home).websearch  # re-read at every use: the allowed sites can be edited while the loop runs
        return WebPolicy.from_config(w) if w.enabled else None

    f.web_policy = web_policy
    f.nom_projet = proj.name or proj.id
    return settings, f


def _projets_partages(settings, premier: str) -> list[str]:
    """12/12: the other projects that join the machine's single loop ([projects.settings.repo] boucle_partagee = true)"""
    return [p.id for p in settings.projects if p.id != premier and p.root and ((p.settings or {}).get("repo") or {}).get("boucle_partagee")]


def cmd_repo_run(args) -> None:
    import threading

    from .repo import loop, relaunch

    settings, f = _repo_factory(args)
    _lock = _claim_machine(settings)  # noqa: F841 (held for the life of the process)
    stop = threading.Event()
    tray = _start_tray(settings, f, stop) if not (args.ticket or args.once) else None
    autres = [] if (args.ticket or args.once) else [_repo_factory(args, pid)[1] for pid in _projets_partages(settings, args.project)]
    for g in [f, *autres]:
        loop.start_watchers(g, stop)
    f.discord(
        f"🏭 Usine locale démarrée ({time.strftime('%H:%M')}) — dev {' / '.join(f.conf['dev_modeles'])}, relecture {f.conf['relecteur_modele']}, design {f.conf['designer_modele']}"
    )
    try:
        if autres:  # 12/12: several projects, one loop (one GPU)
            loop.run_partage([f, *autres], when_empty=relaunch.when_empty, stop=stop)
        else:
            loop.run(f, ticket=args.ticket, once=args.once, when_empty=relaunch.when_empty, stop=stop)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        if tray is not None:
            tray.stop()


def _capability_notices_feed(settings):
    """What the Capability Engine installed, for the tray. Its own connection: the tray runs in its own thread."""
    from . import capability_notices
    from .store import Store

    def feed() -> list[tuple[str, str]]:
        store = Store(Path(settings.home) / "usine.db")
        try:
            return capability_notices.tray_feed(store)
        finally:
            store.close()

    return feed


def _start_tray(settings, f, stop):
    """Taskbar icon for the loop: present while the loop runs, Exit stops it like Ctrl+C. None when disabled or unavailable."""
    if not settings.host.tray:
        return None
    from .tray import Tray

    def status() -> str:
        by: dict[str, int] = {}
        for t in f.tickets():
            by[t.get("statut", "?")] = by.get(t.get("statut", "?"), 0) + 1
        shown = ", ".join(f"{n} {k}" for k, n in sorted(by.items()) if k in ("a_faire", "a_valider", "bloque"))
        return f"{f.state.get('ticket') or 'idle'} - {shown}" if shown else str(f.state.get("ticket") or "idle")

    tray = Tray(on_exit=stop.set, status=status, dashboard_url=f"http://{settings.web.host}:{settings.web.port}", name="Usine")
    tray.notices = _capability_notices_feed(settings)
    return tray if tray.start() else None


def cmd_repo_status(args) -> None:
    _, f = _repo_factory(args)
    by: dict[str, list[str]] = {}
    for t in f.tickets():
        by.setdefault(t.get("statut", "?"), []).append(t["id"] + (f" ({t.get('etat_final')})" if t.get("etat_final") else ""))
    for st, ids in sorted(by.items()):
        print(f"{st:10} {len(ids):3}  {', '.join(ids[-12:])}")
    print(f"tickets folder: {f.tk_dir}")


def cmd_repo_retro(args) -> None:
    from .repo import retro

    _, f = _repo_factory(args)
    print("\n".join(retro.run(f, args.heures, args.jours, args.sans_ia, args.sans_banc, args.sec)))


def cmd_repo_courbe(args) -> None:
    from .repo import courbe

    _, f = _repo_factory(args)
    print("\n".join(courbe.run(f)[1]))


def cmd_repo_banc(args) -> None:
    from .repo.bench import Bench

    _, f = _repo_factory(args)
    b = Bench(f, edit_format=args.edit_format)
    if bool(args.configs) == bool(args.modeles):
        sys.exit("donner --configs (banc_modeles.json) OU --modeles (ancien usage)")
    cfgs = (
        b.charger_configs([x.strip() for x in args.configs.split(",")])
        if args.configs
        else [b.config_par_defaut(x.strip(), args.delai) for x in args.modeles.split(",")]
    )
    tickets = [x.strip() for x in (args.tickets or ",".join(b.cas)).split(",") if x.strip()]
    b.run(cfgs, tickets, args.essais, args.sans_pause)


def cmd_repo_mutations(args) -> None:
    from .repo import mutations

    _, f = _repo_factory(args)
    ok, md = mutations.run(f)
    print(md)
    sys.exit(0 if ok else 1)


def _repo_projects(settings) -> list[str]:
    """Every project that has a ticket loop on a git repository, in configuration order (the shared loop handles them all)."""
    return [p.id for p in settings.projects if p.root and ((p.settings or {}).get("repo") or {})]


def cmd_start(args) -> None:
    """One process for the whole factory: the dashboard, the platform orchestrator, the ticket loop of every project and the
    taskbar icon. One lock for the machine. Closing it (icon > Quitter, or Ctrl+C) stops everything."""
    import threading
    import webbrowser

    from .repo import loop, relaunch
    from .web import serve

    settings = load(args.home)
    from . import pause as PM
    from .host import set_code_hold_file

    PM.set_global_home(getattr(settings, "home", None))
    set_code_hold_file(Path(settings.home) / "CARTE_CODE_ARRETEE" if getattr(settings, "home", None) else None)
    _lock = _claim_machine(settings)  # noqa: F841 (held for the life of the process)
    stop = threading.Event()
    home = getattr(settings, "home", None)  # minimal settings in tests have no home: the guard file is optional
    if home:
        (Path(home) / "arret_voulu").unlink(missing_ok=True)  # started: the next stop that nobody asked for must be relaunched by the guard
    host, port = args.host or settings.web.host, args.port or settings.web.port
    url = f"http://{host}:{port}"

    ids = [] if args.no_loop else _repo_projects(settings)
    factories = []
    for pid in ids:
        ns = argparse.Namespace(home=args.home, project=pid)
        factories.append(_repo_factory(ns, pid)[1])

    def status() -> str:
        parts = []
        for fac in factories:
            by: dict[str, int] = {}
            for t in fac.tickets():
                by[t.get("statut", "?")] = by.get(t.get("statut", "?"), 0) + 1
            shown = ", ".join(f"{n} {k}" for k, n in sorted(by.items()) if k in ("a_faire", "a_valider", "bloque"))
            parts.append(f"{fac.nom_projet}: {fac.state.get('ticket') or 'idle'}" + (f" ({shown})" if shown else ""))
        return " | ".join(parts) or "dashboard only"

    quit_asked = threading.Event()  # set only by the icon's "Quitter" (or Ctrl+C), never by the loop ending on its own
    restart_asked = threading.Event()  # set only by the dashboard's "Redémarrer" button

    def ask_quit() -> None:
        quit_asked.set()
        stop.set()

    def ask_restart() -> None:
        restart_asked.set()
        stop.set()
        # the ticket in progress is interrupted by the exit: its copy would stay locked, so unlock every copy now. The next start also
        # does it (unlock_stale_copies), this is the second belt for a restart that is not followed by a clean start.
        try:
            from .repo.workspace import unlock_stale_copies

            for fac in factories:
                unlock_stale_copies(fac, spare_current=False)  # even the ticket in progress: the process is about to exit
        except Exception:
            pass

    tray = None
    if settings.host.tray:
        from .tray import Tray

        tray = Tray(on_exit=ask_quit, status=status, dashboard_url=url, name="Usine")
        tray.notices = _capability_notices_feed(settings)
        tray.start()

    if factories:
        from .repo.workspace import unlock_stale_copies

        for fac in factories:
            unlock_stale_copies(fac)  # 13/12: copies locked by a process that died (loop crash, restart) must not outlive it
            loop.start_watchers(fac, stop)
        first, others = factories[0], factories[1:]

        def run_loop() -> None:
            try:
                if others:
                    loop.run_partage([first, *others], when_empty=relaunch.when_empty, stop=stop)
                else:
                    loop.run(first, ticket=None, once=False, when_empty=relaunch.when_empty, stop=stop)
            finally:
                stop.set()  # the loop ended (error or stop): bring the rest down too

        threading.Thread(target=run_loop, name="ticket-loop", daemon=True).start()

    if not args.no_browser:
        # 16/12 (the owner: two dashboard tabs): after a restart the tab already open reconnects by itself; open one only if none did
        def open_dashboard() -> None:
            from .web import dashboard_open

            if not dashboard_open(Path(settings.home)):
                webbrowser.open(url)

        threading.Timer(30, open_dashboard).start()
    try:
        serve(settings, host=host, port=port, orchestrate=not args.no_orchestrator, stop=stop, restart=ask_restart)
    except KeyboardInterrupt:
        quit_asked.set()
    finally:
        stop.set()
        if tray is not None:
            tray.stop()
    if quit_asked.is_set():
        if home:
            (Path(home) / "arret_voulu").write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")  # the guard (scripts\usine-garde.ps1) does not relaunch
        sys.exit(QUIT_REQUESTED)
    if restart_asked.is_set():
        sys.exit(RESTART_REQUESTED)


def cmd_agent_profile(args) -> None:
    """Versioned, evidence-based agent profiles; a proposal can never set mastery."""
    from . import agent_profiles

    home = load(args.home).home
    sub = args.sub
    if sub == "list":
        for profile in agent_profiles.list_profiles(home):
            print(f"{profile['agent_id']:28} v{profile['revision']:<4} {profile['status']:12} {profile['profession']['title']}")
        return
    if sub == "create":
        profile = agent_profiles.create_initial(
            home, args.agent_id, profession_id=args.profession_id, title=args.title, mandate=args.mandate,
            specialties=args.specialty, required_capabilities=args.capability,
        )
        print(f"created {profile['agent_id']} v{profile['revision']} ({profile['status']})")
        return
    if sub == "show":
        print(json.dumps(agent_profiles.load_profile(home, args.agent_id), ensure_ascii=False, indent=2))
        return
    if sub == "history":
        for revision in agent_profiles.history(home, args.agent_id):
            print(f"v{revision['revision']:<4} {revision['status']:12} {revision['change'].get('kind', ''):16} {revision['change'].get('summary', '')}")
        return
    if sub == "propose":
        payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
        methods = payload.get("methods", []) if isinstance(payload, dict) else payload
        profile = agent_profiles.propose_methods(
            home, args.agent_id, methods, source_ticket_id=args.from_ticket, proposed_by=args.by,
        )
        print(f"proposal recorded in v{profile['revision']} ({profile['status']}); the model cannot set mastery")
        return
    if sub == "record":
        u = _app(args)
        try:
            observation = agent_profiles.observe_ticket(u, args.ticket)
        finally:
            u.close()
        result = agent_profiles.record_mission(home, args.agent_id, observation)
        if result["changed"] and not result["used_methods"]:
            proposed = agent_profiles.propose_from_observation(home, args.agent_id, observation)
            if proposed is not None:
                result = {**result, "profile": proposed}
                print("one hypothesis method was derived from the observed success")
        profile = result["profile"]
        print(f"{profile['agent_id']} v{profile['revision']} ({profile['status']}); promoted: {result['promoted'] or 'none'}")
        return
    if sub == "refresh":
        u = _app(args)
        try:
            observation = agent_profiles.observe_ticket(u, args.ticket)
        finally:
            u.close()
        profile = agent_profiles.refresh_mission(home, args.agent_id, observation)
        if profile is None:
            print("no observed mission for this ticket")
            return
        print(f"{profile['agent_id']} v{profile['revision']}: mission evidence refreshed")
        return
    if sub == "attach":
        u = _app(args)
        try:
            task_ids = agent_profiles.assign_ticket(home, u.store, args.ticket, args.agent_id, training=args.training)
        finally:
            u.close()
        print(f"{len(task_ids)} task(s) attached to {args.agent_id}" + (" (training mode)" if args.training else ""))
        return
    if sub == "rollback":
        profile = agent_profiles.rollback(home, args.agent_id, args.revision, by=args.by, reason=args.reason)
        print(f"restored as v{profile['revision']} ({profile['status']}); history kept")
        return
    if sub == "brief":
        print(agent_profiles.planner_block(home, args.agent_id, include_experimental=args.training))
        return


def cmd_agents(args) -> None:
    """Agents créés et administrés par l'Usine à partir du registre réel."""
    from . import agent_roster, equipe

    u = _app(args)
    try:
        home = u.settings.home
        if args.sub == "sync":
            created = agent_roster.ensure_roster(home, u.registry)
            if not created:
                print("aucun nouvel agent créé (roster déjà à jour)")
                return
            for row in created:
                gaps = ", ".join(row.get("gaps") or []) or "aucun"
                print(
                    f"created {row['agent_id']} [{row['profession_id']}] "
                    f"capabilities: {', '.join(row.get('capabilities') or [])}; gaps: {gaps}"
                )
            print(f"{len(created)} agent(s) créé(s)")
            return
        if args.sub == "review":
            apply = bool(getattr(args, "apply", False))
            decisions = agent_roster.review_roster(home, u.store, apply=apply)
            if not decisions:
                print("aucune décision : aucune preuve ne déclenche de règle")
                return
            for decision in decisions:
                state = "appliquée" if decision.get("applied") else "proposition (dry-run)"
                print(f"{decision['action']} {decision['agent_id']} — {state} — {decision['summary']}")
                print(
                    f"  preuves tickets={decision.get('evidence_ticket_ids') or []} "
                    f"taches={decision.get('evidence_task_ids') or []}"
                )
                if decision.get("applied"):
                    print(
                        f"  révision {decision.get('revision_before')} -> {decision.get('revision')} "
                        f"(statut {decision.get('status_after')})"
                )
            if not apply:
                print("dry-run par défaut : relancer avec --apply pour appliquer")
            return
        if args.sub == "validators":
            rows = equipe.validator_coverage(home, u.store, u.registry)
            if not rows:
                print("aucune capacité dans le registre")
                return
            headers = ("capacité", "classe", "tâches réussies", "validées", "non validées")
            widths = [len(headers[0]), len(headers[1]), len(headers[2]), len(headers[3]), len(headers[4])]
            for row in rows:
                values = (
                    str(row["capability"]), str(row["classification"]),
                    str(row["tasks_succeeded"]), str(row["tasks_validated"]),
                    str(row["tasks_unvalidated"]),
                )
                for index, value in enumerate(values):
                    widths[index] = max(widths[index], len(value))
            print("  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)))
            print("  ".join("-" * width for width in widths))
            for row in rows:
                values = (
                    str(row["capability"]), str(row["classification"]),
                    str(row["tasks_succeeded"]), str(row["tasks_validated"]),
                    str(row["tasks_unvalidated"]),
                )
                print("  ".join(value.ljust(widths[index]) for index, value in enumerate(values)))
            return
        if args.sub == "experts":
            if bool(getattr(args, "merge", False)):
                apply = bool(getattr(args, "apply", False))
                merges = agent_roster.merge_expert_profiles(home, apply=apply)
                if not merges:
                    print("aucune fiche d'expert active à fusionner")
                for retitle in agent_roster.retitle_expert_canonicals(home, apply=apply):
                    state = f"retitrée (v{retitle.get('revision')})" if retitle["applied"] else "proposition (dry-run)"
                    print(f"titre {retitle['agent_id']}: « {retitle['before']} » -> « {retitle['after']} » — {state}")
                if not merges:
                    return
                for merge in merges:
                    print(
                        f"groupe {merge['key']}: {merge['before']} fiche(s) avant -> "
                        f"{merge['after']} fiche(s) après — canonique {merge['canonical_id']} "
                        f"({merge['canonical_label']})"
                    )
                    if merge.get("aliases"):
                        print("  alias ajoutés : " + ", ".join(merge["aliases"]))
                    for duplicate in merge.get("duplicates") or []:
                        state = (
                            f"retirée (v{duplicate.get('revision')})"
                            if merge.get("applied") else "proposition (dry-run)"
                        )
                        print(
                            f"  doublon {duplicate['agent_id']} ({duplicate['label']}) — "
                            f"{state} — {duplicate['summary']}"
                        )
                if not apply:
                    print("dry-run par défaut : relancer avec --merge --apply pour appliquer")
                else:
                    print("fusion appliquée : aucune fiche supprimée, historique conservé")
                return
            rules, _rules_source = equipe.load_rules(home)
            label_counts: dict[str, int] = {}
            label_focus: dict[str, dict[str, int]] = {}
            for task in u.store.find(Task):
                if str(getattr(task, "capability", "") or "") != "review.expert":
                    continue
                params = task.params if isinstance(task.params, dict) else {}
                expert = params.get("expert") if isinstance(params.get("expert"), dict) else {}
                raw_label = " ".join(str(expert.get("name") or "").split())
                if not agent_roster.expert_domain_key(raw_label):
                    continue
                label_counts[raw_label] = label_counts.get(raw_label, 0) + 1
                focus = " ".join(str(expert.get("focus") or "").split())
                if focus:
                    focus_bucket = label_focus.setdefault(raw_label, {})
                    focus_bucket[focus] = focus_bucket.get(focus, 0) + 1
            if not label_counts:
                print("aucune tâche review.expert avec un domaine nommé")
                return
            min_tasks = max(0, int(getattr(args, "min_tasks", 3)))
            apply = bool(getattr(args, "apply", False))
            rows = []
            for group in agent_roster.group_expert_labels(label_counts, rules):
                members = group["members"]
                label = str(group["canonical_label"])
                focus_counts: dict[str, int] = {}
                for member_label, _count in members:
                    for value, count in (label_focus.get(str(member_label)) or {}).items():
                        focus_counts[value] = focus_counts.get(value, 0) + int(count)
                focus = (
                    sorted(focus_counts.items(), key=lambda item: (-item[1], item[0]))[0][0]
                    if focus_counts else ""
                )
                key = agent_roster.expert_domain_key(label, home) or group["key"]
                rows.append({
                    "key": key, "label": label, "focus": focus,
                    "tasks": sum(int(count) for _member, count in members),
                })
            rows.sort(key=lambda row: (-row["tasks"], row["key"]))
            for row in rows:
                existing = agent_roster.find_expert_profile(home, row["key"])
                status = f"fiche {existing['agent_id']}" if existing else "fiche absente"
                print(f"{row['key']}: {row['tasks']} tâche(s) — {row['label']} — {status}")
                if apply and not getattr(args, "merge", False) and row["tasks"] >= min_tasks and existing is None:
                    profile = agent_roster.ensure_expert(home, row["label"], row["focus"])
                    if profile:
                        print(f"  créée: {profile['agent_id']} (v{profile['revision']})")
            if not apply:
                print(f"dry-run par défaut (seuil {min_tasks}) : relancer avec --apply pour créer les fiches")
            else:
                print(f"seuil {min_tasks} : aucune tâche existante modifiée")
            return
    finally:
        u.close()


def cmd_team(args) -> None:
    """Choix d'équipe en lecture seule (dry-run) : stratégie, équipe, difficulté, lacunes, scores."""
    from . import patterns, team_selection

    u = _app(args)
    try:
        explicit = str(getattr(args, "explicit", "") or "")
        before = patterns.choose(args.request)
        result = team_selection.choose_team(
            args.request,
            explicit=explicit,
            registry=u.registry,
            home=u.settings.home,
            store=u.store,
        )
        print(f"stratégie avant (patterns.choose) : {before}")
        print(f"stratégie choisie : {result['pattern']}")
        if result["pattern"] in patterns.PATTERNS:
            print(f"  {patterns.PATTERNS[result['pattern']]['title']} — {patterns.PATTERNS[result['pattern']]['summary']}")
        difficulty = result.get("difficulty") or {}
        print(
            f"difficulté : {difficulty.get('level', '?')} "
            f"({float(difficulty.get('score') or 0.0):.2f})"
        )
        for factor in difficulty.get("factors") or []:
            print(f"  - {factor}")
        team = result.get("team") or []
        print("équipe :" if team else "équipe : aucune")
        for member in team:
            print(
                f"  - {member.get('name', '')} [{member.get('agent_id', '')}] "
                f"{member.get('role', '')} : {member.get('why', '')}"
            )
        gaps = result.get("gaps") or []
        print("lacunes de capacité : " + (", ".join(gaps) if gaps else "aucune"))
        print("scores :")
        for name, row in (result.get("scores") or {}).items():
            score = float(row.get("score") or 0.0) if isinstance(row, dict) else float(row or 0.0)
            detail = str(row.get("detail") or "") if isinstance(row, dict) else ""
            print(f"  - {name}: {score:.3f} — {detail}")
        print(f"pourquoi : {result.get('why', '')}")
        if result.get("fallback"):
            print("repli sûr : oui (patterns.choose inchangé)")
    finally:
        u.close()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="usine", description="Local-first production orchestrator")
    p.add_argument("--home", help="home folder (default: $USINE_HOME or ~/.usine)")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init").set_defaults(fn=cmd_init)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("components")
    s.add_argument("--check", action="store_true")
    s.set_defaults(fn=cmd_components)

    sub.add_parser("skills", help="what the factory can do, who does it, what is lacking").set_defaults(fn=cmd_skills)
    s = sub.add_parser("research", help="research a tool, library or model on GitHub / Hugging Face / PyPI: sourced comparison, licenses read")
    s.add_argument("need", help="short generic description of the tool wanted (never project text)")
    s.add_argument("--capability", default="")
    s.add_argument("--name", action="append", help="a PyPI package name worth checking (repeatable)")
    s.add_argument("--language", default="")
    s.add_argument("--kind", action="append", choices=["github", "huggingface", "pypi"])
    s.add_argument("--pipeline", default="", help="Hugging Face task, e.g. image-to-3d")
    s.add_argument("--limit", type=int, default=5)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_research)
    s = sub.add_parser("capabilities", help="Capability Engine: resolve a request, skill registry, acquisition")
    cs = s.add_subparsers(dest="sub", required=True)
    c = cs.add_parser("resolve", help="the capabilities a request needs and the real state of each")
    c.add_argument("request")
    c.add_argument("--json", action="store_true")
    c = cs.add_parser("search", help="tool search: the few capability contracts a goal needs (MCP, Ollama, ComfyUI, native)")
    c.add_argument("query")
    c.add_argument("--limit", type=int, default=5)
    c.add_argument("--all", action="store_true", help="also unavailable capabilities")
    c.add_argument("--json", action="store_true")
    c = cs.add_parser("contract", help="the normalised contract of one capability")
    c.add_argument("name")
    cs.add_parser("registry", help="skills acquired by the engine: state, versions, reliability, production results")
    c = cs.add_parser("acquire", help="research, install in a sandbox, test and register a missing capability now")
    c.add_argument("capability")
    c.add_argument("--exclude", action="append", help="a package not to use")
    cs.add_parser("jobs", help="queued, running and finished acquisitions")
    cs.add_parser("notices", help="what the engine installed on its own, and why")
    c = cs.add_parser("undo", help="take one acquisition back (notice id); the library is not installed again on its own")
    c.add_argument("notice")
    c = cs.add_parser("allow", help="let the engine install a library again after an undo")
    c.add_argument("capability")
    c.add_argument("package")
    s.set_defaults(fn=cmd_capabilities)
    s = sub.add_parser("state", help="the pinned state of a mission (goal, constraints, decisions, graph, results, artifacts, next steps, resume)")
    s.add_argument("ticket")
    s.add_argument("--chars", type=int, default=6000)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_state)
    s = sub.add_parser("mcp", help="MCP servers already configured on this machine")
    mc = s.add_subparsers(dest="sub", required=True)
    mc.add_parser("discover", help="list the servers found in known config files (nothing is started)")
    mc.add_parser("connect", help="connect one explicitly (id or name from discover)").add_argument("server")
    s.set_defaults(fn=cmd_mcp)
    s = sub.add_parser("mission", help="scheduled and recurring missions (ordinary tickets fired by the clock)")
    ms = s.add_subparsers(dest="sub", required=True)
    c = ms.add_parser("add", help="schedule a mission")
    c.add_argument("text")
    c.add_argument("--name")
    c.add_argument("--project")
    c.add_argument("--at", help="ISO date/time, e.g. 2026-12-26T08:30 (local time)")
    c.add_argument("--every", type=int, help="repeat every N seconds (60 minimum)")
    c.add_argument("--daily", help="every day at HH:MM (local time)")
    c.add_argument("--priority", type=int, default=5)
    c.add_argument("--after", help="mission id that must have delivered first")
    c.add_argument("--retries", type=int, default=1)
    c.add_argument("--max-runs", type=int, default=0)
    ms.add_parser("list")
    for n in ("pause", "resume", "remove"):
        ms.add_parser(n).add_argument("mission")
    s.set_defaults(fn=cmd_mission)
    s = sub.add_parser("reconcile", help="re-read a ticket's Blueprint and recompute its Goal/Progress Ledger without running tasks")
    s.add_argument("ticket")
    s.set_defaults(fn=cmd_reconcile)
    s = sub.add_parser("conformance", help="proof-backed conformity per criterion and requirement domain (PLAN-005)")
    s.add_argument("ticket")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_conformance)
    s = sub.add_parser("why", help="explain the orchestration decisions for a ticket from its recorded evidence")
    s.add_argument("ticket")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_why)
    s = sub.add_parser("proof", help="read-only evidence dossier for a ticket")
    s.add_argument("ticket")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_proof)
    s = sub.add_parser("attempts", help="durable transcript of attempts for a ticket")
    s.add_argument("ticket")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_attempts)
    s = sub.add_parser("nano-setup", help="install NVIDIA nanolize (pinned, Apache-2.0, own virtualenv) and the nano-coding skills")
    s.set_defaults(fn=cmd_nano_setup)
    s = sub.add_parser("simplify", help="measure, triage, open/close or discard a code simplification (isolated copy, NVIDIA verification)")
    s.add_argument("action", choices=["measure", "triage", "lessons", "open", "close", "discard"])
    s.add_argument("path", nargs="?", default=".", help="folder (measure, triage, open) or job id (close, discard)")
    s.add_argument("--scope", action="append", default=[], help="file glob relative to the folder; repeatable")
    s.add_argument("--check", action="append", default=[], help='explicit check command, "python" = the factory interpreter; repeatable')
    s.set_defaults(fn=cmd_simplify)
    s = sub.add_parser("skill-history", help="list, compare or roll back versions of an approved skill")
    s.add_argument("name")
    s.add_argument("--compare", nargs=2, type=int, metavar=("FROM", "TO"))
    s.add_argument("--rollback", type=int)
    s.add_argument("--by", default="owner")
    s.set_defaults(fn=cmd_skill_history)
    s = sub.add_parser("config-history", help="inspect or compare revisions of usine.toml")
    s.add_argument("--compare")
    s.set_defaults(fn=cmd_config_history)
    s = sub.add_parser("config-snapshot", help="archive the current usine.toml (budgets, models, project connector choices)")
    s.add_argument("--reason", default="snapshot manuel")
    s.add_argument("--by", default="owner")
    s.set_defaults(fn=cmd_config_snapshot)
    s = sub.add_parser("config-restore", help="restore an archived usine.toml revision")
    s.add_argument("revision")
    s.add_argument("--by", default="owner")
    s.set_defaults(fn=cmd_config_restore)
    s = sub.add_parser("metrics", help="read-only production measures; --out writes data for GitHub")
    s.add_argument("--json", action="store_true", help="print the full JSON report instead of Markdown")
    s.add_argument("--days", type=int, default=None, help="only tickets created in the last N days")
    s.add_argument("--out", help="write latest.json, latest.md and snapshots/YYYY-MM-DD.json in this folder")
    s.set_defaults(fn=cmd_metrics)
    s = sub.add_parser("experience", help="orchestrator craft: consolidate graded missions into methods, or roll back to an earlier version")
    s.add_argument("action", choices=["consolidate", "rollback"])
    s.add_argument("version", nargs="?", help="rollback: the version to bring back")
    s.add_argument("--reason", default="")
    s.set_defaults(fn=cmd_experience)
    s = sub.add_parser("skill-source", help="discover an MCP server as a way to get skills (the owner is asked before it is added)")
    s.add_argument("id")
    s.add_argument("--title")
    s.add_argument("--give", action="append", required=True, metavar="SKILL=TOOL")
    s.add_argument("--run", nargs=argparse.REMAINDER, required=True, help="last option: the command that starts the server")
    s.set_defaults(fn=cmd_skill_source)

    pj = sub.add_parser("project").add_subparsers(dest="sub", required=True)
    s = pj.add_parser("check", help="check the application contract (MCP server, capabilities, root)")
    s.add_argument("project", nargs="?")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_project_check)

    mt = sub.add_parser("method", help="method lab: question how a delivered result was made, try another way on a copy, keep what is proved").add_subparsers(dest="sub", required=True)
    s = mt.add_parser("reflect", help="observe, diagnose, try one experiment, measure, keep (the delivery is never modified)")
    s.add_argument("ticket")
    s.add_argument("--steps", type=int, default=5, help="programs the experiment may run at most")
    s.add_argument("--experiments", type=int, default=1, help="candidate experiments to compare (1-3)")
    s.add_argument("--model", default="qwen3-coder:30b")
    s.add_argument("--vision-model", default="qwen3-vl:8b-instruct")
    s.add_argument("--catalogue", action="store_true", help="give the diagnosis the skills the factory really has")
    s.add_argument("--out", help="folder for the trial (default: <home>/method_lab/<ticket>)")
    s.set_defaults(fn=cmd_method)
    s = mt.add_parser("list", help="methods tried, adopted, refuted or revoked")
    s.set_defaults(fn=cmd_method)
    s = mt.add_parser("revoke", help="stop offering an adopted method to the planner")
    s.add_argument("id")
    s.add_argument("--why", default="")
    s.set_defaults(fn=cmd_method)
    s = sub.add_parser("request")
    s.add_argument("text")
    s.add_argument("-p", "--project")
    s.add_argument("-a", "--attach", action="append", help="file to attach (repeatable)")
    s.add_argument("--priority", type=int, default=5)
    s.add_argument("--force", action="store_true", help="créer même si une demande active identique existe")
    s.set_defaults(fn=cmd_request)

    s = sub.add_parser("evolve", help="extend a delivered project (usine-projet.json) from a plain request, guard-checked")
    s.add_argument("project", help="project id from usine.toml, or a folder holding usine-projet.json")
    s.add_argument("text", nargs="?", default="")
    s.add_argument("--genre", help="kind of addition declared in the manifest (default: guessed from the text)")
    s.add_argument("--into", help="factory project id to file the request under when PROJECT is a folder")
    s.add_argument("--check", action="store_true", help="only run the project's guard")
    s.add_argument("--dry-run", action="store_true", help="print the request and context without sending")
    s.add_argument("--priority", type=int, default=5)
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_evolve)

    tk = sub.add_parser("ticket").add_subparsers(dest="sub", required=True)
    s = tk.add_parser("new")
    s.add_argument("title")
    s.add_argument("--request")
    s.add_argument("-p", "--project")
    s.add_argument("--goal")
    s.add_argument("--priority", type=int, default=5)
    s.add_argument("--draft", action="store_true")
    s.set_defaults(fn=cmd_ticket_new)

    ts = sub.add_parser("task").add_subparsers(dest="sub", required=True)
    s = ts.add_parser("add")
    s.add_argument("ticket")
    s.add_argument("capability")
    s.add_argument("title")
    s.add_argument("--after", action="append")
    s.add_argument("--input", action="append", help="key=value (value parsed as JSON when possible)")
    s.add_argument("--param", action="append")
    s.add_argument("--hint")
    s.set_defaults(fn=cmd_task_add)

    s = sub.add_parser("bench-roles", help="measure the installed models on every role (pauses the code loops while it runs)")
    s.add_argument("--role", action="append", help="only this role (repeatable)")
    s.add_argument("--model", action="append", help="only this text model (repeatable)")
    s.add_argument("--vision", action="append", help="only this vision model (repeatable)")
    s.set_defaults(fn=cmd_bench_roles)
    s = sub.add_parser("route", help="which production line requests would take (nothing is produced)")
    s.add_argument("text", nargs="*")
    s.add_argument("--image", action="store_true", help="as if an image were attached")
    s.set_defaults(fn=cmd_route)
    s = sub.add_parser("status")
    s.add_argument("ticket", nargs="?")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("decide")
    s.add_argument("decision")
    s.add_argument("choice", type=int, nargs="?")
    s.add_argument("--text")
    s.add_argument("--by", default="human")
    s.set_defaults(fn=cmd_decide)

    s = sub.add_parser("events")
    s.add_argument("-f", "--follow", action="store_true")
    s.add_argument("--ticket")
    s.set_defaults(fn=cmd_events)

    s = sub.add_parser("lineage", help="walk up from a run, task, ticket or artifact to the initial need")
    s.add_argument("id")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_lineage)

    s = sub.add_parser("tree", help="the whole tree of a request: epic, stories, steps, with statuses")
    s.add_argument("request_id")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_tree)

    s = sub.add_parser("run")
    s.add_argument("--once", action="store_true")
    s.add_argument("--timeout", type=float, default=3600)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("serve")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--no-run", action="store_true", help="dashboard only, no orchestrator")
    s.add_argument("--demo", action="store_true", help="add simulated components and a sample ticket")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("start", help="the whole factory in one process: dashboard, orchestrator, every project's ticket loop, taskbar icon")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--no-browser", action="store_true", help="do not open the dashboard in the browser at start-up")
    s.add_argument("--no-loop", action="store_true", help="no repository ticket loop (dashboard and platform orchestrator only)")
    s.add_argument("--no-orchestrator", action="store_true", help="no platform orchestrator")
    s.set_defaults(fn=cmd_start)

    rp = sub.add_parser("repo").add_subparsers(dest="sub", required=True)
    s = rp.add_parser("run")
    s.add_argument("project")
    s.add_argument("--ticket")
    s.add_argument("--once", action="store_true")
    s.set_defaults(fn=cmd_repo_run)
    s = rp.add_parser("status")
    s.add_argument("project")
    s.set_defaults(fn=cmd_repo_status)
    s = rp.add_parser("mutations")
    s.add_argument("project")
    s.set_defaults(fn=cmd_repo_mutations)
    s = rp.add_parser("retro", help="nightly retrospective (findings, closed-list settings, report to the supervision)")
    s.add_argument("project")
    s.add_argument("--heures", type=int, default=24)
    s.add_argument("--jours", type=int, default=7)
    s.add_argument("--sans-ia", action="store_true")
    s.add_argument("--sans-banc", action="store_true")
    s.add_argument("--sec", action="store_true", help="reports only: no setting changed, no notification")
    s.set_defaults(fn=cmd_repo_retro)
    s = rp.add_parser("banc", help="model bench: replays delivered tickets on each model configuration")
    s.add_argument("project")
    s.add_argument("--configs")
    s.add_argument("--modeles")
    s.add_argument("--tickets")
    s.add_argument("--essais", type=int, default=1)
    s.add_argument("--delai", type=int, default=900)
    s.add_argument("--sans-pause", action="store_true")
    s.add_argument("--edit-format", choices=["diff", "whole", "udiff", "diff-fenced"], default=None)
    s.set_defaults(fn=cmd_repo_banc)
    s = rp.add_parser("courbe", help="learning curve: who finished each ticket")
    s.add_argument("project")
    s.set_defaults(fn=cmd_repo_courbe)

    ap = sub.add_parser("agent-profile", help="versioned evidence-based agent profiles")
    asp = ap.add_subparsers(dest="sub", required=True)
    s = asp.add_parser("list")
    s.set_defaults(fn=cmd_agent_profile)
    s = asp.add_parser("create")
    s.add_argument("agent_id")
    s.add_argument("--profession-id", default="")
    s.add_argument("--title", required=True)
    s.add_argument("--mandate", required=True)
    s.add_argument("--specialty", action="append", default=[])
    s.add_argument("--capability", action="append", default=[])
    s.set_defaults(fn=cmd_agent_profile)
    for name in ("show", "history", "brief"):
        s = asp.add_parser(name)
        s.add_argument("agent_id")
        if name == "brief":
            s.add_argument("--training", action="store_true")
        s.set_defaults(fn=cmd_agent_profile)
    s = asp.add_parser("propose")
    s.add_argument("agent_id")
    s.add_argument("--file", required=True, help="JSON list of proposed methods, or {\"methods\": [...]}")
    s.add_argument("--from-ticket", default="")
    s.add_argument("--by", default="model")
    s.set_defaults(fn=cmd_agent_profile)
    s = asp.add_parser("record")
    s.add_argument("agent_id")
    s.add_argument("ticket")
    s.set_defaults(fn=cmd_agent_profile)
    s = asp.add_parser("refresh", help="refresh the stored evidence of an observed mission (no mastery change)")
    s.add_argument("agent_id")
    s.add_argument("ticket")
    s.set_defaults(fn=cmd_agent_profile)
    s = asp.add_parser("attach", help="attach a ticket's tasks to an agent profile (before launch or before a retry)")
    s.add_argument("agent_id")
    s.add_argument("ticket")
    s.add_argument("--training", action="store_true", help="also show hypothesis/experimented methods to the Planner")
    s.set_defaults(fn=cmd_agent_profile)
    s = asp.add_parser("rollback")
    s.add_argument("agent_id")
    s.add_argument("revision", type=int)
    s.add_argument("--by", default="owner")
    s.add_argument("--reason", default="")
    s.set_defaults(fn=cmd_agent_profile)

    ag = sub.add_parser("agents", help="agents créés et administrés par l'Usine (registre réel)")
    ags = ag.add_subparsers(dest="sub", required=True)
    s = ags.add_parser("sync", help="créer une fiche par métier réellement présent dans le registre")
    s.set_defaults(fn=cmd_agents)
    s = ags.add_parser("review", help="examiner les résultats réels et proposer/appliquer les décisions par rôle")
    s.add_argument("--apply", action="store_true", help="appliquer les décisions dans de nouvelles révisions versionnées")
    s.set_defaults(fn=cmd_agents)
    s = ags.add_parser("validators", help="couverture des validateurs par capacité et tâches validées/non validées")
    s.set_defaults(fn=cmd_agents)
    s = ags.add_parser("experts", help="domaines d'expert vus dans les tâches review.expert (dry-run par défaut)")
    s.add_argument("--min-tasks", type=int, default=3, help="créer une fiche seulement pour un domaine vu au moins N fois")
    s.add_argument("--merge", action="store_true", help="fusionner les fiches d'experts synonymes existantes (dry-run par défaut)")
    s.add_argument("--apply", action="store_true", help="créer les fiches des domaines au-dessus du seuil")
    s.set_defaults(fn=cmd_agents)

    tm = sub.add_parser("team", help="choix d'équipe selon capacités, difficulté et fiabilité (dry-run)")
    tms = tm.add_subparsers(dest="sub", required=True)
    s = tms.add_parser("choose", help="afficher stratégie, équipe, difficulté, lacunes, scores et pourquoi")
    s.add_argument("request", help="demande en texte libre")
    s.add_argument("--explicit", default="", help="stratégie explicite (plan_execute, supervisor, parallel_fan_out)")
    s.set_defaults(fn=cmd_team)

    args = p.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # a cp1252 Windows console must never kill the process
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args.fn(args)


if __name__ == "__main__":
    main()
