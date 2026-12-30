"""Recover only a redundant write-action echo in the v17 PDF critic.

The advertised schema, including the six-ID limit, remains unchanged. A write
action consumes no action-specific IDs. Its support, counterevidence and goal
mappings still go through the adapter's normal checks against displayed passages.
"""

from typing import Self

from pydantic import ModelWrapValidatorHandler, TypeAdapter, ValidationError, model_validator

from researchos.providers.library import GoalEvidenceReview
from researchos.tools.local import CandidateID

_PASSAGES = TypeAdapter(tuple[CandidateID, ...])


class CheckedDecision(GoalEvidenceReview):
    @model_validator(mode="wrap")
    @classmethod
    def validate_write_echo(cls, data: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        try:
            return handler(data)
        except ValidationError as error:
            if error.error_count() != 1 or not isinstance(data, dict):
                raise
            failure = error.errors(include_input=False, include_url=False)[0]
            if failure["type"] != "too_long" or failure["loc"] != ("action", "evidence_ids"):
                raise
            action = data.get("action")
            if not isinstance(action, dict) or action.get("kind") != "write":
                raise
            ids = action.get("evidence_ids")
            if not isinstance(ids, (tuple, list)) or not 6 < len(ids) <= 18:
                raise
            # The tuple length error may hide an invalid item beyond position six.
            # Validate all IDs before discarding any. Never truncate a command.
            try:
                keys = _PASSAGES.validate_python(tuple(ids), strict=True)
            except ValidationError:
                raise error from None
            if len(set(keys)) != len(keys):
                raise
            checked = handler({**data, "action": {**action, "evidence_ids": []}})
            known = set(checked.support_ids) | set(checked.counter_ids)
            for group in checked.goal_evidence.values():
                known.update(group)
            if "" in known or not set(keys) <= known:
                raise
            return checked
