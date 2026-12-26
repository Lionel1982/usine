from usine.builtins import edits

ENGINE = "export const A = 1;\n\nexport function apply(card) {\n  return card;\n}\n\nfunction other() {\n  return 2;\n}\n"


def test_an_exact_block_is_replaced_and_the_rest_is_kept():
    changed, problems = edits.apply(
        {"src/engine.js": ENGINE.replace("\n", "\r\n")},
        {"edits": [{"path": "src/engine.js", "find": "  return card;\n", "replace": "  return card || null;\n"}], "files": []},
    )
    assert not problems
    assert changed["src/engine.js"] == ENGINE.replace("return card;", "return card || null;").replace("\n", "\r\n")


def test_a_block_that_is_absent_or_repeated_is_said():
    for find in ("return 3;", "return "):
        _, problems = edits.apply({"a.js": ENGINE}, {"edits": [{"path": "a.js", "find": find, "replace": "x"}]})
        assert problems


def test_a_big_existing_file_is_never_taken_back_whole():
    big = "const x = 1;\n" * 2000
    _, problems = edits.apply({"a.js": big}, {"edits": [], "files": [{"path": "a.js", "content": "const x = 2;"}]})
    assert "edits" in problems[0]
    assert edits.is_big({"a.js": big}) and not edits.is_big({"a.js": ENGINE})


def test_the_excerpt_holds_the_asked_blocks_verbatim():
    code = edits.excerpt({"src/engine.js": ENGINE}, [{"path": "src/engine.js", "names": ["apply"]}])
    assert "export function apply(card) {\n  return card;\n}" in code and "function other" not in code
    assert "src/engine.js" in edits.index({"src/engine.js": ENGINE}) and "apply" in edits.index({"src/engine.js": ENGINE})


def test_broken_javascript_is_caught():
    assert edits.syntax_problems({"a.mjs": "export function f( {\n"})
    assert not edits.syntax_problems({"a.mjs": "export const a = 1;\n"})


def test_a_small_existing_file_is_not_taken_back_whole_either():
    _, problems = edits.apply({"a.js": ENGINE}, {"edits": [], "files": [{"path": "a.js", "content": "export const A = 1;"}]})
    assert "edits" in problems[0]


def test_one_refused_file_leaves_the_others_unwritten():
    import pytest

    from usine.builtins import software

    saved = []
    ctx = type("Ctx", (), {"save_text": lambda self, name, content, **kw: saved.append(name)})()
    with pytest.raises(Exception, match="shrink"):
        software.save_project(
            ctx, "game", [{"path": "cards.js", "content": "new"}, {"path": "engine.js", "content": "x"}], before={"engine.js": "y" * 100}
        )
    assert saved == []


def test_a_change_answered_with_tests_only_is_refused():
    from usine.builtins import software

    ctx = type("Ctx", (), {"params": {"instruction": "Implement the new cards in the game"}})()
    assert software._tests_only(ctx, ["tests/t14_pirates.mjs"])
    assert not software._tests_only(ctx, ["tests/t14_pirates.mjs", "src/cards.js"])
    ctx.params["instruction"] = "Write tests for the new cards"
    assert not software._tests_only(ctx, ["tests/t14_pirates.mjs"])


def test_a_change_is_made_in_several_rounds_and_saved_once(monkeypatch):
    from usine.builtins import software

    answers = [
        {"read": [{"path": "src/engine.js", "names": ["apply"]}]},
        {"summary": "first", "done": False, "edits": [{"path": "src/engine.js", "find": "return card;", "replace": "return card || null;"}]},
        {"summary": "second", "done": True, "edits": [{"path": "src/engine.js", "find": "return card || null;", "replace": "return card || 0;"}]},
    ]
    prompts, saved = [], []

    def fake(ctx, role, prompt, schema, check=None, **kw):
        prompts.append(prompt)
        ans = answers[len(prompts) - 1]
        assert not check or check(ans) is None
        return ans

    monkeypatch.setattr(software, "ask_json", fake)
    monkeypatch.setattr(software, "_brief", lambda ctx: "brief")
    task = type("Task", (), {"capability": "software.change"})()
    ctx = type("Ctx", (), {"task": task, "params": {}, "save_text": lambda self, name, content, **kw: saved.append(content)})()
    files = {"src/engine.js": ENGINE}
    res = software._change_by_blocks(ctx, "game", files, files, "CHANGE TO MAKE: x")
    assert res.outputs["files"] == ["src/engine.js"] and len(saved) == 1 and "return card || 0;" in saved[0]
    assert "ALREADY DONE" in prompts[2] and "return card || null;" in prompts[2]


def test_a_path_written_from_the_root_is_the_project_file():
    for path in ("/src/engine.js", "./src/engine.js", "game/src/engine.js"):
        changed, problems = edits.apply({"src/engine.js": ENGINE}, {"edits": [{"path": path, "find": "return 2;", "replace": "return 3;"}]})
        assert not problems and list(changed) == ["src/engine.js"]
    assert "function other" in edits.excerpt({"src/engine.js": ENGINE}, [{"path": "/src/engine.js", "names": ["other"]}])


def test_a_find_with_other_spacing_is_matched_to_the_text_of_the_file():
    code = "function a() {\n    return 1;\n}\n"
    changed, problems = edits.apply({"a.js": code}, {"edits": [{"path": "a.js", "find": "function a() {\n  return 1;", "replace": "function a() {\n  return 2;"}]})
    assert not problems and "return 2;" in changed["a.js"] and "}" in changed["a.js"]


def test_a_missing_find_says_which_file_holds_the_line():
    files = {"src/config.js": "export const A = 1;\n", "src/cards.js": "  souffle: ritual('Second souffle', 10),\n"}
    _, problems = edits.apply(files, {"edits": [{"path": "src/config.js", "find": "souffle: ritual('Second souffle', 10),", "replace": "x"}]})
    assert "src/cards.js" in problems[0]
    _, problems = edits.apply(files, {"edits": [{"path": "src/cards.js", "find": "  souffle: ritual('Second souffle', 11),", "replace": "x"}]})
    assert "nearest line" in problems[0]
