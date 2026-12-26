from usine.builtins.planner import _invalid_followup_import, _project_importable


def test_followup_without_project_rejects_project_import():
    assert _invalid_followup_import([{"capability": "project.import"}], True, None)


def test_followup_with_delivered_artifacts_does_not_reject_normal_production():
    assert not _invalid_followup_import([{"capability": "media.workflow"}], True, None)


def test_attached_project_can_use_project_import(tmp_path):
    project = type("P", (), {"root": str(tmp_path)})()
    assert not _invalid_followup_import([{"capability": "project.import"}], True, project)


def test_project_without_root_cannot_be_imported_by_a_followup():
    """Un projet créé à l'écran (simple regroupement) n'a pas de dossier : project.import échoue toujours."""
    project = type("P", (), {"root": ""})()
    assert not _project_importable(project)
    assert _invalid_followup_import([{"capability": "project.import"}], True, project)


def test_project_with_missing_root_folder_cannot_be_imported(tmp_path):
    project = type("P", (), {"root": str(tmp_path / "absent")})()
    assert not _project_importable(project)
    assert _invalid_followup_import([{"capability": "project.import"}], True, project)
