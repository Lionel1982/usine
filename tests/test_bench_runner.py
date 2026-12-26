"""Tests of usine.bench_runner: what may be started, the command built, the progress read, and that nothing runs for real."""

import json

import pytest

from usine import bench_runner as B


def req(**kw):
    base = dict(role="coder", model="gpt-oss:20b", project="studio", trials=1)
    base.update(kw)
    return B.BenchRequest(**base)


class FakeProc:
    pid = 4242


class FakePopen:
    """A launcher that records its calls and starts nothing. One instance per test: no state shared between tests."""

    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        return FakeProc()


def test_only_the_developer_role_has_a_bench():
    with pytest.raises(B.BenchRefused, match="no bench exists for the role 'planner'"):
        B.validate(req(role="planner"), None, {"studio"}, [])


def test_unknown_model_is_refused_when_a_list_is_given():
    with pytest.raises(B.BenchRefused, match="neither installed"):
        B.validate(req(model="ghost"), {"gpt-oss:20b"}, {"studio"}, [])


def test_project_without_a_ticket_loop_is_refused():
    with pytest.raises(B.BenchRefused, match="no ticket loop"):
        B.validate(req(project="regnes-deck"), None, {"studio", "regnes"}, [])


@pytest.mark.parametrize("n", [0, 6, -1])
def test_trial_count_is_bounded(n):
    with pytest.raises(B.BenchRefused, match="between 1 and"):
        B.validate(req(trials=n), None, {"studio"}, [])


def test_a_second_bench_is_refused_while_one_runs():
    with pytest.raises(B.BenchRefused, match="already running"):
        B.validate(req(), None, {"studio"}, [{"alive": True}])
    B.validate(req(), None, {"studio"}, [{"alive": False}])  # a finished one does not block


def test_command_is_a_list_with_no_shell_and_quotes_nothing_by_hand():
    cmd = B.command("C:/x/usine.exe", req(model="hf.co/a b/c:Q4", trials=3, tickets=("U13", "U14")), home="C:/h")
    assert cmd == ["C:/x/usine.exe", "--home", "C:/h", "repo", "banc", "studio", "--modeles", "hf.co/a b/c:Q4", "--essais", "3", "--tickets", "U13,U14"]


def test_estimate_gives_a_warning_figure_not_a_promise():
    assert B.estimate_minutes(1) == B.DEFAULT_TICKETS * B.MIN_PER_TRIAL and B.estimate_minutes(3) == 3 * B.DEFAULT_TICKETS * B.MIN_PER_TRIAL and B.estimate_minutes(1, 1) == B.MIN_PER_TRIAL


def test_start_launches_one_process_and_remembers_it(tmp_path):
    fake = FakePopen()
    job = B.start(tmp_path, req(trials=2), "usine.exe", None, {"studio"}, popen=fake)
    assert len(fake.calls) == 1 and job["pid"] == 4242 and job["minutes_estimated"] == B.estimate_minutes(2)
    saved = json.loads((tmp_path / "bench_jobs" / f"{job['id']}.json").read_text(encoding="utf-8"))
    assert saved["model"] == "gpt-oss:20b" and saved["project"] == "studio"
    assert "shell" not in fake.calls[0][1]


def test_start_refuses_before_launching_anything(tmp_path):
    fake = FakePopen()
    with pytest.raises(B.BenchRefused):
        B.start(tmp_path, req(role="writer"), "usine.exe", None, {"studio"}, popen=fake)
    assert fake.calls == [] and not (tmp_path / "bench_jobs").exists()  # a refusal leaves no trace at all


def test_progress_counts_only_this_models_trials_since_the_start(tmp_path):
    f = tmp_path / "resultats.jsonl"
    rows = [
        {"t": "2026-12-12 10:00:00", "modele": "gpt-oss:20b", "ok": True},  # before the job: ignored
        {"t": "2026-12-13 10:05:00", "modele": "gpt-oss:20b", "ok": True},
        {"t": "2026-12-13 10:09:00", "modele": "gpt-oss:20b", "ok": False},
        {"t": "2026-12-13 10:10:00", "modele": "other", "ok": True},
    ]
    f.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    job = {"model": "gpt-oss:20b", "started": "2026-12-13 10:00:00", "trials": 1, "n_tickets": 4}
    assert B.progress(job, f) == {"done": 2, "ok": 1, "expected": 4}


def test_progress_without_a_result_file_is_zero(tmp_path):
    assert B.progress({"model": "m", "started": "2026-12-13 10:00:00", "trials": 1}, tmp_path / "none.jsonl")["done"] == 0


def test_stop_uses_the_injected_killer_and_never_a_real_one(tmp_path, monkeypatch):
    (tmp_path / "bench_jobs").mkdir()
    (tmp_path / "bench_jobs" / "j1.json").write_text(json.dumps({"id": "j1", "pid": 777, "model": "m", "started": "x", "trials": 1}), encoding="utf-8")
    monkeypatch.setattr(B, "pid_alive", lambda pid: True)
    killed = []
    assert B.stop(tmp_path, "j1", killer=killed.append) == {"stopped": True, "pid": 777} and killed == [777]


def test_stopping_a_finished_bench_does_nothing(tmp_path, monkeypatch):
    (tmp_path / "bench_jobs").mkdir()
    (tmp_path / "bench_jobs" / "j1.json").write_text(json.dumps({"id": "j1", "pid": 777}), encoding="utf-8")
    monkeypatch.setattr(B, "pid_alive", lambda pid: False)
    assert B.stop(tmp_path, "j1", killer=lambda p: 1 / 0)["stopped"] is False


def test_stopping_an_unknown_bench_is_refused(tmp_path):
    with pytest.raises(B.BenchRefused, match="no such bench"):
        B.stop(tmp_path, "nope")


def test_corrupt_job_files_are_ignored(tmp_path):
    (tmp_path / "bench_jobs").mkdir()
    (tmp_path / "bench_jobs" / "bad.json").write_text("{", encoding="utf-8")
    assert B.list_jobs(tmp_path) == []
