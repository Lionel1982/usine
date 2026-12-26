"""The CSV demonstrator end to end, with a scripted model in place of Ollama.

request + CSV -> planner picks the python-data-app recipe -> profile -> generate (first version has a
bug) -> tests fail -> repair round -> tests pass -> program run on the real CSV -> delivery exported.
Everything except the model answers is real: pytest runs, the generated program runs, files are zipped.
"""

import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from usine.app import build
from usine.config import load
from usine.contracts import Artifact, Task, TaskStatus, Ticket, TicketStatus

APP_BUGGY = """import argparse, csv, html, os
from collections import defaultdict

def load(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter=","))

def totals(rows, key, value):
    out = defaultdict(float)
    for r in rows:
        out[r[key]] += float(r[value])
    return dict(out)

def bar_chart(data, title):
    w, h = 400, 200
    m = max(data.values()) if data else 1
    bw = w // max(1, len(data))
    bars = "".join(f'<rect x="{i*bw}" y="{h - v/m*h:.0f}" width="{bw-4}" height="{v/m*h:.0f}" fill="#c9884f"/>' for i, v in enumerate(data.values()))
    return f'<h2>{html.escape(title)}</h2><svg width="{w}" height="{h}">{bars}</svg>'

def build(rows):
    return "<!doctype html><html><body>" + bar_chart(totals(rows, "region", "sales"), "Sales by region") + "</body></html>"

def main():
    p = argparse.ArgumentParser()
    p.add_argument("csv")
    p.add_argument("--out", default="out")
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "dashboard.html"), "w", encoding="utf-8") as f:
        f.write(build(load(a.csv)))

if __name__ == "__main__":
    main()
"""

TESTS = """import app

def test_totals_by_region():
    rows = [{"region": "north", "sales": "10"}, {"region": "north", "sales": "5"}, {"region": "south", "sales": "1"}]
    assert app.totals(rows, "region", "sales") == {"north": 15.0, "south": 1.0}

def test_dashboard_has_chart(tmp_path):
    f = tmp_path / "d.csv"
    f.write_text("date;region;sales\\n2026-01-01;north;3\\n", encoding="utf-8")
    html = app.build(app.load(str(f)))
    assert "<svg" in html
    assert html.endswith("</html>")
"""

PLAN = {
    "title": "Tableau de bord des ventes",
    "spec": "Programme Python qui lit le CSV et produit dashboard.html avec un graphique par région.",
    "acceptance": ["python app.py ventes.csv --out out produit out/dashboard.html"],
    "unknowns": [],
    "recipe": "python-data-app",
    "subgoals": [],
    "tasks": [],
}


def files(app_src):
    return {
        "files": [
            {"path": "app.py", "content": app_src},
            {"path": "tests/test_app.py", "content": TESTS},
            {"path": "README.md", "content": "# Ventes\n\n`python app.py fichier.csv --out dossier`\n"},
        ],
        "summary": "v1",
    }


class ScriptedModel(BaseHTTPRequestHandler):
    """Answers by role, recognised from the prompt."""

    calls: list[str] = []

    def do_GET(self):
        self._send({"models": [{"name": "qwen3-coder:30b"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = body["prompt"]
        if "RECIPES" in prompt:
            role, ans = "planner", PLAN
        elif "FAILURE TO FIX" in prompt:
            role = "repair"
            # the real fix: honour the delimiter given by the data profile (the CSV uses ';')
            ans = {
                "files": [
                    {"path": "app.py", "content": APP_BUGGY.replace('csv.DictReader(f, delimiter=",")', 'csv.DictReader(f, delimiter=";")')}
                ],
                "summary": "use ';'",
            }
        elif "Python syntax error" in prompt:
            role, ans = "generate-fixed", files(APP_BUGGY)
        else:
            # first answer: the classic small-model slip, an f-string broken over two lines
            role, ans = (
                "generate",
                files(APP_BUGGY.replace("return f'<h2>{html.escape(title)}</h2>", "return f'<h2>{html.escape(title)}\n</h2>")),
            )
        type(self).calls.append(role)
        self._send({"response": json.dumps(ans), "done": True, "done_reason": "stop"})

    def _send(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def u(tmp_path, monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USINE_OLLAMA__URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    ScriptedModel.calls = []
    app = build(load())
    yield app
    app.close()
    srv.shutdown()


def test_csv_request_to_tested_delivery(u, tmp_path):
    csv_file = tmp_path / "ventes.csv"
    csv_file.write_text("date;region;sales\n2026-12-01;north;120\n2026-12-01;south;80\n2026-12-02;north;30\n", encoding="utf-8")
    att = u.artifacts.put_file("inputs/ventes.csv", csv_file)
    req = u.engine.create_request(
        "Voici un CSV, crée-moi un programme Python qui en fait un tableau de bord avec graphiques.", attachments=[att.id]
    )
    u.registry.set_enabled("builtin.judge", False)  # this test is about building; the review has test_review.py
    t = u.engine.intake(req.id)

    u.orchestrator.run_until_idle(120)

    ticket = u.store.require(Ticket, t.id)
    tasks = {x.title: x for x in u.store.find(Task, ticket_id=t.id)}
    if ticket.status != TicketStatus.DONE:
        for e in u.store.events(ticket_id=t.id):
            print(e.type, e.summary)
    assert ticket.status == TicketStatus.DONE
    assert ticket.title == "Tableau de bord des ventes" and ticket.spec.startswith("Programme Python")
    # the f-string broken over two lines is written back by code (no second call); then the first test round fails on the
    # delimiter, a repair round is inserted, then everything passes
    assert ScriptedModel.calls == ["planner", "generate", "repair"]
    assert any(title.startswith("Repair after failed test") for title in tasks)
    assert all(x.status == TaskStatus.SUCCEEDED for x in tasks.values())
    # the program really ran on the user's file
    dash = u.artifacts.latest(t.id, "result/dashboard.html")
    assert dash and "<svg" in u.artifacts.read_text(dash)
    # app.py has 2 versions (generated, repaired); the delivery contains the repaired one
    assert [a.version for a in u.artifacts.versions(t.id, "app/app.py")] == [1, 2]
    delivery = u.artifacts.latest(t.id, "delivery.zip")
    with zipfile.ZipFile(u.artifacts.path(delivery)) as z:
        names = set(z.namelist())
        assert {"app/app.py", "app/tests/test_app.py", "app/README.md", "result/dashboard.html", "DELIVERY.json"} <= names
        assert 'delimiter=";"' in z.read("app/app.py").decode()
    deliver = next(x for x in tasks.values() if x.capability == "deliver.package")
    assert (u.settings.deliveries_dir / "tableau-de-bord-des-ventes" / "v1" / "app" / "app.py").exists(), deliver.outputs
    assert u.store.find(Artifact, ticket_id=t.id)
