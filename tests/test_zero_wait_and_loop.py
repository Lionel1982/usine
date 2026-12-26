from datetime import timedelta

from usine import review
from usine.app import build
from usine.builtins import decompose as dec
from usine.builtins import planner
from usine.config import load
from usine.contracts import Decision, DecisionStatus, Task, TaskStatus, now


def _app(monkeypatch, tmp_path, **env):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return build(load())


def _open(app, question, options, recommended, age_s=0):
    t = app.engine.create_ticket("zero wait")
    app.engine.activate(t.id)
    task = Task(ticket_id=t.id, title="ask", capability="x.y")
    app.engine.add_tasks(t.id, [task])
    d = app.engine.open_decision(t.id, question, options, recommended, task_id=task.id)
    d.created_at = now() - timedelta(seconds=age_s)
    app.store.put(d)
    return t, task, d


def test_stale_decision_takes_its_recommendation_and_the_task_resumes(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path)
    t, task, d = _open(app, "Which style?", ["sober", "colourful"], 1, age_s=400)
    assert app.store.require(Task, task.id).status == TaskStatus.WAITING_DECISION
    app.orchestrator._autonomy_tick()
    d2 = app.store.require(Decision, d.id)
    assert d2.status == DecisionStatus.ANSWERED and d2.answer == 1 and d2.answered_by == "autonomie"
    assert app.store.require(Task, task.id).status == TaskStatus.READY
    assert app.store.require(Task, task.id).params["decisions"][-1]["label"] == "colourful"
    app.close()


def test_a_recent_decision_waits_and_without_recommendation_the_first_option_is_taken(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path)
    _, _, young = _open(app, "Wide or narrow?", ["narrow", "wide"], None, age_s=10)
    assert app.engine.auto_answer_stale_decisions(300) == []
    assert app.store.require(Decision, young.id).status == DecisionStatus.OPEN
    done = app.engine.auto_answer_stale_decisions(5)
    assert [x.answer for x in done] == [0]
    app.close()


def test_permissions_and_installs_are_never_auto_answered(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path)
    _, _, a = _open(app, "Allow x.y to run “step”? Its permission level is red.", ["Allow x.y", "Not x.y"], 0, age_s=9999)
    _, _, b = _open(app, "Which tool?", ["Install foo", "Not now"], 0, age_s=9999)
    assert app.engine.auto_answer_stale_decisions(0) == []
    assert app.store.require(Decision, a.id).status == DecisionStatus.OPEN
    assert app.store.require(Decision, b.id).status == DecisionStatus.OPEN
    app.close()


def test_autonomy_can_be_switched_off(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path, USINE_AUTONOMY__ENABLED="false")
    _, _, d = _open(app, "Which style?", ["a", "b"], 0, age_s=9999)
    app.orchestrator._autonomy_tick()
    assert app.store.require(Decision, d.id).status == DecisionStatus.OPEN
    app.close()


def test_width_question_and_failed_split_have_a_recommendation():
    q = dec._question({"children": [{"key": "a"}], "problems": ["x"]})
    assert q.recommended == 1
    assert dec._question({"children": [{"key": "a"}], "problems": []}).recommended == 0
    assert planner.WIDTH_OPTIONS[0].startswith("narrow")


def _verdict_task(app, ticket_id, round_, texts):
    t = Task(ticket_id=ticket_id, title=f"verdict {round_}", capability=review.VERDICT, status=TaskStatus.SUCCEEDED,
             outputs={"round": round_, "upheld": [{"text": x, "argument": "a"} for x in texts]})
    app.store.put(t)
    return t


def test_loop_repeats_counts_recurring_defects_even_when_reworded_or_separated(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path)
    t = app.engine.create_ticket("loop")
    up = [{"text": "Le bras est trop long."}]
    assert review.loop_repeats(app.store, t.id, "none", up) == 0
    _verdict_task(app, t.id, 1, ["Le bras est trop long!"])
    assert review.loop_repeats(app.store, t.id, "none", up) == 1
    _verdict_task(app, t.id, 2, ["le bras est trop long"])
    assert review.loop_repeats(app.store, t.id, "none", up) == 2
    _verdict_task(app, t.id, 3, ["Le bras est trop long, ce qui ne respecte pas les remarques du proprietaire."])
    assert review.loop_repeats(app.store, t.id, "none", up) == 3
    _verdict_task(app, t.id, 4, ["Autre defaut"])  # an unrelated complaint does not erase the recurring defect
    assert review.loop_repeats(app.store, t.id, "none", up) == 3
    assert review.loop_repeats(app.store, t.id, "none", [{"text": "Autre defaut"}]) == 1
    app.close()


def test_loop_repeats_recognises_a_paraphrased_style_defect(monkeypatch, tmp_path):
    """24/12: 'details visuels et de texture' then 'style visuel et de details' are the same recurring reproach."""
    app = _app(monkeypatch, tmp_path)
    t = app.engine.create_ticket("loop")
    _verdict_task(app, t.id, 1, ["Le modèle 3D ne correspond pas à la photo d'origine en termes de détails visuels et de texture."])
    up = [{"text": "Le modèle 3D ne correspond pas à la photo d'origine en termes de style visuel et de détails."}]
    assert review.loop_repeats(app.store, t.id, "none", up) == 1
    app.close()
