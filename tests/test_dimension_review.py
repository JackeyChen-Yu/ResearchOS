"""Real StateGraph with local HTTP contract fixtures. No evaluation scores or model calls."""

import json

import httpx
import pytest
from test_comparison_workflow import comparison
from test_paper_study import ALPHA, BETA, add_alpha, study
from test_pdf_research import model_contract, pdf
from test_phase2_live import output, settings

from researchos.api.claim_receipts import check_claim_receipts
from researchos.evidence.report import cited_claims_digest
from researchos.persistence.library import Library, LibraryPaper
from researchos.providers.papers import DimensionReview
from researchos.service import execute


def test_optional_dimensions_reject_invalid_annotations_without_losing_verdicts():
    values = {"a": "result", "b": "conditions", "c": "made_up", "d": None, "e": "metric"}
    review = DimensionReview.model_validate({"items": [], "dimensions": values})
    checked = review.as_review({"a", "b", "c", "d"})
    assert checked._labels == {"a": "result"} and checked.model_dump() == {"items": ()}
    for bad in ("result", None, [], {"x": 42}):
        assert not DimensionReview.model_validate({"items": [], "dimensions": bad}).dimensions


def _run(tmp_path, *, labels=None, repair=None, calls=6, proposal=False):
    conf = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    lib = Library(conf.researchos_data_dir)
    add_alpha(lib)
    beta = lib.add(LibraryPaper(title="Beta", arxiv_id=BETA + "v1"))
    lib.put_pdf(pdf("Beta feedback methods"), paper_id=beta.id)
    roles = []
    contract = model_contract(roles)

    def respond(req):
        system, user = json.loads(req.content)["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        data = json.loads(user["content"])
        if role in ("planner", "critic"):
            return contract(req)
        roles.append(role)
        if role == "writer":
            if roles.count(role) == 2:
                assert repair
                if repair == "timeout":
                    raise httpx.ReadTimeout("contract test")
                if repair == "truncate":
                    raw = output({}).json()
                    raw["choices"][0]["finish_reason"] = "length"
                    return httpx.Response(200, json=raw)
                if repair == "reject":
                    return output({"edits": [{"claim_id": "not-issued", "text": "Never publish"}]})
                if repair in ("verify_failure", "negative") and "issues" in data:
                    return output({"edits": [{"claim_id": "Beta", "text": "Edited"}]})
            ids = {
                data["papers"][str(row["paper_index"])]: row["evidence_id"]
                for row in data["evidence"]
            }
            value = comparison(ids)
            if proposal:
                assert "建议不要填入 assignments" in system["content"]
                value["sections"][0]["claims"].append(
                    {
                        "claim_id": "plan",
                        "text": "Repeat the experiment",
                        "kind": "proposal",
                        "evidence_ids": [ids["Alpha"]],
                    }
                )
                value["assignments"]["plan"] = "proposal"
            if roles.count(role) == 2:
                assert value["sections"][0]["claims"][0]["claim_id"] == "Beta"
                value["sections"][0]["claims"][0]["text"] = "Edited"
            if not repair:
                del value["assignments"]["Beta"]
                value["assignments"]["eta"] = "result"
            return output(value)
        assert role == "verify"
        if proposal:
            assert any(
                c["claim_id"] == "plan"
                and c["text"] == "Repeat the experiment"
                and c["evidence_ids"]
                for c in data["claims"]
            )
        if repair == "verify_failure" and roles.count(role) == 2:
            return output({"wrong": "contract"})
        initial = roles.count(role) == 1
        judgments = []
        for claim in data["claims"]:
            key = claim["claim_id"]
            outcome = "supported"
            if key == "Beta" and repair:
                outcome = "partial" if initial else "contradicted"
            judgments.append({"claim_id": key, "verdict": outcome, "reason": "scope"})
        body = {"items": judgments}
        if not repair:
            assert "dimensions" in system["content"]
            if labels is not None:
                body["dimensions"] = labels
        return output(body)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        run = execute(
            study(ALPHA, BETA, procedure_focus=True, max_model_calls=calls),
            tmp_path,
            settings=conf,
            client=http,
        )
    report = run.report
    events = (run.directory / "events.jsonl").read_bytes()
    assert check_claim_receipts(run.directory, report, events, require_receipt=True)
    trace = json.loads((run.directory / "retrieval.json").read_bytes())
    assert trace["published_ids"] == [ref.evidence.evidence_id for ref in report.references]
    assert report.references
    return report, roles, [json.loads(s) for s in events.splitlines()]


def test_redundant_proposal_tag_does_not_bypass_review_or_spend_a_second_draft(tmp_path):
    report, roles, events = _run(tmp_path, labels={"Beta": "metric"}, proposal=True, calls=4)
    assert roles == ["planner", "critic", "writer", "verify"]
    normalizations = [e["details"] for e in events if e["event_type"] == "model_output_normalized"]
    assert normalizations == [{"proposal_tags": 1}]
    plan = report.sections[0].claims[-1]
    assert plan.kind == "proposal" and plan.text == "Repeat the experiment" and plan.evidence_ids
    for paper in report.comparison.papers:
        assert all(plan not in paper.claims_for(field) for field in paper.cells)


@pytest.mark.parametrize("calls", [4, 6])
def test_verified_facts_fill_only_the_missing_dimension_in_one_pass(tmp_path, calls):
    report, roles, events = _run(
        tmp_path,
        labels={"Beta": "metric", "Alpha": "method", "scope": "result", "eta": "result"},
        calls=calls,
    )
    assert roles == ["planner", "critic", "writer", "verify"]
    assert report.status == "completed"
    first, second = report.comparison.papers
    assert set(first.cells) == {"metric", "limitation"} and set(second.cells) == {"metric"}
    assert second.cells["metric"].text == "Beta uses Accuracy"
    assert report.comparison.conditions.claim_id == "scope"
    assert [
        e["details"]["count"] for e in events if e["event_type"] == "study_dimensions_added"
    ] == [1]


@pytest.mark.parametrize("labels", [None, {}, {"eta": "method"}, {"Beta": "conditions"}])
def test_uncategorized_fact_remains_readable_and_does_not_trigger_a_rewrite(tmp_path, labels):
    report, roles, events = _run(tmp_path, labels=labels)
    assert roles == ["planner", "critic", "writer", "verify"]
    assert report.status == "partial" and report.stop_reason == "incomplete_comparison"
    assert not report.comparison.papers[1].cells
    assert any(c.text == "Beta uses Accuracy" for c in report.iter_claims())
    assert any(e["event_type"] == "study_dimensions_missing" for e in events)


@pytest.mark.parametrize("failure", ["reject", "timeout", "truncate", "verify_failure", "negative"])
def test_failed_repair_preserves_only_the_first_supported_statements(tmp_path, failure):
    report, roles, events = _run(tmp_path, repair=failure)
    assert report.status == "partial"
    assert roles.count("writer") == 2
    assert roles.count("verify") == (2 if failure in ("verify_failure", "negative") else 1)
    assert report.comparison.papers[0].cells["metric"].text == "Alpha uses F1"
    assert not report.comparison.papers[1].cells
    assert not any(c.claim_id == "Beta" or c.text == "Edited" for c in report.iter_claims())
    restored = [e for e in events if e["event_type"] == "study_revision_rejected"]
    if failure == "negative":
        assert not restored
    else:
        assert len(restored) == 1
        assert restored[0]["details"]["restored_claims_sha256"] == cited_claims_digest(report)
        assert any("修订未完成" in item.text for item in report.limitations)
