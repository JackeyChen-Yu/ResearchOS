"""ID-only provenance for local paper searches. No access to grading labels."""

import json
from collections.abc import Mapping, Sequence
from typing import Literal, Self

from pydantic import model_validator

from researchos.contracts import Contract, Event, Plan, TaskResult
from researchos.persistence.run import RunStore
from researchos.tools.local import CandidateID, Ranking


class SearchStep(Ranking):
    round: int
    task: int  # plan position, not a free-form model-generated name
    supplement: bool
    shared: bool = False
    duration_ms: float | None
    merged_ids: tuple[CandidateID, ...]


class DraftStep(Contract):
    attempt: int
    selected_ids: tuple[CandidateID, ...]
    cited_ids: tuple[CandidateID, ...]
    rejected_ids: tuple[CandidateID, ...]
    unverified_ids: tuple[CandidateID, ...] = ()
    writer_error: str | None = None
    verify_error: str | None = None


class RetrievalTrace(Contract):
    version: Literal["retrieval-v1"] = "retrieval-v1"
    searches: tuple[SearchStep, ...]
    complete_ranking: bool
    drafts: tuple[DraftStep, ...] = ()
    published_ids: tuple[CandidateID, ...] = ()

    @model_validator(mode="after")
    def verify_reuse(self) -> Self:
        # Completion order may differ from plan order. Only the latter is
        # persisted, so the worker which computed the ranking can appear later.
        def identity(step: SearchStep) -> tuple[object, ...]:
            return (
                step.shared,
                step.method,
                step.candidate_ids,
                step.channels and step.channels.bm25,
                step.channels and step.channels.embedding,
                step.channels and step.channels.depth,
                step.channels and step.channels.rrf_k,
                step.rerank and step.rerank.before_ids,
            )

        if self.complete_ranking and any(step.reused for step in self.searches):
            sources: dict[tuple[object, ...], int] = {}
            for step in self.searches:
                if not step.reused:
                    key = identity(step)
                    sources[key] = min(step.round, sources.get(key, step.round))
            for step in self.searches:
                if step.reused and sources.get(identity(step), step.round + 1) > step.round:
                    raise ValueError("复用检索缺少相同候选与排序的原始计算")
        return self


def search_steps(
    events: Sequence[Event], plans: Sequence[Plan], results: Mapping[str, TaskResult]
) -> tuple[SearchStep, ...]:
    # Workers finish out of order. Join by ID but export in stable plan order.
    finished = {
        event.task_id: event
        for event in events
        if event.event_type == "tool_finished" and event.details.get("ranking") is not None
    }
    steps = []
    for plan in plans:
        for position, task in enumerate(plan.tasks, 1):
            event = finished.get(task.id)
            if event is None:
                continue
            ranking = Ranking.model_validate(event.details["ranking"])
            if ranking.relevance_ranks != results[task.id].relevance_ranks:
                raise ValueError("事件与任务结果中的原始名次不一致")
            if ranking.relevance_ranks and ranking.returned_ids != results[task.id].evidence_ids:
                raise ValueError("事件与任务结果中的 PDF 片段顺序不一致")
            elapsed = event.details.get("search_ms")
            steps.append(
                SearchStep(
                    **ranking.model_dump(),
                    round=plan.version,
                    task=position,
                    supplement=plan.gap_id is not None,
                    duration_ms=elapsed if isinstance(elapsed, (int, float)) else None,
                    merged_ids=results[task.id].evidence_ids,
                )
            )
    return tuple(steps)


def capture(
    store: RunStore,
    plans: Sequence[Plan],
    results: Mapping[str, TaskResult],
    published_ids: tuple[str, ...],
) -> RetrievalTrace:
    events = [Event.model_validate_json(raw) for raw in store.events()]
    shared = json.loads(store.get("shared_round") or "{}")
    prefix = tuple(
        SearchStep.model_validate(item).model_copy(update={"shared": True})
        for item in shared.get("searches", ())
    )
    searches = prefix + search_steps(events, plans, results)
    drafts = tuple(
        DraftStep.model_validate(event.details["draft"])
        for event in events
        if event.event_type == "citations_checked" and "draft" in event.details
    )
    # Old operation caches have hits but no complete candidate ranking.
    return RetrievalTrace(
        searches=searches,
        complete_ranking=len(searches) == store.count("local"),
        drafts=drafts,
        published_ids=published_ids,
    )
