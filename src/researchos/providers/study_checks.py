"""Separate explicit user questions from planner goals during semantic review."""

import re
from collections.abc import Mapping

from pydantic import Field, ValidationError, model_validator

from researchos.providers.papers import (
    QuestionCheck,
    QuestionReview,
    ResearchGoalCheck,
    StudySemanticReview,
)

# Keep original wording. A period in a decimal or abbreviation is not a boundary.
_END = re.compile(r"[^。！？；;?!\n]+[？?]|[^。！？；;?!\n]+")
_REQUEST = re.compile(
    r"请|分别|比较|列出|查明|核对|给出|判断|如何|怎样|能否|为什么|多少|哪些|"
    r"\b(?:what|how|why|which|compare|list|explain|identify|report|show|give)\b",
    re.I,
)
_ANOTHER = re.compile(
    r"[，,]\s*(?=(?:[^，,。?？]{0,12}?(?:为何|如何|怎样|是否|为什么|有多少|能否|哪里|什么)|"
    r"(?:what|how|why|which)\b))",
    re.I,
)


def question_parts(question: str) -> dict[str, str]:
    """Expose up to six checks without truncating long prompts or inventing criteria."""
    sentences = [m[0].strip() for m in _END.finditer(question)]
    questions = [s for s in sentences if s.endswith(("?", "？"))]
    # Commands remain in the separate original_question and planner goals.
    # Audit interrogatives first so citation instructions don't displace them.
    selected = questions or [s for s in sentences if _REQUEST.search(s)]
    parts: list[str] = []
    for i, sentence in enumerate(selected):
        chunks: list[str] = []
        start = 0
        for separator in _ANOTHER.finditer(sentence):
            chunk = sentence[start : separator.start()]
            if _REQUEST.search(chunk) and len(chunk) >= 6:
                chunks.append(chunk)
                start = separator.end()
        chunks.append(sentence[start:])
        room = 6 - len(parts) - (len(selected) - i - 1)
        split = 1 < len(chunks) <= room and all(len(s) >= 6 for s in chunks)
        parts.extend(chunks if split else [sentence])
    parts = list(dict.fromkeys(parts))
    if len(parts) < 2 or len(parts) > 6 or sum(map(len, parts)) > 960:
        return {}
    return {f"q{i}": part for i, part in enumerate(parts, 1)}


class ChecklistReview(QuestionReview):
    """Checks may veto a positive verdict. They cannot upgrade an open verdict."""

    question_parts: tuple[ResearchGoalCheck, ...] = Field(max_length=6)

    def checked(self, expected: Mapping[str, str]) -> StudySemanticReview:
        review = self.as_review()
        root, *rest = review.coverage
        parts = self.question_parts
        # Preserve the union so later local citation checks invalidate the root
        # if any part relies on a dropped claim. Do not count a missing ID as support.
        complete = (
            bool(expected)
            and len(parts) == len(expected)
            and {item.goal_id for item in parts} == expected.keys()
            and all(item.status == "covered" and item.claim_ids for item in parts)
        )
        ids = tuple(
            dict.fromkeys((*root.claim_ids, *(k for item in parts for k in item.claim_ids)))
        )
        if not complete or not root.claim_ids or root.status != "covered" or len(ids) > 20:
            root = ResearchGoalCheck(goal_id="question", status="open")
        else:
            root = ResearchGoalCheck(goal_id="question", status="covered", claim_ids=ids)
        return StudySemanticReview(items=review.items, coverage=(root, *rest))


class MappedReview(QuestionReview):
    """Unusable detail checks veto the root, without losing valid item verdicts."""

    question_parts: dict[str, QuestionCheck] = Field(default_factory=dict, max_length=6)

    @model_validator(mode="before")
    @classmethod
    def isolate_unusable_parts(cls, value: object) -> object:
        if not isinstance(value, dict) or "question_parts" not in value:
            return value
        raw = value["question_parts"]
        if isinstance(raw, dict) and len(raw) <= 6:
            try:
                for part in raw.values():
                    QuestionCheck.model_validate(part)
            except ValidationError:
                pass
            else:
                return value
        # In particular, an unordered array without identifiers cannot be
        # matched to the source questions, even if its length happens to fit.
        return {**value, "question_parts": {}}

    def checked(self, expected: Mapping[str, str]) -> StudySemanticReview:
        return ChecklistReview(
            items=self.items,
            question=self.question,
            coverage=self.coverage,
            question_parts=tuple(
                ResearchGoalCheck(goal_id=key, status=part.status, claim_ids=part.claim_ids)
                for key, part in self.question_parts.items()
            ),
        ).checked(expected)
