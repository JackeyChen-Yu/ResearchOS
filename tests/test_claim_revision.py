"""In-process graph and local contract tests. No network or model results used for scoring."""

import json

import httpx
import pytest
from test_paper_study import ALPHA, add_alpha, study
from test_pdf_research import model_contract
from test_phase2_live import output, settings

from researchos.contracts import Claim, ReportDraft, Section
from researchos.persistence.library import Library
from researchos.providers.chat import ModelError
from researchos.providers.claim_revision import Correction, Corrections, revision_for
from researchos.providers.papers import SemanticReview, Verdict
from researchos.service import execute


def example():
    a = Claim(claim_id="a", kind="fact", text="Keep", evidence_ids=("e",))
    b = Claim(claim_id="b", kind="inference", text="Revise", evidence_ids=("e", "f"))
    draft = ReportDraft(
        summary_claims=(a,),
        sections=(Section(title="Body", claims=(b,)),),
        assignments={"a": "method", "b": "conditions"},
    )
    review = SemanticReview(
        items=(
            Verdict(claim_id="a", verdict="supported", reason="ok"),
            Verdict(claim_id="b", verdict="partial", reason="omit extrapolation"),
        )
    )
    return draft, {"b": "语义核验：partial"}, review


def test_only_text_can_change_and_reviewer_must_cover_the_whole_draft():
    draft, invalid, review = example()
    plan = revision_for(draft, invalid, review)
    assert plan and plan.reasons == {"b": "omit extrapolation"}
    fixed = plan.apply(Corrections(edits=(Correction(claim_id="b", text="Narrower"),)))
    assert fixed.summary_claims == draft.summary_claims and fixed.assignments == draft.assignments
    original = draft.sections[0].claims[0]
    assert original.text == "Revise"
    assert fixed.sections[0].claims == (original.model_copy(update={"text": "Narrower"}),)
    assert revision_for(draft, {"b": "missing source"}, review) is None
    assert revision_for(draft, invalid, SemanticReview(items=review.items[1:])) is None
    assert revision_for(draft, invalid, SemanticReview(items=review.items * 2)) is None
    for name, text in [("a", "outside"), ("b", "Revise"), ("b", "Keep")]:
        with pytest.raises(ModelError):
            plan.apply(Corrections(edits=(Correction(claim_id=name, text=text),)))


@pytest.mark.parametrize("scenario", ["correct", "other_id", "timeout", "still_partial", "missing"])
def test_graph_repairs_once_and_never_publishes_an_unchecked_patch(tmp_path, scenario):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    add_alpha(Library(config.researchos_data_dir))
    roles = []
    original = model_contract(roles, assign_facts=True)
    contexts = []

    def respond(request):
        user = json.loads(request.content)["messages"][1]
        content = json.loads(user["content"])
        if "issues" in content:
            roles.append("writer")
            assert len(content["issues"]) == 1
            issue = content["issues"][0]
            assert (issue["claim_id"], issue["reason"]) == ("claim", "narrow scope")
            assert issue["evidence_ids"] == contexts[0][0]["evidence_ids"]
            if scenario == "timeout":
                raise httpx.ReadTimeout("unconfirmed")
            name = "f0" if scenario == "other_id" else "claim"
            return output({"edits": [{"claim_id": name, "text": "Only Alpha"}]})
        result = original(request)
        if roles[-1] == "verify":
            contexts.append(content["claims"])
            data = json.loads(result.json()["choices"][0]["message"]["content"])
            if len(contexts) == 1 or scenario == "still_partial":
                data["items"][0].update(verdict="partial", reason="narrow scope")
            elif scenario == "missing":
                data["items"].pop(0)
            return output(data)
        return result

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(study(ALPHA, max_model_calls=6), tmp_path, settings=config, client=client)
    assert roles[:5] == ["planner", "critic", "writer", "verify", "writer"]
    if scenario in ("timeout", "other_id"):
        assert len(roles) == 5
    else:
        assert roles[5:] == ["verify"]
        assert contexts[1][1:] == contexts[0][1:]
        assert contexts[1][0] == {**contexts[0][0], "text": "Only Alpha"}
    texts = {c.claim_id: c.text for c in run.report.summary_claims}
    assert texts["f0"] == "Alpha feedback"
    if scenario == "correct":
        assert texts["claim"] == "Only Alpha" and run.report.status == "completed"
    else:
        assert "claim" not in texts and run.report.status == "partial"
    if scenario == "missing":
        assert "未获得核验结果" in run.report.limitations[-1].text
