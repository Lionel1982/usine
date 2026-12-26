"""26/12 (equerre): the planner wrote {"from_task": "task_01"}; add_tasks raised GraphError instead of a plan rejection."""
from usine.builtins import planner


def test_a_literal_from_task_id_unknown_to_the_plan_is_rejected():
    tasks = [
        {"id": "tsk_real", "title": "Modele 3D", "capability": "media.workflow", "inputs": {"image": {"from_task": "task_01"}}, "params": {}},
        {"id": "tsk_other", "title": "Controle", "capability": "3d.print.check", "inputs": {"mesh": {"from_task": "tsk_real"}}, "params": {}},
    ]
    assert planner._unknown_task_references(tasks) == [("Modele 3D", ["task_01"])]
