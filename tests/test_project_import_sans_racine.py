"""Un projet créé à l'écran (sans dossier racine) ne fait plus échouer project.import à chaque essai (banc-05, 23/12)."""

from __future__ import annotations

import time

import pytest

from usine.adapters.base import RunContext
from usine.app import build
from usine.builtins import project as P
from usine.config import load
from usine.contracts import Project, Task


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def _ctx(u, tmp_path, pid):
    t = Task(ticket_id="tkt_x", title="Import", capability="project.import", params={"project_id": pid})
    return RunContext(task=t, inputs={}, run_id="r", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)


def test_project_without_root_gets_a_default_folder_and_imports_nothing(u, tmp_path):
    u.store.put(Project(id="banc-05-video-montage", name="Banc 05"))
    result = P.import_files(_ctx(u, tmp_path, "banc-05-video-montage"))
    assert result.outputs["files"] == []
    saved = u.store.get(Project, "banc-05-video-montage")
    assert saved.root and saved.root.replace("\\", "/").endswith("workspaces/projects/banc-05-video-montage")
    # second attempt: same answer, no error
    assert P.import_files(_ctx(u, tmp_path, "banc-05-video-montage")).outputs["files"] == []


def test_unknown_project_still_fails_clearly(u, tmp_path):
    from usine.adapters.base import AdapterError
    with pytest.raises(AdapterError):
        P.import_files(_ctx(u, tmp_path, "inconnu"))
