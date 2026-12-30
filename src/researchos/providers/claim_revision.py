"""Small, traceable corrections to individual claims in an otherwise verified paper study."""

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import Field

from researchos.contracts import Claim, Contract, ReportDraft
from researchos.evidence.percent_claims import PERCENT_GAP
from researchos.evidence.report import revised_section
from researchos.evidence.row_conditions import CONDITION_GAP
from researchos.providers.chat import ModelError
from researchos.providers.papers import SemanticReview


class Correction(Contract):
    claim_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=1600)


class Corrections(Contract):
    edits: tuple[Correction, ...] = Field(min_length=1, max_length=4)


@dataclass(frozen=True)
class Revision:
    draft: ReportDraft
    reasons: Mapping[str, str]

    def apply(self, corrections: Corrections) -> ReportDraft:
        replacements = {item.claim_id: item.text for item in corrections.edits}
        if (
            len(replacements) != len(corrections.edits)
            or replacements.keys() != self.reasons.keys()
        ):
            raise ModelError("invalid_output")
        used = {c.text for c in self.draft.iter_claims()}
        if used.intersection(replacements.values()) or len(set(replacements.values())) != len(
            replacements
        ):
            raise ModelError("invalid_output")

        def replace(c: Claim) -> Claim:
            if c.claim_id not in replacements:
                return c
            return c.model_copy(update={"text": replacements[c.claim_id]})

        return self.draft.model_copy(
            update={
                "summary_claims": tuple(map(replace, self.draft.summary_claims)),
                "sections": tuple(
                    revised_section(section, i, tuple(map(replace, section.claims)))
                    for i, section in enumerate(self.draft.sections, 1)
                ),
                "limitations": tuple(map(replace, self.draft.limitations)),
            }
        )


def revision_for(
    draft: ReportDraft, invalid: Mapping[str, str], review: SemanticReview
) -> Revision | None:
    """Require complete verdicts and a narrow semantic or bound row issue."""
    if not 1 <= len(invalid) <= 4:
        return None
    by_id = {c.claim_id: c for c in draft.iter_claims()}
    checks = {item.claim_id: item for item in review.items}
    if (
        len(by_id) != len(tuple(draft.iter_claims()))
        or len(checks) != len(review.items)
        or by_id.keys() != checks.keys()
        or not invalid.keys() <= by_id.keys()
    ):
        return None
    reasons = {}
    for key, verdict in checks.items():
        if key in invalid:
            if not by_id[key].evidence_ids or not 1 <= len(key) <= 128:
                return None
            if verdict.verdict == "partial" and invalid[key] == "语义核验：partial":
                reasons[key] = verdict.reason
            elif verdict.verdict == "supported" and invalid[key] in (CONDITION_GAP, PERCENT_GAP):
                reasons[key] = invalid[key]
            else:
                return None
        elif verdict.verdict != "supported":
            return None
    return Revision(draft, reasons)
