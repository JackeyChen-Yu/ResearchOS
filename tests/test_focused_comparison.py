"""The structured writer uses the existing live graph and isolated test transports."""

import json

import httpx
import pytest
from pydantic import ValidationError
from test_adaptive_study import output, query, read_request, review, setup, supported

from researchos.providers.comparison import FocusedComparison
from researchos.providers.library import compact_progress
from researchos.providers.papers import QuestionReview
from researchos.service import execute


def test_reference_only_unique_exact_progress_and_preserve_history():
    row = {"objective": "a", "acceptance": "b", "terms": ["x"], "status": "empty"}
    goals = {"one": "a。完成条件：b"}
    assert compact_progress([row], goals) == [{"goal_id": "one", "terms": ["x"], "status": "empty"}]
    assert row["acceptance"] == "b"
    assert compact_progress([row], {"one": "different"}) == [row]
    assert compact_progress([row], {**goals, "two": goals["one"]}) == [row]


def example(a="ea", b="eb"):
    facts = [
        dict(dimension="method", text="Alpha uses feedback.", evidence_ids=[a]),
        dict(dimension="budget", text="Beta uses 680 core days.", evidence_ids=[b]),
    ]
    inference = dict(text="The two papers use different metrics.", evidence_ids=[a, b])
    return {"facts": facts, "comparison": [inference]}


def test_dimensions_are_inseparable_from_facts_and_draft_ids_do_not_collide():
    data = example()
    parsed = FocusedComparison.model_validate(data)
    first = parsed.draft(amendment=False, english=True)
    assert [s.title for s in first.sections] == ["Method", "Budget"]
    assert first.assignments == {
        "study-comparison-1": "conditions",
        "study-fact-1": "method",
        "study-fact-2": "budget",
    }
    repair = parsed.draft(amendment=True, english=False)
    assert len(repair.summary_claims) == 3 and not repair.sections
    assert set(first.assignments).isdisjoint(repair.assignments)
    assert all(c.evidence_ids for c in repair.iter_claims())
    with pytest.raises(ValidationError):
        FocusedComparison.model_validate({**data, "facts": data["facts"] * 6})
    data["facts"][0]["dimension"] = "conditions"
    with pytest.raises(ValidationError):
        FocusedComparison.model_validate(data)


def test_require_original_question_even_when_subquestions_covered():
    with pytest.raises(ValidationError):
        QuestionReview.model_validate(
            {"items": [], "coverage": [dict(goal_id="pdf-1", status="covered", claim_ids=["a"])]}
        )


@pytest.mark.parametrize(
    "scenario",
    [
        "exact",
        "missing_question",
        "wrong_scope",
        "unbound",
        "counter",
        "repair",
        "irrelevant",
        "duplicates",
        "missing_excerpt",
    ],
)
@pytest.mark.parametrize("revision", [11, 13, 14, 15, 16, 17])
def test_live_graph_focus(tmp_path, scenario, revision):
    repair = scenario in {"repair", "irrelevant"}
    config, original = setup(tmp_path, model_calls=6 if repair else 4)
    study = original.paper_study.model_copy(update={"adaptive_revision": revision})
    request = original.model_copy(update={"paper_study": study})
    roles = []

    def respond(http):
        role, body = read_request(http)
        roles.append(role)
        if role == "planner":
            return output({"queries": [query(["feedback", "TPUv3"])]})
        if role == "critic":
            if revision >= 14:
                assert body["completed_tasks"][0]["goal_id"] in body["research_goals"]
            return output(
                review(body, {"kind": "write", "reason": "Fixture."}, verdict="supported")
            )
        if role == "writer":
            assert "split_table_ids" not in body
            if revision >= 14:
                for row in body["evidence"]:
                    assert "title" not in row
                    row["title"] = body["papers"][str(row["paper_index"])]
            a = next(row["evidence_id"] for row in body["evidence"] if row["title"] == "Alpha")
            b = next(
                row["evidence_id"]
                for row in body["evidence"]
                if row["title"] == "Beta" and "680" in row["text"]
            )
            data = example(a, b)
            if scenario == "missing_excerpt":
                data["facts"][0]["text"] = "The provided excerpts do not report the GPU count."
            if scenario == "wrong_scope":
                data["facts"][0]["evidence_ids"] = [a, b]
            if scenario == "unbound":
                data["comparison"][0]["evidence_ids"] = [a]
            if repair:
                if roles.count("writer") == 1:
                    if scenario == "repair":
                        data["comparison"] = []
                else:
                    assert {"study-fact-1", "study-fact-2"} <= {
                        x["claim_id"] for x in body["verified_claims"]
                    }
                    data["facts"] = data["facts"][:1] if revision >= 16 else []
                    if scenario == "irrelevant":
                        data["comparison"][0]["text"] = "Both studies use feedback."
            return output(data)
        assert role == "verify" and body["original_question"] == request.question
        assert "question" not in body["research_goals"]
        if revision >= 16:
            assert set(body["papers"].values()) == {"Alpha", "Beta"}
            for row in body["cited_evidence"]:
                assert "title" not in row and row["page_offset"] >= 0
                assert str(row["paper_index"]) in body["papers"]
                assert row["text"] and row["page"] > 0
        else:
            assert "papers" not in body
        data = supported(body)
        ids = [c["claim_id"] for c in body["claims"]]
        data.setdefault("coverage", [])
        if scenario == "wrong_scope":
            assert "study-fact-1" not in ids
        if scenario == "unbound":
            assert "study-comparison-1" not in ids
        if scenario != "missing_question":
            data["question"] = dict(status="covered", claim_ids=ids)
        if scenario == "duplicates":
            data["coverage"].append(dict(goal_id="question", status="covered", claim_ids=ids))
        if scenario == "counter":
            data["items"][0]["verdict"] = "contradicted"
        if repair:
            if roles.count(role) == 1:
                data["question"] = dict(status="open", claim_ids=[])
            else:
                assert ids == ["new-comparison-1"]
                assert "study-fact-1" in {row["claim_id"] for row in body["verified_prior"]}
                if scenario == "irrelevant":
                    data["question"]["claim_ids"] = ["study-fact-1"]
        return output(data)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = execute(request, tmp_path / "runs", settings=config, client=client)
    assert roles == ["planner", "critic", "writer", "verify"] + (
        ["writer", "verify"] if repair else []
    )
    assert result.report
    events = [
        json.loads(row) for row in (result.directory / "events.jsonl").read_bytes().splitlines()
    ]
    expected = scenario in ("exact", "repair") or (scenario == "missing_excerpt" and revision < 15)
    assert (result.report.status == "completed") == expected
    if scenario == "missing_excerpt" and revision >= 15:
        gaps = [e for e in events if e["event_type"] == "study_excerpt_gap"]
        assert gaps[0]["details"]["claim_ids"] == ["study-fact-1"]
        assert "study-fact-1" not in {c.claim_id for c in result.report.iter_claims()}
    if repair:
        if revision >= 16:
            removed = next(e for e in events if e["event_type"] == "study_repeated_additions")
            assert removed["details"] == {"removed": 1, "proposed": 2}
        event = next(e["details"] for e in events if e["event_type"] == "study_amendment_checked")
        assert event["accepted"] == (scenario == "repair")
        assert event["added_claims"] == int(scenario == "repair")
    if scenario in ("exact", "repair"):
        assert len(result.report.references) == 2
        assert {"study-fact-1", "study-fact-2"} <= {c.claim_id for c in result.report.iter_claims()}
        assert result.report.comparison.conditions
    if scenario == "counter":
        assert "study-comparison-1" not in {c.claim_id for c in result.report.iter_claims()}


@pytest.mark.parametrize("block", ["attribution", "duplicate"])
def test_v16_does_not_close_an_open_goal_with_indirect_or_repeated_evidence(
    tmp_path, monkeypatch, block
):
    from researchos.graph import workflow

    # A repair reserves two slots, but filtering all additions should spend only one.
    config, original = setup(tmp_path, model_calls=6)
    study = original.paper_study.model_copy(update={"adaptive_revision": 16})
    request = original.model_copy(update={"paper_study": study})
    roles = []

    def reject_indirect(items, evidence, sources):
        ids = {c.claim_id for c in items}
        assert all(row.source_id in sources for row in evidence.values())
        return (
            {"study-comparison-1": "Missing native result."} if "study-comparison-1" in ids else {}
        )

    if block == "attribution":
        monkeypatch.setattr(workflow, "attribution_gaps", reject_indirect)

    def respond(http):
        role, body = read_request(http)
        roles.append(role)
        if role == "planner":
            return output({"queries": [query(["feedback", "TPUv3"])]})
        if role == "critic":
            return output(review(body, {"kind": "write", "reason": "Test."}, verdict="supported"))
        if role == "writer":
            by_paper = {row["paper_index"]: row["evidence_id"] for row in body["evidence"]}
            data = example(by_paper[1], by_paper[2])
            if "verified_claims" in body or block == "duplicate":
                data["comparison"] = []
            return output(data)
        assert role == "verify" and roles.count("verify") == 1
        data = supported(body)
        ids = [c["claim_id"] for c in body["claims"]]
        assert ids == ["study-fact-1", "study-fact-2"]
        data["question"] = (
            dict(status="covered", claim_ids=ids)
            if block == "attribution"
            else dict(status="open", claim_ids=[])
        )
        return output(data)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = execute(request, tmp_path / "runs", settings=config, client=client)
    assert result.report and result.report.status == "partial"
    events = [
        json.loads(r)["event_type"]
        for r in (result.directory / "events.jsonl").read_bytes().splitlines()
    ]
    if block == "attribution":
        assert "study_attribution_gap" in events
    else:
        assert "study_repeated_additions" in events
    assert roles.count("writer") == 2 and roles.count("verify") == 1
    assert "study-comparison-1" not in {c.claim_id for c in result.report.iter_claims()}
