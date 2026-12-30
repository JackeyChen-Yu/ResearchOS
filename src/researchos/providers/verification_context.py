"""Lossless wire representation for long PDF reviews, with request-local references."""

from collections.abc import Mapping, Sequence
from typing import Any

from researchos.contracts import Evidence, Source
from researchos.evidence.display_labels import display_title

INDEXED_REVIEW = (
    "papers 按论文编号列出原题名。以下证据均来自 PDF 全文。"
    "cited_evidence 每行为 [证据编号,论文编号,页码,页内偏移,章节,原文]。"
    "claims 每行为 [claim_id,kind,主张,证据编号列表,比较维度]。"
    "仅按每条绑定的编号查证，不能借用其他条目的依据。"
)


def indexed_context(
    items: Sequence[dict[str, Any]],
    evidence: Sequence[Evidence],
    sources: Mapping[str, Source],
    *,
    paper_map: Mapping[str, str] | None = None,
) -> dict[str, object] | None:
    """Index only complete, plain full-text PDF spans. Tables keep their original protocol."""
    titles: dict[int, str] = {}
    numbers = {key: i for i, key in enumerate(paper_map or {}, 1)}
    refs: dict[str, int] = {}
    rows: list[list[object]] = []
    for entry in evidence:
        source = sources[entry.source_id]
        loc = entry.locator
        if (
            not source.library_id
            or entry.scope != "full_text"
            or loc.page is None
            or loc.table_index is not None
            or source.published_at is not None
            or entry.evidence_id in refs
        ):
            return None
        title = display_title(source.title)
        if paper_map and paper_map.get(source.library_id) != title:
            return None
        owner = numbers.setdefault(source.library_id, len(numbers) + 1)
        if titles.setdefault(owner, title) != title:
            return None
        index = len(rows) + 1
        refs[entry.evidence_id] = index
        rows.append([index, owner, loc.page, loc.start, loc.section, entry.exact_span])
    if not rows or any(key not in refs for item in items for key in item["evidence_ids"]):
        return None
    return {
        "papers": titles,
        "cited_evidence": rows,
        "claims": [
            [
                row["claim_id"],
                row["kind"],
                row["text"],
                [refs[key] for key in row["evidence_ids"]],
                row.get("dimension"),
            ]
            for row in items
        ],
    }
