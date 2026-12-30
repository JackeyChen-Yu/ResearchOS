"""Check cited PDF claims against the verification attempts from this publication."""

import json
import re
import sqlite3
from collections.abc import Iterable
from pathlib import Path

from researchos.contracts import Event, Report
from researchos.evidence.report import TABLE_NOTE, cited_claims_digest, notice_id
from researchos.persistence.usage import readonly_ledger

_KINDS = (
    "citations_checked",
    "paper_study_continued",
    "study_revision_rejected",
    "study_action_selected",
)
_RECEIPTS = {
    "cited_claims_sha256": "citations_checked",
    "restored_claims_sha256": "study_revision_rejected",
}
_MARKERS = (*_KINDS, *_RECEIPTS, "\\u")


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("历史记录字段重复")
    return fields


def _checks(directory: Path, lines: Iterable[str]) -> list[Event]:
    relevant: list[dict[str, object]] = []
    recorded = False
    for line in lines:
        if not isinstance(line, str):
            raise ValueError("核验事件格式无效")
        if not any(marker in line for marker in _MARKERS):
            continue
        data = json.loads(line, object_pairs_hook=_unique_fields)
        if not isinstance(data, dict):
            raise ValueError("核验事件格式无效")
        details = data.get("details")
        for key, kind in _RECEIPTS.items():
            if not isinstance(details, dict) or key not in details:
                continue
            if data.get("event_type") != kind:
                raise ValueError("核验摘要与事件类型不符")
            value = details[key]
            if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
                raise ValueError("核验摘要格式无效")
            recorded = True
        if data.get("event_type") in _KINDS:
            relevant.append(data)
    if not recorded:
        # Older exports can also predate other fields on today's Event model.
        # The independent span, citation and execution-scope checks still apply.
        return []
    checks: list[Event] = []
    for data in relevant:
        event = Event.model_validate(data)
        previous = checks[-1].event_id if checks else 0
        if event.run_id != directory.name or event.event_id <= previous:
            raise ValueError("核验事件的运行或顺序不一致")
        checks.append(event)
    return checks


def _ledger_checks(directory: Path) -> list[Event] | None:
    try:
        with readonly_ledger(directory) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            rows = db.execute("SELECT value FROM events ORDER BY id")
            return _checks(directory, (row[0] for row in rows))
    except (OSError, sqlite3.Error):
        # Older JSONL exports need not have an execution database. Without
        # it, the independent paid-action authorization already fails closed.
        return None


def check_claim_receipts(
    directory: Path, report: Report, log: bytes | None, *, require_receipt: bool = False
) -> bool:
    """False means a known historical gap, never an authorization to spend."""
    events = _ledger_checks(directory)
    exported = _checks(directory, (log or b"").decode("utf-8-sig").split("\n"))
    if events is not None and log is not None and events != exported:
        raise ValueError("本机账本与导出的核验事件不一致")
    # Older archives remain readable. A new, claim-specific annotation requires
    # both copies of the publication receipt, including the original claim digest.
    if require_receipt and (not events or not exported):
        return False
    if not events and not exported:
        return True
    checks: list[object] = []
    rollback: Event | None = None
    inspection: object = None
    for event in events or exported:
        data = event.details
        if event.event_type == "paper_study_continued":
            # The earlier report must not authorize new statements about newly
            # attached papers, even if the same evidence IDs are in both drafts.
            checks.clear()
            inspection = None
            rollback = None
        elif event.event_type == "study_action_selected":
            inspection = data.get("evidence_ids") if data.get("action") == "inspect_page" else None
        elif event.event_type == "study_revision_rejected":
            rollback = event
        elif event.event_type == "citations_checked":
            checks.append(data.get("cited_claims_sha256"))
    if not checks:
        # Early continuations reused the first publication's event key.
        return False
    expected = checks[-1]
    if rollback:
        # A contradictory review can withdraw claims from the original version.
        # Never reinstate them by authorizing its unreduced digest.
        expected = rollback.details.get("restored_claims_sha256")
        if not rollback.details.get("disputed_claims"):
            if expected is not None and expected != checks[0]:
                raise ValueError("回退主张与初次核验不一致")
            expected = checks[0]
    elif report.stop_reason == "verify_unconfirmed" and report.references:
        expected = checks[0]
    if expected is None:
        return False
    if expected == cited_claims_digest(report):
        return True
    # publish() adds this deterministic, directly cited warning *after* the
    # verification step. Require its exact text and original page selection.
    for claim in report.limitations:
        if (
            claim.kind == "limitation"
            and claim.text == TABLE_NOTE
            and list(claim.evidence_ids) == inspection
            and claim.claim_id
            == notice_id("study-table-check", (c for c in report.iter_claims() if c is not claim))
            and expected == cited_claims_digest(report, {claim.claim_id: "publication note"})
        ):
            return True
    raise ValueError("报告主张正文或引文与核验记录不一致")
