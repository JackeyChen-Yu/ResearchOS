"""Regression checks on in-memory claims, without a model, archive or evaluation data."""

import pytest

from researchos.contracts import Claim, Reference, Report
from researchos.evaluation.artifacts import VERSION
from researchos.evaluation.dataset import Aspect, Label, PublicTask
from researchos.evaluation.scoring import SCORING_VERSION, CitationAudit, grade, packet
from researchos.evidence.ledger import Ledger
from researchos.tools.local import Fixture


def evaluate_claim(text, *, source=0, kind="fact", failure=None, stop="evidence_sufficient"):
    docs = [
        Fixture(
            id=f"d{i}",
            title=f"Paper {i}",
            text=body,
            source_type="paper",
            canonical_url=f"https://example.org/{i}",
            tags=(),
        )
        for i, body in enumerate(("An attention mechanism.", "An unrelated passage."))
    ]
    ledger = Ledger()
    keys = [ledger.register("search", doc) for doc in docs]
    audit = CitationAudit(ledger, {doc.id: doc for doc in docs})
    ref = Reference(
        number=1,
        evidence=ledger.evidence[keys[0]],
        source=ledger.sources[ledger.evidence[keys[source]].source_id],
    )
    task = PublicTask(
        id="example",
        topic_group="topic",
        split="dev",
        category="fact_check",
        question="What mechanism is used?",
        corpus_id="example",
        report_language="en",
    )
    aspect = Aspect(
        id="mechanism",
        patterns=(r"(?<!\w)attention mechanism(?!\w)",),
        source_groups=(("d0",),),
        kinds=(kind,),
    )
    label = Label(id=task.id, status="draft", aspects=(aspect,))
    claim = Claim(claim_id="c", kind=kind, text=text, evidence_ids=(keys[0],))
    summary = (claim,)
    if failure:
        summary += (Claim(claim_id=failure, kind="limitation", text="Failed."),)
    report = Report(
        title="Example",
        question=task.question,
        mode="live",
        status="partial" if failure or stop == "writer_failed" else "completed",
        stop_reason=stop,
        summary_claims=summary,
        references=(ref,),
    )
    usage = dict(
        local_tool_calls=1,
        external_tool_calls=0,
        model_calls=3,
        token_budget_accounted=100,
        active_seconds=1,
        rounds=1,
    )
    return grade(task, label, report, audit, usage), packet("test", report, audit)


def test_swapping_two_genuine_sources_invalidates_the_citation_and_blind_packet():
    accepted, original = evaluate_claim("An attention mechanism")
    assert accepted.success and original.evidence[0].title == "Paper 0"
    rejected, blinded = evaluate_claim("An attention mechanism", source=1)
    assert not rejected.success and not rejected.normalized_success
    assert rejected.citation_valid == 0 and rejected.citation_total == 1
    assert "引用无法定位" in rejected.failures and not rejected.matched
    assert rejected.retrieved == ("mechanism",)
    assert blinded.claims[0].evidence_ids and not blinded.evidence


@pytest.mark.parametrize(
    ("failure", "stop"),
    [
        (None, "writer_failed"),
        ("writer-unavailable", "time_budget"),
        ("agent-unavailable", "model_budget"),
    ],
)
def test_fallback_excerpts_are_not_model_claims_or_citations(failure, stop):
    result, blind = evaluate_claim(
        "原文摘录「An attention mechanism.」", failure=failure, stop=stop
    )
    assert result.failures == ("模型写作失败",)
    assert not result.success and not result.normalized_success and not result.abstained
    assert not result.matched and not result.normalized_matched
    assert result.retrieved == ("mechanism",)
    assert result.citation_valid == result.citation_total == 0
    assert result.citation_judged == result.citation_supported == 0
    assert result.facts == result.supported_facts == 0
    assert not blind.claims and not blind.evidence
    assert blind.review_id == "test" and blind.question == "What mechanism is used?"
    # Genuine quotes in an otherwise normal answer retain the original support rule.
    normal, cited = evaluate_claim("原文摘录「An attention mechanism.」")
    assert normal.success and normal.citation_supported == normal.facts == 1
    assert cited.claims and cited.evidence


@pytest.mark.parametrize(
    "text",
    [
        "No attention mechanism.",
        "No attention mechanisms.",
        "The authors did not use an attention mechanism.",
        "It doesn't use attention mechanisms.",
        "It works without an attention mechanism.",
        "Neither attention mechanisms nor pooling were used.",
        "Attention mechanism was not used.",
        "Attention mechanisms weren't included.",
    ],
)
def test_denied_mentions_cannot_pass_either_metric(text):
    result, _ = evaluate_claim(text)
    assert not result.success and not result.normalized_success
    assert not result.matched and not result.normalized_matched
    assert result.citation_valid == 1


@pytest.mark.parametrize(
    ("text", "strict"),
    [
        ("The model uses not only attention mechanisms but also pooling.", False),
        ("No pooling. Attention mechanisms were used.", False),
        ("No pooling but attention mechanism.", True),
        ("No attention mechanism in A. B uses an attention mechanism.", True),
        ("The attention mechanism did not improve performance.", True),
        ("Our method doesn't use pooling; it uses attention mechanisms.", False),
    ],
)
def test_negative_cues_do_not_disqualify_an_independent_positive_mention(text, strict):
    result, _ = evaluate_claim(text, kind="inference")
    assert result.success is strict and result.normalized_success


def test_limitation_and_archive_schema_keep_their_previous_semantics():
    limited, _ = evaluate_claim("No attention mechanism.", kind="limitation")
    assert limited.success and limited.normalized_success
    plural, _ = evaluate_claim("No attention mechanisms.", kind="limitation")
    assert not plural.success and not plural.normalized_success
    assert SCORING_VERSION == "phase11-v4" and VERSION == "phase7-v1"
