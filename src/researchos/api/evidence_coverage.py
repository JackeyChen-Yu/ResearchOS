"""Read-only PDF provenance. Never search again, infer citations, or open a replacement PDF."""

import json
from hashlib import sha256
from pathlib import Path

from researchos.api.views import (
    _checked_bytes,
    _unique_fields,
    checked_materials,
    report_actions_allowed,
)
from researchos.contracts import Contract, Event, Plan, Request
from researchos.persistence.artifacts import body
from researchos.persistence.run import exclusive_run
from researchos.persistence.usage import readonly_ledger
from researchos.retrieval import DraftStep, RetrievalTrace
from researchos.tools.local import Ranking


class CoverageHit(Contract):
    evidence_id: str
    page: int
    section: str | None
    excerpt: str
    start: int
    end: int
    selected: bool
    citation: int | None
    rounds: tuple[int, ...]


class PaperCoverage(Contract):
    paper_id: str
    sha256: str
    title: str
    hits: tuple[CoverageHit, ...]


class EvidenceCoverage(Contract):
    report_sha256: str
    papers: tuple[PaperCoverage, ...]


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("无法核对检索记录")


def _events(directory: Path) -> tuple[list[Event], Request, dict[str, str], dict[str, str]]:
    with readonly_ledger(directory) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        state = dict(
            db.execute(
                "SELECT key,value FROM state WHERE key IN ('request','pdf_versions','pdf_titles')"
            )
        )
        events = []
        for position, (key, raw) in enumerate(
            db.execute("SELECT id,value FROM events ORDER BY id"), 1
        ):
            event = Event.model_validate_json(raw)
            _require(event.run_id == directory.name and key == position == event.event_id)
            events.append(event)
        # A self-consistent JSON export alone does not establish that a search
        # finished. Bind each recorded local operation without reading PDF payloads.
        complete = {
            key
            for key, status, nonempty in db.execute(
                "SELECT key,status,payload IS NOT NULL FROM operations WHERE category='local'"
            )
            if status == "done" and nonempty
        }
        calls: dict[str, str] = {}
        expected: set[str] = set()
        for event in events:
            details = event.details
            if event.event_type == "tool_started" and details.get("tool") == "search_local":
                task_id = event.task_id
                if not task_id or task_id in calls:
                    raise ValueError("重复或缺失的检索任务标识")
                call_id = details["call_id"]
                _require(details["task_id"] == task_id and isinstance(call_id, str))
                calls[task_id] = str(call_id)
                expected.add(f"local:v1:{call_id}:{details['cache_key']}")
            if event.event_type == "tool_finished" and "ranking" in details:
                _require(
                    details.get("provider") == "local"
                    and calls.pop(event.task_id or "") == details["call_id"]
                )
        _require(not calls and complete == expected)
        _require(
            db.execute("SELECT COUNT(*) FROM operations WHERE category='local'").fetchone()[0]
            == len(expected)
        )
    return (
        events,
        Request.model_validate_json(state["request"]),
        json.loads(state["pdf_versions"], object_pairs_hook=_unique_fields),
        json.loads(state["pdf_titles"], object_pairs_hook=_unique_fields),
    )


def _returns(trace: RetrievalTrace, events: list[Event]) -> dict[str, set[int]]:
    plans: dict[int, Plan] = {}
    ranked: dict[str, Ranking] = {}
    merged: dict[str, tuple[str, ...]] = {}
    drafts: list[DraftStep] = []
    for event in events:
        data = event.details
        if event.event_type == "plan_created":
            plan = Plan.model_validate(data)
            _require(plan.version not in plans)
            plans[plan.version] = plan
        elif event.event_type == "tool_finished" and data.get("ranking") is not None:
            if not event.task_id or event.task_id in ranked:
                raise ValueError("重复的检索任务")
            ranked[event.task_id] = Ranking.model_validate(data["ranking"])
        elif event.event_type == "worker_merged" and event.task_id:
            _require(event.task_id not in merged)
            values = data.get("evidence_ids")
            if not isinstance(values, list):
                raise ValueError("缺少合并记录")
            merged[event.task_id] = tuple(values)
        elif event.event_type == "citations_checked" and "draft" in data:
            drafts.append(DraftStep.model_validate(data["draft"]))
    _require(trace.complete_ranking and trace.drafts == tuple(drafts))
    by_hit: dict[str, set[int]] = {}
    previous = (0, 0)
    for step in trace.searches:
        _require((step.round, step.task) > previous)
        previous = (step.round, step.task)
        plan = plans[step.round]
        _require(1 <= step.task <= len(plan.tasks) and not step.shared)
        task = plan.tasks[step.task - 1]
        actual = ranked.pop(task.id)
        _require(
            actual.model_dump() == step.model_dump(include=set(Ranking.model_fields))
            and step.returned_ids == step.merged_ids == merged[task.id]
            and step.returned_ids == step.candidate_ids[: step.limit]
            and step.supplement == (plan.gap_id is not None)
        )
        for key in step.returned_ids:
            by_hit.setdefault(key, set()).add(step.round)
    _require(not ranked)
    return by_hit


def evidence_coverage(directory: Path, report_sha256: str) -> EvidenceCoverage:
    """Join only verified merged hits to writer attempts and displayed citation numbers."""
    with exclusive_run(directory):
        report, ledger = checked_materials(directory)
        _require(
            report.mode == "live"
            and bool(report.library_titles)
            and sha256(body(report.model_dump(mode="json")).encode()).hexdigest() == report_sha256
            and report_actions_allowed(directory, report, ledger)
        )
        raw = _checked_bytes(directory / "retrieval.json", directory.lstat(), 32 * 1024**2)
        if not raw:
            raise ValueError("缺少检索归档")
        trace = RetrievalTrace.model_validate(json.loads(raw, object_pairs_hook=_unique_fields))
        events, request, versions, titles = _events(directory)
        owners = request.library_ids or ()
        _require(
            bool(owners)
            and set(owners) == versions.keys() == titles.keys()
            and sorted(titles.values()) == sorted(report.library_titles)
        )
        rounds = _returns(trace, events)
        selected = {key for draft in trace.drafts for key in draft.selected_ids}
        citations = {ref.evidence.evidence_id: ref.number for ref in report.references}
        _require(
            tuple(citations) == trace.published_ids
            and len(citations) == len(report.references)
            and citations.keys() <= selected <= rounds.keys() == ledger.evidence.keys()
        )
        groups: dict[str, list[CoverageHit]] = {key: [] for key in owners}
        for key, searches in rounds.items():
            item = ledger.evidence[key]
            source = ledger.sources[item.source_id]
            loc = item.locator
            owner = source.library_id
            if not owner or not loc.page or item.scope != "full_text" or not ledger.verifies(key):
                raise ValueError("片段无法定位到原件")
            _require(versions[owner] == source.content_hash and titles[owner] == source.title)
            groups[owner].append(
                CoverageHit(
                    evidence_id=key,
                    page=loc.page,
                    section=loc.section,
                    excerpt=item.exact_span,
                    start=loc.start,
                    end=loc.end,
                    selected=key in selected,
                    citation=citations.get(key),
                    rounds=tuple(sorted(searches)),
                )
            )
        return EvidenceCoverage(
            report_sha256=report_sha256,
            papers=tuple(
                PaperCoverage(
                    paper_id=key, sha256=versions[key], title=titles[key], hits=tuple(groups[key])
                )
                for key in owners
            ),
        )
