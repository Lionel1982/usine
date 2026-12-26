"""bench_runner.detail: what the bench screen shows (phase, time, one line per trial, end of the log)."""

import json
import time

from usine import bench_runner as BR

START = "2026-12-13 11:00:00"
T0 = time.mktime(time.strptime(START, "%Y-%m-%d %H:%M:%S"))


def _job(tmp_path, alive=True, trials=1, tickets=4, log="", model="m1"):
    lg = tmp_path / "b.log"
    lg.write_text(log, encoding="utf-8")
    return {"id": "j1", "role": "coder", "model": model, "project": "p", "trials": trials, "n_tickets": tickets,
            "pid": 1, "started": START, "log": str(lg), "minutes_estimated": 16, "alive": alive}


def _results(tmp_path, rows):
    f = tmp_path / "res.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return f


def _row(ok=True, t="2026-12-13 11:05:00", model="m1", ticket="U1"):
    return {"t": t, "modele": model, "ticket": ticket, "essai": 1, "ok": ok, "duree_s": 60.0, "jetons_entree": 100,
            "jetons_sortie": 50, "jetons_s": 80.5, "lignes_ajoutees": 7, "lignes_supprimees": 1, "gpu_temp_pic_c": 71, "vram_pic_mo": 20000}


def test_waiting_for_the_factory_to_pause(tmp_path):
    d = BR.detail(_job(tmp_path, log="[banc] attente de la pause\n"), None, now=T0 + 90)
    assert d["phase"] == BR.PHASE_WAITING
    assert d["done"] == 0 and d["expected"] == 4
    assert d["elapsed_s"] == 90
    assert d["remaining_s"] == 16 * 60 - 90


def test_running_once_the_series_started(tmp_path):
    d = BR.detail(_job(tmp_path, log="[banc] serie {}\n"), None, now=T0 + 10)
    assert d["phase"] == BR.PHASE_RUNNING


def test_each_measured_trial_is_listed_with_its_numbers(tmp_path):
    f = _results(tmp_path, [_row(True), _row(False, "2026-12-13 11:06:00", ticket="U2")])
    d = BR.detail(_job(tmp_path, log="serie"), f, now=T0 + 600)
    assert d["done"] == 2 and d["ok"] == 1
    first = d["trials"][0]
    assert first["ticket"] == "U1" and first["ok"] is True and first["seconds"] == 60.0
    assert first["tokens_in"] == 100 and first["tokens_out"] == 50 and first["lines_added"] == 7
    assert first["gpu_temp_c"] == 71 and first["vram_mb"] == 20000


def test_remaining_time_follows_the_pace_of_the_trials(tmp_path):
    f = _results(tmp_path, [_row(), _row(ticket="U2")])
    d = BR.detail(_job(tmp_path, log="serie"), f, now=T0 + 600)
    assert d["remaining_s"] == 600  # 2 trials took 600 s, 2 are left


def test_other_models_and_older_rows_are_ignored(tmp_path):
    f = _results(tmp_path, [_row(model="other"), _row(t="2026-12-12 09:00:00")])
    assert BR.detail(_job(tmp_path, log="serie"), f, now=T0 + 5)["done"] == 0


def test_finished_when_every_expected_trial_is_there(tmp_path):
    f = _results(tmp_path, [_row(ticket=f"U{i}") for i in range(4)])
    d = BR.detail(_job(tmp_path, alive=False), f, now=T0 + 900)
    assert d["phase"] == BR.PHASE_DONE and d["remaining_s"] is None


def test_stopped_when_the_process_is_gone_early(tmp_path):
    f = _results(tmp_path, [_row()])
    assert BR.detail(_job(tmp_path, alive=False), f, now=T0 + 300)["phase"] == BR.PHASE_STOPPED


def test_log_tail_is_bounded_and_a_missing_log_is_empty(tmp_path):
    j = _job(tmp_path, log="x" * 9000)
    assert len(BR.detail(j, None, now=T0)["log_tail"]) == BR.LOG_TAIL_CHARS
    j["log"] = str(tmp_path / "missing.log")
    assert BR.detail(j, None, now=T0)["log_tail"] == ""


def test_pid_alive_reads_raw_bytes_so_a_non_utf8_console_cannot_break_it(monkeypatch):
    class Done:
        stdout = b'"python.exe","4242","Console","1","\xff\xfe 12 Ko"\r\n'  # bytes that are not valid UTF-8

    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        return Done()

    monkeypatch.setattr(BR.os, "name", "nt")
    monkeypatch.setattr(BR.subprocess, "run", fake_run)
    assert BR.pid_alive(4242) is True
    assert BR.pid_alive(99) is False
    assert "text" not in seen  # raw bytes, never decoded with the console's code page


def test_trials_come_from_the_bench_log_even_when_the_result_file_is_not_updated(tmp_path):
    row = json.dumps(_row(ticket="U13"))
    j = _job(tmp_path, log="[banc] serie {}\n[banc] " + row + "\n")
    d = BR.detail(j, _results(tmp_path, []), now=T0 + 400)
    assert d["done"] == 1 and d["trials"][0]["ticket"] == "U13"
    assert BR.progress(j, None) == {"done": 1, "ok": 1, "expected": 4}


def test_the_result_file_only_adds_what_the_log_does_not_have(tmp_path):
    a, b = _row(ticket="U1"), _row(ticket="U2", t="2026-12-13 11:06:00")
    j = _job(tmp_path, log="[banc] " + json.dumps(a) + "\n")
    d = BR.detail(j, _results(tmp_path, [a, b]), now=T0 + 700)
    assert [x["ticket"] for x in d["trials"]] == ["U1", "U2"]


def test_the_default_number_of_tickets_is_the_benchs_own_list():
    from usine.repo.bench import CAS_STUDIO

    assert BR.DEFAULT_TICKETS == len(CAS_STUDIO) >= 4


def test_result_files_of_several_projects_add_up_without_duplicates(tmp_path):
    a, b = _row(ticket="U1"), _row(ticket="U2", t="2026-12-13 11:06:00")
    f1 = tmp_path / "r1.jsonl"
    f1.write_text(json.dumps(a) + "\n", encoding="utf-8")
    f2 = tmp_path / "r2.jsonl"
    f2.write_text(json.dumps(a) + "\n" + json.dumps(b) + "\n", encoding="utf-8")
    d = BR.detail(_job(tmp_path, log=""), [f1, f2], now=T0 + 700)
    assert [x["ticket"] for x in d["trials"]] == ["U1", "U2"]
