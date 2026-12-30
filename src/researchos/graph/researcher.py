from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from time import monotonic, perf_counter
from typing import Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import TypeAdapter

from researchos.contracts import (
    Contract,
    Evidence,
    Paper,
    PaperAction,
    PaperSearchArgs,
    Task,
    ToolCall,
)
from researchos.evidence.ledger import digest
from researchos.providers.chat import ModelError, operation_scope
from researchos.providers.strategies import lexical_query
from researchos.storage import Trace
from researchos.tools.grouped_search import FrozenSearches
from researchos.tools.local import PAPER_LIMIT, Hit, LocalCorpus, RankedSearch
from researchos.tools.papers import PaperResult, PaperTools
from researchos.tools.pdf_index import PROCEDURE_CONTEXT_POLICY
from researchos.tools.procedure import METHOD_HITS, study_query_limit


class InterruptedSearch(Contract):
    reason: Literal["time_budget", "cancelled"]


class SearchStopped(Exception):
    def __init__(self, reason: Literal["time_budget", "cancelled"]):
        self.reason = reason


# Legacy local:v1 records contain only the returned hits. Never reconstruct a
# missing ranking by re-running a query against a potentially different index.
LOCAL_RESULT = TypeAdapter(RankedSearch | tuple[Hit, ...] | InterruptedSearch)


class PaperPolicy(Protocol):
    def choose(self, task: Task, dependencies: Sequence[Evidence]) -> PaperAction: ...


@dataclass(frozen=True)
class Job:
    task: Task
    max_attempts: int
    budget_limit: int
    dependencies: tuple[Evidence, ...] = ()


@dataclass(frozen=True)
class Outcome:
    task_id: str
    hits: tuple[Hit, ...] = ()
    papers: tuple[Paper, ...] = ()
    local_calls: int = 0
    external_calls: int = 0
    error: str | None = None


class WorkerInput(TypedDict):
    job: Job


class WorkerOutput(TypedDict):
    outcomes: dict[str, Outcome]


class WorkerState(TypedDict, total=False):
    job: Job
    action: PaperAction
    call: ToolCall
    error: str
    hits: tuple[Hit, ...]
    paper_result: PaperResult
    external_calls: int
    outcomes: dict[str, Outcome]


class Researcher:
    def __init__(
        self,
        trace: Trace,
        *,
        corpus: LocalCorpus | None = None,
        tools: PaperTools | None = None,
        policy: PaperPolicy | None = None,
        study_evidence_targets: bool = False,
        native_targets: bool = False,
        balanced_targets: bool = False,
        explicit_targets: bool = False,
        combined_targets: bool = False,
        scoped_targets: bool = False,
        mechanism_targets: bool = False,
        evidence_focus: bool = False,
        procedure_focus: bool = False,
        procedure_context_tokens: int | None = None,
    ) -> None:
        self.trace = trace
        self.corpus = corpus
        self.tools = tools
        self.policy = policy
        self.study_evidence_targets = study_evidence_targets
        self.native_targets = native_targets
        self.balanced_targets = balanced_targets
        self.explicit_targets = explicit_targets
        self.combined_targets = combined_targets
        self.scoped_targets = scoped_targets
        self.mechanism_targets = mechanism_targets
        self.evidence_focus = evidence_focus
        self.procedure_focus = procedure_focus
        self.procedure_context_tokens = procedure_context_tokens
        self._searches = (
            FrozenSearches(corpus)
            if policy is not None
            and corpus is not None
            and corpus.pdf_index is None
            and corpus.index is not None
            and corpus.index.mode in ("embedding", "rrf", "rerank")
            else None
        )

    def select(self, state: WorkerState) -> WorkerState:
        job = state["job"]
        self.trace.emit(
            "researcher",
            "worker_started",
            job.task.objective,
            task_id=job.task.id,
            details={"library_ids": job.task.library_ids} if job.task.library_ids else None,
        )
        if self.trace.store and self.trace.store.cancelled():
            return {"error": "cancelled"}
        if self.policy is None:
            return {}
        store = self.trace.store
        scope = f"task:{job.task.id}"
        if store and "unknown" in store.model_attempts(scope, "researcher", job.task.id).values():
            # A restart can change the prompt fingerprint of this exact task.
            return {"error": "researcher_unconfirmed"}
        try:
            with operation_scope(scope):
                action = self.policy.choose(job.task, job.dependencies)
            return {
                "action": PaperAction.model_validate(
                    self.trace.redactor.value(action.model_dump(mode="json"))
                )
            }
        except ModelError as exc:
            if exc.code == "replay_mismatch":
                raise
            if exc.code == "unknown_operation":
                # A paper tool can also return unknown_operation without a model call.
                return {"error": "researcher_unconfirmed"}
            if (
                exc.code == "blocked_by_unconfirmed"
                and store
                and store.model_attempts(scope, "researcher", job.task.id)
            ):
                return {"error": "researcher_retry_blocked"}
            return {"error": exc.code}

    def validate(self, state: WorkerState) -> WorkerState:
        if "error" in state:
            return {}
        job = state["job"]
        action = state.get("action")
        tool = action.tool if action else "search_local"
        args = action.args if action else job.task.query
        # A scoped method query reserves its extra PDF slots in the approved plan.
        # Abstract search, unrelated tasks and arbitrary large limits stay capped.
        method_plan = (
            self.procedure_focus
            and action is None
            and self.corpus is not None
            and self.corpus.pdf_index is not None
            and job.task.library_ids
            and job.task.query.limit == METHOD_HITS
            and study_query_limit(
                job.task.objective,
                job.task.query.terms,
                enabled=self.procedure_focus,
                context=self.procedure_context_tokens,
            )
            == METHOD_HITS
        )
        if self.corpus and self.corpus.is_paper and args.limit > PAPER_LIMIT and not method_plan:
            args = args.model_copy(update={"limit": PAPER_LIMIT})
        if tool not in job.task.allowed_tools:
            return {"error": "tool_not_allowed"}
        if (
            isinstance(args, PaperSearchArgs)
            and args.title_only
            and (tool != "search_arxiv" or job.task.search_intent != "original")
        ):
            return {"error": "tool_not_allowed"}
        if job.task.library_ids:
            index = self.corpus.pdf_index if self.corpus else None
            if (
                tool != "search_local"
                or index is None
                or not set(job.task.library_ids) <= index.versions.keys()
            ):
                return {"error": "tool_not_allowed"}
        cache_input = f"{tool}:{args.model_dump_json()}"
        # Keep historical BM25 operation keys stable. Newly scoped neural
        # searches must never replay the same query for a different paper.
        if job.task.library_ids and (self.evidence_focus or (self.corpus and self.corpus.index)):
            cache_input += f":{job.task.library_ids}:{job.task.objective}:{job.task.acceptance}"
        if job.task.library_ids and self.procedure_focus:
            cache_input += (
                f":{PROCEDURE_CONTEXT_POLICY}:{job.task.library_ids}:"
                f"{job.task.objective}:{job.task.acceptance}"
            )
        remaining = max(0.001, self.trace.deadline - monotonic())
        call = ToolCall(
            call_id=f"{self.trace.run_id}-{job.task.id}-1",
            task_id=job.task.id,
            tool=tool,
            validated_args=args,
            timeout=min(15, remaining) if action else remaining,
            cache_key=digest(cache_input),
        )
        return {"call": call}

    def check_search(self) -> None:
        if monotonic() >= self.trace.deadline:
            raise SearchStopped("time_budget")
        if self.trace.store and self.trace.store.cancelled():
            raise SearchStopped("cancelled")

    def execute(self, state: WorkerState) -> WorkerState:
        if "error" in state:
            return {}
        job = state["job"]
        started = monotonic()
        call = state["call"]
        self.trace.emit(
            "researcher",
            "tool_started",
            job.task.objective,
            task_id=job.task.id,
            details={
                **call.model_dump(mode="json"),
                **({"library_ids": job.task.library_ids} if job.task.library_ids else {}),
            },
        )
        if self.corpus is not None:
            return self._execute_local(self.corpus, job, call, started)
        if self.tools is None:
            raise RuntimeError("missing paper tools")
        allowed = tuple(
            tool for tool in job.task.allowed_tools if tool in ("search_openalex", "search_arxiv")
        )
        reply, physical = self.tools.research(
            state["action"], allowed, self.trace.deadline, job.task.id, job.max_attempts
        )
        self.trace.emit(
            "researcher",
            "tool_finished",
            f"论文检索返回 {len(reply.data)} 项",
            task_id=job.task.id,
            started=started,
            once=f"tool-summary:{call.call_id}",
            details={
                "provider": reply.provider,
                "call_id": call.call_id,
                "ok": reply.ok,
                "cache_hit": reply.cache_hit,
                "error_code": reply.error_code,
                "retryable": reply.retryable,
            },
        )
        return {"paper_result": reply, "external_calls": physical}

    def _execute_local(
        self, corpus: LocalCorpus, job: Job, call: ToolCall, started: float
    ) -> WorkerState:
        args = call.validated_args
        query = lexical_query(args.query, args.limit) if isinstance(args, PaperSearchArgs) else args
        key = f"local:v1:{call.call_id}:{call.cache_key}"
        store = self.trace.store
        previous = store.get_operation(key) if store else None
        # A peer can only reuse a ranking once capture() can recover its source event.
        with ExitStack() as publication:
            if previous and previous.status == "done" and previous.payload:
                result = LOCAL_RESULT.validate_json(previous.payload)
            else:
                if monotonic() >= self.trace.deadline:
                    return {"error": "time_budget"}
                if store:
                    reserve = store.reserve(key, "local", job.budget_limit)
                    if reserve.status != "reserved":
                        reason = "tool_budget" if reserve.status == "budget" else reserve.status
                        return {"error": reason}
                if corpus.is_paper:
                    before = perf_counter()
                    try:
                        if job.task.library_ids:
                            goal = f"{job.task.objective} {job.task.acceptance}"
                            ranked = corpus.search_ranked(
                                query,
                                check=self.check_search,
                                paper_ids=job.task.library_ids,
                                study_goal=goal if self.study_evidence_targets else "",
                                focus_goal=goal if self.evidence_focus else "",
                                procedure_goal=goal if self.procedure_focus else "",
                                native_targets=self.native_targets,
                                balanced_targets=self.balanced_targets,
                                explicit_targets=self.explicit_targets,
                                combined_targets=self.combined_targets,
                                scoped_targets=self.scoped_targets,
                                mechanism_targets=self.mechanism_targets,
                            )
                        else:
                            ranked = (
                                publication.enter_context(
                                    self._searches.pending(query, self.check_search)
                                )
                                if self._searches is not None
                                else corpus.search_ranked(query, check=self.check_search)
                            )
                    except SearchStopped as stopped:
                        result = InterruptedSearch(reason=stopped.reason)
                    else:
                        result = ranked.model_copy(
                            update={"search_ms": round((perf_counter() - before) * 1000, 3)}
                        )
                else:
                    result = corpus.search(query)
                if store:
                    store.finish(key, LOCAL_RESULT.dump_json(result).decode())
            if isinstance(result, InterruptedSearch):
                self.trace.emit(
                    "researcher",
                    "tool_finished",
                    "本机检索已中止",
                    task_id=job.task.id,
                    started=started,
                    once=key,
                    usage={"local_tool_calls": 1},
                    details={"provider": "local", "error_code": result.reason},
                )
                return {"error": result.reason, "hits": ()}
            hits = result.hits if isinstance(result, RankedSearch) else result
            self.trace.emit(
                "researcher",
                "tool_finished",
                f"本地检索命中 {len(hits)} 项",
                task_id=job.task.id,
                started=started,
                usage={"local_tool_calls": 1},
                once=key,
                details={
                    "provider": "local",
                    "call_id": call.call_id,
                    **(
                        {
                            "ranking": result.ranking.model_dump(mode="json"),
                            "search_ms": result.search_ms,
                        }
                        if isinstance(result, RankedSearch)
                        else {}
                    ),
                    "hits": [
                        {
                            "fixture_id": hit.document.id,
                            "score": hit.score,
                            "matched": hit.matched_terms,
                        }
                        for hit in hits
                    ],
                },
            )
            return {"hits": hits}

    def submit(self, state: WorkerState) -> WorkerOutput:
        task_id = state["job"].task.id
        reply = state.get("paper_result")
        outcome = Outcome(
            task_id=task_id,
            hits=state.get("hits", ()),
            papers=reply.data if reply else (),
            local_calls=int("hits" in state),
            external_calls=state.get("external_calls", 0),
            error=reply.error_code if reply and reply.error_code else state.get("error"),
        )
        self.trace.emit(
            "researcher",
            "worker_finished",
            outcome.error or "提交本任务材料",
            task_id=task_id,
            once=f"worker-finished:{task_id}",
        )
        return {"outcomes": {task_id: outcome}}

    def compile(
        self, *, legacy_observe: bool = False
    ) -> CompiledStateGraph[WorkerState, None, WorkerInput, WorkerOutput]:
        graph = StateGraph(WorkerState, input_schema=WorkerInput, output_schema=WorkerOutput)
        graph.add_node("select", self.select)
        graph.add_node("validate", self.validate)
        graph.add_node("execute", self.execute)
        graph.add_node("submit", self.submit)
        graph.add_edge(START, "select")
        graph.add_edge("select", "validate")
        graph.add_edge("validate", "execute")
        if legacy_observe:
            # Older checkpoints can be waiting on this node between execute and submit.
            graph.add_node("observe", lambda _: {})
            graph.add_edge("execute", "observe")
            graph.add_edge("observe", "submit")
        else:
            graph.add_edge("execute", "submit")
        graph.add_edge("submit", END)
        return graph.compile()
