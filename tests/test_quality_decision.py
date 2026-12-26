from usine.review import quality_decision


def test_acceptance_requires_evidence():
    assert quality_decision({"accepted": True})["decision"] == "insufficient_evidence"
    assert quality_decision({"accepted": True, "evidence": ["mesh facts"]})["decision"] == "accepted"


def test_defect_requests_correction_and_detects_no_progress():
    first = quality_decision({"evidence": ["facts"], "defects": ["texture"]})
    assert first["decision"] == "correct" and not first["no_progress"]
    second = quality_decision({"evidence": ["facts"], "defects": ["texture"]}, first)
    assert second["decision"] == "correct" and second["no_progress"]


def test_regression_takes_priority_over_acceptance():
    result = quality_decision({"accepted": True, "evidence": ["facts"], "regressions": ["UV lost"]})
    assert result["decision"] == "correct"


def test_reserved_acceptance_is_distinct():
    assert quality_decision({"acceptable": True, "evidence": ["report"]})["decision"] == "accepted_with_reservations"
