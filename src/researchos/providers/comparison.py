"""A compact writer response for multi-paper studies.

The model supplies text and references. The application assigns stable IDs,
separates the report sections and binds each finding to its own dimension.
"""

from pydantic import Field

from researchos.contracts import (
    DIMENSION_LABELS,
    Claim,
    ComparisonTag,
    Contract,
    Dimension,
    ReportDraft,
    Section,
)


class CitedText(Contract):
    text: str = Field(min_length=1, max_length=420)
    evidence_ids: tuple[str, ...] = Field(min_length=1, max_length=8)


class Finding(CitedText):
    dimension: Dimension


class FocusedComparison(Contract):
    facts: tuple[Finding, ...] = Field(max_length=10)
    comparison: tuple[CitedText, ...] = Field(max_length=2)

    def draft(self, *, amendment: bool, english: bool) -> ReportDraft:
        tags: dict[str, ComparisonTag] = {}
        facts: dict[Dimension, list[Claim]] = {}
        comparisons: list[Claim] = []
        prefix = "new" if amendment else "study"
        for n, item in enumerate(self.facts, 1):
            key = f"{prefix}-fact-{n}"
            facts.setdefault(item.dimension, []).append(
                Claim(claim_id=key, kind="fact", text=item.text, evidence_ids=item.evidence_ids)
            )
            tags[key] = item.dimension
        for n, inference in enumerate(self.comparison, 1):
            key = f"{prefix}-comparison-{n}"
            comparisons.append(
                Claim(
                    claim_id=key,
                    kind="inference",
                    text=inference.text,
                    evidence_ids=inference.evidence_ids,
                )
            )
            tags[key] = "conditions"
        # The amendment path consumes only summary_claims, keeps previously
        # verified sections, and merges only claims needed to close a goal.
        if amendment:
            return ReportDraft(
                summary_claims=(*comparisons, *(c for group in facts.values() for c in group)),
                assignments=tags,
            )
        return ReportDraft(
            summary_claims=tuple(comparisons),
            sections=tuple(
                Section(
                    title=key.capitalize() if english else DIMENSION_LABELS[key],
                    claims=tuple(group),
                )
                for key, group in facts.items()
            ),
            assignments=tags,
        )
