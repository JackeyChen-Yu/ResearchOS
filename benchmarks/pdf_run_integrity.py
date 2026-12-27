"""Cross-check the files exported by a single independent PDF run. No replay."""

from collections.abc import Callable
from math import isfinite
from pathlib import Path

from pydantic import TypeAdapter

from researchos.contracts import (
    UNCONFIRMED_BEFORE_WRITING,
    Event,
    Plan,
    Report,
    Request,
    TaskResult,
)
from researchos.evaluation.acceptance import public_counts
from researchos.evidence.report import cited_claims_digest
from researchos.providers.papers import SemanticReview
from researchos.retrieval import DraftStep, RetrievalTrace, search_steps


def optional[T](load: Callable[[], T]) -> tuple[T | None, str]:
    """Damage to one optional artifact must not hide unrelated measurements."""
    try:
        return load(), "verified"
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError):
        return None, "invalid"


def events_for(run: Path) -> tuple[tuple[Event, ...] | None, str]:
    events, status = optional(
        lambda: tuple(
            Event.model_validate_json(line)
            for line in (run / "events.jsonl").read_bytes().splitlines()
        )
    )
    if events is None:
        return None, status
    if not events or events[-1].event_type != "artifacts_saved":
        return None, "incomplete"
    if any(e.run_id != run.name or e.event_id != n for n, e in enumerate(events, 1)):
        return None, "conflict"
    return events, status


def check_budget(
    request: Request,
    budget: dict[str, object],
    usage: dict[str, object],
    events: tuple[Event, ...] | None,
) -> dict[str, object]:
    """Unknown usage stays unknown. Disagreements are not evidence of actual spend."""
    issues: list[str] = []
    for key, expected in {
        "max_model_requests": request.max_model_calls,
        "max_local_searches": request.max_tools,
        "max_rounds": request.max_rounds,
        "max_estimated_tokens": request.max_estimated_tokens,
        "max_external_retrieval_requests": 0,
        "max_judge_requests": 0,
    }.items():
        if key not in budget:
            issues.append(f"missing:{key}")
        elif type(budget[key]) is not int or budget[key] != expected:
            issues.append(f"conflict:{key}")

    counts = public_counts(usage)
    held = usage.get("token_budget_accounted")
    counts["token_budget_accounted"] = held if type(held) is int and held >= 0 else None
    for key, limit in {
        "model_calls": request.max_model_calls,
        "local_tool_calls": request.max_tools,
        "rounds": request.max_rounds,
        "token_budget_accounted": request.max_estimated_tokens,
        "external_tool_calls": 0,
        "shared_model_calls": 0,
        "shared_local_tool_calls": 0,
    }.items():
        value = counts[key]
        if value is not None and value > limit:
            issues.append(f"limit:{key}")
    elapsed = usage.get("active_seconds")
    if (
        isinstance(elapsed, bool)
        or not isinstance(elapsed, (float, int))
        or (isinstance(elapsed, float) and not isfinite(elapsed))
        or elapsed < 0
    ):
        elapsed = None
        issues.append("unknown:active_seconds")
    elif elapsed > request.max_active_seconds:
        issues.append("limit:active_seconds")

    if events is None:
        issues.append("unknown:events")
    else:
        models = [event for event in events if event.event_type == "model_finished"]
        if any(e.details.get("model") != budget.get("model") for e in models):
            issues.append("conflict:model")
        if any(e.node == "judge" for e in models):
            issues.append("limit:judge_requests")
        if any(e.usage.get("model_calls") != 1 for e in models) or any(
            value < 0 for e in events for value in e.usage.values()
        ):
            issues.append("conflict:event_usage")
        missing = sum(
            "input_tokens" not in e.usage or "output_tokens" not in e.usage for e in models
        )
        observed = {
            "rounds": sum(e.event_type == "plan_created" for e in events),
            "model_calls": len(models),
            "model_calls_without_usage": missing,
            "local_tool_calls": sum(e.usage.get("local_tool_calls", 0) for e in events),
            "external_tool_calls": sum(e.usage.get("external_tool_calls", 0) for e in events),
        }
        if not missing:
            for key in ("input_tokens", "output_tokens"):
                observed[key] = sum(e.usage[key] for e in models)
            observed["token_budget_accounted"] = (
                observed["input_tokens"] + observed["output_tokens"]
            )
        else:
            counts["input_tokens"] = counts["output_tokens"] = None
        for key, actual in observed.items():
            if counts[key] is not None and counts[key] != actual:
                counts[key] = None
                issues.append(f"conflict:{key}")
    for key, value in counts.items():
        if value is None and f"conflict:{key}" not in issues:
            issues.append(f"unknown:{key}" if key in usage else f"missing:{key}")
    if counts["unknown_operations"]:
        issues.append("unknown:operations")
    if counts["model_calls"] == 0:
        issues.append("unknown:live_calls")
    failed = any(item.startswith(("conflict:", "limit:")) for item in issues)
    return {
        **counts,
        "active_seconds": elapsed,
        "budget_ok": False if failed else None if issues else True,
        "budget_issues": issues,
    }


def check_searches(
    run: Path,
    trace: RetrievalTrace,
    events: tuple[Event, ...],
    request: Request,
) -> str:
    """Rebuild the exported order from the recorded events, never from a fresh search."""
    plans, status = optional(
        lambda: TypeAdapter(tuple[Plan, ...]).validate_json(
            (run / "plan_versions.json").read_bytes()
        )
    )
    if plans is None:
        return status
    results, status = optional(
        lambda: TypeAdapter(dict[str, TaskResult]).validate_json(
            (run / "task_results.json").read_bytes()
        )
    )
    if results is None:
        return status
    if not trace.complete_ranking or not trace.searches:
        return "incomplete"
    if (
        len(plans) != 1
        or plans[0].version != 1
        or plans[0].gap_id is not None
        or [e.details for e in events if e.event_type == "plan_created"]
        != [plan.model_dump(mode="json") for plan in plans]
    ):
        return "conflict"
    tasks = {task.id for task in plans[0].tasks}
    finished = [e for e in events if e.event_type == "tool_finished"]
    merged = [e for e in events if e.event_type == "worker_merged"]
    workers = {key for key, result in results.items() if result.status in ("completed", "empty")}
    if (
        tasks != results.keys()
        or any(result.task_id != key for key, result in results.items())
        or any(
            bool(result.evidence_ids) != (result.status == "completed")
            for result in results.values()
        )
        or len(finished) != len(trace.searches)
        or len(finished) > request.max_tools
        or len(finished) != len(workers)
        or len(merged) != len(workers)
        or {e.task_id for e in finished} != workers
        or {e.task_id for e in merged} != workers
        or {e.task_id for e in events if e.event_type == "task_skipped"} != tasks - workers
        or any(e.usage.get("local_tool_calls") != 1 for e in finished)
        or any(
            e.details.get("evidence_ids") != list(results[e.task_id].evidence_ids)
            for e in merged
            if e.task_id is not None
        )
    ):
        return "conflict"
    expected, status = optional(lambda: search_steps(events, plans, results))
    if expected is None:
        return status
    if expected != trace.searches or any(
        step.limit != plans[0].tasks[step.task - 1].query.limit
        or step.returned_ids != step.merged_ids
        for step in expected
    ):
        return "conflict"
    return "verified"


def recorded_drafts(events: tuple[Event, ...]) -> tuple[DraftStep, ...]:
    return tuple(
        DraftStep.model_validate(event.details.get("draft"))
        for event in events
        if event.event_type == "citations_checked"
    )


def claim_binding(report: Report, events: tuple[Event, ...] | None, *, required: bool) -> str:
    """Legacy runs only carry claim IDs. Never invent a missing verification receipt."""
    if not events:
        return "unavailable"
    check = next((e for e in reversed(events) if e.event_type == "citations_checked"), None)
    if not check:
        return "incomplete"
    if "cited_claims_sha256" not in check.details:
        return "incomplete" if required else "legacy"
    if check.details["cited_claims_sha256"] != cited_claims_digest(report):
        return "conflict"
    return "verified"


def final_verdicts(report: Report, events: tuple[Event, ...]) -> str:
    """Follow the graph's final verify step, never a verdict from an earlier draft."""
    # Publication can append uncited limitations. A rejected claim can also share
    # its passages with a supported one, so rejected_ids cannot identify claims.
    cited = [c.claim_id for c in report.iter_claims() if c.evidence_ids]
    if len(set(cited)) != len(cited) or any(
        c.kind in ("fact", "inference") and not c.evidence_ids for c in report.iter_claims()
    ):
        return "conflict"
    checks = [i for i, e in enumerate(events) if e.event_type == "citations_checked"]
    if not checks:
        return "incomplete"
    start = checks[-2] + 1 if len(checks) > 1 else 0
    end = checks[-1]
    if events[end].node != "verify" or any(
        e.event_type in ("report_drafted", "semantic_reviewed", "semantic_review_unavailable")
        for e in events[end + 1 :]
    ):
        return "conflict"
    if not cited:
        return "verified"
    details = events[end].details
    if "invalid" not in details:
        return "incomplete"
    invalid = details["invalid"]
    if not isinstance(invalid, dict) or not all(isinstance(v, str) for v in invalid.values()):
        return "invalid"
    if set(cited).intersection(invalid):
        return "conflict"
    segment = events[start:end]
    if any(e.event_type == "semantic_review_unavailable" for e in segment):
        return "verification_unavailable"
    reviews = [e for e in segment if e.event_type == "semantic_reviewed"]
    if not reviews:
        return "incomplete"
    if (
        len(reviews) != 1
        or reviews[0].node != "verify"
        or any(
            e.event_type == "report_drafted" and e.event_id > reviews[0].event_id for e in segment
        )
    ):
        return "conflict"
    review, status = optional(lambda: SemanticReview.model_validate(reviews[0].details))
    if review is None:
        return status
    verdicts = {item.claim_id: item.verdict for item in review.items}
    # The graph rejects all claims when even one verdict ID is duplicated.
    if len(verdicts) != len(review.items) or any(verdicts.get(k) != "supported" for k in cited):
        return "conflict"
    return "verified"


def check_publication(
    report: Report, trace: RetrievalTrace | None, events: tuple[Event, ...] | None
) -> tuple[bool | None, str]:
    """A saved excerpt after writer failure is never a citation from the model."""
    archived = trace.drafts if trace else ()
    recorded, status = optional(lambda: recorded_drafts(events or ()))
    if report.stop_reason in UNCONFIRMED_BEFORE_WRITING:
        if recorded is None:
            return None, status
        if (
            (report.stop_reason == "planner_unconfirmed" and report.references)
            or report.status == "completed"
            or report.comparison
            or archived
            or recorded
            or (trace and trace.published_ids)
        ):
            return None, "conflict"
        return None, report.stop_reason
    if report.stop_reason == "writer_failed" or any(
        steps and steps[-1].writer_error for steps in (archived, recorded)
    ):
        return True, "writer_failed"
    if recorded is None:
        return None, status
    if trace and events and recorded != archived:
        return None, "conflict"
    drafts = archived or recorded
    if not drafts:
        return None, "incomplete"
    if drafts[-1].verify_error or drafts[-1].unverified_ids:
        return False, "verification_unavailable"
    published = tuple(ref.evidence.evidence_id for ref in report.references)
    cited = {key for claim in report.iter_claims() for key in claim.evidence_ids}
    if (
        len(set(published)) != len(published)
        or set(published) != cited
        or not cited.issubset(drafts[-1].selected_ids)
        or not cited.issubset(drafts[-1].cited_ids)
        or (trace and trace.published_ids != published)
    ):
        return False, "conflict"
    return False, final_verdicts(report, events) if events else "events_unavailable"
