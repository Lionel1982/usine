"""24/12 (B02A01): a brief that lists a GIF / a PNG capture of a page gets a distinct export.web_capture step after the writer."""
from __future__ import annotations

from usine.builtins import planner

CAT = {"software.generate": {}, "software.test": {}, "deliver.package": {}, "export.web_capture": {}, "review.panel": {}}
BRIEF = ("Réalise une animation 2D en boucle parfaite de 4 secondes. Livrer : une page HTML autonome, un GIF animé de 4 secondes, "
         "une capture PNG et un README.md. Critères : animation fluide à 24 images/s minimum.")


def _plan():
    return [
        {"id": "g", "title": "Écrire la page", "capability": "software.generate", "depends_on": [], "inputs": {}, "params": {}},
        {"id": "t", "title": "Tests", "capability": "software.test", "depends_on": ["g"], "inputs": {}, "params": {}},
        {"id": "p", "title": "Livrer", "capability": "deliver.package", "depends_on": ["t"], "inputs": {}, "params": {}},
    ]


def test_a_brief_with_a_gif_plans_a_capture_after_the_writer():
    out = planner._ensure_capture_step(_plan(), BRIEF, CAT)
    cap = [t for t in out if t["capability"] == "export.web_capture"]
    assert len(cap) == 1
    c = cap[0]
    assert c["depends_on"] == ["g"] and c["inputs"]["page"] == {"from_task": "g"}
    assert c["params"] == {"formats": ["png", "gif"], "seconds": 4.0, "fps": 24}
    by = {t["id"]: t for t in out}
    assert c["id"] in by["t"]["depends_on"] and c["id"] in by["p"]["depends_on"]  # tests and package wait for the capture
    assert "Do NOT write the GIF" in by["g"]["params"]["constraints"]  # the writer must not produce the GIF/PNG


def test_a_brief_without_media_leaves_the_plan_unchanged():
    plan = _plan()
    before = [dict(t) for t in plan]
    out = planner._ensure_capture_step(plan, "Écris un programme qui trie une liste de nombres.", CAT)
    assert out == before and not any(t["capability"] == "export.web_capture" for t in out)


def test_a_plan_that_already_captures_is_untouched():
    plan = _plan() + [{"id": "c", "title": "Capture", "capability": "export.web_capture", "depends_on": ["g"], "inputs": {}, "params": {}}]
    assert planner._ensure_capture_step(plan, BRIEF, CAT) == plan


def test_no_capture_when_the_component_or_a_page_writer_is_missing():
    assert planner._ensure_capture_step(_plan(), BRIEF, {k: v for k, v in CAT.items() if k != "export.web_capture"}) == _plan()
    no_writer = [t for t in _plan() if t["capability"] != "software.generate"]
    assert planner._ensure_capture_step(no_writer, BRIEF, CAT) == no_writer


def test_png_only_capture_of_a_page():
    out = planner._ensure_capture_step(_plan(), "Une page HTML de statistiques, et une capture d'écran de la page.", CAT)
    cap = next(t for t in out if t["capability"] == "export.web_capture")
    assert cap["params"]["formats"] == ["png"]
