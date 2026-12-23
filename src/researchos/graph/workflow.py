import re
from dataclasses import replace
from time import monotonic
from typing import Annotated, Literal, TypedDict, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Overwrite, Send, interrupt

from researchos.contracts import (
    Claim,
    Evidence,
    Plan,
    Report,
    ReportDraft,
    Request,
    Review,
    SearchArgs,
    Section,
    StopReason,
    Task,
    TaskResult,
)
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import claims, discard_invalid, invalid_claims, references
from researchos.graph.researcher import Job, Outcome, PaperPolicy, Researcher
from researchos.providers.chat import ModelError, operation_scope
from researchos.providers.offline import ResearchAdapter
from researchos.providers.papers import PAPER_TOOLS, LiveAdapter, SemanticReview
from researchos.providers.strategies import fixed_query, offline_step
from researchos.storage import Trace
from researchos.tools.local import LocalCorpus
from researchos.tools.papers import PaperTools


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
    jobs: tuple[Job, ...]
    outcomes: Annotated[dict[str, Outcome], merge_outcomes]
    local_calls: int
    external_calls: int
    writer_error: str | None
    approved: bool
    semantic_reviews: tuple[SemanticReview, ...]
    stop_reason: StopReason
    draft: ReportDraft
    invalid: dict[str, str]
    repairs: int
    report: Report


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
        self.worker = Researcher(trace, corpus=corpus, tools=paper_tools, policy=paper_policy)
        self.live_adapter = adapter if isinstance(adapter, LiveAdapter) else None

    def time_left(self, state: State) -> float:
        elapsed = monotonic() - self.trace.started
        return state["request"].max_active_seconds - elapsed

    def cancelled(self) -> bool:
        return bool(self.trace.store and self.trace.store.cancelled())

    def tool_count(self, state: State) -> int:
        if self.trace.store:
            return self.trace.store.count("local" if self.worker.corpus is not None else "tool")
        return len(state.get("queries", ()))

    def evidence(self, state: State) -> tuple[Evidence, ...]:
        return self.ledger.independent(state.get("evidence_ids", ()))

    def planner(self, state: State) -> State:
        plans = state.get("plans", ())
        if not plans and self.initial_plan is not None:
            plan = self.initial_plan
        elif not plans:
            try:
                request = state["request"]
                with operation_scope("planner:1"):
                    tasks = (
                        (fixed_query(request.question),)
                        if request.strategy == "B0"
                        else self.adapter.plan(request.question)
                    )
            except ModelError as exc:
                if exc.code not in ("unknown_operation", "time_budget", "cancelled"):
                    raise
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
            task = Task(
                id=task_id,
                objective=gap.description,
                acceptance=gap.acceptance,
                allowed_tools=(state["request"].paper_sources or PAPER_TOOLS)
                if state["request"].mode != "offline"
                else ("search_local",),
                query=gap.suggested_query,
            )
            plan = Plan(version=len(plans) + 1, tasks=(task,), gap_id=gap.gap_id)
        self.trace.emit(
            "planner",
            "plan_created",
            "生成补充计划" if plans else "生成初始计划",
            details=plan.model_dump(mode="json"),
            once=f"plan:{plan.version}",
        )
        return {"plans": (*plans, plan)}

    def schedule(self, state: State) -> State:
        results = dict(state.get("results", {}))
        queries = list(state.get("queries", ()))
        seen_queries = {query.signature for query in queries}
        request = state["request"]
        current = state["plans"][-1].tasks
        pending = {task.id: task for task in current if task.id not in results}
        jobs: list[Job] = []
        remaining = max(0, request.max_tools - self.tool_count(state))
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
            elif any(results[key].status != "completed" for key in task.depends_on):
                reason = "dependency_incomplete"
            elif task.query.signature in seen_queries:
                reason = "equivalent_query"
            if reason:
                results[task.id] = TaskResult(task_id=task.id, status="skipped", reason=reason)
                self.trace.emit("scheduler", "task_skipped", reason, task_id=task.id)
                continue
            queries.append(task.query)
            seen_queries.add(task.query.signature)
            dependencies = self.ledger.independent(
                tuple(key for dep in task.depends_on for key in results[dep].evidence_ids)
            )
            jobs.append(
                Job(
                    task=task,
                    max_attempts=1,
                    budget_limit=request.max_tools,
                    dependencies=dependencies,
                )
            )
        if jobs:
            if self.worker.corpus is None:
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
        local = state.get("local_calls", 0)
        external = state.get("external_calls", 0)
        for task_id, outcome in state["outcomes"].items():
            ids = [self.ledger.register(task_id, hit.document) for hit in outcome.hits]
            for paper in outcome.papers:
                if (key := self.ledger.register_paper(task_id, paper)) is not None:
                    ids.append(key)
            evidence_ids.update(ids)
            status: Literal["completed", "empty", "failed"]
            if outcome.error:
                status = "failed"
            else:
                status = "completed" if ids else "empty"
            results[task_id] = TaskResult(
                task_id=task_id,
                status=status,
                reason=outcome.error,
                evidence_ids=tuple(dict.fromkeys(ids)),
            )
            local += outcome.local_calls
            external += outcome.external_calls
            self.trace.emit(
                "merge",
                "worker_merged",
                status,
                task_id=task_id,
                details={
                    "evidence_ids": ids,
                    "error_code": outcome.error,
                    "source_count": len(set(self.ledger.work_by_source.values())),
                },
            )
        if self.trace.store:
            self.trace.store.put("ledger", self.ledger.snapshot())
        return {
            "results": dict(sorted(results.items())),
            "evidence_ids": tuple(sorted(evidence_ids)),
            "local_calls": local,
            "external_calls": external,
            # Clear the wave payload after snapshots and IDs have been registered.
            "outcomes": cast(dict[str, Outcome], Overwrite({})),
        }

    def critic(self, state: State) -> State:
        evidence = self.evidence(state)
        request = state["request"]
        try:
            if request.strategy == "B0" and self.live_adapter is not None:
                review = Review(
                    task_id="fixed-search",
                    verdict="supported" if evidence else "insufficient",
                    support_ids=tuple(item.evidence_id for item in evidence),
                    stop_recommendation=True,
                    summary="固定流程已完成单次检索。",
                )
            else:
                with operation_scope(f"critic:{len(state['plans'])}"):
                    review = self.adapter.review(request.question, evidence)
        except ModelError as exc:
            review = Review(
                task_id="comparison",
                verdict="insufficient",
                stop_recommendation=True,
                summary=f"证据审查未完成（{exc.code}）。",
            )
        self.trace.emit(
            "critic", "evidence_reviewed", review.summary, details=review.model_dump(mode="json")
        )
        if self.cancelled():
            stop: StopReason | None = "cancelled"
        elif review.verdict == "supported":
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
            review.stop_recommendation
            or not review.gap
            or review.gap.suggested_query.signature
            in {query.signature for query in state.get("queries", ())}
        ):
            stop = "no_new_strategy"
        elif len(state["plans"]) >= request.max_rounds:
            stop = "round_limit"
        else:
            stop = None
        update: State = {"reviews": (*state.get("reviews", ()), review)}
        self.trace.emit(
            "critic",
            "route_selected",
            stop or "supplement",
            details={"gap_id": review.gap.gap_id if review.gap else None},
        )
        if stop:
            update["stop_reason"] = (
                stop if evidence or stop == "cancelled" else "insufficient_evidence"
            )
        return update

    def after_critic(self, state: State) -> Literal["writer", "approval", "planner"]:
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
        request = state["request"]
        plans = state.get("plans", ())
        queries = state.get("queries", ())
        evidence = self.evidence(state)
        feedback = tuple(f"{key}: {value}" for key, value in state.get("invalid", {}).items())
        repairs = state.get("repairs", 0) + bool(feedback)
        can_search = (
            not feedback
            and not self.cancelled()
            and self.time_left(state) > 0
            and len(queries) < request.max_tools
            and self.tool_count(state) < request.max_tools
        )
        error = None
        sufficient = False
        try:
            if self.live_adapter:
                with operation_scope(f"agent:{len(plans)}:{repairs}"):
                    decision = self.live_adapter.agent_step(
                        request.question, evidence, queries, can_search, feedback
                    )
            else:
                decision = offline_step(
                    self.adapter, request.question, evidence, queries, can_search, feedback
                )
            query = decision.query
            if (
                query is not None
                and can_search
                and query.signature not in {q.signature for q in queries}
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
            draft = ReportDraft(
                summary_claims=(
                    Claim(
                        claim_id="agent-unavailable",
                        kind="limitation",
                        text=f"单智能体未能提交报告（{exc.code}）。",
                    ),
                )
            )
        self.trace.emit("agent", "report_drafted", "单智能体结束检索", details={"repairs": repairs})
        return {
            "plans": plans,
            "results": state.get("results", {}),
            "reviews": state.get("reviews", ()),
            "draft": draft,
            "writer_error": error,
            "repairs": repairs,
            "stop_reason": (
                "evidence_sufficient"
                if evidence and sufficient
                else "no_new_strategy"
                if evidence
                else "insufficient_evidence"
            ),
        }

    def writer(self, state: State) -> State:
        feedback = tuple(
            f"{claim_id}: {error}" for claim_id, error in state.get("invalid", {}).items()
        )
        writer_error = None
        try:
            with operation_scope(f"writer:{len(state['plans'])}:{state.get('repairs', 0)}"):
                draft = self.adapter.write(
                    state["request"].question, self.evidence(state), state["reviews"][-1], feedback
                )
        except ModelError as exc:
            writer_error = exc.code
            excerpts = tuple(
                Claim(
                    claim_id=f"preserved-{item.evidence_id}",
                    kind="fact",
                    text=f"原文摘录「{item.exact_span}」",
                    evidence_ids=(item.evidence_id,),
                )
                for item in self.evidence(state)
            )
            draft = ReportDraft(
                sections=(Section(title="已取得的证据", claims=excerpts),) if excerpts else (),
                summary_claims=(
                    Claim(
                        claim_id="writer-unavailable",
                        kind="limitation",
                        text=f"未能完成模型写作（{exc.code}）。可查看本次检索的原始证据账本。",
                    ),
                ),
            )
        repairs = state.get("repairs", 0) + bool(feedback)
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
        return {"draft": draft, "repairs": repairs, "writer_error": writer_error}

    def verify(self, state: State) -> State:
        draft = state["draft"]
        invalid = invalid_claims(draft, self.ledger)
        semantic = state.get("semantic_reviews", ())
        if self.live_adapter is not None:
            for claim in claims(draft):
                if not state.get("writer_error") and re.search(r"(?i)https?://|www\.", claim.text):
                    invalid[claim.claim_id] = "主张文本含外部 URL"
            if state.get("writer_error") == "invalid_output" and not state["repairs"]:
                invalid["writer-output"] = "草稿未通过输出契约"
            result = SemanticReview(items=())
            if not state.get("writer_error"):
                try:
                    with operation_scope(f"verify:{len(state['plans'])}:{state['repairs']}"):
                        result = self.live_adapter.verify(draft, self.evidence(state), set(invalid))
                except ModelError as exc:
                    self.trace.emit("verify", "semantic_review_unavailable", exc.code)
                verdicts = {item.claim_id: item.verdict for item in result.items}
                duplicated = len(verdicts) != len(result.items)
                for item in claims(draft):
                    if item.claim_id not in invalid:
                        verdict = verdicts.get(item.claim_id, "insufficient")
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
        self.trace.emit(
            "verify",
            "citations_checked",
            f"发现 {len(invalid)} 项引用或主张问题",
            details={"invalid": invalid},
        )
        return {"invalid": invalid, "semantic_reviews": semantic}

    def publish(self, state: State) -> State:
        draft = state["draft"]
        invalid = state["invalid"]
        dropped = sum(claim.claim_id in invalid for claim in claims(draft))
        if invalid:
            draft = discard_invalid(draft, invalid)
        stop = state["stop_reason"]
        status: Literal["completed", "partial", "insufficient_evidence"] = "partial"
        if stop == "insufficient_evidence" or not self.evidence(state):
            status = "insufficient_evidence"
        elif stop == "evidence_sufficient" and not dropped and not state.get("writer_error"):
            if state["request"].mode != "live" or any(
                item.kind in ("fact", "inference") for item in claims(draft)
            ):
                status = "completed"
        report = Report(
            **draft.model_dump(),
            title={"offline": "离线研究报告", "papers": "论文材料清单", "live": "研究报告"}[
                state["request"].mode
            ],
            question=state["request"].question,
            stop_reason=stop,
            status=status,
            references=references(draft, self.ledger),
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
    workflow: Workflow, checkpointer: BaseCheckpointSaver[str] | None = None
) -> CompiledStateGraph[State, None, State, State]:
    graph = StateGraph(State)
    graph.add_node("planner", workflow.planner)
    graph.add_node("agent", workflow.agent)
    graph.add_node("scheduler", workflow.schedule)
    graph.add_node("researcher", workflow.worker.compile())
    graph.add_node("merge", workflow.merge)
    graph.add_node("critic", workflow.critic)
    graph.add_node("approval", workflow.approval)
    graph.add_node("writer", workflow.writer)
    graph.add_node("verify", workflow.verify)
    graph.add_node("publish", workflow.publish)
    graph.add_conditional_edges(
        START,
        lambda state: "agent" if state["request"].strategy == "B1" else "planner",
        ["agent", "planner"],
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
    graph.add_conditional_edges("critic", workflow.after_critic, ["planner", "approval", "writer"])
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
    if state["invalid"] and not state["repairs"]:
        return "agent" if state["request"].strategy == "B1" else "writer"
    return "publish"
