from collections.abc import Sequence
from dataclasses import dataclass
from time import monotonic
from typing import Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import TypeAdapter

from researchos.contracts import Evidence, Paper, PaperAction, PaperSearchArgs, Task, ToolCall
from researchos.evidence.ledger import digest
from researchos.providers.chat import ModelError, operation_scope
from researchos.providers.strategies import lexical_query
from researchos.storage import Trace
from researchos.tools.local import PAPER_LIMIT, Hit, LocalCorpus
from researchos.tools.papers import PaperResult, PaperTools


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
    ) -> None:
        self.trace = trace
        self.corpus = corpus
        self.tools = tools
        self.policy = policy

    def select(self, state: WorkerState) -> WorkerState:
        job = state["job"]
        self.trace.emit("researcher", "worker_started", job.task.objective, task_id=job.task.id)
        if self.trace.store and self.trace.store.cancelled():
            return {"error": "cancelled"}
        if self.policy is None:
            return {}
        try:
            with operation_scope(f"task:{job.task.id}"):
                action = self.policy.choose(job.task, job.dependencies)
            return {
                "action": PaperAction.model_validate(
                    self.trace.redactor.value(action.model_dump(mode="json"))
                )
            }
        except ModelError as exc:
            return {"error": exc.code}

    def validate(self, state: WorkerState) -> WorkerState:
        if "error" in state:
            return {}
        job = state["job"]
        action = state.get("action")
        tool = action.tool if action else "search_local"
        args = action.args if action else job.task.query
        if self.corpus and self.corpus.is_paper and args.limit > PAPER_LIMIT:
            args = args.model_copy(update={"limit": PAPER_LIMIT})
        if tool not in job.task.allowed_tools:
            return {"error": "tool_not_allowed"}
        remaining = max(0.001, self.trace.deadline - monotonic())
        call = ToolCall(
            call_id=f"{self.trace.run_id}-{job.task.id}-1",
            task_id=job.task.id,
            tool=tool,
            validated_args=args,
            timeout=min(15, remaining) if action else remaining,
            cache_key=digest(f"{tool}:{args.model_dump_json()}"),
        )
        return {"call": call}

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
            details=call.model_dump(mode="json"),
        )
        if self.corpus is not None:
            args = call.validated_args
            query = (
                lexical_query(args.query, args.limit) if isinstance(args, PaperSearchArgs) else args
            )
            key = f"local:v1:{call.call_id}:{call.cache_key}"
            store = self.trace.store
            previous = store.get_operation(key) if store else None
            if previous and previous.status == "done" and previous.payload:
                hits = TypeAdapter(tuple[Hit, ...]).validate_json(previous.payload)
            else:
                if monotonic() >= self.trace.deadline:
                    return {"error": "time_budget"}
                if store:
                    reserve = store.reserve(key, "local", job.budget_limit)
                    if reserve.status != "reserved":
                        reason = "tool_budget" if reserve.status == "budget" else reserve.status
                        return {"error": reason}
                hits = self.corpus.search(query)
                if store:
                    stored = TypeAdapter(tuple[Hit, ...]).dump_json(hits).decode()
                    store.finish(key, stored)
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

    def observe(self, state: WorkerState) -> WorkerState:
        reply = state.get("paper_result")
        if reply is not None and reply.error_code:
            return {"error": reply.error_code}
        return {}

    def submit(self, state: WorkerState) -> WorkerOutput:
        task_id = state["job"].task.id
        reply = state.get("paper_result")
        outcome = Outcome(
            task_id=task_id,
            hits=state.get("hits", ()),
            papers=reply.data if reply else (),
            local_calls=int("hits" in state),
            external_calls=state.get("external_calls", 0),
            error=state.get("error"),
        )
        self.trace.emit(
            "researcher",
            "worker_finished",
            outcome.error or "提交本任务材料",
            task_id=task_id,
            once=f"worker-finished:{task_id}",
        )
        return {"outcomes": {task_id: outcome}}

    def compile(self) -> CompiledStateGraph[WorkerState, None, WorkerInput, WorkerOutput]:
        graph = StateGraph(WorkerState, input_schema=WorkerInput, output_schema=WorkerOutput)
        graph.add_node("select", self.select)
        graph.add_node("validate", self.validate)
        graph.add_node("execute", self.execute)
        graph.add_node("observe", self.observe)
        graph.add_node("submit", self.submit)
        graph.add_edge(START, "select")
        graph.add_edge("select", "validate")
        graph.add_edge("validate", "execute")
        graph.add_edge("execute", "observe")
        graph.add_edge("observe", "submit")
        graph.add_edge("submit", END)
        return graph.compile()
