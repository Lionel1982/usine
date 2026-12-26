"""Scenarios A-F of the Capability Engine, run for real, with an evidence dossier.

    python scripts/capability_scenarios.py --home <bench home> --out docs/capability-engine-proofs

Real: web research, pip installs in virtualenvs, Blender, the functional tests, the orchestrator, the planner code, the
artifacts, the metrics. Scripted: ONLY the answer of the planner model (the graphics card is busy with production and no
model is loaded for this bench). Never point --home at the production home.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def plan_for(request: str) -> dict:
    """The scripted planner answer, by request. The capabilities it names are the ones the analysis put in its prompt."""
    def task(key, title, cap, **kw):
        return {"key": key, "title": title, "capability": cap, **kw}

    low = request.lower()
    if "personnage" in low:
        tasks = [task("rig", "Rigger le personnage", "3d.rigging"),
                 task("walk", "Animer une marche", "3d.animation", depends_on=["rig"], inputs={"glb": {"from": "rig"}}),
                 task("check", "Inspecter le GLB", "bench.inspect_glb", depends_on=["walk"], inputs={"glb": {"from": "walk"}})]
    elif "affiche" in low:
        tasks = [task("html", "Mettre le texte en HTML", "text.markdown_to_html", inputs={"markdown": "# Portes ouvertes\n\n* samedi\n* entree libre"}),
                 task("qr", "Faire le QR code", "image.qrcode", depends_on=["html"], inputs={"text": "https://example.org/portes-ouvertes"},
                      params={"apres": {"from": "html"}})]
    else:
        tasks = [task("qr", "Faire le QR code", "image.qrcode", inputs={"text": "https://example.org/usine"})]
    return {"title": request[:60], "spec": request, "acceptance": ["les fichiers demandes existent"], "unknowns": [], "recipe": "", "subgoals": [], "tasks": tasks}


def stub_ollama(names: list[str]) -> str:
    """A model list and nothing else: the planner's availability check passes, any real generation would fail."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"models": [{"name": n, "model": n} for n in names] if self.path == "/api/tags" else []}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    home, out = Path(args.home).resolve(), Path(args.out).resolve()
    if home.name == ".home" or (home / "usine.db").exists():
        print("refused: use a fresh bench home, never the production one", file=sys.stderr)
        return 2
    os.environ.update({"USINE_HOME": str(home), "USINE_WEBSEARCH__ENABLED": "false", "USINE_LLM__STRUCTURE": "false",
                       "USINE_HOST__YIELD_TO_STUDIO": "false",
                       "USINE_COMFY_URL": "http://127.0.0.1:9", "USINE_COMFY_DIR": str(home / "no-comfy"),  # the bench never touches the card
                       "USINE_RESOURCES__GPU_VRAM_MB": "16000", "USINE_MEDIA_BUSY": str(home / "media_busy.json"),
                       "USINE_MACHINE__WARN_AVAILABLE_MB": "256", "USINE_MACHINE__WARN_COMMIT_MB": "256",
                       "USINE_MACHINE__CRITICAL_AVAILABLE_MB": "128", "USINE_MACHINE__CRITICAL_COMMIT_MB": "128"})
    out.mkdir(parents=True, exist_ok=True)

    from usine import blender_skills, capability_engine, capability_registry, modeler, production_metrics, skill_docs, techresearch
    from usine.adapters.python_call import register
    from usine.app import build
    from usine.builtins import planner
    from usine.config import load
    from usine.contracts import Artifact, ComponentManifest, Run, Task, TaskStatus, Ticket

    planner.ask_json = lambda ctx, role, prompt, schema=None, **kw: (prompts.append(prompt), plan_for(prompt.split("REQUEST:\n", 1)[-1].split("\n\n", 1)[0]))[1]
    prompts: list[str] = []
    from usine.builtins.llm import DEFAULT_MODELS

    os.environ["USINE_OLLAMA__URL"] = stub_ollama(sorted(set(DEFAULT_MODELS.values()) | set((getattr(load(), "models", None) or {}).values())))
    u = build(load())
    u.registry.set_enabled("builtin.judge", False)

    def inspect(ctx):
        path = ctx.inputs.get("glb")
        arts = [a for a in ctx.artifacts.store.find(Artifact, ticket_id=ctx.task.ticket_id) if a.name.endswith("walk.glb")]
        facts = modeler.glb_facts(ctx.artifacts.path(arts[-1])) if arts else {}
        assert facts, f"no walk.glb to inspect (input {path})"
        ctx.save_json("inspection/glb_facts.json", facts)
        return {"facts": facts}

    register("bench.inspect", inspect)
    u.registry.register(ComponentManifest(id="bench.inspector", kind="script", capabilities=[{"name": "bench.inspect_glb", "description": "reads what a GLB contains"}],
                                          execution={"adapter": "python", "config": {"callable": "bench.inspect"}}))
    skills = capability_registry.SkillRegistry(u.store)
    dossier: dict = {"home": str(home), "scripted": "planner model answer only", "scenarios": {}}

    def drain(ticket_id: str, limit_s: float = 900) -> None:
        end = time.time() + limit_s
        while time.time() < end:
            u.orchestrator.run_until_idle(limit_s)
            for t in list(capability_engine._WORKERS.values()):
                t.join(limit_s)
            tasks = u.store.find(Task, ticket_id=ticket_id)
            job_busy = any(j.get("state") in ("queued", "running") for j in (u.store.meta_get(capability_engine.JOBS_KEY, {}) or {}).values())
            if not job_busy and not any(t.status in (TaskStatus.READY, TaskStatus.RUNNING) for t in tasks):
                return
            time.sleep(1)

    def produce(request: str, attachments: list[str] | None = None) -> dict:
        req = u.engine.create_request(request, attachments=attachments or [])
        t = u.engine.intake(req.id)
        t0 = time.time()
        drain(t.id)
        ticket = u.store.require(Ticket, t.id)
        tasks = u.store.find(Task, ticket_id=t.id)
        rows = []
        for task in tasks:
            runs = u.store.find(Run, task_id=task.id)
            rows.append({"task": task.id, "title": task.title, "capability": task.capability, "status": str(task.status), "skills": task.params.get("skills", []),
                         "runs": [{"id": r.id, "component": r.component_id, "status": str(r.status), "loaded_skills": r.loaded_skills, "error": (r.error or "")[-200:]} for r in runs]})
        arts = [{"name": a.name, "bytes": u.artifacts.path(a).stat().st_size} for a in u.store.find(Artifact, ticket_id=t.id)]
        events = [f"{e.type}: {e.summary[:220]}" for e in u.store.events(ticket_id=t.id) if e.type.startswith(("capability", "capengine", "skill", "task.status", "run.failed"))]
        return {"ticket": t.id, "status": str(ticket.status), "seconds": round(time.time() - t0, 1), "tasks": rows, "artifacts": arts, "events": events[-40:]}

    def metrics() -> dict:
        rep = production_metrics.collect(u.store, home=home)
        return {"skills": rep.get("skills"), "registry": skills.summary()}

    def step(name: str, fn) -> None:
        t0 = time.time()
        try:
            data = fn()
            data["ok"] = data.get("ok", True)
        except Exception as e:  # a failed scenario is a result, written as such
            import traceback

            data = {"ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-2500:]}
        data["seconds"] = round(time.time() - t0, 1)
        dossier["scenarios"][name] = data
        print(name, "OK" if data["ok"] else "FAILED " + data.get("error", ""), data["seconds"], "s", flush=True)
        (out / "evidence.json").write_text(json.dumps(dossier, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    dossier["metrics_before"] = metrics()

    def a_research():
        rep = techresearch.run("qr code generator python", home=home, capability="image.qrcode", names=["segno", "qrcode", "pyqrcode"], language="python", limit=4)
        shutil.copy(Path(rep.path).with_suffix(".md"), out / "A-research-qrcode.md")
        rig = techresearch.run("automatic rigging skeleton skin weights mesh", home=home, capability="3d.rigging", kinds=("github", "huggingface"), limit=5)
        shutil.copy(Path(rig.path).with_suffix(".md"), out / "A-research-rigging.md")
        return {"ok": bool(rep.chosen) and len([c for c in rep.candidates if c.viable]) >= 2, "chosen": rep.chosen, "rationale": rep.rationale,
                "candidates": [{"id": c.id, "score": c.score, "license": c.license_raw, "viable": c.viable, "why_not": c.rejected[:2]} for c in rep.candidates],
                "rigging_candidates": [{"id": c.id, "license": c.license_raw, "viable": c.viable, "why_not": c.rejected[:2]} for c in rig.candidates]}

    def b_acquire():
        res = capability_engine.acquirer_for(home, u.store, u.registry, u.engine.bus, u.settings).acquire("document.pdf_text")
        return {"ok": res.ok, "package": res.package, "skill": res.skill_id, "steps": [(s.name, s.ok, s.detail[:200]) for s in res.steps], "test": res.test,
                "record": skills.get(res.skill_id) if res.ok else None}

    def c_use():
        assert "image.qrcode" not in u.registry.catalogue(), "the factory must not know QR codes yet"
        p = produce("Crée un QR code vers https://example.org/usine")
        acquired = skills.best("image.qrcode")
        return {**p, "ok": p["status"].endswith("done") and bool(acquired) and any(t["skills"] for t in p["tasks"] if t["capability"] == "image.qrcode"),
                "acquired": acquired and acquired["id"], "planner_saw_analysis": "CAPABILITY ANALYSIS" in prompts[-1]}

    def d_compose():
        blender = blender_skills.find_blender()
        assert blender, "Blender not installed"
        mesh = home / "bench" / "humanoid.glb"
        mesh.parent.mkdir(parents=True, exist_ok=True)
        blender_skills.fixture_humanoid(blender, str(mesh))
        att = u.artifacts.put_file("inputs/personnage.glb", mesh)
        p = produce("Rigge ce personnage 3D, ajoute une animation de marche et livre un GLB exploitable", [att.id])
        facts = next((u.store.require(Task, t["task"]).outputs.get("facts") for t in p["tasks"] if t["capability"] == "bench.inspect_glb"), None)
        for a in u.store.find(Artifact, ticket_id=p["ticket"]):
            if a.name.endswith(("walk.glb", "rigged.glb")):
                shutil.copy(u.artifacts.path(a), out / f"D-{Path(a.name).name}")
        return {**p, "ok": p["status"].endswith("done") and bool(facts), "glb_facts": facts}

    def e_learn():
        before = skills.best("image.qrcode")
        jobs_before = u.store.meta_get(capability_engine.JOBS_KEY, {})
        p = produce("Crée un QR code vers https://example.org/usine pour le second flyer")
        after = skills.best("image.qrcode")
        reacquired = sum(1 for e in u.store.events(ticket_id=p["ticket"]) if e.type in ("capability.acquired", "capengine.acquire.start"))
        return {**p, "ok": p["status"].endswith("done") and reacquired == 0 and after["production"]["uses"] > before["production"]["uses"],
                "reliability_before": before["reliability"], "reliability_after": after["reliability"], "uses_before": before["production"]["uses"],
                "uses_after": after["production"]["uses"], "reacquisitions": reacquired, "evidence_cards": capability_engine.sync_evidence_cards(home, u.registry, u.store),
                "jobs_before": jobs_before}

    def f_failure():
        broken = skills.best("image.qrcode")
        python = Path(broken["execution"]["python"])
        package = broken["origin"]["package"]
        site = next((python.parents[1] / "Lib" / "site-packages").glob("**/" + package.lower().replace("-", "_")), None)
        assert site and site.is_dir(), f"library folder of {package} not found"
        shutil.rmtree(site)  # a real breakage: the library disappears from the skill's virtualenv
        p = produce("Prépare l'affiche des portes ouvertes : convertir Markdown en HTML, avec son QR code")
        jobs = u.store.meta_get(capability_engine.JOBS_KEY, {}) or {}
        alternative = skills.best("image.qrcode", exclude={broken["id"]})
        html = [t for t in p["tasks"] if t["capability"] == "text.markdown_to_html"]
        qr = [t for t in p["tasks"] if t["capability"] == "image.qrcode"]
        return {**p, "ok": p["status"].endswith("done") and bool(alternative) and len(html[0]["runs"]) == 1 and qr[0]["runs"][-1]["status"].endswith("succeeded"),
                "broken": broken["id"], "failures_of_broken": skills.get(broken["id"])["production"]["fail"], "alternative": alternative and alternative["id"],
                "job": jobs.get("image.qrcode"), "html_step_runs": len(html[0]["runs"]), "qr_step_runs": [r["component"] + " " + r["status"] for r in qr[0]["runs"]]}

    for name, fn in (("A-research", a_research), ("B-acquisition", b_acquire), ("C-use", c_use), ("D-composition", d_compose), ("E-learning", e_learn), ("F-failure", f_failure)):
        step(name, fn)

    dossier["metrics_after"] = metrics()
    dossier["registry"] = [{k: r.get(k) for k in ("id", "state", "reliability", "component", "current", "license", "production", "origin")} for r in skills.all().values()]
    dossier["skill_docs"] = [{"name": d.name, "approved_by": d.approved_by, "tools": d.tools} for d in skill_docs.list_all(home)]
    (out / "evidence.json").write_text(json.dumps(dossier, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    u.close()
    return 0 if all(s["ok"] for s in dossier["scenarios"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
