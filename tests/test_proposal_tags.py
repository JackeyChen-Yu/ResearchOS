"""Table annotations are optional. Proposed changes must never become measured facts."""

import json

import pytest
from pydantic import ValidationError

from researchos.contracts import ReportDraft
from researchos.providers.library import MultiPaperDraft, StudyComparisonDraft


def example():
    return {
        "summary_claims": [
            {"claim_id": "f", "kind": "fact", "text": "Measured", "evidence_ids": ["a"]},
            {"claim_id": "p", "kind": "proposal", "text": "Measure again", "evidence_ids": ["a"]},
        ],
        "assignments": {"f": "metric", "p": "proposal"},
    }


def test_only_the_standard_study_writer_can_discard_redundant_proposal_tags():
    raw = example()
    draft = StudyComparisonDraft.model_validate_json(json.dumps(raw))
    assert draft._omitted_tags == 1
    assert draft.assignments == {"f": "metric"}
    assert draft.model_dump(mode="json")["summary_claims"] == raw["summary_claims"]
    with pytest.raises(ValidationError):
        MultiPaperDraft.model_validate(raw)
    with pytest.raises(ValidationError):
        ReportDraft.model_validate(raw)
    assert StudyComparisonDraft.model_validate(draft.model_dump())._omitted_tags == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"f": "proposal"},
        {"unknown": "proposal"},
        {"p": "proposals"},
        {"f": "bad"},
        {" p": "proposal"},
        {"p": None},
        {"p": {"kind": "proposal"}},
        {str(i): "result" for i in range(23)},
    ],
)
def test_do_not_recover_unknown_ids_oversized_maps_or_illegal_fields(bad):
    raw = example()
    raw["assignments"].update(bad)
    with pytest.raises(ValidationError):
        StudyComparisonDraft.model_validate(raw)


def test_duplicate_claim_or_malformed_body_still_invalid():
    raw = example()
    raw["summary_claims"].append(raw["summary_claims"][1])
    with pytest.raises(ValidationError):
        StudyComparisonDraft.model_validate(raw)
    raw = example()
    raw["summary_claims"][0]["unexpected"] = True
    with pytest.raises(ValidationError):
        StudyComparisonDraft.model_validate(raw)
