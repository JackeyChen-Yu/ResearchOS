import json
from contextlib import AbstractContextManager, closing, nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from time import time
from typing import Literal, cast
from uuid import UUID, uuid4

import httpx
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from langsmith import tracing_context
from pydantic import TypeAdapter

from researchos.config import Settings
from researchos.contracts import PaperTool, Plan, Report, Request, Review, SearchArgs, TaskResult
from researchos.evidence.ledger import Ledger, digest
from researchos.evidence.report import markdown
from researchos.graph.researcher import PaperPolicy
from researchos.graph.workflow import State, Workflow, compile_workflow
from researchos.persistence.checkpoint import checkpointer, heartbeat
from researchos.persistence.library import Library, PaperMissing
from researchos.persistence.memory import Memory, Scope, keywords
from researchos.persistence.redact import Redactor
from researchos.persistence.run import RunStore, exclusive_run
from researchos.providers.chat import ChatClient, ModelError
from researchos.providers.library import LibraryAdapter
from researchos.providers.offline import ResearchAdapter, RuleAdapter
from researchos.providers.papers import PAPER_TOOLS, PROMPT_VERSION, LiveAdapter, PapersAdapter
from researchos.publication_dates import relative_publication_dates
from researchos.storage import Trace, write_json, write_jsonl, write_text
from researchos.tools.local import Fixture, LocalCorpus
from researchos.tools.papers import PaperTools

type Decision = Literal["approve", "deny"]
FIXTURES = TypeAdapter(list[Fixture])


@dataclass(frozen=True)
class Run:
    run_id: str
    directory: Path
    report: Report | None


def run_offline(
    request: Request,
    corpus: LocalCorpus,
    runs_dir: Path,
    adapter: ResearchAdapter | None = None,
    *,
    settings: Settings | None = None,
) -> Run:
    if request.mode != "offline":
        raise ValueError("本地语料要求 offline 模式")
    return execute(request, runs_dir, corpus=corpus, adapter=adapter, settings=settings)


def run_online(
    request: Request,
    settings: Settings,
    runs_dir: Path,
    client: httpx.Client,
    *,
    paper_source: PaperTool | None = None,
) -> Run:
    if request.mode == "offline":
        raise ValueError("论文检索要求 papers 或 live 模式")
    settings.check_mode(request.mode)
    return execute(request, runs_dir, settings=settings, client=client, paper_source=paper_source)


def redactor_for(settings: Settings | None) -> Redactor:
    if settings is None:
        return Redactor()
    return Redactor(
        (
            settings.llm_api_key.get_secret_value(),
            settings.openalex_api_key.get_secret_value(),
            settings.tavily_api_key.get_secret_value(),
        )
    )


def memory_for(settings: Settings | None) -> Memory | None:
    if settings and settings.enable_long_term_memory:
        return Memory(settings.researchos_data_dir / "memory.sqlite3")
    return None


def execute(
    request: Request,
    runs_dir: Path,
    *,
    corpus: LocalCorpus | None = None,
    adapter: ResearchAdapter | None = None,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    paper_source: PaperTool | None = None,
    reserved_directory: Path | None = None,
    initial_plan: Plan | None = None,
) -> Run:
    if request.library_ids:
        if (
            corpus is None
            or not corpus.pdf_index
            or tuple(corpus.pdf_index.versions) != request.library_ids
        ):
            raise ValueError("全文研究必须使用本次所选 PDF 的完整索引")
        if initial_plan:
            raise ValueError("全文研究需要独立规划")
    elif corpus and corpus.pdf_index:
        raise ValueError("未明确选择论文，无法使用 PDF 索引")
    if initial_plan is not None and (
        corpus is None or initial_plan.version != 1 or initial_plan.gap_id is not None
    ):
        raise ValueError("复用首轮计划需要冻结语料和无补检缺口的初始计划")
    if request.mode == "live" and corpus is None and request.research_date is None:
        today = date.today()
        dates = request.publication_dates
        if dates is None and request.publication_years is None:
            dates = relative_publication_dates(request.question, today)
        request = request.model_copy(
            update={
                "research_date": today,
                "publication_dates": dates,
                "paper_sort": "recent"
                if dates and request.paper_sort == "relevance"
                else request.paper_sort,
            }
        )
    memory = memory_for(settings) if request.strategy != "A3" and not request.library_ids else None
    if request.remember and memory is None:
        raise ValueError("保存经验需要启用 ENABLE_LONG_TERM_MEMORY")
    redactor = redactor_for(settings)
    request = Request.model_validate(redactor.value(request.model_dump(mode="json")))
    scope = Scope(request.user_id, request.project_id)
    hints = (
        ()
        if memory is None
        else tuple(
            item.query
            for item in memory.related(scope, request.mode, request.question)
            if item.outcome == "verified"
        )
    )
    if corpus is not None:
        cleaned = FIXTURES.validate_python(
            redactor.value(
                FIXTURES.dump_python(
                    list(corpus.documents),
                    mode="json",
                )
            )
        )
        if tuple(cleaned) != corpus.documents:
            corpus = LocalCorpus(cleaned)
    if request.mode != "offline" and (settings is None or client is None):
        raise ValueError("论文检索缺少已配置的客户端")
    selected = paper_source or (
        "search_openalex"
        if settings and settings.openalex_api_key.get_secret_value().strip()
        else "search_arxiv"
    )
    directory = reserved_directory or reserve_run_directory(runs_dir)
    with exclusive_run(directory), closing(RunStore(directory / "run.sqlite3")) as store:
        store.put("thread_id", str(uuid4()))
        store.put("request", request.model_dump(mode="json"))
        store.put("preferred_source", selected)
        store.put("memory_hints", hints)
        if initial_plan is not None:
            store.put("initial_plan", redactor.value(initial_plan.model_dump(mode="json")))
        if request.mode == "live" and settings:
            store.put("model_identity", model_identity(settings))
        if corpus and corpus.pdf_index:
            store.put("pdf_versions", corpus.pdf_index.versions)
            store.put("pdf_titles", corpus.pdf_index.titles)
        elif corpus is not None:
            store.put("corpus", FIXTURES.dump_python(list(corpus.documents), mode="json"))
        write_json(directory / "request.json", request.model_dump(mode="json"))
        return drive(
            directory,
            store,
            request,
            corpus=corpus,
            adapter=adapter,
            settings=settings,
            client=client,
            preferred=selected,
            memory=memory,
            redactor=redactor,
        )


def reserve_run_directory(runs_dir: Path) -> Path:
    directory = runs_dir / str(uuid4())
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    return directory


def model_identity(settings: Settings) -> str:
    return digest(f"{settings.llm_base_url.rstrip('/')}\n{settings.llm_model}")


def resume_run(
    run_id: str,
    runs_dir: Path,
    settings: Settings,
    *,
    decision: Decision | None = None,
    client: httpx.Client | None = None,
) -> Run:
    directory = run_directory(runs_dir, run_id)
    database = directory / "run.sqlite3"
    if not database.is_file():
        raise ValueError("该运行创建于持久化功能之前，没有可恢复检查点")
    with exclusive_run(directory), closing(RunStore(database)) as store:
        saved = store.get("request")
        if not saved:
            raise ValueError("运行尚未保存输入，无法恢复")
        request = Request.model_validate_json(saved)
        recorded = json.loads(store.get("approval_decision") or "null")
        if recorded is not None and decision and decision != recorded["value"]:
            raise ValueError("审批已提交，不能改写之前的决定")
        manifest = read_manifest(directory)
        if manifest and "report" in manifest:
            if decision and recorded is None:
                raise ValueError("已完成的运行没有待处理审批")
            return Run(
                directory.name,
                directory,
                Report.model_validate_json((directory / "report.json").read_bytes()),
            )
        settings.check_mode(request.mode)
        if request.mode == "live" and json.loads(
            store.get("model_identity") or "null"
        ) != model_identity(settings):
            raise ValueError("恢复需沿用原模型和服务地址")
        local = store.get("corpus")
        corpus = LocalCorpus(FIXTURES.validate_json(local)) if local else None
        if request.library_ids:
            versions = json.loads(store.get("pdf_versions") or "{}")
            titles = json.loads(store.get("pdf_titles") or "{}")
            try:
                library = Library(settings.researchos_data_dir)
                corpus = library.corpus(request.library_ids)
            except PaperMissing:
                raise ValueError("所选 PDF 已移除，无法继续研究") from None
            if not corpus.pdf_index or corpus.pdf_index.versions != versions:
                raise ValueError("所选 PDF 已更换，请使用当前文件新建研究")
            redactor = redactor_for(settings)
            corpus = LocalCorpus(
                [
                    doc.model_copy(
                        update={"title": titles[doc.pdf.paper_id], "text": redactor.text(doc.text)}
                    )
                    for doc in corpus.documents
                    if doc.pdf
                ]
            )
        preferred = cast(PaperTool, json.loads(store.get("preferred_source") or '"search_arxiv"'))
        context: AbstractContextManager[httpx.Client | None]
        if request.mode == "offline":
            context = nullcontext(None)
        elif client is not None:
            context = nullcontext(client)
        else:
            context = httpx.Client(follow_redirects=False, trust_env=False)
        with context as transport:
            return drive(
                directory,
                store,
                request,
                corpus=corpus,
                settings=settings,
                client=transport,
                preferred=preferred,
                memory=None if request.library_ids else memory_for(settings),
                redactor=redactor_for(settings),
                resuming=True,
                decision=decision,
            )


def drive(
    directory: Path,
    store: RunStore,
    request: Request,
    *,
    corpus: LocalCorpus | None = None,
    adapter: ResearchAdapter | None = None,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    preferred: PaperTool = "search_arxiv",
    memory: Memory | None = None,
    redactor: Redactor,
    resuming: bool = False,
    decision: Decision | None = None,
) -> Run:
    run_id = directory.name
    thread = json.loads(store.get("thread_id") or "null")
    trace = Trace(
        run_id,
        directory / "events.jsonl",
        store,
        redactor=redactor,
        max_seconds=request.max_active_seconds,
    )
    ledger = Ledger()
    persisted = store.get("ledger")
    if persisted:
        ledger.restore(json.loads(persisted))

    chat = None
    tools = None
    policy: PaperPolicy | None = None
    selected: ResearchAdapter
    tool_names: tuple[str, ...] = ("search_local",)
    if request.mode == "offline":
        selected = adapter if adapter is not None else RuleAdapter()
    else:
        assert settings is not None and client is not None
        if corpus is None:
            tools = PaperTools(
                client,
                settings.openalex_api_key.get_secret_value().strip(),
                trace=trace,
                max_calls=request.max_tools,
            )
            tool_names = PAPER_TOOLS
        if request.mode == "live":
            chat = ChatClient(
                client,
                settings.llm_base_url,
                settings.llm_model,
                settings.llm_api_key.get_secret_value(),
                request.max_model_calls,
                trace,
                trace.deadline,
                request.max_estimated_tokens,
                read_timeout=70 if request.library_ids else 25,
            )
            if request.library_ids:
                if not corpus or not corpus.pdf_index:
                    raise ValueError("全文索引不可用，无法启动研究")
                selected = LibraryAdapter(chat, ledger.sources, request, corpus.pdf_index.titles)
            else:
                selected = LiveAdapter(
                    chat,
                    ledger.sources,
                    tuple(json.loads(store.get("memory_hints") or "[]")),
                    frozen=corpus is not None,
                    request=request,
                )
                if corpus is None or request.strategy not in ("B0", "B1"):
                    policy = selected
        else:
            selected = policy = PapersAdapter(preferred)

    config: RunnableConfig = {
        "configurable": {"thread_id": thread},
        "recursion_limit": 128,
        "max_concurrency": request.max_concurrency,
    }
    meta = {
        "run_id": run_id,
        "thread_id": thread,
        "mode": request.mode,
        "strategy": request.strategy,
        "retrieval": (
            "library_pdf"
            if request.library_ids
            else "frozen_published_papers"
            if corpus and corpus.is_paper
            else "frozen_fixture"
            if corpus is not None
            else "online_papers"
        ),
    }
    with tracing_context(enabled=False), checkpointer(directory / "checkpoints.sqlite3") as saver:
        saved_plan = store.get("initial_plan")
        workflow = Workflow(
            corpus,
            selected,
            ledger,
            trace,
            paper_tools=tools,
            paper_policy=policy,
            initial_plan=Plan.model_validate_json(saved_plan) if saved_plan else None,
        )
        graph = compile_workflow(workflow, saver)
        previous = graph.get_state(config, subgraphs=True) if resuming else None
        payload: State | Command[str] | None = None
        if previous and previous.interrupts:
            recorded = json.loads(store.get("approval_decision") or "null")
            value = recorded["value"] if recorded else decision
            if value is None and store.cancelled():
                value = "deny"
            if value is None:
                raise ValueError("运行正在等待审批，请提供 --decision approve 或 deny")
            if not recorded:
                paused_at = float(store.get("paused_at") or time())
                store.put(
                    "approval_decision",
                    {"value": value, "wait_seconds": max(0, time() - paused_at)},
                )
            payload = Command(resume={previous.interrupts[0].id: value})
        elif decision and not store.get("approval_decision"):
            raise ValueError("当前运行没有待处理审批")
        elif not previous or not previous.created_at:
            payload = {"request": request}
            shared = store.get("shared_round")
            if shared:
                if request.strategy != "A1" or not corpus or not corpus.is_paper:
                    raise ValueError("共享首轮仅适用于真实论文的 A1 对照")
                prefix = json.loads(shared)
                payload.update(
                    {
                        "plans": (Plan.model_validate(prefix["plan"]),),
                        "queries": tuple(SearchArgs.model_validate(q) for q in prefix["queries"]),
                        "results": {
                            k: TaskResult.model_validate(v) for k, v in prefix["results"].items()
                        },
                        "evidence_ids": tuple(prefix["evidence_ids"]),
                        "shared_review": Review.model_validate(prefix["review"]),
                        "shared_review_error": prefix.get("review_error"),
                    }
                )
                trace.emit(
                    "input",
                    "shared_first_round",
                    "复用完整组的首轮计划、证据与审查",
                    details={"source_run": prefix["run_id"], **store.shared_counts()},
                    once="shared-prefix",
                )
        if resuming:
            redone, unknown = store.recover_pending()
            trace.emit(
                "input",
                "run_resumed",
                "从 SQLite 检查点恢复",
                details={"idempotent_pending": redone, "unknown_operations": unknown},
            )
        else:
            trace.emit("input", "run_started", f"开始 {request.mode} 研究")
            if corpus and corpus.pdf_index:
                count = len(corpus.pdf_index.versions)
                pages = len(corpus.documents)
                total = sum(
                    {d.pdf.paper_id: d.pdf.total for d in corpus.documents if d.pdf}.values()
                )
                trace.emit(
                    "input",
                    "pdf_index_ready",
                    f"已载入 {count} 篇 PDF，{total} 页中有 {pages} 页可提取正文",
                    details={
                        "pages": pages,
                        "total_pages": total,
                        "papers": count,
                        "passages": len(corpus.pdf_index.passages),
                    },
                )
        write_json(directory / "manifest.json", {**meta, "status": "running"})
        try:
            with heartbeat(store, trace.started):
                # A crash after END but before export needs only the saved terminal state.
                if previous and not previous.next and "report" in previous.values:
                    state = cast(State, previous.values)
                else:
                    state = cast(State, graph.invoke(payload, config=config, durability="sync"))
        except ModelError as exc:
            trace.emit("input", "run_failed", exc.code)
            write_json(directory / "usage.json", store.usage())
            write_json(
                directory / "manifest.json",
                {
                    **meta,
                    "status": "failed",
                    "stop_reason": exc.code,
                },
            )
            raise ValueError(f"{exc}，运行 ID {run_id}") from None
        if "report" not in state:
            snapshot = graph.get_state(config, subgraphs=True)
            if not snapshot.interrupts:
                raise RuntimeError("运行暂停但没有可恢复的审批")
            if store.get("paused_at") is None:
                store.put("paused_at", time())
            write_json(
                directory / "manifest.json",
                {
                    **meta,
                    "status": "awaiting_approval",
                    "approval": redactor.value(snapshot.interrupts[0].value),
                },
            )
            return Run(run_id, directory, None)
    report = state["report"]
    if request.remember and memory and request.strategy != "A3":
        remember_run(memory, request, state, run_id, redactor)
    export(directory, meta, state, ledger, trace, corpus, selected, chat, tool_names)
    return Run(run_id, directory, report)


def remember_run(
    memory: Memory, request: Request, state: State, run_id: str, redactor: Redactor
) -> None:
    scope = Scope(request.user_id, request.project_id)
    topic = " ".join(sorted(keywords(request.question)))[:400]
    instant = time()
    reviewed = {
        key for review in state["reviews"] for key in review.support_ids + review.counter_ids
    }
    for plan in state["plans"]:
        for task in plan.tasks:
            result = state["results"].get(task.id)
            if not result:
                continue
            query = " ".join(sorted(keywords(redactor.text(" ".join(task.query.terms)))))[:240]
            if not query:
                continue
            if result.status == "completed" and reviewed.intersection(result.evidence_ids):
                outcome = "verified"
            elif result.status == "failed" and result.reason:
                outcome = redactor.text(result.reason)[:80]
            else:
                continue
            memory.record(scope, request.mode, run_id, topic, query, outcome, instant=instant)


def export(
    directory: Path,
    meta: dict[str, object],
    state: State,
    ledger: Ledger,
    trace: Trace,
    corpus: LocalCorpus | None,
    adapter: ResearchAdapter,
    chat: ChatClient | None,
    tool_names: tuple[str, ...],
) -> None:
    assert trace.store is not None
    report = state["report"]
    usage = trace.store.usage()
    approval = json.loads(trace.store.get("approval_decision") or "null")
    usage.update(
        {
            "rounds": len(state["plans"]),
            "supplement_plans": sum(p.gap_id is not None for p in state["plans"]),
            "active_seconds": trace.store.active_seconds(),
            "approval_wait_seconds": approval["wait_seconds"] if approval else 0,
        }
    )
    write_json(
        directory / "plan_versions.json", [plan.model_dump(mode="json") for plan in state["plans"]]
    )
    write_json(
        directory / "task_results.json",
        {key: result.model_dump(mode="json") for key, result in state["results"].items()},
    )
    write_json(directory / "usage.json", usage)
    write_jsonl(directory / "sources.jsonl", ledger.sources.values())
    write_jsonl(directory / "snapshots.jsonl", ledger.snapshots.values())
    write_jsonl(directory / "evidence.jsonl", ledger.evidence.values())
    write_jsonl(directory / "reviews.jsonl", state["reviews"])
    write_jsonl(directory / "semantic_reviews.jsonl", state.get("semantic_reviews", ()))
    write_json(directory / "report.json", report.model_dump(mode="json"))
    write_text(
        directory / "report.md",
        markdown(
            report,
            int(usage["local_tool_calls"] or 0),
            int(usage["external_tool_calls"] or 0),
            int(usage["model_calls"] or 0),
        ),
    )
    trace.emit("publish", "artifacts_saved", "已保存报告、计划、证据和事件", once="exported")
    data = (
        "\n".join(
            item.model_dump_json() for item in sorted(corpus.documents, key=lambda doc: doc.id)
        )
        if corpus is not None
        else "\n".join(sorted(snapshot.content_hash for snapshot in ledger.snapshots.values()))
    )
    write_json(
        directory / "manifest.json",
        {
            **meta,
            "status": report.status,
            "stop_reason": report.stop_reason,
            "adapter": type(adapter).__name__,
            "model": chat.model if chat else None,
            "tools": tool_names,
            "prompt_version": PROMPT_VERSION if chat else None,
            "dataset_hash": digest(data),
            "finished_at": datetime.now(UTC).isoformat(),
            "report": "report.md",
        },
    )


def read_manifest(directory: Path) -> dict[str, object]:
    file = directory / "manifest.json"
    try:
        return cast(dict[str, object], json.loads(file.read_bytes()))
    except FileNotFoundError:
        return {}


def cancel_run(runs_dir: Path, run_id: str) -> dict[str, object]:
    directory = run_directory(runs_dir, run_id)
    database = directory / "run.sqlite3"
    if not database.is_file():
        raise ValueError("该运行没有可取消的持久化状态")
    if "report" in read_manifest(directory):
        raise ValueError("该运行已完成")
    with closing(RunStore(database)) as store:
        store.put("cancelled", True)
    return {"run_id": directory.name, "status": "cancellation_requested"}


def run_directory(runs_dir: Path, run_id: str) -> Path:
    try:
        ident = str(UUID(run_id))
    except ValueError:
        raise ValueError("运行 ID 必须是 UUID") from None
    path = runs_dir / ident
    if not path.is_dir():
        raise FileNotFoundError("未找到该运行 ID")
    return path
