"""Carry original passages across bounded study rounds, never earlier conclusions."""

import re
from collections.abc import Iterable, Sequence

from researchos.contracts import Claim, Evidence, Review
from researchos.tools.table_targets import split_table_ids


def reviewed_priority(
    question: str,
    entries: Sequence[Evidence],
    current: Sequence[str],
    earlier: Sequence[Review],
    *,
    shortlisted: Sequence[Evidence] = (),
) -> tuple[str, ...]:
    """Use only returned IDs. Do not let the last review erase previously seen support."""
    returned = {entry.evidence_id for entry in entries}
    linked: dict[str, str] = {}
    for first, second in split_table_ids(question, entries):
        linked[first] = second
        linked[second] = first
    counters = (k for review in reversed(earlier) for k in review.counter_ids)
    visible = {e.evidence_id for e in shortlisted}
    support = (
        k
        for review in reversed(earlier)
        for k in sorted(review.support_ids, key=visible.__contains__)
    )
    # Counterevidence stays visible. Pair a cited row with its original header
    # before lower-priority items can fill the remaining writer budget.
    ordered: dict[str, None] = {}
    for key in (*counters, *current, *support):
        if key in returned:
            ordered[key] = None
            if key in linked:
                ordered[linked[key]] = None
    return tuple(ordered)


# A statement about missing material in a search window is not a finding
# about the underlying paper. Do not flag negative results or a paper's own
# explicit non-reporting. An actual limitation is allowed in the report.
_WINDOW_GAP = re.compile(
    r"(?:所给|所示|提供的?|给出的?|已检索到的?|已返回的?|可见的?|当前的?|现有的?)"
    r"(?:原文|证据|材料|文本)?(?:片段|摘录|选段|节选|引文|上下文)"
    r"(?:中|里|内)?(?:均|并|仍|还|也|都|明确)?(?:未|没有|不曾)"
    r"(?:明确|直接|具体)?(?:出现|给出|提及|说明|报告|披露|列出|提供|包含|展示|找到)"
    r"|\b(?:provided|supplied|visible|retrieved|selected|available)\s+"
    r"(?:text\s+|evidence\s+)?(?:excerpts?|passages?|snippets?|fragments?|context)"
    r"\s+(?:(?:do|does|did)\s+not\s+|(?:doesn|don|didn)['’]t\s+)"
    r"(?:explicitly\s+)?(?:state|specify|report|provide|mention|include|contain|show)\b",
    re.I,
)


def excerpt_gaps(items: Iterable[Claim]) -> dict[str, str]:
    """A missing passage can motivate a follow-up, but cannot satisfy a requested fact."""
    return {
        item.claim_id: "选段未提及不能作为论文事实。请用直接证据补齐该项，材料不足时保留缺口。"
        for item in items
        if item.kind == "fact" and _WINDOW_GAP.search(item.text)
    }
