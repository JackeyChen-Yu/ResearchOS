"""Numeric comparisons with a single source in a nested table row."""

from hashlib import sha256

import pytest
from test_claim_revision import example
from test_evidence_focus import A
from test_procedure_focus import piece

from researchos.contracts import Claim
from researchos.evidence.ledger import pdf_page_identity
from researchos.evidence.row_conditions import CONDITION_GAP, ambiguous_pair
from researchos.evidence.row_context import RowContext
from researchos.persistence.library import page_documents
from researchos.providers.claim_revision import revision_for
from researchos.tools.row_alignment import IndentedRow

ABOVE = "Small batch 69.1"
LINE = "w/o crop 64.0"
PAGE = f"Table 1: Models\nBaseline 78.4\n{ABOVE}\n{LINE}\nNext 60.9"
PAIR = "去除裁剪后从78.4降至64.0。"
HINTS = [(LINE, ABOVE)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (PAIR, True),
        ("64.0% versus 78.4% in the main model.", True),
        ("64.0 vs 78.4 under SMALL   BATCH", False),
        ("小批次内 69.1 对比 64.0", False),
        ("64.0 vs 78.40", False),
        ("164.0 vs 78.4", False),
        ("64.01 vs 78.4", False),
        ("64.0 vs 78.4.2", False),
        ("64.0 to 70.2", False),
        ("64.0 is cited only once", False),
        ("64.0 across 78 runs", False),
        ("Baseline 78.4 vs 60.9", False),
    ],
)
def test_comparison_vs_unrelated_or_already_scoped_metrics(text, expected):
    assert ambiguous_pair(text, PAGE, HINTS, [PAGE]) is expected


def test_no_row_inference_on_multiple_sources_or_multiple_metrics_from_one_row():
    assert not ambiguous_pair(PAIR, PAGE, HINTS, [PAGE, "Other model 64.0"])
    assert not ambiguous_pair(PAIR, PAGE, [(LINE + " 78.4", ABOVE)], [PAGE])
    assert ambiguous_pair(PAIR, PAGE, [(LINE, None)], [PAGE])


def test_bound_row_requires_same_quotation_and_claim_citation():
    docs = tuple(page_documents(A, "Title", sha256(b"pdf").hexdigest(), ["a", "b", PAGE]))
    key = pdf_page_identity(docs[-1])[2]
    ctx = RowContext(docs, lambda *_: pytest.fail("No additional PDF read"))
    row = IndentedRow(
        PAGE.index(LINE), PAGE.index(LINE) + len(LINE), PAGE.index(ABOVE), PAGE.index(LINE) - 1
    )
    ctx.rows[key] = (row,)
    ev = piece("x", 0, PAGE, snapshot_id=key)
    claim = Claim(claim_id="x1", kind="fact", text=PAIR, evidence_ids=("x",))
    assert ctx.comparison_gaps([claim], {"x": ev}) == {}
    ctx.annotate([ev], [{"evidence_id": "x", "text": PAGE}])
    assert ctx.comparison_gaps([claim], {"x": ev}) == {"x1": CONDITION_GAP}
    assert not ctx.comparison_gaps(
        [claim], {"x": ev.model_copy(update={"snapshot_id": "elsewhere"})}
    )
    for update in (
        {"kind": "limitation"},
        {"evidence_ids": ("y",)},
        {"text": "Small batch " + PAIR},
    ):
        assert not ctx.comparison_gaps([claim.model_copy(update=update)], {"x": ev})


def test_local_hold_and_partial_can_be_corrected_together_without_rewriting_verdicts():
    draft, invalid, review = example()
    plan = revision_for(draft, {**invalid, "a": CONDITION_GAP}, review)
    assert plan and plan.reasons == {"a": CONDITION_GAP, "b": "omit extrapolation"}
    assert review.items[0].verdict == "supported"
    assert not revision_for(draft, {"b": CONDITION_GAP}, review)
    assert not revision_for(draft, {**invalid, "a": "unrelated error"}, review)
