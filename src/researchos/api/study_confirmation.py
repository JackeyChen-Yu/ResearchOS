"""Separate permission to attach the first PDF from permission to use a report."""

import json
import sqlite3
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from researchos.api.views import (
    _checked_bytes,
    _history_record,
    checked_materials,
    report_actions_allowed,
)
from researchos.contracts import Event, Plan, Report, Request
from researchos.evidence.ledger import Ledger
from researchos.paper_study import StudyCandidate, study_candidates
from researchos.persistence.artifacts import body
from researchos.persistence.library import Library
from researchos.persistence.usage import readonly_ledger
from researchos.recovery import recovery_request
from researchos.service import PLANS

STUDY_ERRORS = (ValueError, OSError, LookupError, TypeError, sqlite3.Error, RecursionError)


def _require(value: object) -> None:
    if not value:
        raise ValueError("无法核对原研究及确认的论文，请刷新后重新选择")


def _empty_study(directory: Path, report: Report, ledger: Ledger) -> None:
    """Only the acquisition-only publication, never a damaged graph publication."""
    parent = directory.lstat()
    manifest = _history_record(directory / "manifest.json", parent) or {}
    public = Request.model_validate(_history_record(directory / "request.json", parent))
    _require(
        public.paper_study
        and not public.library_ids
        and public.mode == "live"
        and (public.user_id, public.project_id) == ("local", "default")
        and manifest.get("run_id") == directory.name
        and manifest.get("mode") == "live"
        and manifest.get("retrieval") == "paper_study"
        and manifest.get("adapter") == "PaperStudy"
        and manifest.get("report") == "report.md"
        and manifest.get("status") == manifest.get("stop_reason") == "insufficient_evidence"
        and not manifest.get("study_revision")
        and not (ledger.evidence or ledger.snapshots or ledger.sources)
        and tuple(p.identifier for p in report.study_papers) == public.paper_study.identifiers
        and all(p.status == "missing" and not p.sha256 for p in report.study_papers)
        and report
        == Report(
            title="指定论文全文研究",
            question=public.question,
            mode="live",
            status="insufficient_evidence",
            stop_reason="insufficient_evidence",
            study_papers=report.study_papers,
        )
    )
    _require(
        json.loads(_checked_bytes(directory / "plan_versions.json", parent, 1024) or b"") == []
    )
    _require(json.loads(_checked_bytes(directory / "task_results.json", parent, 1024) or b"") == {})
    with readonly_ledger(directory) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        saved = recovery_request(directory, db)
        state = dict(
            db.execute(
                "SELECT key,value FROM state WHERE key IN "
                "('thread_id','ledger','pdf_versions','study_revision','pdf_index_sha256',"
                "'study_papers','paper-study:0','paper-study:1','paper-study:2')"
            )
        )
        thread = json.loads(state["thread_id"])
        _require(
            saved == public
            and {"user_id", "project_id", "mode", "question"}
            <= saved.model_fields_set & public.model_fields_set
            and isinstance(thread, str)
            and thread
            and manifest.get("thread_id", thread) == thread
            and not {"ledger", "pdf_versions", "study_revision", "pdf_index_sha256"} & state.keys()
            and json.loads(state["study_papers"])
            == [paper.model_dump(mode="json") for paper in report.study_papers]
            and all(
                json.loads(state[f"paper-study:{index}"]) == paper.model_dump(mode="json")
                for index, paper in enumerate(report.study_papers)
            )
            and not db.execute(
                "SELECT 1 FROM operations WHERE category IN ('model','local') LIMIT 1"
            ).fetchone()
        )
        events = [
            Event.model_validate_json(v)
            for (v,) in db.execute("SELECT value FROM events ORDER BY id")
        ]
    log = _checked_bytes(directory / "events.jsonl", parent, 32 * 1024**2)
    _require(
        log
        and events
        and events == [Event.model_validate_json(row) for row in log.splitlines()]
        and all(e.run_id == directory.name and i == e.event_id for i, e in enumerate(events, 1))
        and events[0].event_type == "paper_study_started"
        and events[-1].event_type == "artifacts_saved"
        and tuple(
            e.details.get("identifier") for e in events if e.event_type == "paper_study_missing"
        )
        == tuple(p.identifier for p in report.study_papers)
    )


def may_attach_first_pdf(directory: Path, payload: bytes) -> bool:
    try:
        if not Report.model_validate_json(payload).study_papers:
            return False
        report, ledger = checked_materials(directory)
        _require(body(report.model_dump(mode="json")).encode() == payload)
        _empty_study(directory, report, ledger)
        return True
    except STUDY_ERRORS:
        return False


@dataclass(frozen=True)
class _Publication:
    report: Report
    request: Request
    plans: tuple[Plan, ...]
    thread: str


def _checked_publication(directory: Path) -> _Publication:
    report, ledger = checked_materials(directory)
    _require(report.mode == "live" and any(p.status == "missing" for p in report.study_papers))
    if report.library_titles:
        _require(report_actions_allowed(directory, report, ledger))
    else:
        _empty_study(directory, report, ledger)
    # The worker reuses queries from the exported plans. Check them against
    # the actual graph records before allowing another model request.
    raw = _checked_bytes(directory / "plan_versions.json", directory.lstat(), 4 * 1024**2)
    plans = PLANS.validate_json(raw or b"")
    with readonly_ledger(directory) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        request = recovery_request(directory, db)
        thread = json.loads(
            db.execute("SELECT value FROM state WHERE key='thread_id'").fetchone()[0]
        )
        events = (
            Event.model_validate_json(value)
            for (value,) in db.execute("SELECT value FROM events ORDER BY id")
            if "plan_created" in value
        )
        recorded = tuple(
            Plan.model_validate(event.details)
            for event in events
            if event.event_type == "plan_created" and event.run_id == directory.name
        )
    _require(plans == recorded and isinstance(thread, str) and thread)
    return _Publication(report, request, plans, thread)


@dataclass(frozen=True)
class StudyReview:
    publication: _Publication
    candidates: tuple[StudyCandidate, ...]
    stamp: str

    def confirm(self, choices: dict[str, str], stamp: str | None) -> dict[str, str]:
        _require(stamp is None or (stamp == self.stamp and choices))
        current = {row.library_id: row.sha256 for row in self.candidates if row.sha256}
        if choices:
            _require(all(current.get(key) == value for key, value in choices.items()))
            return dict(choices)
        # Legacy callers requested all matching local PDFs with {}. Freeze
        # this exact set before queuing; never let the worker expand it.
        matches = {
            row.library_id: row.sha256
            for row in self.candidates
            if row.sha256 and row.version_matches
        }
        _require(matches)
        return matches

    def recheck(
        self, directory: Path, report: Report, plans: tuple[Plan, ...]
    ) -> tuple[StudyCandidate, ...]:
        _require(
            self.publication.report == report
            and self.publication.plans == plans
            and self.publication == _checked_publication(directory)
        )
        return self.candidates


def review_study(directory: Path, library: Library) -> StudyReview:
    publication = _checked_publication(directory)
    candidates = study_candidates(publication.report.study_papers, library)
    raw = body(
        [
            directory.name,
            publication.thread,
            publication.request.model_dump(mode="json"),
            publication.report.model_dump(mode="json"),
            [plan.model_dump(mode="json") for plan in publication.plans],
            [row.model_dump(mode="json") for row in candidates],
        ]
    )
    return StudyReview(publication, candidates, sha256(raw.encode()).hexdigest())
