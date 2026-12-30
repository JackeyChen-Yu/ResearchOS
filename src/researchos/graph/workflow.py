import re
from dataclasses import replace
from time import monotonic
from typing import Annotated, Literal, TypedDict, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Overwrite, Send, interrupt

from researchos.contracts import (
    DIMENSION_LABELS,
    UNCONFIRMED_BEFORE_WRITING,
    Claim,
    Event,
    Evidence,
    Gap,
    Plan,
    Report,
    ReportDraft,
    Request,
    Review,
    SearchArgs,
    SearchIntent,
    Section,
    StopReason,
    StudyAction,
    Task,
    TaskResult,
)
from researchos.evidence.display_labels import display_title, duplicated_titles
from researchos.evidence.ledger import Ledger, canonical_url
from researchos.evidence.numeric_consistency import numeric_conflicts
from researchos.evidence.paired_metrics import swapped_claims
from researchos.evidence.percent_claims import percent_gaps
from researchos.evidence.report import (
    TABLE_NOTE,
    append_limitation,
    cited_claims_digest,
    claims,
    comparison_table,
    discard_invalid,
    invalid_claims,
    references,
)
from researchos.evidence.study_provenance import attribution_gaps
from researchos.graph.researcher import Job, Outcome, PaperPolicy, Researcher
from researchos.graph.study_evidence import excerpt_gaps, reviewed_priority
from researchos.providers.chat import ModelError, operation_scope
from researchos.providers.claim_revision import revision_for
from researchos.providers.library import LibraryAdapter
from researchos.providers.offline import ResearchAdapter
from researchos.providers.papers import (
    PAPER_TOOLS,
    LiveAdapter,
    SemanticReview,
    StudySemanticReview,
)
from researchos.providers.strategies import fixed_query
from researchos.providers.study_repair import novel_additions
from researchos.providers.topic import TopicAdapter
from researchos.retrieval import DraftStep, search_steps
from researchos.storage import Trace
from researchos.tools.hybrid import query_signature
from researchos.tools.local import LocalCorpus
from researchos.tools.method_context import method_context
from researchos.tools.papers import PaperTools
from researchos.tools.pdf_index import (
    focus_context_priorities,
    pdf_context_limit,
    retain_split_tables,
    select_pdf_evidence,
    study_context_priorities,
    window_context_limit,
)
from researchos.tools.procedure import (
    METHOD_HITS,
    METHOD_MIN_CONTEXT,
    STANDARD_HITS,
    study_query_limit,
)
from researchos.tools.result_rows import named_result


def merge_outcomes(left: dict[str, Outcome], right: dict[str, Outcome]) -> dict[str, Outcome]:
    for key in left.keys() & right.keys():
        if left[key] != right[key]:
            raise ValueError(f"研究任务结果冲突：{key}")
    return dict(sorted((left | right).items()))


class State(TypedDict, total=False):
    request: Request
    plans: tuple[Plan, ...]
    results: dict[str, TaskResult]
    evidence_ids: tuple[str, ...]
    queries: tuple[SearchArgs, ...]
    reviews: tuple[Review, ...]
    topic_supplement_failure: str
    shared_review: Review
    shared_review_error: StopReason | None
    jobs: tuple[Job, ...]
    outcomes: Annotated[dict[str, Outcome], merge_outcomes]
    writer_error: str | None
    writer_input: tuple[str, ...]
    approved: bool
    semantic_reviews: tuple[SemanticReview, ...]
    stop_reason: StopReason
    draft: ReportDraft
    invalid: dict[str, str]
    comparison_issue: str | None
    repairs: int
    can_repair: bool
    report: Report
    study_revision: int
    study_action: StudyAction | None
    prior_verified: ReportDraft
    study_unresolved: tuple[str, ...]
    prior_study_unresolved: tuple[str, ...]
    correction_failed: bool


def resolve_supplement_query(
    request: Request, gap: Gap, action: StudyAction | None = None
) -> tuple[SearchArgs, tuple[str, ...] | None]:
    """Resolve the exact approved depth and PDF scope before deduplication."""
    scope = action.library_ids if action and action.kind == "search" else None
    query = gap.suggested_query
    study = request.paper_study
    if (
        scope is None
        and request.library_ids
        and study
        and not study.adaptive
        and (
            query.limit >= METHOD_HITS
            or (query.limit == STANDARD_HITS and named_result(gap.description, query.terms))
        )
        and study_query_limit(
            gap.description,
            query.terms,
            enabled=study.procedure_focus,
            context=study.max_context_tokens,
        )
        == METHOD_HITS
    ):
        scope = request.library_ids
        query = query.model_copy(update={"limit": min(METHOD_HITS, query.limit)})
    return query, scope


def _can_expand_query(
    state: State, gap: Gap, action: StudyAction | None, planned: Task | None = None
) -> bool:
    """A full standard result can justify one explicit, deeper method search."""
    if action is not None:
        return False
    request = state["request"]
    query, scope = resolve_supplement_query(request, gap, action)
    if not scope or query.limit != METHOD_HITS:
        return False
    if planned and (
        planned.query != query
        or planned.library_ids != scope
        or planned.objective != gap.description
    ):
        return False
    signature = query_signature(request, query)
    if any(
        q.limit != STANDARD_HITS and query_signature(request, q) == signature
        for q in state.get("queries", ())
    ):
        return False
    return any(
        task.query.limit == STANDARD_HITS
        and (task.library_ids or request.library_ids) == scope
        and query_signature(request, task.query) == signature
        and (result := state["results"].get(task.id)) is not None
        and result.status == "completed"
        and len(result.evidence_ids) == STANDARD_HITS
        for plan in state["plans"]
        for task in plan.tasks
    )


def repair_study_coverage(state: State) -> bool:
    study = state["request"].paper_study
    reviews = state.get("reviews", ())
    return bool(
        study
        and study.adaptive_at_least(5)
        and state.get("study_unresolved")
        and state.get("stop_reason") == "evidence_sufficient"
        and reviews
        and reviews[-1].verdict == "supported"
    )


def unconfirmed_plan(state: State) -> bool:
    """Recognize the graph's sentinel, including checkpoints and paired A1 prefixes."""
    plans = state.get("plans", ())
    if not plans or len(plans[0].tasks) != 1 or state["request"].mode != "live":
        return False
    task = plans[0].tasks[0]
    return (
        task.id == "unavailable-plan"
        and task.objective == "unknown_operation"
        and not task.allowed_tools
    )


def excerpts(evidence: tuple[Evidence, ...], title: str = "已取得的证据") -> tuple[Section, ...]:
    preserved = tuple(
        Claim(
            claim_id=f"preserved-{item.evidence_id}",
            kind="fact",
            text=f"原文摘录「{item.exact_span}」",
            evidence_ids=(item.evidence_id,),
        )
        for item in evidence
    )
    return (Section(title=title, claims=preserved),) if preserved else ()


class Workflow:
    def __init__(
        self,
        corpus: LocalCorpus | None,
        adapter: ResearchAdapter,
        ledger: Ledger,
        trace: Trace,
        *,
        paper_tools: PaperTools | None = None,
        paper_policy: PaperPolicy | None = None,
        initial_plan: Plan | None = None,
    ) -> None:
        self.adapter = adapter
        self.ledger = ledger
        self.trace = trace
        self.initial_plan = initial_plan
        study = (
            adapter.request.paper_study
            if isinstance(adapter, LibraryAdapter) and adapter.request
            else None
        )
        self.worker = Researcher(
            trace,
            corpus=corpus,
            tools=paper_tools,
            policy=paper_policy,
            study_evidence_targets=bool(study and study.adaptive_at_least(7)),
            native_targets=bool(study and study.adaptive_at_least(8)),
            balanced_targets=bool(study and study.adaptive_at_least(9)),
            explicit_targets=bool(study and study.adaptive_at_least(12)),
            combined_targets=bool(study and study.adaptive_at_least(13)),
            scoped_targets=bool(study and study.adaptive_at_least(16)),
            mechanism_targets=bool(study and study.adaptive_at_least(17)),
            evidence_focus=bool(study and study.evidence_focus),
            procedure_focus=bool(study and study.procedure_focus),
            procedure_context_tokens=study.max_context_tokens if study else None,
        )
        self.live_adapter = adapter if isinstance(adapter, LiveAdapter) else None

    def time_left(self, state: State) -> float:
        elapsed = monotonic() - self.trace.started
        return state["request"].max_active_seconds - elapsed

    def cancelled(self) -> bool:
        return bool(self.trace.store and self.trace.store.cancelled())

    def tool_count(self, state: State) -> int:
        if self.trace.store:
            if state["request"].paper_study:
                return self.trace.store.count("local") + self.trace.store.count("tool")
            return self.trace.store.count("local" if self.worker.corpus is not None else "tool")
        return len(state.get("queries", ()))

    def evidence(self, state: State, limit: int | None = None) -> tuple[Evidence, ...]:
        entries = self.ledger.independent(state.get("evidence_ids", ()))
        if not state["request"].library_ids:
            return entries
        # More recent gap searches break ties, without comparing raw BM25 scores across tasks.
        paper_count = len(state["request"].library_ids)
        explicit_limit = limit is not None
        tasks = [
            (task, result)
            for plan in reversed(state["plans"])
            for task in plan.tasks
            if (result := state["results"].get(task.id))
        ]
        study = state["request"].paper_study
        adaptive = bool(study and study.adaptive_at_least(4))
        preferred = (
            study_context_priorities(
                entries,
                tasks,
                structured_only=not adaptive,
                prefer_requirements=bool(study and study.adaptive_at_least(7)),
                native_targets=bool(study and study.adaptive_at_least(8)),
                balanced_targets=bool(study and study.adaptive_at_least(9)),
                explicit_targets=bool(study and study.adaptive_at_least(12)),
                combined_targets=bool(study and study.adaptive_at_least(13)),
                scoped_targets=bool(study and study.adaptive_at_least(16)),
                mechanism_targets=bool(study and study.adaptive_at_least(17)),
            )
            if adaptive or any(item.locator.table_index is not None for item in entries)
            else ()
        )
        results = [result for _, result in tasks]
        if study and study.adaptive_at_least(14) and study.max_context_tokens is not None:
            preferred, capacity = retain_split_tables(
                state["request"].question, entries, results, preferred, paper_count
            )
            if limit is None:
                limit = capacity
        if limit is None:
            limit = (
                window_context_limit(paper_count, entries, preferred)
                if study and study.adaptive_at_least(12) and study.max_context_tokens is not None
                else pdf_context_limit(paper_count)
            )
        if study and study.evidence_focus:
            latest = (
                {task.id for task in state["plans"][-1].tasks} if len(state["plans"]) > 1 else set()
            )
            preferred = focus_context_priorities(entries, tasks, latest, preferred)
        if (
            study
            and study.procedure_focus
            and not explicit_limit
            and (study.max_context_tokens or 0) >= METHOD_MIN_CONTEXT
        ):
            preferred, limit = method_context(
                entries,
                tasks,
                preferred,
                limit,
                paper_count=paper_count,
                plans=state["plans"],
                reviews=state.get("reviews", ()),
            )
        return select_pdf_evidence(entries, results, limit, preferred=preferred)

    def study_progress(self, state: State) -> list[dict[str, object]]:
        assert isinstance(self.adapter, LibraryAdapter)
        numbers = {key: i for i, key in enumerate(self.adapter.titles, 1)}
        return [
            {
                "objective": task.objective[:240],
                "acceptance": task.acceptance[:320],
                "papers": [numbers[key] for key in task.library_ids or () if key in numbers],
                "terms": [term[:60] for term in task.query.terms[:8]],
                "match": task.query.match,
                "status": result.status,
                "error": result.reason,
            }
            for plan in state["plans"][-2:]
            for task in plan.tasks
            if (result := state["results"].get(task.id))
        ]

    def study_query_seen(
        self, state: State, query: SearchArgs, scope: tuple[str, ...], *, only_empty: bool = False
    ) -> bool:
        request = state["request"]
        signature = query_signature(request, query)
        covered: set[str] = set()
        for plan in state["plans"]:
            for task in plan.tasks:
                result = state["results"].get(task.id)
                if (
                    result
                    and result.status != "skipped"
                    and (not only_empty or result.status == "empty")
                    and query_signature(request, task.query) == signature
                ):
                    covered.update(task.library_ids or request.library_ids or ())
        return set(scope) <= covered

    def planner(self, state: State) -> State:
        plans = state.get("plans", ())
        summary = "生成补充计划" if plans else "生成初始计划"
        if not plans and self.initial_plan is not None:
            plan = self.initial_plan
        elif not plans:
            try:
                request = state["request"]
                if (
                    self.live_adapter
                    and request.strategy != "B0"
                    and self.trace.store
                    and self.trace.store.unconfirmed_request("planner", 1)
                ):
                    raise ModelError("unknown_operation")
                with operation_scope("planner:1"):
                    tasks = (
                        (fixed_query(request.question),)
                        if request.strategy == "B0"
                        else self.adapter.plan(request.question)
                    )
            except ModelError as exc:
                if exc.code not in ("unknown_operation", "time_budget", "cancelled"):
                    raise
                if exc.code == "unknown_operation":
                    summary = "规划结果未确认，保留未执行的任务记录"
                tasks = (
                    Task(
                        id="unavailable-plan",
                        objective=exc.code,
                        acceptance="需要规划结果",
                        allowed_tools=(),
                        query=SearchArgs(terms=("unavailable",)),
                    ),
                )
            plan = Plan(version=1, tasks=tasks)
        else:
            gap = state["reviews"][-1].gap
            if gap is None:
                raise ValueError("补检缺少结构化证据缺口")
            task_id = f"supplement-{len(plans)}"
            occupied = state["results"]
            while task_id in occupied:
                task_id += "-next"
            query, scope = resolve_supplement_query(
                state["request"], gap, state.get("study_action")
            )
            task = Task(
                id=task_id,
                objective=gap.description,
                acceptance=gap.acceptance,
                allowed_tools=(state["request"].paper_sources or PAPER_TOOLS)
                if state["request"].mode != "offline" and not state["request"].library_ids
                else ("search_local",),
                query=query,
                search_intent=cast(SearchIntent, gap.evidence_type)
                if state["request"].topic_study
                else None,
                library_ids=scope,
            )
            plan = Plan(version=len(plans) + 1, tasks=(task,), gap_id=gap.gap_id)
        self.trace.emit(
            "planner",
            "plan_created",
            summary,
            details=plan.model_dump(mode="json"),
            once=f"plan:{plan.version}",
        )
        return {"plans": (*plans, plan)}

    def schedule(self, state: State) -> State:
        results = dict(state.get("results", {}))
        queries = list(state.get("queries", ()))
        request = state["request"]
        stage = self.unconfirmed_stage(state)
        if stage in ("planner_unconfirmed", "researcher_unconfirmed"):
            skipped = "blocked_by_unconfirmed" if stage == "researcher_unconfirmed" else stage
            for task in state["plans"][-1].tasks:
                if task.id not in results:
                    results[task.id] = TaskResult(task_id=task.id, status="skipped", reason=skipped)
                    self.trace.emit(
                        "scheduler",
                        "task_skipped",
                        skipped,
                        task_id=task.id,
                        once=f"{stage.removesuffix('_unconfirmed')}-skipped:{task.id}",
                    )
            return {"results": results, "queries": tuple(queries), "jobs": ()}
        seen_queries = {query_signature(request, query) for query in queries}
        seen_scoped = {
            (task.library_ids, query_signature(request, task.query))
            for plan in state["plans"]
            for task in plan.tasks
            if task.library_ids and task.id in results and results[task.id].status != "skipped"
        }
        plan = state["plans"][-1]
        current = plan.tasks
        reviews = state.get("reviews", ())
        gap = reviews[-1].gap if plan.gap_id is not None and reviews else None
        pending = {task.id: task for task in current if task.id not in results}
        jobs: list[Job] = []
        remaining = max(0, request.max_tools - self.tool_count(state))
        model_slots = len(current)
        if self.live_adapter and self.worker.policy and not request.topic_study:
            chat = self.live_adapter.chat
            model_slots = max(0, chat.remaining_calls() - chat.reserve_for_later("researcher"))
            # Reserve one search + re-review for an actionable gap. Apply the
            # same first-round policy in F and A1, even when A1 runs alone.
            if (
                len(state["plans"]) == 1
                and request.max_rounds > 1
                and request.max_model_calls >= 7
                and request.max_tools > 1
                # A planning retry may already have spent the extra capacity.
                # Always allow the first search before protecting a second one.
                and (model_slots >= 3 or queries)
            ):
                model_slots = max(0, model_slots - 2)
                remaining = max(0, remaining - 1)
        if (
            request.library_ids
            and len(state["plans"]) == 1
            and request.max_rounds > 1
            and request.max_tools > 1
            and (remaining > 1 or queries)
        ):
            remaining = max(0, remaining - 1)
        concurrency = 1 if request.strategy in ("A2", "B1") else request.max_concurrency
        while pending and len(jobs) < concurrency and (not jobs or len(jobs) < remaining):
            ready = [task for task in pending.values() if set(task.depends_on) <= results.keys()]
            if not ready:
                break
            task = min(ready, key=lambda task: (-task.priority, task.id))
            del pending[task.id]
            reason = None
            if self.cancelled():
                reason = "cancelled"
            elif self.time_left(state) <= 0:
                reason = "time_budget"
            elif remaining == 0:
                reason = "tool_budget"
            elif len(jobs) >= model_slots:
                reason = "model_budget"
            elif any(results[key].status != "completed" for key in task.depends_on):
                reason = "dependency_incomplete"
            elif (
                (task.library_ids, query_signature(request, task.query)) in seen_scoped
                if task.library_ids
                else query_signature(request, task.query) in seen_queries
            ):
                if not (
                    gap
                    and gap.gap_id == plan.gap_id
                    and len(current) == 1
                    and _can_expand_query(state, gap, state.get("study_action"), task)
                ):
                    reason = "equivalent_query"
            if reason:
                results[task.id] = TaskResult(task_id=task.id, status="skipped", reason=reason)
                self.trace.emit("scheduler", "task_skipped", reason, task_id=task.id)
                continue
            queries.append(task.query)
            seen_queries.add(query_signature(request, task.query))
            if task.library_ids:
                seen_scoped.add((task.library_ids, query_signature(request, task.query)))
            dependencies = self.ledger.independent(
                tuple(key for dep in task.depends_on for key in results[dep].evidence_ids)
            )
            jobs.append(
                Job(
                    task=task,
                    max_attempts=1,
                    budget_limit=(
                        request.max_tools - self.trace.store.count("tool")
                        if request.paper_study and self.trace.store
                        else request.max_tools
                    ),
                    dependencies=dependencies,
                )
            )
        if jobs:
            if self.worker.corpus is None:
                if request.topic_study and self.live_adapter:
                    # Protect unstarted intents under serial execution and one
                    # follow-up if the critic and final report still fit.
                    reserve = int(
                        len(state["plans"]) < request.max_rounds
                        and self.live_adapter.chat.remaining_calls() >= 4
                    )
                    remaining = max(len(jobs), remaining - len(pending) - reserve)
                # Give each ready worker a first attempt before dividing any retry capacity.
                share, extra = divmod(remaining, len(jobs))
                jobs = [
                    replace(job, max_attempts=min(3, share + int(index < extra)))
                    for index, job in enumerate(jobs)
                ]
            self.trace.emit(
                "scheduler",
                "wave_dispatched",
                f"派发 {len(jobs)} 项就绪任务",
                details={
                    "plan_version": state["plans"][-1].version,
                    "task_ids": [job.task.id for job in jobs],
                    "attempt_slots": {job.task.id: job.max_attempts for job in jobs},
                },
            )
        return {"results": results, "queries": tuple(queries), "jobs": tuple(jobs)}

    def merge(self, state: State) -> State:
        results = dict(state["results"])
        evidence_ids = set(state.get("evidence_ids", ()))
        for task_id, outcome in state["outcomes"].items():
            ids = [
                self.ledger.register_pdf(task_id, hit)
                if hit.document.pdf
                else self.ledger.register(task_id, hit.document)
                for hit in outcome.hits
            ]
            sources = []
            for paper in outcome.papers:
                if (key := self.ledger.register_paper(task_id, paper)) is not None:
                    ids.append(key)
                if state["request"].topic_study:
                    alias = "url:" + canonical_url(str(paper.canonical_url))
                    sources.append(self.ledger.aliases[alias])
            evidence_ids.update(ids)
            status: Literal["completed", "empty", "failed", "skipped"]
            if outcome.error == "blocked_by_unconfirmed":
                status = "skipped"
            elif outcome.error:
                status = "failed"
            else:
                status = "completed" if ids else "empty"
            results[task_id] = TaskResult(
                task_id=task_id,
                status=status,
                reason=outcome.error,
                evidence_ids=tuple(dict.fromkeys(ids)),
                source_ids=tuple(dict.fromkeys(sources)),
                relevance_ranks=tuple(
                    h.relevance_rank for h in outcome.hits if h.relevance_rank is not None
                ),
            )
            self.trace.emit(
                "merge",
                "worker_merged",
                status,
                task_id=task_id,
                details={
                    "evidence_ids": ids,
                    **({"source_ids": results[task_id].source_ids} if sources else {}),
                    "error_code": outcome.error,
                    "source_count": len(set(self.ledger.work_by_source.values())),
                },
            )
        if self.trace.store:
            self.trace.store.put("ledger", self.ledger.snapshot())
        if state["plans"][-1].gap_id is not None:
            fresh = evidence_ids.difference(state.get("evidence_ids", ()))
            self.trace.emit(
                "merge",
                "supplement_result",
                "补检工具选择未确认，未执行此次检索"
                if any(o.error == "researcher_unconfirmed" for o in state["outcomes"].values())
                else f"补检新增 {len(fresh)} 条证据",
                details={
                    "gap_id": state["plans"][-1].gap_id,
                    "new_evidence_ids": sorted(fresh),
                    "attempts": sum(
                        o.local_calls + o.external_calls for o in state["outcomes"].values()
                    ),
                },
                once=f"supplement-result:{len(state['plans'])}",
            )
        return {
            "results": dict(sorted(results.items())),
            "evidence_ids": tuple(sorted(evidence_ids)),
            # Clear the wave payload after snapshots and IDs have been registered.
            "outcomes": cast(dict[str, Outcome], Overwrite({})),
        }

    def unconfirmed_stage(self, state: State, *, restoring: bool = False) -> StopReason | None:
        """Also protect restored checkpoints and A1's inherited F prefix."""
        if not self.live_adapter or not state.get("plans"):
            return None
        if unconfirmed_plan(state):
            return "planner_unconfirmed"
        shared = state.get("shared_review_error")
        # Old frozen F prefixes recorded the raw error without a review_error.
        # Only frozen searches can rule out an uncertain external tool request.
        if (
            shared == "researcher_unconfirmed"
            or any(
                result.reason == "researcher_unconfirmed"
                or (self.live_adapter.frozen and result.reason == "unknown_operation")
                for result in state.get("results", {}).values()
            )
            or (
                self.trace.store
                and self.trace.store.unconfirmed_selection(include_pending=restoring)
            )
        ):
            return "researcher_unconfirmed"
        if shared == "critic_unconfirmed" or (
            shared == "review_failed"
            and "shared_review" in state
            and state["shared_review"].summary == "证据审查未完成（unknown_operation）。"
        ):
            return "critic_unconfirmed"
        if self.trace.store and self.trace.store.unconfirmed_request("critic", len(state["plans"])):
            return "critic_unconfirmed"
        return None

    def topic_stop_without_evidence(self, state: State) -> StopReason | None:
        """Without abstracts, review only if a lead and a funded follow-up remain."""
        request = state["request"]
        plans = state["plans"]
        latest = [state["results"][task.id] for task in plans[-1].tasks]
        if self.cancelled() or any(item.reason == "cancelled" for item in latest):
            return "cancelled"
        if self.time_left(state) <= 0 or any(item.reason == "time_budget" for item in latest):
            return "time_budget"
        if not self.ledger.leads() or all(row.status in ("failed", "skipped") for row in latest):
            return "insufficient_evidence"
        if self.tool_count(state) >= request.max_tools:
            return "tool_budget"
        if len(plans) >= request.max_rounds:
            return "round_limit"
        # Keep the next review, writing and verification available. A journaled
        # review can already have spent its slot before a checkpoint interruption.
        if self.live_adapter and self.live_adapter.chat.remaining_calls() < 4:
            if not (
                self.trace.store
                and self.trace.store.model_attempts(f"critic:{len(plans)}", "critic")
            ):
                return "model_budget"
        return None

    def topic_failed_supplement(self, state: State, evidence: tuple[Evidence, ...]) -> State | None:
        """A failed search cannot close the gap or change the previous assessment."""
        plans = state["plans"]
        reviews = state.get("reviews", ())
        last = plans[-1]
        if not reviews or len(reviews) != len(plans) - 1 or not last.gap_id:
            return None
        prior = reviews[-1]
        assessed = set(prior.support_ids + prior.counter_ids)
        if (
            not prior.gap
            or prior.gap.gap_id != last.gap_id
            or not prior.summary
            or prior.verdict == "supported"
            or prior.stop_recommendation
            or not assessed
            or not assessed <= {item.evidence_id for item in evidence}
        ):
            return None
        latest = [state["results"][task.id] for task in last.tasks]
        if any(row.status != "failed" or row.evidence_ids or row.source_ids for row in latest):
            return None
        # If an interrupted step already has a journaled model response, replay it.
        if self.trace.store and self.trace.store.model_attempts(f"critic:{len(plans)}", "critic"):
            return None
        errors = sorted({row.reason or "unknown_error" for row in latest})
        request = state["request"]
        stop: StopReason = "no_new_strategy"
        if self.cancelled() or "cancelled" in errors:
            stop = "cancelled"
        elif self.time_left(state) <= 0 or "time_budget" in errors:
            stop = "time_budget"
        elif self.tool_count(state) >= request.max_tools or "tool_budget" in errors:
            stop = "tool_budget"
        elif len(plans) >= request.max_rounds:
            stop = "round_limit"
        message = (
            f"No new abstracts were available after the follow-up search ({', '.join(errors)}). "
            "The previously identified evidence gap remains open."
            if request.report_language == "en"
            else f"补检未取得新增摘要。{self.topic_errors(errors)}。上一轮的证据缺口仍未解决。"
        )
        self.trace.emit(
            "critic",
            "route_selected",
            "补检未取得新增摘要，沿用上轮审查，保留证据缺口",
            details={
                "stop_reason": stop,
                "review_skipped": True,
                "reused_review_round": len(reviews),
                "gap_id": last.gap_id,
                "error_codes": errors,
            },
            once=f"topic-failed-supplement:{len(plans)}",
        )
        return {"stop_reason": stop, "topic_supplement_failure": message}

    def critic(self, state: State) -> State:
        evidence = self.evidence(state)
        request = state["request"]
        review_error = self.unconfirmed_stage(state)
        if request.topic_study and evidence and not review_error:
            if reused := self.topic_failed_supplement(state, evidence):
                return reused
        if request.topic_study and not evidence and not review_error:
            if reason := self.topic_stop_without_evidence(state):
                self.trace.emit(
                    "critic",
                    "route_selected",
                    reason,
                    details={"review_skipped": True, "source_count": len(self.ledger.leads())},
                    once=f"empty-topic:{len(state['plans'])}",
                )
                return {"stop_reason": reason, "reviews": state.get("reviews", ())}
        adaptive = isinstance(self.adapter, LibraryAdapter) and self.adapter.adaptive
        adaptive_v2 = isinstance(self.adapter, LibraryAdapter) and self.adapter.adaptive_v2
        action: StudyAction | None = None
        if adaptive and not review_error and state["plans"][-1].gap_id:
            results = state["results"]
            latest = [results[task.id] for task in state["plans"][-1].tasks]
            new_ids = {
                key for task in state["plans"][-1].tasks for key in results[task.id].evidence_ids
            }
            prior_ids = {
                key
                for plan in state["plans"][:-1]
                for task in plan.tasks
                for key in results[task.id].evidence_ids
            }
            if (
                not new_ids - prior_ids
                and not self.cancelled()
                and any(result.status in ("empty", "completed") for result in latest)
            ):
                self.trace.emit(
                    "critic",
                    "study_action_selected",
                    "补检未增加原文证据，结束探索",
                    details={"action": "write", "reason": "no_new_evidence"},
                    once=f"study-no-new:{len(state['plans'])}",
                )
                return {
                    "stop_reason": "no_new_strategy" if evidence else "insufficient_evidence",
                    "study_action": None,
                }
        try:
            if review_error:
                # Preserve the measured F prefix for A1 without asking either arm
                # to repeat an unconfirmed operation or invent a gap.
                review = Review(
                    task_id="comparison",
                    verdict="insufficient",
                    stop_recommendation=True,
                    summary=UNCONFIRMED_BEFORE_WRITING[review_error],
                )
            elif "shared_review" in state:
                review = state["shared_review"]
                review_error = state.get("shared_review_error")
            elif request.strategy == "B0" and self.live_adapter is not None:
                review = Review(
                    task_id="fixed-search",
                    verdict="supported" if evidence else "insufficient",
                    support_ids=tuple(item.evidence_id for item in evidence),
                    stop_recommendation=True,
                    summary="固定流程已完成单次检索。",
                )
            else:
                with operation_scope(f"critic:{len(state['plans'])}"):
                    if isinstance(self.adapter, LibraryAdapter) and adaptive:
                        review, action = self.adapter.review_study(
                            request.question,
                            self.evidence(state, 18),
                            tuple(item.evidence_id for item in evidence),
                            self.study_progress(state),
                            goals=self.study_goals(state)
                            if request.paper_study and request.paper_study.adaptive_at_least(6)
                            else None,
                        )
                    elif isinstance(self.adapter, TopicAdapter):
                        review = self.adapter.review_topic(
                            evidence, state["plans"], state["results"], self.tool_count(state)
                        )
                    else:
                        review = self.adapter.review(request.question, evidence)
        except ModelError as exc:
            if exc.code == "replay_mismatch":
                raise
            if exc.code == "unknown_operation":
                review_error = "critic_unconfirmed"
            elif exc.code in ("model_budget", "token_budget", "cancelled", "time_budget"):
                review_error = cast(StopReason, exc.code)
            else:
                review_error = "review_failed"
            review = Review(
                task_id="comparison",
                verdict="insufficient",
                stop_recommendation=True,
                summary=f"证据审查未完成（{exc.code}）。",
            )
        if adaptive_v2 and action and action.kind == "search" and action.library_ids and review.gap:
            query = review.gap.suggested_query
            if query.match == "all" and self.study_query_seen(
                state, query, action.library_ids, only_empty=True
            ):
                broadened = query.model_copy(update={"match": "any"})
                if not self.study_query_seen(state, broadened, action.library_ids):
                    review = review.model_copy(
                        update={
                            "gap": review.gap.model_copy(update={"suggested_query": broadened}),
                            "suggested_query": broadened,
                        }
                    )
                    action = action.model_copy(
                        update={
                            "reason": "共现查询没有命中，改查任一线索。" + action.reason[:250],
                        }
                    )
        if not review_error or review_error not in UNCONFIRMED_BEFORE_WRITING:
            self.trace.emit(
                "critic",
                "evidence_reviewed",
                review.summary,
                details=review.model_dump(mode="json"),
            )
        if (
            self.live_adapter
            and self.live_adapter.frozen
            and request.strategy == "F"
            and len(state["plans"]) == 1
            and self.trace.store
        ):
            self.trace.store.put(
                "first_round",
                {
                    "run_id": self.trace.run_id,
                    "plan": state["plans"][0].model_dump(mode="json"),
                    "results": {k: v.model_dump(mode="json") for k, v in state["results"].items()},
                    "queries": [q.model_dump(mode="json") for q in state["queries"]],
                    "evidence_ids": state.get("evidence_ids", ()),
                    "searches": [
                        step.model_dump(mode="json")
                        for step in search_steps(
                            [Event.model_validate_json(row) for row in self.trace.store.events()],
                            state["plans"],
                            state["results"],
                        )
                    ],
                    "review": review.model_dump(mode="json"),
                    "review_error": review_error,
                    "ledger": self.ledger.snapshot(),
                    "usage": self.trace.store.usage(),
                    "active_seconds": self.trace.store.active_seconds(),
                },
            )
        if review_error and review_error in UNCONFIRMED_BEFORE_WRITING:
            return self.stop_before_writing(state, review_error)
        if self.cancelled():
            stop: StopReason | None = "cancelled"
        elif review_error:
            stop = review_error
        elif action and action.kind != "search":
            stop = (
                "evidence_sufficient"
                if review.verdict == "supported"
                and action.kind != "inspect_page"
                and (not adaptive_v2 or not review.gap or action.kind == "reselect")
                else "no_new_strategy"
                if evidence
                else "insufficient_evidence"
            )
        elif review.verdict == "supported" and not (
            adaptive_v2 and action and action.kind == "search"
        ):
            stop = "evidence_sufficient"
        elif not evidence and review.stop_recommendation:
            stop = "insufficient_evidence"
        elif request.strategy in ("B0", "A1"):
            stop = "supplement_disabled"
        elif self.time_left(state) <= 0:
            stop = "time_budget"
        elif self.tool_count(state) >= request.max_tools:
            stop = "tool_budget"
        elif (
            (review.stop_recommendation and action is None)
            or not review.gap
            or (
                self.study_query_seen(state, review.gap.suggested_query, action.library_ids)
                if action and action.library_ids
                else query_signature(request, review.gap.suggested_query)
                in {query_signature(request, query) for query in state.get("queries", ())}
                and not _can_expand_query(state, review.gap, action)
            )
        ):
            stop = "no_new_strategy"
        elif len(state["plans"]) >= request.max_rounds:
            stop = "round_limit"
        elif self.live_adapter and self.live_adapter.chat.remaining_calls() < (
            3 if request.library_ids or request.topic_study else 4
        ):
            # PDF and topic actions already contain the exact query, no model selection needed.
            stop = "model_budget"
        else:
            stop = None
        update: State = {"reviews": (*state.get("reviews", ()), review)}
        if adaptive:
            update["study_action"] = action
        if action:
            effective = "write" if action.kind == "search" and stop else action.kind
            details: dict[str, object] = {
                "action": effective,
                "proposed_action": action.kind,
                "reason": action.reason,
                "library_ids": action.library_ids,
                "evidence_ids": action.evidence_ids,
                "stop_reason": stop,
                "gap_id": review.gap.gap_id if review.gap else None,
                **({"goal_evidence": action.goal_evidence} if action.goal_evidence else {}),
                "remaining_tools": max(0, request.max_tools - self.tool_count(state)),
                "remaining_rounds": max(0, request.max_rounds - len(state["plans"])),
            }
            self.trace.emit(
                "critic",
                "study_action_selected",
                action.reason if effective == action.kind else "停止补检并整理已有证据",
                details=details,
                once=f"study-action:{len(state['plans'])}",
            )
        self.trace.emit(
            "critic",
            "route_selected",
            stop or "supplement",
            details={"gap_id": review.gap.gap_id if review.gap else None},
        )
        if stop:
            update["stop_reason"] = (
                stop
                if evidence
                or stop
                in ("cancelled", "model_budget", "token_budget", "review_failed", "time_budget")
                else "insufficient_evidence"
            )
        return update

    def stop_before_writing(
        self, state: State, reason: StopReason, *, legacy: bool = False
    ) -> State:
        message = UNCONFIRMED_BEFORE_WRITING[reason]
        self.trace.emit(
            reason.removesuffix("_unconfirmed"),
            reason,
            f"{message}，已停止后续调用",
            details={"error_code": "unknown_operation"},
            once=reason,
        )
        action = "已停止后续模型调用" if legacy else "未执行模型写作与核验"
        return {
            "stop_reason": reason,
            "reviews": state.get("reviews", ()),
            "draft": ReportDraft(
                sections=excerpts(self.evidence(state), "仅供核对的原文摘录")
                if reason != "planner_unconfirmed"
                else (),
                limitations=(
                    Claim(
                        claim_id=reason.replace("_", "-"),
                        kind="limitation",
                        text=f"{message}，{action}。该请求可能已计费，重新研究前请核对用量。",
                    ),
                ),
            ),
            "invalid": {},
        }

    def after_critic(self, state: State) -> Literal["writer", "approval", "planner", "publish"]:
        if state.get("stop_reason", "") in UNCONFIRMED_BEFORE_WRITING:
            return "publish"
        if state.get("stop_reason"):
            return "writer"
        if state["request"].require_approval and not state.get("approved"):
            return "approval"
        return "planner"

    def approval(self, state: State) -> State:
        gap = state["reviews"][-1].gap
        self.trace.emit(
            "approval",
            "approval_requested",
            "等待批准本次运行后续补检",
            once="approval-request",
            details={"gap_id": gap.gap_id if gap else None},
        )
        decision = interrupt(
            {
                "action": "supplemental_research",
                "gap_id": gap.gap_id if gap else None,
                "description": gap.description if gap else "",
            }
        )
        if decision not in ("approve", "deny"):
            raise ValueError("审批决定需要 approve 或 deny")
        self.trace.emit("approval", "approval_resolved", decision, once="approval-resolution")
        if self.cancelled():
            return {"stop_reason": "cancelled"}
        return {"approved": True} if decision == "approve" else {"stop_reason": "approval_denied"}

    def agent(self, state: State) -> State:
        assert self.live_adapter is not None
        request = state["request"]
        plans = state.get("plans", ())
        queries = state.get("queries", ())
        evidence = self.evidence(state)
        feedback = tuple(f"{key}: {value}" for key, value in state.get("invalid", {}).items())
        repairs = state.get("repairs", 0) + bool(feedback)
        scope = f"agent:{len(plans)}:{repairs}"
        # B1 is sequential. Reconstruct the permission in the original prompt,
        # before this step debited its own attempts. Never refund actual usage.
        previous = self.trace.store.model_attempts(scope, "agent") if self.trace.store else {}
        before_decision = self.live_adapter.chat.remaining_calls() + len(previous)
        can_search = (
            not feedback
            and not self.cancelled()
            and self.time_left(state) > 0
            and len(plans) < request.max_rounds
            and before_decision >= 3
            and len(queries) < request.max_tools
            and self.tool_count(state) < request.max_tools
        )
        error = None
        sufficient = False
        try:
            with operation_scope(scope):
                decision = self.live_adapter.agent_step(
                    request.question, evidence, queries, can_search, feedback
                )
            query = decision.query
            if (
                query is not None
                and can_search
                and query_signature(request, query)
                not in {query_signature(request, q) for q in queries}
            ):
                task = Task(
                    id=f"agent-{len(plans) + 1}",
                    objective="单智能体选择检索",
                    acceptance="可定位证据",
                    query=query,
                )
                plan = Plan(version=len(plans) + 1, tasks=(task,))
                self.trace.emit(
                    "agent",
                    "plan_created",
                    task.objective,
                    details=plan.model_dump(mode="json"),
                    once=task.id,
                )
                return {"plans": (*plans, plan)}
            if decision.draft is None:
                raise ModelError("agent_no_final_draft")
            draft = decision.draft
            sufficient = decision.evidence_sufficient
        except ModelError as exc:
            error = exc.code
            reason = {
                "unknown_operation": "单智能体请求结果未确认，已停止本次尝试。请先核对服务商账单。",
                "replay_mismatch": "恢复时请求内容与原始记录不一致，未重新发送本次决策。",
            }.get(error, f"单智能体未能提交报告（{error}）。")
            draft = ReportDraft(
                summary_claims=(
                    Claim(
                        claim_id="agent-unavailable",
                        kind="limitation",
                        text=reason,
                    ),
                )
            )
        self.trace.emit(
            "agent",
            "report_drafted",
            "单智能体未能提交报告" if error else "单智能体结束检索",
            details={"repairs": repairs, "error_code": error},
        )
        return {
            "plans": plans,
            "results": state.get("results", {}),
            "reviews": state.get("reviews", ()),
            "draft": draft,
            "writer_error": error,
            "writer_input": tuple(item.evidence_id for item in evidence),
            "repairs": repairs,
            "stop_reason": (
                cast(StopReason, error)
                if error in ("token_budget", "model_budget", "time_budget", "cancelled")
                else "writer_failed"
                if error
                else "evidence_sufficient"
                if evidence and sufficient
                else "round_limit"
                if len(plans) >= request.max_rounds
                else "tool_budget"
                if self.tool_count(state) >= request.max_tools
                else "no_new_strategy"
                if evidence
                else "insufficient_evidence"
            ),
        }

    @staticmethod
    def topic_errors(errors: list[str]) -> str:
        explanations = {
            "timeout": "检索超时",
            "http_429": "来源限流",
            "unknown_operation": "检索请求结果未确认",
            "connection_error": "连接失败",
            "provider_disabled": "来源已停用",
        }
        return "、".join(f"{explanations.get(code, '检索异常')}（{code}）" for code in errors)

    def topic_limitation(self, state: State) -> State:
        # Keep tool failures distinct from confirmed empty searches. These are
        # execution facts only, so no model output or semantic review is recorded.
        results = state["results"].values()
        leads = len(self.ledger.leads())
        if leads:
            message = f"仅取得 {leads} 条论文题录，没有可引用的摘要。"
        elif any(row.status == "empty" for row in results):
            message = "成功返回的检索结果中没有符合条件的论文。"
        else:
            message = "论文检索未成功，未取得可引用的摘要。"
        errors = sorted({row.reason for row in results if row.status == "failed" and row.reason})
        if errors:
            message += self.topic_errors(errors) + "。"
        message += "未调用模型写作或核验，无法据此得出研究结论。"
        self.trace.emit(
            "writer",
            "report_drafted",
            "没有可引用的摘要，仅整理本地检索记录",
            details={"model_skipped": True, "error_codes": errors, "source_count": leads},
            once="topic-limitation",
        )
        return {
            "draft": ReportDraft(
                limitations=(Claim(claim_id="topic-retrieval", kind="limitation", text=message),)
            ),
            "writer_input": (),
            "repairs": 0,
        }

    def writer(self, state: State) -> State:
        feedback = tuple(
            f"{claim_id}: {error}" for claim_id, error in state.get("invalid", {}).items()
        )
        if issue := state.get("comparison_issue"):
            feedback += (issue,)
        writer_error = None
        evidence = self.evidence(state)
        if state["request"].topic_study and not evidence:
            return self.topic_limitation(state)
        review = state["reviews"][-1]
        if note := state.get("topic_supplement_failure"):
            # Preserve reviews.jsonl as the actual model record. Only the
            # writer's context carries the subsequent tool outcome.
            review = review.model_copy(
                update={"stop_recommendation": True, "summary": f"{note}\n{review.summary}"}
            )
        study = state["request"].paper_study
        if study and study.adaptive_at_least(4) and review.counter_ids:
            evidence = self.ledger.independent(
                tuple(
                    dict.fromkeys(
                        (
                            *review.counter_ids,
                            *(item.evidence_id for item in evidence),
                        )
                    )
                )
            )
        if action := state.get("study_action"):
            if action.kind in ("reselect", "inspect_page"):
                ids = tuple(
                    dict.fromkeys((*action.evidence_ids, *(item.evidence_id for item in evidence)))
                )
                evidence = self.ledger.independent(ids)
                review = review.model_copy(
                    update={
                        "support_ids": tuple(
                            dict.fromkeys((*action.evidence_ids, *review.support_ids))
                        )
                    }
                )
                if action.kind == "inspect_page":
                    review = review.model_copy(
                        update={
                            "summary": "相关表格的表头、单位或行列关系须核对原页。" + action.reason,
                        }
                    )
        repairing = bool(feedback) or repair_study_coverage(state)
        repairs = state.get("repairs", 0) + repairing
        correcting = False
        prior = (
            state.get("prior_verified")
            if repairing and study and study.adaptive_at_least(5)
            else None
        )
        try:
            with operation_scope(f"writer:{len(state['plans'])}:{repairs}"):
                question = state["request"].question
                corrected = None
                if (
                    repairing
                    and study
                    and not study.adaptive
                    and isinstance(self.adapter, LibraryAdapter)
                    and state.get("semantic_reviews")
                    and state.get("writer_input")
                    and not state.get("comparison_issue")
                    and not state.get("writer_error")
                    and (
                        revision := revision_for(
                            state["draft"], state["invalid"], state["semantic_reviews"][-1]
                        )
                    )
                ):
                    previous = tuple(self.ledger.evidence[key] for key in state["writer_input"])
                    correcting = True
                    corrected = self.adapter.correct_claims(question, previous, revision)
                    if corrected is None:
                        correcting = False
                if corrected is not None:
                    draft = corrected
                elif (
                    study
                    and study.adaptive_at_least(6)
                    and isinstance(self.adapter, LibraryAdapter)
                ):
                    goals = self.study_goals(state)
                    mapped = action.goal_evidence if action else {}
                    pending = set(state.get("study_unresolved", ()))
                    groups = [
                        keys
                        for goal, keys in mapped.items()
                        if goal != "question" and (prior is None or goal in pending)
                    ]
                    if "question" in mapped:
                        groups.append(mapped["question"])
                    # Give each subquestion its first excerpt before adding extras.
                    priority = tuple(
                        dict.fromkeys(
                            (
                                *review.counter_ids,
                                *(keys[i] for i in range(3) for keys in groups if i < len(keys)),
                                *review.support_ids,
                            )
                        )
                    )
                    if study.adaptive_at_least(15) and self.adapter.focused:
                        returned = self.ledger.independent(state.get("evidence_ids", ()))
                        if study.adaptive_at_least(16) and study.max_context_tokens is not None:
                            # The critic may cite one half of a relation, e.g. the equation
                            # but not its definition. Consider the scoped task shortlist
                            # before generic support. Counterexamples still come first.
                            scope = self.evidence(state, 5 * len(self.adapter.selected))
                            priority = tuple(
                                dict.fromkeys(
                                    (
                                        *review.counter_ids,
                                        *(
                                            action.evidence_ids
                                            if action
                                            and action.kind in ("inspect_page", "reselect")
                                            else ()
                                        ),
                                        *(item.evidence_id for item in scope),
                                        *priority,
                                    )
                                )
                            )
                        priority = reviewed_priority(
                            question,
                            returned,
                            priority,
                            state["reviews"][:-1],
                            shortlisted=evidence,
                        )
                    evidence = self.ledger.independent(
                        tuple(dict.fromkeys((*priority, *(item.evidence_id for item in evidence))))
                    )
                    if prior is not None:
                        draft = self.adapter.amend(
                            question,
                            evidence,
                            prior,
                            feedback,
                            {key: goal for key, goal in goals.items() if key in pending},
                            priority,
                        )
                        if study.adaptive_at_least(16) and self.adapter.focused:
                            proposed = len(draft.summary_claims)
                            draft = novel_additions(prior, draft)
                            removed = proposed - len(draft.summary_claims)
                            if removed:
                                self.trace.emit(
                                    "writer",
                                    "study_repeated_additions",
                                    "补写中已核验的重复主张不再送审",
                                    details={"removed": removed, "proposed": proposed},
                                    once=f"repeat:{len(state['plans'])}:{repairs}",
                                )
                    else:
                        draft = self.adapter.write(
                            question,
                            evidence,
                            review,
                            feedback,
                            goals=goals,
                            priority=priority,
                        )
                elif prior is not None and isinstance(self.adapter, LibraryAdapter):
                    ids = tuple(
                        dict.fromkeys(
                            (
                                *(key for item in claims(prior) for key in item.evidence_ids),
                                *review.support_ids,
                                *(item.evidence_id for item in evidence),
                            )
                        )
                    )
                    evidence = self.ledger.independent(ids)
                    goals = self.study_goals(state)
                    draft = self.adapter.write(
                        question,
                        evidence,
                        review,
                        feedback,
                        prior=prior,
                        open_goals={key: goals[key] for key in state.get("study_unresolved", ())},
                    )
                else:
                    draft = self.adapter.write(question, evidence, review, feedback)
        except ModelError as exc:
            writer_error = exc.code
            draft = ReportDraft(
                sections=excerpts(evidence),
                summary_claims=(
                    Claim(
                        claim_id="writer-unavailable",
                        kind="limitation",
                        text=f"未能完成模型写作（{exc.code}）。可查看本次检索的原始证据账本。",
                    ),
                ),
            )
        if correcting and writer_error:
            # Keep only the verified part of the first draft. No second generation
            # attempt is allowed if a patch was invalid or its outcome is unknown.
            draft = state["draft"]
        description = {
            "offline": "离线规则生成结构化草稿",
            "papers": "整理已检索的论文材料",
            "live": "模型生成结构化草稿",
        }[state["request"].mode]
        self.trace.emit(
            "writer",
            "report_drafted",
            description if not writer_error else "写作未完成",
            details={"repairs": repairs, "error_code": writer_error},
        )
        return {
            "draft": draft,
            "repairs": repairs,
            "writer_error": writer_error,
            "correction_failed": bool(correcting and writer_error),
            "writer_input": (
                self.adapter.writer_ids
                if isinstance(self.adapter, LibraryAdapter)
                and not writer_error
                and self.adapter.writer_ids is not None
                else tuple(item.evidence_id for item in evidence)
            ),
        }

    def comparison_gap(
        self,
        draft: ReportDraft,
        invalid: dict[str, str],
        *,
        check_dimensions: bool = True,
        for_publication: bool = False,
    ) -> str | None:
        corpus = self.worker.corpus
        if not corpus or not corpus.pdf_index or len(corpus.pdf_index.titles) < 2:
            return None
        covered: set[str] = set()
        individual: set[str] = set()
        unassigned: set[str] = set()
        compared = False
        for claim in claims(draft):
            if claim.claim_id in invalid or claim.kind not in ("fact", "inference"):
                continue
            papers = {
                paper_id
                for key in claim.evidence_ids
                if self.ledger.verifies(key)
                and (
                    paper_id := self.ledger.sources[self.ledger.evidence[key].source_id].library_id
                )
            }
            covered.update(papers)
            compared |= len(papers) >= 2
            if len(papers) == 1 and claim.kind == "fact":
                individual.update(papers)
            if (
                len(papers) == 1
                and claim.kind == "fact"
                and draft.assignments.get(claim.claim_id) not in DIMENSION_LABELS
            ):
                unassigned.update(papers)
        # Use the same selection order and title normalization as the writer
        # and the exported PDF columns. The title never determines ownership.
        titles = corpus.pdf_index.titles
        numbered = duplicated_titles(tuple(titles.values()))
        labels = {
            key: (f"论文 {i} · " if numbered else "") + f"《{display_title(title)}》"
            for i, (key, title) in enumerate(titles.items(), 1)
        }
        missing = [label for key, label in labels.items() if key not in covered]
        if missing:
            return "以下论文缺少通过核验的引用，对比尚不完整：" + "、".join(missing)
        if not compared:
            return "缺少同时引用不同论文的对比结论。现有证据只能支持分别陈述。"
        if unassigned and check_dimensions:
            names = "、".join(label for key, label in labels.items() if key in unassigned)
            if for_publication:
                return f"{names}有已核验事实未归入对比表，可在正文和对应引文中查看。"
            return f"{names}有已核验事实未归入对比表，请在 assignments 中逐条标注各事实的维度。"
        if len(individual) < len(titles):
            missing_names = "、".join(
                label for key, label in labels.items() if key not in individual
            )
            return f"{missing_names}缺少单篇证据支持的事实，无法仅凭跨篇推论或局限完成对比。"
        return None

    def verify(self, state: State) -> State:
        draft = state["draft"]
        invalid = invalid_claims(draft, self.ledger)
        if state.get("correction_failed"):
            invalid.update(state["invalid"])
        if state["request"].topic_study and not state.get("writer_input"):
            return {"invalid": invalid, "can_repair": False}
        semantic = state.get("semantic_reviews", ())
        unverified: set[str] = set()
        unconfirmed = False
        budget_error = state.get("writer_error")
        contradicted: set[str] = set()
        study = state["request"].paper_study
        goals = self.study_goals(state) if study and study.adaptive_at_least(3) else {}
        amended = (
            state.get("prior_verified")
            if state["repairs"] and study and study.adaptive_at_least(6)
            else None
        )
        prior_claims: tuple[Claim, ...] = ()
        if amended is not None:
            goals = {
                key: value
                for key, value in goals.items()
                if key in state.get("prior_study_unresolved", ())
            }
            prior_claims = tuple(
                item
                for item in claims(amended)
                if item.evidence_ids and item.kind in ("fact", "inference")
            )
            existing_ids = {item.claim_id for item in claims(amended)}
            existing_text = {item.text for item in prior_claims}
            new_ids = {item.claim_id for item in claims(draft)}
            if draft.assignments.keys() - new_ids:
                invalid["study-amendment"] = "修订试图修改已有主张的维度"
            for claim in claims(draft):
                if (
                    claim.kind not in ("fact", "inference")
                    or claim.claim_id in existing_ids
                    or claim.text in existing_text
                ):
                    invalid[claim.claim_id] = "补写必须是未登记的新事实或推论"
        result = SemanticReview(items=())
        misattributed: dict[str, str] = {}
        if self.live_adapter is not None:
            presented = set(state["writer_input"]) if "writer_input" in state else None
            for claim in claims(draft):
                if not state.get("writer_error") and re.search(r"(?i)https?://|www\.", claim.text):
                    invalid[claim.claim_id] = "主张文本含外部 URL"
                if (
                    state["request"].library_ids
                    and presented is not None
                    and not set(claim.evidence_ids) <= presented
                ):
                    invalid[claim.claim_id] = "引用了未提供给本次写作的 PDF 片段"
                if (
                    study
                    and study.adaptive_at_least(11)
                    and len(state["request"].library_ids or ()) > 1
                    and claim.claim_id not in invalid
                    and claim.kind in ("fact", "inference")
                ):
                    owners = {
                        self.ledger.sources[self.ledger.evidence[key].source_id].library_id
                        for key in claim.evidence_ids
                    }
                    if claim.kind == "fact" and len(owners) != 1:
                        invalid[claim.claim_id] = "单篇事实只能引用该篇论文原文"
                    elif claim.kind == "inference" and owners != set(
                        state["request"].library_ids or ()
                    ):
                        invalid[claim.claim_id] = "比较推论须同时引用全部所选论文"
            if (
                study
                and study.adaptive_at_least(16)
                and len(state["request"].library_ids or ()) > 1
                and not state.get("writer_error")
            ):
                misattributed = attribution_gaps(
                    (c for c in claims(draft) if c.claim_id not in invalid),
                    self.ledger.evidence,
                    self.ledger.sources,
                )
                if misattributed:
                    invalid.update(misattributed)
                    self.trace.emit(
                        "verify",
                        "study_attribution_gap",
                        "比较中的一方数值只有另一篇论文的转述",
                        details={"claim_ids": list(misattributed)},
                        once=f"attribution:{len(state['plans'])}:{state['repairs']}",
                    )
            truncated_agent = (
                state.get("writer_error") == "incomplete_output"
                and state["request"].strategy == "B1"
            )
            if (state.get("writer_error") == "invalid_output" or truncated_agent) and not state[
                "repairs"
            ]:
                invalid["writer-output"] = "草稿未通过输出契约"
            if not state.get("writer_error"):
                try:
                    with operation_scope(f"verify:{len(state['plans'])}:{state['repairs']}"):
                        evidence = self.evidence(state)
                        if (
                            isinstance(self.adapter, LibraryAdapter)
                            and self.adapter.adaptive
                            and "writer_input" in state
                        ):
                            evidence = self.ledger.independent(state["writer_input"])
                        if amended is not None:
                            result = self.live_adapter.verify(
                                draft,
                                evidence,
                                set(invalid),
                                goals=goals or None,
                                verified_prior=prior_claims,
                            )
                        else:
                            result = self.live_adapter.verify(
                                draft, evidence, set(invalid), goals=goals or None
                            )
                except ModelError as exc:
                    budget_error = exc.code
                    unconfirmed = exc.code in ("unknown_operation", "replay_mismatch")
                    unverified = {
                        key
                        for claim in claims(draft)
                        if claim.claim_id not in invalid
                        for key in claim.evidence_ids
                    }
                    self.trace.emit("verify", "semantic_review_unavailable", exc.code)
                verdicts = {item.claim_id: item.verdict for item in result.items}
                if amended is not None and verdicts.keys() - new_ids:
                    invalid["study-amendment"] = "修订核验返回了未登记的新增主张 ID"
                contradicted = {
                    key for key, verdict in verdicts.items() if verdict == "contradicted"
                }
                duplicated = len(verdicts) != len(result.items)
                for item in claims(draft):
                    if item.claim_id not in invalid:
                        if unconfirmed:
                            invalid[item.claim_id] = "主张核验请求的结果未确认"
                            continue
                        if item.claim_id in result._not_sent:
                            invalid[item.claim_id] = result._not_sent[item.claim_id]
                            unverified.update(item.evidence_ids)
                            continue
                        if item.claim_id not in verdicts:
                            invalid[item.claim_id] = "未获得该主张的核验结果"
                            unverified.update(item.evidence_ids)
                            continue
                        verdict = verdicts[item.claim_id]
                        if verdict != "supported" or duplicated:
                            invalid[item.claim_id] = f"语义核验：{verdict}"
            if result.items:
                semantic = (*semantic, result)
                self.trace.emit(
                    "verify",
                    "semantic_reviewed",
                    f"复核 {len(result.items)} 条主张",
                    details=result.model_dump(mode="json"),
                )
        check_study = bool(
            study
            and study.procedure_focus
            and not study.adaptive
            and result.items
            and not (budget_error or unconfirmed)
        )
        if check_study:
            mismatches = percent_gaps(c for c in claims(draft) if c.claim_id not in invalid)
            if mismatches:
                invalid.update(mismatches)
                self.trace.emit(
                    "verify",
                    "study_percent_gap",
                    "百分数或百分点算式前后不符",
                    details={"claim_ids": list(mismatches)},
                    once=f"percent-gap:{len(state['plans'])}:{state['repairs']}",
                )
        if check_study and self.live_adapter and self.live_adapter.row_context:
            row_gaps = self.live_adapter.row_context.comparison_gaps(
                (c for c in claims(draft) if c.claim_id not in invalid), self.ledger.evidence
            )
            if row_gaps:
                invalid.update(row_gaps)
                self.trace.emit(
                    "verify",
                    "study_row_condition_gap",
                    "缩进行的数值对比缺少可核对的上级条件",
                    details={"claim_ids": list(row_gaps)},
                    once=f"row-gap:{len(state['plans'])}:{state['repairs']}",
                )
        # A semantic reviewer checks individual claims. Compare the supported rows
        # against each other too, including prior text omitted from a narrow amendment.
        conflicts: tuple[tuple[str, str], ...] = ()
        swapped: dict[str, str] = {}
        if study and study.adaptive_at_least(15) and not (budget_error or unconfirmed):
            absent = excerpt_gaps(c for c in claims(draft) if c.claim_id not in invalid)
            if absent:
                invalid.update(absent)
                self.trace.emit(
                    "verify",
                    "study_excerpt_gap",
                    "选段缺失说明不能用作已回答的论文事实",
                    details={"claim_ids": list(absent)},
                    once=f"excerpt-gap:{len(state['plans'])}:{state['repairs']}",
                )
        if study and study.adaptive_at_least(10) and not (budget_error or unconfirmed):
            swapped = swapped_claims(
                (c for c in claims(draft) if c.claim_id not in invalid), self.ledger.evidence
            )
            invalid.update(swapped)
        if study and study.adaptive_at_least(9) and not (budget_error or unconfirmed):
            current = {c.claim_id for c in claims(draft) if c.claim_id not in invalid}
            supported = ReportDraft(
                summary_claims=(
                    *prior_claims,
                    *(c for c in claims(draft) if c.claim_id in current),
                )
            )
            conflicts = numeric_conflicts(supported)
            for pair in conflicts:
                for key in pair:
                    if key in current:
                        invalid[key] = "同一证据的测试条件与成对指标互换，请核对列序后再写"
        ordinary = bool(study and study.procedure_focus and not study.adaptive)
        if ordinary and result._labels and not (budget_error or unconfirmed):
            labels = {
                c.claim_id: result._labels[c.claim_id]
                for c in claims(draft)
                if c.claim_id in result._labels
                and c.claim_id not in invalid
                and c.claim_id not in draft.assignments
                and c.kind == "fact"
                and len(
                    {
                        self.ledger.sources[self.ledger.evidence[k].source_id].library_id
                        for k in c.evidence_ids
                    }
                )
                == 1
            }
            if labels:
                # Ignore stray keys such as a bare number instead of a claim ID.
                # Never guess a partial ID or bind it to a different statement.
                known = {c.claim_id for c in claims(draft)}
                assigned = {k: v for k, v in draft.assignments.items() if k in known}
                draft = ReportDraft.model_validate(
                    {
                        **draft.model_dump(exclude={"assignments"}),
                        "assignments": {**assigned, **labels},
                    }
                )
                self.trace.emit(
                    "verify",
                    "study_dimensions_added",
                    f"为 {len(labels)} 条已核验的单篇事实补全对比维度",
                    details={"count": len(labels)},
                    once=f"dimensions:{len(state['plans'])}:{state['repairs']}",
                )
        # A report-level requirement must never collide with a model-supplied claim ID.
        gap = (
            None
            if state.get("writer_error") or unconfirmed
            else self.comparison_gap(draft, invalid)
        )
        remaining = self.unresolved_goals(goals, draft, invalid, result, prior=prior_claims)
        if (
            (conflicts or swapped or misattributed)
            and "question" in goals
            and "question" not in remaining
        ):
            remaining = ("question", *remaining)
        combined = None
        accepted = False
        added_claims = 0
        if amended is not None:
            closed = goals.keys() - set(remaining)
            needed = (
                {
                    key
                    for check in result.coverage
                    if check.goal_id in closed
                    for key in check.claim_ids
                }
                if isinstance(result, StudySemanticReview)
                else set()
            )
            additions = tuple(
                claim for claim in draft.summary_claims if not closed or claim.claim_id in needed
            )
            proposed = amended.model_copy(
                update={
                    "summary_claims": (*amended.summary_claims, *additions),
                    "assignments": amended.assignments
                    | {
                        claim.claim_id: draft.assignments[claim.claim_id]
                        for claim in additions
                        if claim.claim_id in draft.assignments
                    },
                }
            )
            original_gap = self.comparison_gap(amended, {})
            proposed_gap = (
                self.comparison_gap(proposed, invalid)
                if not invalid and not budget_error
                else original_gap
            )
            accepted = (
                not invalid
                and not budget_error
                and (original_gap is not None or proposed_gap is None)
                and bool(len(remaining) < len(goals) or (original_gap and not proposed_gap))
            )
            combined = proposed if accepted else amended
            added_claims = len(additions) if accepted else 0
            gap = proposed_gap if accepted else original_gap
            if not accepted:
                remaining = tuple(goals)
        details: dict[str, object] = {"invalid": invalid}
        if conflicts:
            details["numeric_conflict_count"] = len(conflicts)
        if swapped:
            details["protocol_swap_count"] = len(swapped)
        if gap:
            details["comparison_issue"] = gap
        if state["request"].library_ids and (combined is not None or not state.get("writer_error")):
            details["cited_claims_sha256"] = (
                cited_claims_digest(combined)
                if combined is not None
                else cited_claims_digest(draft, invalid)
            )
        if self.worker.corpus and self.worker.corpus.is_paper and "writer_input" in state:
            # Model-supplied IDs can contain arbitrary text. Export ledger IDs only.
            # Preserved excerpts after a writer failure are not model citations.
            cited = {
                key
                for claim in claims(draft)
                for key in claim.evidence_ids
                if not state.get("writer_error") and key in self.ledger.evidence
            }
            rejected = {
                key
                for claim in claims(draft)
                if claim.claim_id in invalid
                for key in claim.evidence_ids
                if key in cited
            }
            # A cited span can support several claims. A skipped claim does not
            # invalidate a separate, verified use of the same span.
            if not budget_error:
                retained_ids = {
                    key
                    for claim in claims(draft)
                    if claim.claim_id not in invalid
                    for key in claim.evidence_ids
                }
                rejected.difference_update(unverified & retained_ids)
                unverified.difference_update(retained_ids)
            details["draft"] = DraftStep(
                attempt=state["repairs"] + 1,
                selected_ids=state["writer_input"],
                cited_ids=tuple(sorted(cited)),
                rejected_ids=tuple(sorted(rejected - unverified)),
                unverified_ids=tuple(sorted(unverified & cited)),
                writer_error=state.get("writer_error"),
                verify_error=None if state.get("writer_error") else budget_error,
            ).model_dump(mode="json")
        # A continuation restarts the repair count but keeps the original
        # event ledger. Preserve the first version's existing deduplication key.
        check_key = f"checked:{state.get('repairs', 0)}"
        if revision := state.get("study_revision"):
            check_key = f"study:{revision}:{check_key}"
        self.trace.emit(
            "verify",
            "citations_checked",
            "未能确认主张核验结果"
            if unconfirmed
            else f"发现 {len(invalid) + int(bool(gap))} 项引用或主张问题",
            details=details,
            once=check_key if "draft" in details else None,
        )
        can_repair = not self.live_adapter or self.live_adapter.chat.remaining_calls() >= 2
        result_state: State = {
            "invalid": invalid,
            "comparison_issue": gap,
            "semantic_reviews": semantic,
            "can_repair": can_repair,
        }
        labels_only = (
            ordinary
            and bool(gap)
            and not invalid
            and self.comparison_gap(draft, invalid, check_dimensions=False) is None
        )
        if ordinary:
            result_state["draft"] = draft
            if labels_only:
                result_state["can_repair"] = False
                self.trace.emit(
                    "verify", "study_dimensions_missing", "保留已核验正文，未归类的事实不放入对比表"
                )
        if goals or amended is not None:
            result_state["study_unresolved"] = remaining
            if not state["repairs"]:
                result_state["prior_study_unresolved"] = remaining
        if combined is not None:
            result_state.update({"draft": combined, "invalid": {}, "writer_error": None})
            self.trace.emit(
                "verify",
                "study_amendment_checked",
                "已合并核验通过的补写" if accepted else "保留已有核验结果",
                details={
                    "accepted": accepted,
                    "closed_goals": tuple(key for key in goals if key not in remaining),
                    "added_claims": added_claims,
                    "error_code": budget_error,
                },
                once=f"study-amendment:{len(state['plans'])}",
            )
        elif ordinary and isinstance(self.adapter, LibraryAdapter):
            if not state["repairs"] and not (unconfirmed or budget_error) and result.items:
                result_state["prior_verified"] = discard_invalid(draft, invalid)
            elif (
                state["repairs"]
                and budget_error
                and not unconfirmed
                and not contradicted
                and (verified := state.get("prior_verified"))
                and any(c.evidence_ids for c in claims(verified))
            ):
                # Only a confirmed failure of the repair can reach this fallback.
                # Keep the original receipt and never turn raw excerpts into citations.
                restored = append_limitation(
                    verified,
                    "study-repair-unavailable",
                    "修订未完成，本报告仅保留上一次已核验的内容。",
                )
                result_state.update(
                    {
                        "draft": restored,
                        "invalid": {},
                        "writer_error": None,
                        "comparison_issue": self.comparison_gap(restored, {}),
                        "can_repair": False,
                    }
                )
                if state["stop_reason"] == "evidence_sufficient":
                    result_state["stop_reason"] = "writer_failed"
                self.trace.emit(
                    "verify",
                    "study_revision_rejected",
                    "修订未完成，保留已核验主张",
                    details={
                        "disputed_claims": 0,
                        "restored_claims_sha256": cited_claims_digest(restored),
                        "error_code": budget_error,
                    },
                    once=f"study-restored:{state.get('study_revision', 0)}:{len(state['plans'])}",
                )
        elif isinstance(self.adapter, LibraryAdapter) and self.adapter.adaptive:
            if not state["repairs"] and not unconfirmed and not state.get("writer_error"):
                result_state["prior_verified"] = discard_invalid(draft, invalid)
            elif state["repairs"] and (prior := state.get("prior_verified")) is not None:

                def identity(claim: Claim, version: ReportDraft) -> tuple[object, ...]:
                    return (
                        claim.kind,
                        claim.text,
                        frozenset(claim.evidence_ids),
                        version.assignments.get(claim.claim_id),
                    )

                retained = {
                    identity(claim, draft)
                    for claim in claims(draft)
                    if claim.claim_id not in invalid
                }
                earlier = {identity(claim, prior) for claim in claims(prior) if claim.evidence_ids}
                original_open = set(state.get("prior_study_unresolved", tuple(goals)))
                revised_open = set(result_state.get("study_unresolved", ()))
                coverage_regression = bool(
                    study and study.adaptive_revision == 5 and revised_open - original_open
                )
                if invalid or budget_error or earlier - retained or coverage_regression:
                    disputed = {
                        identity(claim, draft)
                        for claim in claims(draft)
                        if claim.claim_id in contradicted
                    }
                    restored = discard_invalid(
                        prior,
                        {
                            claim.claim_id: "修订复核存在反证"
                            for claim in claims(prior)
                            if identity(claim, prior) in disputed
                        },
                    )
                    if study and study.adaptive_revision == 5 and budget_error == "context_budget":
                        restored = append_limitation(
                            restored,
                            "study-repair-context-budget",
                            "修订的输入预算不足，报告沿用上一版已核验的主张。",
                        )
                        result_state["writer_error"] = None
                        if state["stop_reason"] == "evidence_sufficient":
                            result_state["stop_reason"] = "unresolved_requirements"
                    result_state["draft"] = restored
                    result_state["invalid"] = {}
                    result_state["comparison_issue"] = self.comparison_gap(restored, {})
                    if goals:
                        result_state["study_unresolved"] = (
                            tuple(goals)
                            if earlier & disputed
                            else state.get("prior_study_unresolved", tuple(goals))
                        )
                    self.trace.emit(
                        "verify",
                        "study_revision_rejected",
                        "修订未保留全部已核验内容，保留上一版",
                        details={
                            "lost_claims": len(earlier - retained),
                            "invalid_claims": len(invalid),
                            "disputed_claims": len(earlier & disputed),
                            "restored_claims_sha256": cited_claims_digest(restored),
                            **(
                                {"regressed_goals": len(revised_open - original_open)}
                                if coverage_regression
                                else {}
                            ),
                        },
                        once=f"study-revision:{len(state['plans'])}",
                    )
        if goals:
            unresolved = result_state["study_unresolved"]
            self.trace.emit(
                "verify",
                "study_coverage_checked",
                f"核对原问题与子问题，仍有 {len(unresolved)} 项待回答",
                details={"goal_count": len(goals), "unresolved": unresolved},
                once=f"study-coverage:{len(state['plans'])}:{state['repairs']}",
            )
        if unconfirmed:
            result_state.update(
                self.stop_unconfirmed_verify(state["repairs"], budget_error or "unknown_operation")
            )
        elif budget_error in ("token_budget", "model_budget", "time_budget", "cancelled"):
            result_state["stop_reason"] = cast(StopReason, budget_error)
            result_state["can_repair"] = False
        elif (invalid or gap) and not state["repairs"] and not can_repair and not labels_only:
            self.trace.emit(
                "verify", "repair_skipped", "剩余模型额度不足以重写并核验，保留已核验内容"
            )
            result_state["stop_reason"] = "model_budget"
        return result_state

    def study_goals(self, state: State) -> dict[str, str]:
        return {
            "question": state["request"].question,
            **{
                task.id: f"{task.objective}。完成条件：{task.acceptance}"
                for task in state["plans"][0].tasks
            },
        }

    @staticmethod
    def unresolved_goals(
        goals: dict[str, str],
        draft: ReportDraft,
        invalid: dict[str, str],
        review: SemanticReview,
        *,
        prior: tuple[Claim, ...] = (),
    ) -> tuple[str, ...]:
        if not isinstance(review, StudySemanticReview):
            return tuple(goals)
        verified = {
            claim.claim_id
            for claim in claims(draft)
            if claim.kind in ("fact", "inference")
            and claim.evidence_ids
            and claim.claim_id not in invalid
        }
        known = verified | {claim.claim_id for claim in prior}
        covered = set()
        duplicates = set()
        seen = set()
        for check in review.coverage:
            if check.goal_id in seen:
                duplicates.add(check.goal_id)
            seen.add(check.goal_id)
            if (
                check.status == "covered"
                and set(check.claim_ids) <= known
                and verified.intersection(check.claim_ids)
            ):
                covered.add(check.goal_id)
        return tuple(key for key in goals if key not in covered or key in duplicates)

    def stop_unconfirmed_verify(self, repairs: int, code: str = "unknown_operation") -> State:
        # A repair would create new operation keys and could send the same
        # verifier request again despite the prior attempt's unknown outcome.
        self.trace.emit(
            "verify",
            "repair_skipped",
            "核验请求结果未确认，已停止自动重写和再次核验",
            details={"error_code": code},
            once=f"unconfirmed:{repairs}",
        )
        return {"stop_reason": "verify_unconfirmed", "can_repair": False}

    def publish(self, state: State) -> State:
        draft = state["draft"]
        invalid = state["invalid"]
        dropped = sum(claim.claim_id in invalid for claim in claims(draft))
        stop = state["stop_reason"]
        unconfirmed = stop == "verify_unconfirmed"
        if unconfirmed:
            preserved = state.get("prior_verified") if state.get("repairs") else None
            draft = preserved or ReportDraft()
            draft = append_limitation(
                draft,
                "verify-unconfirmed",
                "主张核验请求的结果未确认，未经核验的结论未发布。检索证据仍保存在本次运行中。",
            )
        elif invalid:
            draft = discard_invalid(draft, invalid)
        if (action := state.get("study_action")) and action.kind == "inspect_page":
            page_ids = tuple(key for key in action.evidence_ids if key in self.ledger.evidence)
            if page_ids:
                draft = append_limitation(
                    draft, "study-table-check", TABLE_NOTE, evidence_ids=page_ids
                )
        if state.get("writer_error") and stop == "evidence_sufficient":
            stop = "writer_failed"
        if unresolved := state.get("study_unresolved"):
            goals = self.study_goals(state)
            missing = tuple(goals[key][:240] for key in unresolved if key != "question")
            summary = "当前报告的已核验主张尚未覆盖原问题的全部条件。"
            if missing:
                summary += " 待补齐：" + "；".join(missing)
            draft = append_limitation(draft, "study-unresolved-goals", summary)
            if stop == "evidence_sufficient":
                stop = "unresolved_requirements"
        library = self.worker.corpus.pdf_index if self.worker.corpus else None
        comparison_ready = (
            not state.get("writer_error")
            and not unconfirmed
            and stop not in UNCONFIRMED_BEFORE_WRITING
        )
        if comparison_ready and (gap := self.comparison_gap(draft, {}, for_publication=True)):
            draft = append_limitation(draft, "pdf-comparison-gap", gap)
            if stop == "evidence_sufficient":
                stop = "incomplete_comparison"
        status: Literal["completed", "partial", "insufficient_evidence"] = "partial"
        if stop == "insufficient_evidence" or not self.evidence(state):
            status = "insufficient_evidence"
        elif stop == "evidence_sufficient" and not dropped and not state.get("writer_error"):
            if state["request"].mode != "live" or any(
                item.kind in ("fact", "inference") for item in claims(draft)
            ):
                status = "completed"
        title = {"offline": "离线研究报告", "papers": "论文材料清单", "live": "研究报告"}[
            state["request"].mode
        ]
        if state["request"].topic_study:
            title = "主题研究报告"
            note = state.get("topic_supplement_failure")
            if note and not any(row.text == note for row in draft.limitations):
                # Record the execution outcome even if the writer omitted it.
                used = {item.claim_id for item in claims(draft)}
                key = "topic-supplement"
                while key in used:
                    key += "-next"
                limitation = Claim(claim_id=key, kind="limitation", text=note)
                draft = draft.model_copy(update={"limitations": (*draft.limitations, limitation)})
        if library:
            title = "跨论文对比报告" if len(library.titles) > 1 else "论文全文研究报告"
        refs = references(draft, self.ledger)
        report = Report(
            **draft.model_dump(exclude={"assignments"}),
            comparison=(
                comparison_table(draft, refs, library.titles, library.versions)
                if library and comparison_ready
                else None
            ),
            title=title,
            library_titles=tuple(library.titles.values()) if library else (),
            question=state["request"].question,
            stop_reason=stop,
            status=status,
            references=refs,
            dropped_claims=dropped,
            mode=state["request"].mode,
            leads=self.ledger.leads(),
            publication_dates=state["request"].publication_dates,
            research_date=state["request"].research_date,
        )
        self.trace.emit(
            "publish",
            "report_validated",
            f"报告状态 {report.status}",
            details={"references": len(report.references), "dropped_claims": dropped},
        )
        return {"report": report}


def compile_workflow(
    workflow: Workflow,
    checkpointer: BaseCheckpointSaver[str] | None = None,
    *,
    legacy_observe: bool = False,
) -> CompiledStateGraph[State, None, State, State]:
    graph = StateGraph(State)
    graph.add_node("planner", workflow.planner)
    graph.add_node("agent", workflow.agent)
    graph.add_node("scheduler", workflow.schedule)
    graph.add_node("researcher", workflow.worker.compile(legacy_observe=legacy_observe))
    graph.add_node("merge", workflow.merge)
    graph.add_node("critic", workflow.critic)
    graph.add_node("approval", workflow.approval)
    graph.add_node("writer", workflow.writer)
    graph.add_node("verify", workflow.verify)
    graph.add_node("publish", workflow.publish)
    graph.add_conditional_edges(
        START,
        lambda state: (
            "critic"
            if "shared_review" in state
            else "agent"
            if state["request"].strategy == "B1"
            else "planner"
        ),
        ["agent", "planner", "critic"],
    )
    graph.add_conditional_edges(
        "agent",
        lambda state: "verify" if "draft" in state and state.get("stop_reason") else "scheduler",
        ["verify", "scheduler"],
    )
    graph.add_edge("planner", "scheduler")
    graph.add_conditional_edges("scheduler", dispatch, ["researcher", "critic", "agent"])
    graph.add_edge("researcher", "merge")
    graph.add_edge("merge", "scheduler")
    graph.add_conditional_edges(
        "critic", workflow.after_critic, ["planner", "approval", "writer", "publish"]
    )
    graph.add_conditional_edges(
        "approval",
        lambda state: "writer" if state.get("stop_reason") else "planner",
        ["writer", "planner"],
    )
    graph.add_edge("writer", "verify")
    graph.add_conditional_edges(
        "verify",
        after_verify,
        ["writer", "agent", "publish"],
    )
    graph.add_edge("publish", END)
    return graph.compile(checkpointer=checkpointer)


def dispatch(state: State) -> list[Send] | Literal["critic", "agent"]:
    if state["jobs"]:
        return [Send("researcher", {"job": job}) for job in state["jobs"]]
    return "agent" if state["request"].strategy == "B1" else "critic"


def after_verify(state: State) -> Literal["writer", "agent", "publish"]:
    if (
        (state["invalid"] or state.get("comparison_issue") or repair_study_coverage(state))
        and not state["repairs"]
        and state.get("can_repair", True)
    ):
        return "agent" if state["request"].strategy == "B1" else "writer"
    return "publish"
