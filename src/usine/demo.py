"""Demo components and a sample ticket, to see the dashboard move without any model installed.

`usine serve --demo` registers simulated components (they sleep, write small artifacts, sometimes
fail or ask a question) and creates one ticket whose graph has parallel branches, a retry on
another component, and a human decision.
"""

from __future__ import annotations

import random
import time

from .adapters import Question, Result, register
from .app import Usine
from .contracts import ComponentManifest, Task


def _slow(lo: float = 1.5, hi: float = 4.0) -> None:
    time.sleep(random.uniform(lo, hi))


def profile_csv(ctx):
    _slow()
    return {"columns": ["date", "region", "sales"], "rows": 1240, "date_column": "date"}


def flaky_coder(ctx):
    _slow()
    if ctx.task.attempts <= 1:
        from .adapters import AdapterError

        raise AdapterError("SEARCH/REPLACE block rejected (simulated small-model failure)")
    return {}


def coder(ctx):
    _slow(2, 5)
    ctx.save_text("dashboard.py", "import pandas as pd\nimport plotly.express as px\n# generated dashboard\n", filename="dashboard.py")
    return {"entrypoint": "dashboard.py"}


def tester(ctx):
    _slow()
    ctx.save_text("test-report.md", "12 passed in 0.8s\n")
    return {"passed": 12, "failed": 0}


def designer(ctx):
    _slow()
    if not ctx.params.get("decisions"):
        return Result(
            question=Question(text="Quel style pour les graphiques ?", options=["Sobre (thème du Studio)", "Coloré"], recommended=0)
        )
    ctx.save_text("style.css", ":root { --accent: #c9884f; }\n")
    return {"style": ctx.params["decisions"][-1]["label"]}


def packager(ctx):
    _slow()
    ctx.save_text("README.md", "# Sales dashboard\n\n`python dashboard.py data.csv`\n")
    return {"ready": True}


COMPONENTS = [
    ("demo.csv-profiler", "data.profile", profile_csv, 0.8, 0),
    ("demo.small-coder", "code.generate", flaky_coder, 0.7, 9000),
    ("demo.big-coder", "code.generate", coder, 0.6, 12000),
    ("demo.test-runner", "code.test", tester, 0.9, 0),
    ("demo.designer", "design.style", designer, 0.7, 0),
    ("demo.packager", "deliver.package", packager, 0.9, 0),
]


def install(u: Usine) -> str:
    for cid, capability, fn, quality, vram in COMPONENTS:
        register(cid, fn)
        u.registry.register(
            ComponentManifest(
                id=cid,
                name=cid.split(".", 1)[1].replace("-", " ").capitalize(),
                kind="script",
                description="Simulated component (demo)",
                capabilities=[{"name": capability, "quality": quality}],
                requirements={"gpu_vram_mb": vram},
                execution={"adapter": "python", "config": {"callable": cid}},
                tags=["demo"],
            ),
            source="demo",
        )
    req = u.engine.create_request(
        "Voici un CSV de ventes. Crée-moi un programme Python qui le transforme en tableau de bord avec graphiques. "
        "Je veux pouvoir importer un nouveau fichier chaque jour.",
        source="cli",
        author="demo",
    )
    t = u.engine.create_ticket("[DÉMO, composants simulés] Tableau de bord des ventes depuis un CSV", request_id=req.id, goal=req.text)
    u.engine.revise_ticket(
        t.id,
        spec="Programme Python : lit un CSV (date, région, ventes), produit un tableau de bord HTML avec 3 graphiques, "
        "accepte un nouveau fichier chaque jour.",
        acceptance=["`python dashboard.py data.csv` produit dashboard.html", "les tests passent", "README d'utilisation"],
        unknowns=["Style visuel des graphiques"],
        reason="spec written by the demo planner",
    )
    u.engine.activate(t.id)
    a = Task(ticket_id=t.id, title="Analyser le CSV", capability="data.profile", component_hint="demo.csv-profiler")
    b = Task(
        ticket_id=t.id, title="Écrire le programme", capability="code.generate", inputs={"schema": {"from_task": a.id}}, max_attempts=3
    )
    c = Task(ticket_id=t.id, title="Choisir le style", capability="design.style")
    d = Task(ticket_id=t.id, title="Tester le programme", capability="code.test", depends_on=[b.id])
    e = Task(ticket_id=t.id, title="Livrer le paquet", capability="deliver.package", depends_on=[d.id, c.id])
    u.engine.add_tasks(t.id, [a, b, c, d, e], reason="demo plan")
    return t.id
