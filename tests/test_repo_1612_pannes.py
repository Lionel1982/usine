"""16/12 evening: the three failed requests of the dashboard (data program, pictures of a delivered game, card series)."""

from types import SimpleNamespace

from usine.builtins import software, structured


def test_a_line_break_left_inside_a_one_line_python_string_is_written_back_as_backslash_n():
    broken = "def svg(w):\n    out = f'<svg width=\"{w}\">\n'  # it's the header\n    doc = '''a\nb'''\n    return out + doc\n"
    answer = {"files": [{"path": "app.py", "content": broken}]}
    assert software.python_syntax_errors(answer) is None
    ns = {}
    exec(answer["files"][0]["content"], ns)
    assert ns["svg"](3) == '<svg width="3">\na\nb'


def test_a_really_broken_python_file_is_still_refused():
    answer = {"files": [{"path": "app.py", "content": "def f(:\n    pass\n"}]}
    assert "app.py" in software.python_syntax_errors(answer)
    assert answer["files"][0]["content"] == "def f(:\n    pass\n"


class Store:
    def __init__(self, arts=(), tasks=()):
        self.arts, self.tasks = list(arts), list(tasks)

    def find(self, model, **kw):
        return self.arts if model.__name__ == "Artifact" else self.tasks


def art(name, text, version=1):
    return SimpleNamespace(name=name, version=version, metadata={}, text=text)


def ctx_for(arts, saved=None):
    store = Store(arts)
    return SimpleNamespace(
        task=SimpleNamespace(ticket_id="t", id="x"),
        artifacts=SimpleNamespace(store=store, read_text=lambda a: a.text),
        save_text=lambda name, content, **kw: saved.append(name),
    )


def test_a_path_that_repeats_the_project_name_is_the_existing_file():
    saved = []
    software.save_project(ctx_for([], saved), "app", [{"path": "app/index.html", "content": "<img>x"}], before={"index.html": "<p>x"})
    assert saved == ["app/index.html"]


def test_a_real_sub_folder_with_the_project_name_is_kept():
    saved = []
    software.save_project(ctx_for([], saved), "app", [{"path": "app/__init__.py", "content": "x = 1\n"}])
    assert saved == ["app/app/__init__.py"]


def test_a_copy_written_under_the_project_name_twice_is_not_read():
    files = software.load_project(ctx_for([art("app/index.html", "one"), art("app/app/index.html", "two")]), "app")
    assert files == {"index.html": "one"}


def test_javascript_tests_are_run_with_node_not_pytest():
    assert software.test_command({"logic.js": "", "tests/logic.test.js": ""}) == ["node", "--test", "tests/logic.test.js"]
    assert software.test_command({"app.py": "", "tests/test_app.py": ""}) is None


def test_a_refused_answer_is_told_to_the_model():
    files = {"logic.js": "const a = 1;\n" * 100, "tests/a.test.js": "assert.ok(1)\n"}
    short = {"files": [{"path": "logic.js", "content": "const a = 2;"}]}
    assert "complete" in software.answer_problems(short, files)
    same = {"files": [{"path": "logic.js", "content": files["logic.js"]}]}
    assert "changes nothing" in software.answer_problems(same, files)
    weaker = {"files": [{"path": "tests/a.test.js", "content": "// nothing\n"}]}
    assert "assertion" in software.answer_problems(weaker, files)


def test_the_listed_items_of_a_change_are_made_one_at_a_time():
    series = {"cards": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}], "theme": "x"}
    assert [i["id"] for i in software.listed_items({"series": series, "project": "game"})] == ["a", "b"]
    assert software.listed_items({"request": "x", "tags": ["a", "b"]}) == []


def sim(c, s):
    return {"by_players": {"4": {"win_rate_by_school": {"C": c, "S": s}}}}


def threshold_ctx(inputs, params=None):
    params = params or {
        "rules": [{"path": "by_players.*.win_rate_by_school.*", "min": 0.75, "max": 1.25}],
        "repair_project": "game",
        "rerun": {"title": "Simulate again", "capability": "game.simulate", "inputs": {"overrides": {}, "games": 300}},
    }
    task = SimpleNamespace(title="Check the balance", capability="check.thresholds", inputs={"data": {"from_task": "sim"}})
    return SimpleNamespace(inputs=inputs, params=params, task=task)


def test_out_of_bounds_the_game_is_first_measured_without_the_change():
    res = structured.thresholds(threshold_ctx({"data": sim(0.70, 1.4)}))
    base, check = res.continuation
    assert base["capability"] == "game.simulate" and base["inputs"] == {"games": 300}
    assert check["capability"] == "check.thresholds" and check["depends_on"] == [base["id"]]
    assert check["inputs"] == {"data": {"from_task": "sim"}, "baseline": {"from_task": base["id"]}}


def test_what_was_already_out_of_bounds_is_not_blamed_on_the_change():
    res = structured.thresholds(threshold_ctx({"data": sim(0.71, 1.27), "baseline": sim(0.70, 1.25)}))
    assert res.outputs["passed"] and res.outputs["already_out"] == 2


def test_what_the_change_makes_worse_is_still_refused_and_the_baseline_follows():
    res = structured.thresholds(threshold_ctx({"data": sim(0.71, 1.40), "baseline": sim(0.70, 1.25)}))
    assert [p for p in res.outputs["problems"] if ".S" in p] and len(res.outputs["problems"]) == 1
    assert "baseline" in res.continuation[-1]["inputs"]


def test_an_item_of_the_list_is_not_done_while_its_id_is_nowhere_in_the_code(monkeypatch):
    from usine.builtins import software

    seen = []

    def fake(ctx, role, prompt, schema, check=None, **kw):
        if "read" in str(schema.get("properties", {}).keys()):
            return {"read": [{"path": "src/cards.js", "names": []}]}
        other = {"summary": "s", "done": True, "edits": [{"path": "src/cards.js", "find": "const A = 1;", "replace": "const A = 1; // canonnade"}]}
        seen.append(check(other))
        card = "abordage" if len(seen) == 1 else "coffre"
        good = {"summary": "s", "done": True, "edits": [{"path": "src/cards.js", "find": "const A = 1;", "replace": f"const A = 1; // {card}"}]}
        if card == "coffre":
            good["edits"][0].update(find="const A = 1;", replace="const A = 1; // coffre")
        assert check(good) is None
        return good

    monkeypatch.setattr(software, "ask_json", fake)
    monkeypatch.setattr(software, "_brief", lambda ctx: "brief")
    task = type("Task", (), {"capability": "software.change"})()
    inputs = {"series": {"cards": [{"id": "abordage"}, {"id": "coffre"}]}}
    ctx = type("Ctx", (), {"task": task, "params": {}, "inputs": inputs, "save_text": lambda self, *a, **kw: None})()
    files = {"src/cards.js": "const A = 1;\n"}
    software._change_by_blocks(ctx, "game", files, files, "CHANGE TO MAKE: x")
    assert seen and all("is not in the code" in p for p in seen)
