import json
from datetime import date
from pathlib import Path

import pytest

from researchos.contracts import Claim, Report
from researchos.conversation import CONTEXT_BYTES, Turn, build_context, offline_reply


@pytest.fixture
def report() -> Report:
    path = Path(__file__).resolve().parents[1] / "examples/phase1/baseline/report.json"
    return Report.model_validate_json(path.read_bytes())


def test_history_is_recent_complete_pairs_or_fully_excluded(report: Report):
    turns = tuple(
        Turn(question=f"Q{i}", answer=f"A{i}", citations=(3,), model="demo", context_turns=0)
        for i in range(9)
    )
    context = build_context(report, turns, "它呢？", 3)
    assert context.context_turns == 3
    assert [m["role"] for m in context.messages] == ["user", "assistant"] * 3 + ["user"]
    assert [m["content"] for m in context.messages[:-1:2]] == ["Q6", "Q7", "Q8"]
    assert json.loads(context.messages[-2]["content"]) == {"answer": "A8", "citations": [3]}
    assert context.references[0] == 3
    assert build_context(report, turns, "它呢？", 0) == build_context(report, (), "它呢？")


@pytest.mark.parametrize(
    ("limit", "pin", "expected"),
    [
        (3, 2, [2, 11, 12]),
        (3, 11, [10, 11, 12]),
        (3, 12, [10, 11, 12]),
        (6, 1, [1, 8, 9, 10, 11, 12]),
    ],
)
def test_pinned_turn_counts_toward_limit_and_stays_in_order(report, limit, pin, expected):
    turns = tuple(
        Turn(question=f"Q{i}", answer=f"A{i}", citations=(), model=None, context_turns=0)
        for i in range(1, 13)
    )
    context = build_context(report, turns, "继续", history_limit=limit, pinned_turn=pin)
    assert context.context_turns == limit
    assert [m["content"] for m in context.messages[:-1:2]] == [f"Q{i}" for i in expected]
    replies = [json.loads(m["content"]) for m in context.messages[1::2]]
    assert [r["answer"] for r in replies] == [f"A{i}" for i in expected]
    assert [r["answer"] for r in replies if r.get("pinned")] == [f"A{pin}"]


def test_pin_bounds_and_report_only_mode(report: Report):
    turn = Turn(question="上一轮", answer="历史内容", citations=(3,), model=None, context_turns=0)
    assert build_context(report, (turn,), "它呢？", 0, 1) == build_context(report, (), "它呢？")
    for invalid in (0, -1, 2):
        with pytest.raises(ValueError, match="固定"):
            build_context(report, (turn,), "它呢？", 3, invalid)


def test_escaped_long_pin_and_latest_pair_both_fit(report: Report):
    turns = tuple(
        Turn(
            question=f"Q{i}" + "\x00" * 1996,
            answer=f"A{i}" + "\x01" * 7996,
            citations=(3,) if i == 1 else (2,),
            model=None,
            context_turns=0,
        )
        for i in range(1, 10)
    )
    report = report.model_copy(update={"question": "\x02" * 4000})
    question = "\x03" * 2000
    context = build_context(report, turns, question, 6, 1)
    assert len(json.dumps(context.messages, ensure_ascii=False).encode()) <= CONTEXT_BYTES
    assert json.loads(context.messages[-1]["content"])["question"] == question
    assert context.messages[0]["content"].startswith("Q1")
    assert context.messages[-3]["content"].startswith("Q9")
    assert context.context_turns >= 2
    assert context.references[:2] == (2, 3)
    assert context.previous == (2,)
    assert offline_reply(build_context(report, turns, "固定轮次的依据？", 3, 1)).citations == (3,)
    assert offline_reply(build_context(report, turns, "它的依据？", 3, 1)).citations == (2,)


def test_bytes_include_escaped_strings_and_entire_new_question(report: Report):
    turn = Turn(
        question="问" * 2000, answer="答" * 8000, citations=(1,), context_turns=0, model=None
    )
    question = '\x01"\n😀' * 500
    many = tuple(Claim(claim_id=str(i), text="\x02" * 500, kind="limitation") for i in range(24))
    report = report.model_copy(update={"question": "\x00" * 4000, "limitations": many})
    context = build_context(report, (turn,) * 10, question)
    assert len(json.dumps(context.messages, ensure_ascii=False).encode()) <= CONTEXT_BYTES
    assert json.loads(context.messages[-1]["content"])["question"] == question
    assert 0 < context.context_turns < 6
    assert context.references and context.statements
    assert len(turn.answer) == 8000


def test_ranking_keeps_relevant_source_and_linked_claim_in_large_report(report: Report):
    sample = report.references[0]
    references = tuple(
        sample.model_copy(
            update={
                "number": i,
                "evidence": sample.evidence.model_copy(
                    update={
                        "evidence_id": str(i),
                        "exact_span": "control group " * 120
                        + ("Adaptive sampling" if i == 25 else ""),
                    }
                ),
            }
        )
        for i in range(1, 26)
    )
    claim = Claim(claim_id="c", kind="fact", text="自适应采样", evidence_ids=("25",))
    report = report.model_copy(
        update={
            "references": references,
            "summary_claims": (claim,),
            "research_date": date(2026, 3, 15),
            "publication_dates": (date(2025, 12, 15), date(2026, 3, 15)),
        }
    )
    for question in ("Adaptive sampling?", "自适应采样？", "See [25]"):
        context = build_context(report, (), question)
        data = json.loads(context.messages[-1]["content"])["report"]
        assert data["research_date"] == "2026-03-15"
        assert data["publication_dates"] == ["2025-12-15", "2026-03-15"]
        assert context.references[0] == 25
        if question == "Adaptive sampling?":
            assert "Adaptive sampling" in data["references"][0]["excerpt"]
        assert len(context.references) < len(references)
        assert [r["number"] for r in data["references"]] == list(context.references)
        assert data["claims"][0]["citations"] == [25]
        assert all(set(c["citations"]) <= set(context.references) for c in data["claims"])


def test_local_followups_use_report_excerpts_instead_of_prior_answers(report: Report):
    first = offline_reply(build_context(report, (), "引用 3 说了什么？"))
    assert first.citations == (3,)
    assert report.references[2].evidence.exact_span in first.answer
    history = (first.model_copy(update={"answer": "未经核查的回答"}),)
    for question in ("它呢？", "What about that source?"):
        reply = offline_reply(build_context(report, history, question))
        assert reply.context_turns == 1 and reply.model is None
        assert reply.citations == (3,) and "未经核查" not in reply.answer
        assert report.references[2].evidence.exact_span in reply.answer
    assert offline_reply(build_context(report, history, "改看 [1]")).citations == (1,)
    assert not offline_reply(build_context(report, history, "引用 [99]")).citations
    assert not offline_reply(build_context(report, history, "今天的天气？")).citations


def test_limitations_and_insufficient_evidence(report: Report):
    summary = offline_reply(build_context(report, (), "总结主要结论"))
    assert summary.answer == report.summary_claims[0].text
    limits = offline_reply(build_context(report, (summary,), "这个结论有什么局限？"))
    assert report.limitations[0].text in limits.answer
    assert report.summary_claims[0].text not in limits.answer
    empty = Report(title="无证据", question="?", stop_reason="tool_budget", status="partial")
    reply = offline_reply(build_context(empty, (), "What evidence is available?"))
    assert "未找到" in reply.answer and not reply.citations
