from __future__ import annotations

from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus


def _app(tmp_path):
    return build(load(tmp_path / "home"))


def test_a_replan_after_a_late_failure_does_not_make_the_media_again(tmp_path):
    u = _app(tmp_path)
    try:
        t = u.engine.create_ticket("Figurine")
        u.engine.activate(t.id)
        plan = Task(ticket_id=t.id, title="Plan", capability="plan.request", status=TaskStatus.SUCCEEDED)
        img = Task(ticket_id=t.id, title="Image", capability="media.image", status=TaskStatus.SUCCEEDED)
        mdl = Task(ticket_id=t.id, title="3D", capability="media.workflow", status=TaskStatus.SUCCEEDED,
                   inputs={"image": {"from_task": img.id}}, depends_on=[img.id])
        late = Task(ticket_id=t.id, title="Package", capability="deliver.package", status=TaskStatus.FAILED,
                    status_reason="boom", depends_on=[mdl.id])
        for x in (plan, img, mdl, late):
            u.store.put(x)
        u.engine.refresh(t.id)
        replan = [x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "plan.request" and x.params.get("replan")]
        assert replan and replan[0].params["keep_media"] == [img.id, mdl.id] or set(replan[0].params["keep_media"]) == {img.id, mdl.id}
        new_img = Task(ticket_id=t.id, title="Image bis", capability="media.image")
        new_mdl = Task(ticket_id=t.id, title="3D bis", capability="media.workflow",
                       inputs={"image": {"from_task": new_img.id}}, depends_on=[new_img.id])
        chk = Task(ticket_id=t.id, title="Check", capability="3d.print.check", inputs={"mesh": {"from_task": new_mdl.id}},
                   depends_on=[new_mdl.id])
        kept = u.engine._reuse_made_media(replan[0], [new_img, new_mdl, chk])
        assert [x.id for x in kept] == [chk.id]
        assert chk.inputs["mesh"]["from_task"] == mdl.id and chk.depends_on == [mdl.id]
    finally:
        u.close()


def test_a_replan_after_a_media_failure_may_make_media_again(tmp_path):
    u = _app(tmp_path)
    try:
        t = u.engine.create_ticket("Figurine")
        u.engine.activate(t.id)
        for x in (Task(ticket_id=t.id, title="Plan", capability="plan.request", status=TaskStatus.SUCCEEDED),
                  Task(ticket_id=t.id, title="3D", capability="media.workflow", status=TaskStatus.FAILED, status_reason="x")):
            u.store.put(x)
        u.engine.refresh(t.id)
        replan = [x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "plan.request" and x.params.get("replan")]
        assert replan and not replan[0].params.get("keep_media")
    finally:
        u.close()
