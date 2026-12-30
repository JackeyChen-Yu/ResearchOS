"""Cross-round evidence selection must not copy conclusions or unreturned IDs."""

import pytest
from test_table_targets import BRIDGE, CAPTION, GOAL, HEADER, ROW, fragment

from researchos.contracts import Claim, Review
from researchos.graph.study_evidence import excerpt_gaps, reviewed_priority


def assessment(support, counter=()):
    return Review(
        task_id="review",
        verdict="insufficient",
        support_ids=support,
        counter_ids=counter,
        stop_recommendation=False,
        summary="Old conclusions must not enter the draft.",
    )


def test_only_seen_ids_return_counterevidence_first_and_pairs_together():
    entries = [fragment("x", str(i), f"span {i}", page=i + 2) for i in range(6)]
    entries.extend(
        [
            fragment("a", "h", HEADER + BRIDGE),
            fragment("a", "r", BRIDGE + ROW + CAPTION, len(HEADER)),
        ]
    )
    reviews = [
        assessment(("x1", "outside", "x3"), ("x5",)),
        assessment(("x3", "x2", "x4"), ("outside", "x0")),
    ]
    order = reviewed_priority(
        GOAL, entries, ("ar", "x3", "unknown"), reviews, shortlisted=entries[:3]
    )
    assert order == ("x0", "x5", "ar", "ah", "x3", "x4", "x2", "x1")
    assert reviewed_priority(GOAL, [], ("ar",), reviews) == ()
    assert reviewed_priority(GOAL, entries[:-1], ("ah",), ()) == ("ah",)


@pytest.mark.parametrize(
    ("text", "missing"),
    [
        ("The supplied passages do not provide the original rate.", True),
        ("论文所给证据片段中未出现其摘要实验的设置。", True),
        ("可见片段未报告生成束宽。", True),
        ("The model does not include positional encoding.", False),
        ("This paper did not report latency.", False),
        ("实验未发现显著差异。", False),
        ("基于所给片段不能证明该结论普遍成立。", False),
        ("The retrieved snippets report no improvement.", False),
    ],
)
def test_excerpt_absence_does_not_establish_a_paper_fact(text, missing):
    item = Claim(claim_id="c1", kind="fact", text=text, evidence_ids=("e1",))
    assert bool(excerpt_gaps([item])) is missing
    for kind in ("inference", "limitation"):
        assert not excerpt_gaps([item.model_copy(update={"kind": kind})])
