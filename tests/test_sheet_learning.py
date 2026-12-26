from usine import modeler


def _row(wf, ok, detail="", constraint_only=False):
    return {"workflow": wf, "ok": ok, "detail": detail, "constraint_only": constraint_only}


def test_refusals_about_missing_named_files_do_not_count_against_a_workflow():
    rows = modeler.history([{"skill": modeler.SKILL, "component": "w", "ok": False, "goal": "photo,character|x",
                             "detail": "livrable demandé absent : esquisses.png; livrable demandé absent : README.md"},
                            {"skill": modeler.SKILL, "component": "w", "ok": False, "goal": "photo,character|x", "detail": "visage flou; livrable demandé absent : esquisses.png"}])
    assert rows[0]["constraint_only"] is True and rows[1]["constraint_only"] is False


def test_the_sheet_route_is_tried_then_judged_on_real_verdicts_either_way():
    assert modeler.sheet_preferred([], "sheet", "single")[0] is True  # starting knowledge, tried before being judged
    bad = [_row("sheet", False, "visage flou") for _ in range(3)] + [_row("single", True) for _ in range(3)]
    assert modeler.sheet_preferred(bad, "sheet", "single")[0] is False  # the factory changes its mind on evidence
    good = [_row("sheet", True) for _ in range(3)] + [_row("single", False, "texture floue") for _ in range(3)]
    assert modeler.sheet_preferred(good, "sheet", "single")[0] is True
    paperwork = [_row("sheet", False, "x", True) for _ in range(5)] + [_row("sheet", True), _row("sheet", True)]
    assert modeler.sheet_preferred(paperwork, "sheet", "single")[0] is True