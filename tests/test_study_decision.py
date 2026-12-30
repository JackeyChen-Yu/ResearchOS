"""The parser never relaxes tool actions or hides malformed review payloads."""

import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from researchos.providers.library import GoalEvidenceReview
from researchos.providers.study_decision import CheckedDecision


def decision(count, kind="write"):
    ids = [f"ev-{index:016x}" for index in range(count)]
    return {
        "task_id": "review",
        "summary": "Examine the selected records.",
        "verdict": "supported",
        "support_ids": ids[::3],
        "counter_ids": ids[1::3],
        "goal_evidence": {"question": ids[2::3]},
        "stop_recommendation": True,
        "action": {"kind": kind, "reason": "Ready.", "papers": [1], "evidence_ids": ids},
    }


def test_advertised_schema_still_has_six_as_the_bound():
    schema = CheckedDecision.model_json_schema()
    assert schema["$defs"]["SuggestedAction"]["properties"]["evidence_ids"]["maxItems"] == 6
    assert schema["properties"] == GoalEvidenceReview.model_json_schema()["properties"]


@pytest.mark.parametrize("count", [0, 1, 6])
@pytest.mark.parametrize("kind", ["write", "search", "reselect", "inspect_page"])
def test_in_range_decisions_remain_identical(count, kind):
    data = decision(count, kind)
    data["support_ids"] = []  # no new redundancy requirement for ordinary actions
    assert CheckedDecision.model_validate(data).model_dump() == (
        GoalEvidenceReview.model_validate(data).model_dump()
    )


@pytest.mark.parametrize("count", [7, 8, 18])
def test_only_redundant_write_echo_can_be_omitted_without_mutating_input(count):
    data = decision(count)
    snapshot = deepcopy(data)
    with pytest.raises(ValidationError):
        GoalEvidenceReview.model_validate(data)
    expected = deepcopy(data)
    expected["action"]["evidence_ids"] = []
    baseline = GoalEvidenceReview.model_validate(expected).model_dump()
    checked = CheckedDecision.model_validate_json(json.dumps(data))
    assert isinstance(checked, GoalEvidenceReview)
    assert checked.model_dump() == baseline
    assert CheckedDecision.model_validate(data) == checked
    assert data == snapshot
    data["action"]["evidence_ids"] = tuple(data["action"]["evidence_ids"])
    assert CheckedDecision.model_validate(data) == checked


@pytest.mark.parametrize("kind", ["search", "reselect", "inspect_page", "unknown"])
def test_nonwriting_commands_must_still_reject_a_seventh_id(kind):
    with pytest.raises(ValidationError):
        CheckedDecision.model_validate_json(json.dumps(decision(7, kind)))


def test_nonredundant_duplicate_and_overbudget_ids_fail():
    missing = decision(8)
    missing["counter_ids"].pop()
    duplicate = decision(8)
    duplicate["action"]["evidence_ids"][-1] = duplicate["action"]["evidence_ids"][0]
    for data in (missing, duplicate, decision(19)):
        with pytest.raises(ValidationError) as exc:
            CheckedDecision.model_validate_json(json.dumps(data))
        assert exc.value.errors()[0]["loc"] == ("action", "evidence_ids")


@pytest.mark.parametrize(
    "bad", ["", " ", "unknown", "ev-0001", "ev-0000000000000001 ", None, 9, [], {}]
)
def test_invalid_echoes_still_fail_even_if_repeated_in_another_field(bad):
    data = decision(8)
    data["action"]["evidence_ids"][-1] = bad
    data["counter_ids"][-1] = bad
    with pytest.raises(ValidationError):
        CheckedDecision.model_validate_json(json.dumps(data))


@pytest.mark.parametrize(
    "change",
    [
        {"unknown": True},
        {"summary": "x" * 321},
        {"goal_evidence": {"hint": "not-a-list"}},
        {"support_ids": [None]},
        {"gap": {}},
        {"counter_ids": [False]},
        {"goal_evidence": {str(i): [] for i in range(7)}},
        {"action": {"reason": "  "}},
        {"action": {"extra": "unrecognized"}},
        {"action": {"papers": [1, 2, 3, 4]}},
        {"action": {"evidence_ids": "invalid"}},
    ],
)
def test_overflow_must_not_mask_independent_errors(change):
    data = decision(8)
    data["support_ids"] = data["action"]["evidence_ids"][:]
    if "action" in change:
        data["action"].update(change["action"])
    else:
        data.update(change)
    with pytest.raises(ValidationError) as original:
        GoalEvidenceReview.model_validate(data)
    with pytest.raises(ValidationError) as checked:
        CheckedDecision.model_validate(data)
    assert checked.value.errors() == original.value.errors()


def test_unused_oversized_action_cannot_mask_empty_provenance():
    data = decision(8)
    data["support_ids"].append("   ")
    with pytest.raises(ValidationError):
        CheckedDecision.model_validate(data)
