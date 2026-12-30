import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError
from test_adaptive_study import output, query, read_request, review, setup, supported
from test_focused_comparison import example

from researchos.graph.workflow import Workflow
from researchos.providers.library import AdaptivePlan, PhrasePlan
from researchos.providers.study_checks import ChecklistReview, MappedReview, question_parts
from researchos.service import execute


def test_bounded_parts_are_original_questions():
    q = "有训练条件限制时，方法如何采样，训练时怎样更新权重？两种测量可以直接比较吗？请按表格列出。"
    parts = question_parts(q)
    assert list(parts) == ["q1", "q2", "q3"]
    assert all(value in q for value in parts.values())
    assert parts["q1"].startswith("有训练条件")
    assert len(question_parts("How is it measured? What does it cost?")) == 2
    assert not question_parts("Why?")
    assert not question_parts("".join(f"What is item {n}?" for n in range(7)))
    assert not question_parts("Why " + "x" * 1000 + "? How measured?")
    assert not question_parts("How does it work? How does it work?")
    assert len(question_parts("请列出主要设置。比较各自的成本。")) == 2


@pytest.mark.parametrize("case", ["ok", "missing", "duplicate", "unknown", "empty", "open", "veto"])
def test_question_checks_can_only_reduce_coverage(case):
    expected = {"q1": "one", "q2": "two"}
    checks = [
        {"goal_id": key, "claim_ids": [key + "-fact"], "status": "covered"} for key in expected
    ]
    if case == "missing":
        checks.pop()
    if case == "duplicate":
        checks.append(checks[0])
    if case == "unknown":
        checks[0]["goal_id"] = "invented"
    if case == "empty":
        checks[0]["claim_ids"] = []
    if case == "open":
        checks[0]["status"] = "open"
    response = ChecklistReview.model_validate(
        {
            "question": {"status": "open" if case == "veto" else "covered", "claim_ids": ["root"]},
            "items": [],
            "coverage": [],
            "question_parts": checks,
        }
    )
    verdict = response.checked(expected)
    assert (verdict.coverage[0].status == "covered") is (case == "ok")
    if case == "ok":
        assert verdict.coverage[0].claim_ids == ("root", "q1-fact", "q2-fact")
        draft = example()
        from researchos.providers.comparison import FocusedComparison

        original = FocusedComparison.model_validate(draft).draft(amendment=False, english=True)
        assert Workflow.unresolved_goals({"question": "q"}, original, {}, verdict) == ("question",)


@pytest.mark.parametrize("mapped", [False, True])
@pytest.mark.parametrize("omit", [True, False])
def test_question_parts_graph_requires_every_answer(tmp_path: Path, omit: bool, mapped: bool):
    cfg, original = setup(tmp_path, model_calls=4)
    req = original.model_copy(
        update={
            "question": "How is feedback used? What is the training cost?",
            "paper_study": original.paper_study.model_copy(update={"adaptive_revision": 17}),
        }
    )
    roles = []

    def respond(http):
        role, body = read_request(http)
        roles.append(role)
        if role == "planner":
            return output({"queries": [query(["feedback", "TPUv3"])]})
        if role == "critic":
            return output(review(body, {"kind": "write", "reason": "Test"}, verdict="supported"))
        if role == "writer":
            choices = {row["paper_index"]: row["evidence_id"] for row in body["evidence"]}
            return output(example(choices[1], choices[2]))
        assert role == "verify"
        assert set(body["question_parts"]) == {"q1", "q2"}
        data = supported(body)
        ids = [c["claim_id"] for c in body["claims"]]
        data["question"] = {"status": "covered", "claim_ids": ids}
        data["question_parts"] = [
            dict(goal_id=f"q{n}", claim_ids=[f"study-fact-{n}"], status="covered")
            for n in range(1, 2 if omit else 3)
        ]
        if mapped:
            data["question_parts"] = {row.pop("goal_id"): row for row in data["question_parts"]}
        return output(data)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = execute(req, tmp_path / "runs", settings=cfg, client=client)
    assert roles == ["planner", "critic", "writer", "verify"]
    assert result.report and (result.report.status == "partial") is (omit or not mapped)
    events = [
        json.loads(line) for line in (result.directory / "events.jsonl").read_bytes().splitlines()
    ]
    check = next(e for e in events if e["event_type"] == "study_question_parts_checked")
    assert check["details"]["veto"] is (omit or not mapped)
    assert "claim_ids" not in check["details"]


@pytest.mark.parametrize("size", [12, 13, 14, 18])
def test_pdf_query_overflow_keeps_the_exact_tokenized_input(size: int):
    terms = [f"phrase {i}" for i in range(size)]
    row = {"queries": [query(terms)]}
    packed = PhrasePlan.model_validate_json(json.dumps(row)).queries[0].query
    assert len(packed.terms) == 12
    assert " ".join(packed.terms) == " ".join(terms)
    assert packed.match == "any" and packed.limit == 5 and len(terms) == size
    if size > 12:
        with pytest.raises(ValidationError):
            AdaptivePlan.model_validate(row)


@pytest.mark.parametrize("tail", [None, {}, 2, " ", "x" * 81])
def test_no_coercion_of_invalid_or_unbounded_queries(tail):
    for item in [query(["x"] * 12 + [tail]), query(["x"] * 19), query(["x"] * 13, match="all")]:
        with pytest.raises(ValidationError):
            PhrasePlan.model_validate({"queries": [item]})


@pytest.mark.parametrize(
    "parts",
    [
        [{"status": "covered", "claim_ids": ["result"]}] * 2,
        {"q1": {"status": "bad"}},
        {},
        None,
        {"q4": {"claim_ids": ["result"], "status": "covered"}},
    ],
)
def test_bad_part_metadata_never_discards_valid_verdict_or_upgrades_coverage(parts):
    row = dict(claim_id="result", verdict="supported", reason="Fixture")
    payload = {
        "items": [row],
        "question": {"claim_ids": ["result"], "status": "covered"},
        "coverage": [],
        "question_parts": parts,
    }
    result = MappedReview.model_validate_json(json.dumps(payload)).checked(
        {"q1": "one", "q2": "two"}
    )
    assert result.items[0].claim_id == "result" and result.coverage[0].status == "open"
    with pytest.raises(ValidationError):
        MappedReview.model_validate({**payload, "items": [{"claim_id": "without-verdict"}]})
