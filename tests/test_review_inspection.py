"""Review inspection must not confuse its own partial excerpt with a truncated source (an earlier production loop, 21/12)."""

from __future__ import annotations

from types import SimpleNamespace

from usine import review
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "0")
    return build(load())


def test_inspection_inventory_measures_whole_file_and_marks_partial_excerpt(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket("gros fichier")
        text = "function start() {\n  return 1;\n}\n" + ("// commentaire\n" * 1800) + "function endGame() { return 2; }\n"
        u.artifacts.put_bytes("app/game.js", text.encode("utf-8"), ticket_id=t.id)
        ctx = SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=t.id))
        rendered, _pictures, facts = review._inspection(ctx)
        info = facts["inventory"][0]
        assert info["name"] == "app/game.js" and info["chars"] == len(text) and info["lines"] == len(text.splitlines())
        assert info["complete"] is False and "app/game.js" in facts["partial_files"]
        assert any("start" in s for s in info["symbols"]) and any("endGame" in s for s in info["symbols"])
        assert "INSPECTION PARTIELLE" in rendered and "n'est PAS une preuve" in rendered and "endGame" in rendered
        assert "INSPECTION PARTIELLE ===" in rendered and "FICHIER COMPLET ===" not in rendered
    finally:
        u.close()


def test_small_file_is_read_complete_and_labelled(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket("petit fichier")
        u.artifacts.put_bytes("app/game.js", b"function update() { return 42; }\n", ticket_id=t.id)
        ctx = SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=t.id))
        rendered, _pictures, facts = review._inspection(ctx)
        assert facts["partial_files"] == [] and facts["inventory"][0]["complete"] is True
        assert "FICHIER COMPLET ===" in rendered and "function update" in rendered
    finally:
        u.close()


def test_verdict_refuses_truncation_claim_based_on_partial_excerpt(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket("boucle an earlier production")
        u.artifacts.put_bytes("app/game.js", ("function update() {\n" + "  // x\n" * 15000 + "}\n").encode("utf-8"), ticket_id=t.id)
        opinion = Task(ticket_id=t.id, title="Expert", capability="review.expert", status=TaskStatus.SUCCEEDED,
                       params={"expert": {"name": "Expert QA", "focus": "runtime"}},
                       outputs={"expert": "Expert QA", "items": [{"kind": "block", "text": "Le code source fourni est incomplet et tronqué", "argument": "La fonction update est coupée."}]})
        u.store.put(opinion)
        verdict = Task(ticket_id=t.id, title="Verdict", capability="review.verdict", params={"opinions": [opinion.id], "round": 1})
        u.store.put(verdict)
        ctx = SimpleNamespace(artifacts=u.artifacts, task=verdict, params=verdict.params, settings=u.settings)
        res = review.verdict(ctx)
        assert res.outputs["decision"] == "accepted"  # no verified blocker, no automatic correction on an unverified truncation
        assert res.outputs["upheld"] == []
        assert any(b.get("inspection_required") for b in res.outputs["rejected"])
        assert "app/game.js" in res.outputs["inspection"]["partial_files"]
        assert not res.new_tasks
    finally:
        u.close()


def test_final_once_meta_reports_blockers_without_reopening_a_correction_loop(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket("revue finale unique")
        u.artifacts.put_bytes("app/game.js", b"function update() { return 42; }\n", ticket_id=t.id)
        opinion = Task(ticket_id=t.id, title="Expert", capability="review.expert", status=TaskStatus.SUCCEEDED,
                       params={"expert": {"name": "Expert QA", "focus": "runtime"}},
                       outputs={"expert": "Expert QA", "items": [{"kind": "block", "text": "Une interaction ne marche pas", "argument": "Le test navigateur montre que E ne déclenche rien."}]})
        u.store.put(opinion)
        verdict = Task(ticket_id=t.id, title="Verdict", capability="review.verdict", params={"opinions": [opinion.id], "round": 1})
        u.store.put(verdict)
        u.store.meta_set(review.FINAL_REVIEW_KEY, t.id)
        monkeypatch.setattr(review, "ask_json", lambda *a, **k: {"decisions": [{"number": 1, "upheld": True, "reason": "vérifié"}]})
        ctx = SimpleNamespace(artifacts=u.artifacts, task=verdict, params=verdict.params, settings=u.settings)
        res = review.verdict(ctx)
        assert res.outputs["decision"] == "reservations" and res.outputs["final_review"] is True
        assert len(res.outputs["upheld"]) == 1 and not res.new_tasks  # reported, never auto-redone
    finally:
        u.close()


def test_inspection_lists_the_produced_video_and_ignores_attempt_bookkeeping(tmp_path, monkeypatch):
    """Combat Épique (22/12): the experts read the failed first attempt and never saw that result/video.mp4 existed."""
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket("animation")
        u.artifacts.put_bytes("result/video.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, ticket_id=t.id, mime="video/mp4")
        u.artifacts.put_bytes("attempts/comparison.json", b'{"error": "ollama HTTP 404"}', ticket_id=t.id)
        ctx = SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=t.id))
        rendered, _pictures, facts = review._inspection(ctx)
        assert [i["name"] for i in facts["inventory"]] == ["result/video.mp4"]
        assert "result/video.mp4: fichier video/mp4" in rendered and "présent" in rendered
        assert "404" not in rendered and facts["partial_files"] == []
    finally:
        u.close()


def test_the_verdict_gives_the_production_pictures_to_its_judge(tmp_path, monkeypatch):
    """A visual blocker (several views, copies, wireframe) can only be upheld if the verdict judge sees the images."""
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket("Golem")
        u.artifacts.put_bytes("result/render.png", b"\x89PNG\r\n\x1a\nfake", ticket_id=t.id, mime="image/png", kind="image")
        opinion = Task(
            ticket_id=t.id, title="Expert 3D", capability="review.expert", status=TaskStatus.SUCCEEDED,
            params={"expert": {"name": "Expert 3D", "focus": "look"}},
            outputs={"expert": "Expert 3D", "items": [{"kind": "block", "text": "La référence montre quatre vues",
                                                        "argument": "Quatre golems sont visibles dans le rendu."}]},
        )
        u.store.put(opinion)
        verdict = Task(ticket_id=t.id, title="Verdict", capability="review.verdict", params={"opinions": [opinion.id], "round": 1})
        u.store.put(verdict)
        seen = {}

        def judge(ctx_, role, prompt, schema, **kw):
            seen.update(prompt=prompt, images=kw.get("images"))
            return {"decisions": [{"number": 1, "upheld": False, "reason": "vérifié sur les images"}]}

        monkeypatch.setattr(review, "ask_json", judge)
        ctx = SimpleNamespace(artifacts=u.artifacts, task=verdict, params=verdict.params, settings=u.settings)
        review.verdict(ctx)
        assert len(seen["images"]) == 1
        assert "pictures of the production are attached" in seen["prompt"]
        assert "count the subjects" in seen["prompt"]
    finally:
        u.close()


def test_the_owners_photo_is_the_first_picture_of_the_inspection(tmp_path, monkeypatch):
    """23/12: the judge never saw the photo (an attachment without ticket), so an unfaithful redesign always passed."""
    import base64

    u = _app(tmp_path, monkeypatch)
    try:
        photo = u.artifacts.put_bytes("inputs/photo.png", b"\x89PNG photo", filename="photo.png", mime="image/png")
        doc = u.artifacts.put_bytes("inputs/notes.txt", b"notes", filename="notes.txt", mime="text/plain")
        req = u.engine.create_request("Une figurine de cette personne", attachments=[photo.id, doc.id])
        t = u.engine.intake(req.id, title="Une figurine")
        u.artifacts.put_bytes("result/image_1.png", b"\x89PNG redessin", ticket_id=t.id)
        ctx = SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=t.id))
        rendered, pictures, _ = review._inspection(ctx)
        assert base64.b64decode(pictures[0]) == b"\x89PNG photo" and len(pictures) == 2
        assert "PHOTO D'ORIGINE du propriétaire" in rendered and "result/image_*" in rendered
        assert review._original_concept_image(u.store, t.id) == photo.id  # no concept task: the attachment is the original
    finally:
        u.close()



def test_the_judge_receives_a_contract_between_request_deliverables_and_evidence(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket("Une figurine de cette personne")
        u.artifacts.put_bytes("result/image_1.png", b"\x89PNG redessin", ticket_id=t.id)
        ctx = SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=t.id))
        rendered, pictures, _ = review._inspection(ctx)
        assert len(pictures) == 1
        low = rendered.lower()
        assert "CONTRAT DE JUGEMENT" in rendered and "n'ajoute aucune exigence absente" in low
        assert "preuve d'inspection" in low and "ce ne sont pas des livrables" in low
        assert "IMAGE 1 = fichier image result/image_1.png" in rendered
        assert "ne reproche pas l'absence de rigging" in low
    finally:
        u.close()

def test_without_attachment_the_inspection_is_unchanged(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket("petit fichier")
        u.artifacts.put_bytes("result/image_1.png", b"\x89PNG redessin", ticket_id=t.id)
        ctx = SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=t.id))
        rendered, pictures, _ = review._inspection(ctx)
        assert len(pictures) == 1 and "PHOTO D'ORIGINE" not in rendered
        assert review._original_concept_image(u.store, t.id) is None
    finally:
        u.close()
