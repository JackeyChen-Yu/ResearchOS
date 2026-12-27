"""Reconcile local model attempts without exposing prompts, keys or responses."""

import json
import sqlite3
from collections.abc import Mapping, Sequence
from math import isfinite
from pathlib import Path
from typing import Any, get_args

from researchos.contracts import Event
from researchos.persistence.usage import display_count, readonly_ledger, usage_totals
from researchos.providers.chat import Role

_ROLES = frozenset(get_args(Role.__value__))
_FIELDS = ("model_calls", "model_calls_without_usage", "input_tokens", "output_tokens")
_SQL = """SELECT o.status, o.input_tokens, o.output_tokens, e.id, e.value
    FROM operations o LEFT JOIN events e ON o.key=e.dedupe
    WHERE o.category='model' ORDER BY e.id IS NULL, e.id, o.rowid"""


def _same(value: object, expected: object) -> bool:
    return type(value) is type(expected) and value == expected


def _event(raw: str, ident: int, run: str) -> dict[str, Any] | None:
    try:
        item = json.loads(raw)
    except (ValueError, RecursionError, TypeError):
        return None
    if (
        not isinstance(item, dict)
        or not _same(item.get("event_id"), ident)
        or item.get("run_id") != run
        or item.get("event_type") != "model_finished"
        or not isinstance(item.get("usage"), dict)
        or not _same(item["usage"].get("model_calls"), 1)
    ):
        return None
    return item


def audit_model_calls(
    directory: Path,
    ledger: Mapping[str, object],
    exported: Mapping[str, object],
    events: Sequence[Event],
) -> dict[str, object] | None:
    """Link each model operation to its own event, never by position or just by total."""
    try:
        with readonly_ledger(directory) as db:
            totals = usage_totals(db)
            if any(not _same(totals[k], ledger.get(k)) for k in _FIELDS):
                return None  # The user resumed between reading totals and opening the details.
            operations = db.execute(_SQL).fetchall()
    except (OSError, sqlite3.Error, TypeError, ValueError, RecursionError):
        return None

    conflict = any(k in exported and not _same(exported[k], ledger.get(k)) for k in _FIELDS)
    incomplete = not all(k in exported for k in _FIELDS)
    linked: set[int] = set()
    finished = [event for event in events if event.event_type == "model_finished"]
    observed = {event.event_id: event for event in finished}
    attempts = []
    for status, prompt, completion, ident, raw in operations:
        left, right = display_count(prompt), display_count(completion)
        if status != "done" or left is None or right is None:
            left = right = None
            incomplete = True
        role = "other"
        duration = None
        outcome = {"pending": "pending", "unknown": "unknown"}.get(status, "unrecorded")
        item = _event(raw, ident, directory.name) if ident is not None else None
        if item is None:
            conflict |= ident is not None
            incomplete = True
            ident = None
        else:
            linked.add(ident)
            try:
                conflict |= observed.get(ident) != Event.model_validate(item)
            except ValueError:
                conflict = True
            details = item["usage"]
            conflict |= not _same(details.get("input_tokens"), left) or not _same(
                details.get("output_tokens"), right
            )
            summary = item.get("public_summary")
            conflict |= status == "pending" or (summary == "unknown_operation") != (
                status == "unknown"
            )
            if status == "done":
                outcome = "ok" if summary == "ok" else "failed"
            node = item.get("node")
            if isinstance(node, str) and node in _ROLES:
                role = node
            else:
                incomplete = True
            ms = item.get("duration_ms")
            if (
                isinstance(ms, (float, int))
                and not isinstance(ms, bool)
                and 0 <= ms <= 2**53 - 1
                and isfinite(ms)
            ):
                duration = ms
            else:
                incomplete = True
        attempts.append(
            dict(
                role=role,
                event_id=ident,
                outcome=outcome,
                duration_ms=duration,
                input_tokens=left,
                output_tokens=right,
            )
        )

    conflict |= len(linked) != len(finished) or linked != set(observed)
    return {
        "status": "conflict" if conflict else "incomplete" if incomplete else "matched",
        "attempts": attempts,
    }
