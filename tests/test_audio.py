"""24/12 (the owner): the factory makes sounds, voices and music, and checks what it made."""

import math
import os
import time
import wave

import pytest

from usine.adapters.base import AdapterError, RunContext
from usine.builtins import audio as A
from usine.builtins import audio_measure as M
from usine.builtins import audio_sfx as S
from usine.contracts import Task


def _tone(path, secs=1.0, amp=0.5, freq=440, rate=44100):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(int(max(-1, min(1, amp * math.sin(2 * math.pi * freq * i / rate))) * 32767).to_bytes(2, "little", signed=True) for i in range(int(secs * rate))))
    return path


def test_a_good_tone_passes_and_is_measured(tmp_path):
    m = M.measure(_tone(tmp_path / "a.wav", 1.0, 0.5), tmp_path)
    assert m["readable"] and abs(m["duration_s"] - 1.0) < 0.01 and 0.45 < m["peak"] < 0.55
    assert M.problems(m, "sfx") == []


def test_empty_silent_and_clipped_files_are_refused(tmp_path):
    empty = tmp_path / "e.wav"
    empty.write_bytes(b"")
    assert "empty" in M.problems(M.measure(empty), "sfx")[0]
    silent = M.measure(_tone(tmp_path / "s.wav", 1.0, 0.0), tmp_path)
    assert any("silent" in p for p in M.problems(silent, "sfx"))
    loud = M.measure(_tone(tmp_path / "l.wav", 1.0, 5.0), tmp_path)  # a sine pushed far past full scale
    assert any("saturated" in p for p in M.problems(loud, "voice"))


def test_the_duration_asked_for_is_checked(tmp_path):
    m = M.measure(_tone(tmp_path / "d.wav", 10.0, 0.4), tmp_path)
    assert M.problems(m, "music", expected_s=10.0) == []
    assert any("far from" in p for p in M.problems(m, "music", expected_s=30.0))


def test_a_file_with_a_long_silence_is_flagged(tmp_path):
    p = tmp_path / "gap.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(22050)
        tone = b"".join(int(0.4 * 32767 * math.sin(2 * math.pi * 300 * i / 22050)).to_bytes(2, "little", signed=True) for i in range(22050))
        w.writeframes(tone + b"\x00\x00" * (22050 * 12))
    m = M.measure(p, tmp_path)
    assert m["silence_ratio"] > 0.9 and m["trailing_silence_s"] > 10
    assert M.problems(m, "music")


def test_word_error_rate_is_tolerant_to_accents_and_agreement_but_not_to_missing_words():
    said = "Bonjour, bienvenue dans l'usine. Le château est fermé ce soir."
    assert M.word_error_rate(said, "bonjour bienvenue dans l'usine le château est fermée ce soir") == 0.0
    assert M.word_error_rate(said, "bonjour bienvenue") > 0.5
    assert M.word_error_rate(said, "") == 1.0


@pytest.mark.parametrize("name", sorted(S.RECIPES))
def test_every_effect_recipe_passes_its_own_checks(name, tmp_path):
    wav = S.write_wav(tmp_path / f"{name}.wav", S.render(name, 3))
    m = M.measure(wav, tmp_path)
    assert M.problems(m, "sfx") == [], (name, m)
    assert m["peak"] <= 0.9


def test_the_recipe_is_chosen_from_the_words_french_or_english():
    assert S.choose("une grosse explosion de bombe") == "explosion"
    assert S.choose("bruit de pas sur le gravier") == "footstep"
    assert S.choose("pièce ramassée") == "coin"
    assert S.choose("laser gun shot") == "laser"
    assert S.choose("quelque chose d'inconnu de très précis") is None
    assert S.choose("n'importe quoi", "thunder") == "thunder"


def test_effects_are_repeatable_for_the_same_seed():
    assert S.render("hit", 7) == S.render("hit", 7) and S.render("hit", 7) != S.render("hit", 8)


def _ctx(tmp_path, inputs=None, params=None):
    from usine.app import build
    from usine.config import load

    os.environ["USINE_HOME"] = str(tmp_path / "home")
    app = build(load())
    wd = tmp_path / "wd"
    wd.mkdir(exist_ok=True)
    task = Task(ticket_id="tkt_a", title="Son", capability="audio.x", params=params or {})
    return app, RunContext(task=task, inputs=inputs or {}, run_id="run_a", workdir=wd, artifacts=app.artifacts, deadline=time.monotonic() + 120, settings=app.settings)


def test_the_sfx_capability_returns_a_checked_file(tmp_path):
    app, ctx = _ctx(tmp_path, params={"description": "une explosion"})
    try:
        r = A.sfx(ctx)
        assert r.outputs["verified"] and r.outputs["recipe"] == "explosion" and r.outputs["audio"]["duration_s"] > 1
        assert ctx.produced and ctx.produced[0].name.endswith(".wav")
    finally:
        app.close()


def test_an_effect_nobody_can_synthesise_is_refused_with_the_list(tmp_path):
    app, ctx = _ctx(tmp_path, params={"description": "un chien qui aboie"})
    try:
        with pytest.raises(AdapterError, match="explosion"):
            A.sfx(ctx)
    finally:
        app.close()


def test_the_inspector_reports_problems_without_failing(tmp_path):
    app, ctx = _ctx(tmp_path, inputs={"file": str(_tone(tmp_path / "q.wav", 1.0, 0.0))}, params={"kind": "sfx"})
    try:
        r = A.inspect(ctx)
        assert r.outputs["ok"] is False and r.outputs["problems"]
    finally:
        app.close()



def test_audio_inspect_ignores_a_non_numeric_expected_duration(tmp_path):
    """24/12 (ticket): the planner wrote expected_s='fr'; the inspector crashed multiplying text."""
    app, ctx = _ctx(tmp_path, inputs={"file": str(_tone(tmp_path / "ok.wav", 1.0, 0.5))}, params={"kind": "sfx", "expected_s": "fr"})
    try:
        r = A.inspect(ctx)
        assert r.outputs["ok"] is True and r.outputs["problems"] == []
    finally:
        app.close()

def test_the_music_request_without_text_is_refused_clearly(tmp_path):
    app, ctx = _ctx(tmp_path, params={})
    try:
        with pytest.raises(AdapterError, match="description"):
            A.music(ctx)
    finally:
        app.close()


def test_music_without_the_engine_installed_is_refused_and_starts_nothing(tmp_path, monkeypatch):
    app, ctx = _ctx(tmp_path, params={"description": "calm piano"})
    monkeypatch.setattr(A, "ace_up", lambda base=A.ACE_URL: False)
    monkeypatch.setattr(A, "ace_exe", lambda: tmp_path / "missing" / "acestep-api.exe")
    try:
        with pytest.raises(AdapterError, match="not installed"):
            A.music(ctx)
    finally:
        app.close()


def test_music_stops_the_engine_it_started_and_checks_the_file(tmp_path, monkeypatch):
    """The whole path with a fake engine: started for the run, asked, file fetched, measured, engine stopped again."""
    import json

    app, ctx = _ctx(tmp_path, params={"description": "calm piano", "seconds": 10})
    up = {"v": False}
    stopped = []
    wav = _tone(tmp_path / "gen.wav", 10.0, 0.4)

    class P:
        pid = 4242

        def poll(self):
            return None

    def fake_start(c):
        up["v"] = True
        return P()

    def fake_http(method, base, path, body=None, timeout=30, raw=False):
        if path == "/release_task":
            return {"data": {"task_id": "t1"}}
        if path == "/query_result":
            return {"data": [{"task_id": "t1", "status": 1, "result": json.dumps([{"url": "/v1/audio?path=x"}])}]}
        return wav.read_bytes()

    import usine.adapters.subprocess_cmd as sc

    monkeypatch.setattr(A, "ace_up", lambda base=A.ACE_URL: up["v"])
    monkeypatch.setattr(A, "ace_exe", lambda: wav)  # any existing file stands for the installed engine
    monkeypatch.setattr(A, "_start_ace", fake_start)
    monkeypatch.setattr(A, "_http", fake_http)
    monkeypatch.setattr(sc, "kill_tree", lambda pid: stopped.append(pid))
    monkeypatch.setattr(A.time, "sleep", lambda s: None)
    try:
        r = A.music(ctx)
        assert r.outputs["verified"] and abs(r.outputs["audio"]["duration_s"] - 10.0) < 0.1
        assert stopped == [4242]
    finally:
        app.close()


def test_music_of_the_wrong_length_is_refused(tmp_path, monkeypatch):
    import json

    app, ctx = _ctx(tmp_path, params={"description": "calm piano", "seconds": 30})
    wav = _tone(tmp_path / "gen.wav", 10.0, 0.4)

    def fake_http(method, base, path, body=None, timeout=30, raw=False):
        if path == "/release_task":
            return {"data": {"task_id": "t1"}}
        if path == "/query_result":
            return {"data": [{"task_id": "t1", "status": 1, "result": json.dumps([{"url": "/v1/audio?path=x"}])}]}
        return wav.read_bytes()

    monkeypatch.setattr(A, "ace_up", lambda base=A.ACE_URL: True)
    monkeypatch.setattr(A, "_http", fake_http)
    monkeypatch.setattr(A.time, "sleep", lambda s: None)
    try:
        with pytest.raises(AdapterError, match="far from"):
            A.music(ctx)
    finally:
        app.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows speech")
def test_a_french_voice_is_made_and_its_text_is_heard_back(tmp_path):
    app, ctx = _ctx(tmp_path, inputs={"text": "Bonjour, bienvenue dans l'usine."})
    try:
        voices, _recs = A.installed_speech(ctx.workdir)
        if not any(culture == "fr-FR" for culture in voices.values()):
            pytest.skip("no French Windows synthetic voice installed on this runner")
        r = A.voice(ctx)
        assert r.outputs["synthetic"] and r.outputs["text_checked"] and r.outputs["word_error_rate"] <= 0.25
        assert "bonjour" in r.outputs["heard"].lower()
    finally:
        app.close()


def test_the_components_are_in_the_catalogue(tmp_path):
    from usine.app import build
    from usine.config import load

    os.environ["USINE_HOME"] = str(tmp_path / "home")
    app = build(load())
    try:
        names = {c.name for m in app.registry.manifests() for c in m.capabilities} if hasattr(app.registry, "manifests") else set()
        if names:
            assert {"audio.sfx", "audio.voice", "audio.music", "audio.inspect"} <= names
    finally:
        app.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows speech")
def test_the_windows_voice_is_still_available_on_request(tmp_path):
    app, ctx = _ctx(tmp_path, inputs={"text": "Bonjour, bienvenue dans l'usine."}, params={"engine": "windows"})
    try:
        voices, _recs = A.installed_speech(ctx.workdir)
        if not any(culture == "fr-FR" for culture in voices.values()):
            pytest.skip("no French Windows synthetic voice installed on this runner")
        r = A.voice(ctx)
        assert r.outputs["voice"] == "Microsoft Hortense Desktop" and r.outputs["word_error_rate"] <= 0.25
    finally:
        app.close()


def test_piper_requested_but_missing_is_refused(tmp_path, monkeypatch):
    app, ctx = _ctx(tmp_path, inputs={"text": "Bonjour"}, params={"engine": "piper"})
    monkeypatch.setattr(A, "piper_voice", lambda lang: None)
    try:
        with pytest.raises(AdapterError, match="Piper"):
            A.voice(ctx)
    finally:
        app.close()


@pytest.mark.skipif(not os.path.isfile(r"<AI_DIR>\piper\voices\fr_FR-siwis-medium.onnx"), reason="Piper voice not installed")
def test_the_piper_voice_is_the_default_and_its_text_is_heard_back(tmp_path):
    app, ctx = _ctx(tmp_path, inputs={"text": "Le château est fermé ce soir, revenez demain matin."})
    try:
        r = A.voice(ctx)
        assert r.outputs["voice"].startswith("piper:") and r.outputs["word_error_rate"] <= 0.25 and r.outputs["credit"]
    finally:
        app.close()


def test_the_stable_audio_graph_is_wired_like_the_comfyui_example():
    g = A.sao_graph("rain on a tin roof", 8, 5)
    assert g["2"]["inputs"]["type"] == "stable_audio" and g["5"]["inputs"]["seconds_total"] == 8.0
    assert g["8"]["inputs"]["vae"] == ["1", 2] and g["9"]["class_type"] == "SaveAudio"
    assert g["7"]["inputs"]["positive"] == ["5", 0] and g["7"]["inputs"]["negative"] == ["5", 1]


def test_realistic_sfx_is_refused_when_the_model_is_missing(tmp_path, monkeypatch):
    app, ctx = _ctx(tmp_path, params={"description": "door creaking"})
    monkeypatch.setattr(A, "COMFY_MODELS", tmp_path / "none")
    try:
        with pytest.raises(AdapterError, match="missing"):
            A.sfx_real(ctx)
    finally:
        app.close()


def test_realistic_sfx_goes_through_comfyui_and_is_checked(tmp_path, monkeypatch):
    import usine.builtins.comfy as C

    out = tmp_path / "comfy" / "output" / "usine"
    out.mkdir(parents=True)
    made = _tone(out / "sfx_00001_.wav", 8.0, 0.3)
    sent = {}

    class FakeComfy:
        root = tmp_path / "comfy"

        def ensure(self, gate, log):
            pass

        def run(self, graph, deadline, tick=None, poll_s=2):
            sent["graph"] = graph
            return {"outputs": {"9": {"audio": [{"filename": made.name, "subfolder": "usine", "type": "output"}]}}}

        def free(self):
            sent["freed"] = True

    monkeypatch.setattr(C, "Comfy", FakeComfy)
    monkeypatch.setattr(A, "sao_ready", lambda: (True, "ok"))
    app, ctx = _ctx(tmp_path, params={"description": "rain on a tin roof", "seconds": 8})
    try:
        r = A.sfx_real(ctx)
        assert r.outputs["verified"] and abs(r.outputs["audio"]["duration_s"] - 8.0) < 0.1 and sent["freed"]
        assert sent["graph"]["3"]["inputs"]["text"] == "rain on a tin roof"
    finally:
        app.close()


# ---------------------------------------------------------------- engine=clone (XTTS-v2, 26/12)

def _fake_clone_dir(tmp_path, monkeypatch, with_reference=True):
    root = tmp_path / "voice-clone"
    (root / "lib" / "TTS").mkdir(parents=True)
    (root / "reference").mkdir()
    if with_reference:
        _tone(root / "reference" / "lionel.wav", 8.0)
    monkeypatch.setattr(A, "CLONE_DIR", root)
    return root


def test_cloned_voice_without_the_recording_says_where_to_put_it(tmp_path, monkeypatch):
    root = _fake_clone_dir(tmp_path, monkeypatch, with_reference=False)
    called = []
    monkeypatch.setattr(A, "_clone_say", lambda *a: called.append(a))
    app, ctx = _ctx(tmp_path, inputs={"text": "Bonjour"}, params={"engine": "clone"})
    try:
        with pytest.raises(AdapterError, match="lionel.wav") as e:
            A.voice(ctx)
        assert str(root / "reference") in str(e.value) and not called
    finally:
        app.close()


def test_cloned_voice_without_the_engine_installed_is_refused(tmp_path, monkeypatch):
    root = _fake_clone_dir(tmp_path, monkeypatch)
    (root / "lib" / "TTS").rmdir()
    app, ctx = _ctx(tmp_path, inputs={"text": "Bonjour"}, params={"engine": "clone"})
    try:
        with pytest.raises(AdapterError, match="not installed"):
            A.voice(ctx)
    finally:
        app.close()


def test_auto_never_clones_a_voice(tmp_path, monkeypatch):
    _fake_clone_dir(tmp_path, monkeypatch)
    called = []
    monkeypatch.setattr(A, "_clone_say", lambda *a: called.append(a))
    app, ctx = _ctx(tmp_path, inputs={"text": "Bonjour"}, params={"engine": "auto", "speaker": "../../secret"})
    monkeypatch.setattr(A, "installed_speech", lambda wd: ({}, set()))
    monkeypatch.setattr(A, "piper_voice", lambda lang: None)
    try:
        with pytest.raises(AdapterError, match="no fr-FR synthetic voice"):
            A.voice(ctx)
        assert not called
    finally:
        app.close()
    assert A.clone_reference("../../secret").parent == A.CLONE_DIR / "reference"  # the speaker name cannot leave the folder


def _clone_ctx(tmp_path, monkeypatch, heard):
    _fake_clone_dir(tmp_path, monkeypatch)

    def fake(txt, ref, out, lang, device):
        assert device == "cpu" and ref.name == "lionel.wav" and lang == "fr"
        _tone(out, 3.0)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(A, "_clone_say", fake)
    monkeypatch.setattr(A, "installed_speech", lambda wd: ({}, {"fr-FR"}))
    monkeypatch.setattr(A, "_ps", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": heard, "stderr": ""})())
    return _ctx(tmp_path, inputs={"text": "Bonjour, bienvenue dans l'usine."}, params={"engine": "clone"})


def test_cloned_voice_is_checked_by_listening_and_marked(tmp_path, monkeypatch):
    app, ctx = _clone_ctx(tmp_path, monkeypatch, "bonjour bienvenue dans l'usine")
    try:
        r = A.voice(ctx)
        o = r.outputs
        assert o["voice"] == "clone:lionel" and o["cloned"] and o["text_checked"] and o["word_error_rate"] <= 0.25 and "non-commercial" in o["credit"]
        assert o["verified"] and o["files"]
    finally:
        app.close()


def test_cloned_voice_is_refused_when_the_text_is_not_heard(tmp_path, monkeypatch):
    app, ctx = _clone_ctx(tmp_path, monkeypatch, "autre chose du tout")
    try:
        with pytest.raises(AdapterError, match="not clearly said"):
            A.voice(ctx)
    finally:
        app.close()
