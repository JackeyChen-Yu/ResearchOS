import json
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, closing, nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from time import monotonic, time
from typing import Literal, cast
from uuid import UUID, uuid4

import httpx
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from langsmith import tracing_context
from pydantic import TypeAdapter

from researchos.config import DEFAULT_STUDY_CONTEXT, Settings
from researchos.contracts import (
    UNCONFIRMED_BEFORE_WRITING,
    PaperTool,
    Plan,
    Report,
    ReportDraft,
    Request,
    Review,
    SearchArgs,
    StopReason,
    TaskResult,
)
from researchos.evidence.ledger import Ledger, digest
from researchos.evidence.row_context import RowContext
from researchos.graph.researcher import LOCAL_RESULT, InterruptedSearch, PaperPolicy
from researchos.graph.workflow import State, Workflow, compile_workflow
from researchos.paper_study import (
    STUDY_RESULTS,
    StudyCandidate,
    continuation_sources,
    prepare_study,
)
from researchos.persistence.artifacts import artifacts, pdf_receipt
from researchos.persistence.checkpoint import checkpointer, heartbeat
from researchos.persistence.library import Library, PaperMissing
from researchos.persistence.memory import Memory, Scope, keywords
from researchos.persistence.redact import Redactor
from researchos.persistence.run import RunStore, exclusive_run
from researchos.providers.chat import ChatClient, ModelError
from researchos.providers.library import (
    COMPARISON_PROMPT_VERSION,
    LibraryAdapter,
)
from researchos.providers.offline import ResearchAdapter, RuleAdapter
from researchos.providers.papers import PAPER_TOOLS, PROMPT_VERSION, LiveAdapter, PapersAdapter
from researchos.providers.topic import TOPIC_POLICY, TopicAdapter
from researchos.publication_dates import relative_publication_dates
from researchos.recovery import check_recovery_limits, recovery_request
from researchos.storage import Trace, retry_sharing_violation, write_json, write_text
from researchos.tools.hybrid import profile, query_signature
from researchos.tools.inference import inference_fields, recorded_inference
from researchos.tools.local import Fixture, LocalCorpus, RankedSearch, retrieval_models
from researchos.tools.papers import PaperTools
from researchos.tools.pdf_index import (
    CONTEXT_POLICY,
    PROCEDURE_CONTEXT_POLICY,
    STUDY_CONTEXT_POLICY,
)

type Decision = Literal["approve", "deny"]
FIXTURES = TypeAdapter(list[Fixture])
PLANS = TypeAdapter(tuple[Plan, ...])
CONDITION_CHECK_POLICY = "stage-and-table-v5"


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


def _clean_corpus(
    corpus: LocalCorpus, redactor: Redactor, titles: dict[str, str] | None = None
) -> LocalCorpus:
    documents = list(corpus.documents)
    if titles is not None:
        documents = [
            doc.model_copy(update={"title": titles[doc.pdf.paper_id]}) if doc.pdf else doc
            for doc in documents
        ]
    cleaned = FIXTURES.validate_python(redactor.value(FIXTURES.dump_python(documents, mode="json")))
    return corpus if tuple(cleaned) == corpus.documents else LocalCorpus(cleaned)


def _pdf_index_state(corpus: LocalCorpus) -> dict[str, object]:
    assert corpus.pdf_index is not None
    return {
        "pdf_versions": corpus.pdf_index.versions,
        "pdf_titles": corpus.pdf_index.titles,
        "pdf_index_sha256": corpus.pdf_index_fingerprint(),
        "pdf_tables": FIXTURES.dump_python(list(corpus.pdf_tables), mode="json"),
    }


def _saved_pdf_tables(store: RunStore, versions: dict[str, str]) -> list[Fixture]:
    try:
        tables = FIXTURES.validate_json(store.get("pdf_tables") or "[]")
        if all(
            doc.pdf is not None
            and doc.pdf.table_index is not None
            and versions.get(doc.pdf.paper_id) == doc.pdf.sha256
            for doc in tables
        ):
            return tables
    except ValueError:
        pass
    raise ValueError("PDF 表格快照与原研究不一致，请核对原记录或新建研究")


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
    expected_inference: dict[str, object] | None = None,
    pdf_budget_sha256: str | None = None,
) -> Run:
    if request.topic_study and (corpus is not None or adapter is not None or initial_plan):
        raise ValueError("主题研究需要独立规划，不能混用冻结语料或自定义计划")
    if request.topic_study and request.paper_sort == "citations":
        # Only OpenAlex supports this ordering. Pin the saved scope so neither a
        # retry nor an approved supplement silently switches to arXiv date order.
        request = request.model_copy(update={"paper_sources": ("search_openalex",)})
        paper_source = "search_openalex"
    if request.paper_study:
        if (
            settings is None
            or client is None
            or corpus is not None
            or adapter is not None
            or request.library_ids
            or initial_plan
            or expected_inference is not None
            or pdf_budget_sha256 is not None
        ):
            raise ValueError("指定论文研究需要模型连接，并从论文标识开始获取全文")
        settings.check_mode(request.mode)
        directory = reserved_directory or reserve_run_directory(runs_dir)
        with exclusive_run(directory), closing(RunStore(directory / "run.sqlite3")) as store:
            if not store.get("request"):
                initialize_study(directory, store, request, settings)
            saved = Request.model_validate_json(store.get("request") or "null")
            return drive_study(directory, store, saved, settings, client)
    if pdf_budget_sha256 is not None and (
        request.mode != "live"
        or len(request.library_ids or ()) < 2
        or len(pdf_budget_sha256) != 64
        or any(ch not in "0123456789abcdef" for ch in pdf_budget_sha256)
    ):
        raise ValueError("无效的多论文预算摘要")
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
    memory = (
        memory_for(settings)
        if request.strategy != "A3"
        and not request.library_ids
        and (not request.topic_study or request.remember)
        else None
    )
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
        corpus = _clean_corpus(corpus, redactor)
    if request.retrieval != "baseline" and not (corpus and corpus.is_paper):
        raise ValueError("检索策略仅适用于冻结论文与所选 PDF")
    inference = inference_fields(
        request.retrieval, frozen_graph=bool(corpus and not corpus.pdf_index)
    ).get("inference")
    if expected_inference is not None and inference != expected_inference:
        raise ValueError("本机推理配置与预算不一致，请重新预览并确认")
    if corpus and corpus.is_paper:
        corpus = corpus.with_retrieval(
            request.retrieval,
            settings.embedding_model_dir if settings else None,
            settings.reranker_model_dir if settings else None,
        )
    if request.mode != "offline" and (settings is None or client is None):
        raise ValueError("论文检索缺少已配置的客户端")
    selected = paper_source or (
        "search_openalex"
        if settings and settings.openalex_api_key.get_secret_value().strip()
        else "search_arxiv"
    )
    if request.topic_study and request.paper_sources and selected not in request.paper_sources:
        selected = request.paper_sources[0]
    directory = reserved_directory or reserve_run_directory(runs_dir)
    with exclusive_run(directory), closing(RunStore(directory / "run.sqlite3")) as store:
        store.put("thread_id", str(uuid4()))
        if pdf_budget_sha256 is not None:
            store.put("pdf_budget_sha256", pdf_budget_sha256)
        store.put("request", request.model_dump(mode="json"))
        store.put("preferred_source", selected)
        if corpus and corpus.is_paper:
            store.put("retriever", profile(request.retrieval))
            if inference is not None:
                store.put("inference", inference)
        store.put("memory_hints", hints)
        if initial_plan is not None:
            store.put("initial_plan", redactor.value(initial_plan.model_dump(mode="json")))
        if request.mode == "live" and settings:
            store.put("model_identity", model_identity(settings))
        if corpus and corpus.pdf_index:
            store.put_many(_pdf_index_state(corpus))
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


def initialize_study(
    directory: Path, store: RunStore, request: Request, settings: Settings
) -> None:
    cleaned = Request.model_validate(redactor_for(settings).value(request.model_dump(mode="json")))
    if cleaned.paper_study != request.paper_study:
        raise ValueError("论文标识包含敏感信息，请核对输入")
    study = cleaned.paper_study
    assert study
    study = study.model_copy(
        update={
            "max_context_tokens": study.max_context_tokens or DEFAULT_STUDY_CONTEXT,
            "adaptive_revision": (study.adaptive_revision or 7) if study.adaptive else None,
        }
    )
    cleaned = cleaned.model_copy(update={"paper_study": study})
    store.put_many(
        {
            "thread_id": str(uuid4()),
            "model_identity": model_identity(settings),
            "request": cleaned.model_dump(mode="json"),
            "retriever": profile(cleaned.retrieval),
            **({"procedure_policy": PROCEDURE_CONTEXT_POLICY} if study.procedure_focus else {}),
            **inference_fields(cleaned.retrieval),
        }
    )
    write_json(directory / "request.json", cleaned.model_dump(mode="json"))


class ProcedurePolicyError(ValueError):
    def __init__(self) -> None:
        super().__init__(
            "原文选段策略已改变或无法核对，无法继续原研究。已生成的报告仍可查看，请用原件新建研究。"
        )


def check_procedure_policy(
    db: sqlite3.Connection, request: Request, manifest: dict[str, object]
) -> None:
    """Do not relabel existing scores or a paused writer under a new PDF policy."""
    state = dict(
        db.execute("SELECT key,value FROM state WHERE key IN ('procedure_policy','thread_id')")
    )
    recorded = state.get("procedure_policy")
    label = manifest.get("context_policy")
    # The retrieval version did not change when condition and table checks
    # were added. A previously planned run must also match its prompt policy.
    study = request.paper_study
    checks_conditions = bool(study and study.procedure_focus and not study.adaptive)
    if "condition_check" in manifest and (
        not checks_conditions or manifest["condition_check"] != CONDITION_CHECK_POLICY
    ):
        raise ProcedurePolicyError
    if not (request.paper_study and request.paper_study.procedure_focus):
        if recorded is not None or (isinstance(label, str) and label.startswith("pdf-procedure-")):
            raise ProcedurePolicyError
        return
    version = json.loads(recorded) if recorded is not None else None
    # A queue or acquisition-only run has no local scores or writer context
    # to mix. Only a matching pair of old acquisition labels may be upgraded.
    unplanned = (
        not db.execute("SELECT 1 FROM state WHERE key='ledger'").fetchone()
        and not db.execute(
            "SELECT 1 FROM operations WHERE category IN ('local','model') LIMIT 1"
        ).fetchone()
        and not db.execute("SELECT 1 FROM events WHERE dedupe='plan:1'").fetchone()
    )
    if checks_conditions and "condition_check" not in manifest and not unplanned:
        raise ProcedurePolicyError
    unscored = manifest.get("retrieval") in (None, "paper_study") and unplanned
    if (
        unscored
        and manifest.get("retrieval") == "paper_study"
        and isinstance(label, str)
        and label.startswith("pdf-procedure-")
    ):
        if not request.library_ids and version == label:
            return
        # The first attachment updates its state atomically, then starts the
        # graph. A crash between those steps leaves the old acquisition manifest.
        if (
            request.library_ids
            and version == PROCEDURE_CONTEXT_POLICY
            and manifest.get("status") == "insufficient_evidence"
            and db.execute(
                "SELECT 1 FROM state WHERE key='study_revision' AND value='1'"
            ).fetchone()
            and db.execute(
                "SELECT 1 FROM state WHERE key='study_continuation_plan' AND value='null'"
            ).fetchone()
        ):
            return
    if recorded is not None and version != PROCEDURE_CONTEXT_POLICY:
        raise ProcedurePolicyError
    if "context_policy" in manifest:
        if label != PROCEDURE_CONTEXT_POLICY:
            raise ProcedurePolicyError
        # Old checkpoints carried the policy only in the active graph manifest.
        if recorded is None and (
            manifest.get("retrieval") != "library_pdf"
            or not manifest.get("thread_id")
            or manifest["thread_id"] != json.loads(state.get("thread_id") or "null")
        ):
            raise ProcedurePolicyError
        return
    # A missing label after planning must never imply the current version.
    if not unscored or (request.library_ids and recorded is None):
        raise ProcedurePolicyError


def _check_retrieval(
    store: RunStore,
    request: Request,
    manifest: dict[str, object],
    *,
    frozen_graph: bool = False,
) -> None:
    """Reject drift before lookup, continuation or a checkpointed graph run."""
    check_procedure_policy(store.db, request, manifest)
    if request.paper_study and not request.library_ids and manifest.get("status") == "queued":
        # The API's queued placeholder predates lookup and has no inference state.
        manifest = {}
    previous = json.loads(store.get("retriever") or "null")
    if previous is None and request.retrieval == "baseline":
        previous = profile("baseline")  # pre-9.2 and pre-index study checkpoints
    if previous != profile(request.retrieval) or manifest.get("retriever", previous) != previous:
        raise ValueError("检索策略或向量模型版本已改变，请新建研究")
    current = inference_fields(request.retrieval, frozen_graph=frozen_graph).get("inference")
    saved = store.get("inference")
    if current is not None and saved is None:
        raise ValueError("旧检查点未记录本机推理配置，无法核实，请保留原记录并新建研究")
    recorded = recorded_inference(
        request.retrieval, {"inference": json.loads(saved)} if saved is not None else {}
    )
    if recorded != current or (
        manifest and recorded_inference(request.retrieval, manifest) != recorded
    ):
        raise ValueError("本机推理配置已改变，请恢复原配置或新建研究")


def drive_study(
    directory: Path, store: RunStore, request: Request, settings: Settings, client: httpx.Client
) -> Run:
    previous = read_manifest(directory)
    _check_retrieval(store, request, previous)
    retrieval_models(request.retrieval, settings.embedding_model_dir, settings.reranker_model_dir)
    redactor = redactor_for(settings)
    trace = Trace(
        directory.name,
        directory / "events.jsonl",
        store,
        redactor=redactor,
        max_seconds=request.max_active_seconds,
    )
    meta: dict[str, object] = {
        "run_id": directory.name,
        "status": "running",
        "mode": "live",
        "model": settings.llm_model,
        "retrieval": "paper_study",
        "retriever": profile(request.retrieval),
        **inference_fields(request.retrieval),
    }
    if request.paper_study and request.paper_study.procedure_focus:
        store.put("procedure_policy", PROCEDURE_CONTEXT_POLICY)
        meta["context_policy"] = PROCEDURE_CONTEXT_POLICY
    write_json(directory / "manifest.json", meta)
    trace.emit("input", "paper_study_started", "开始获取指定论文的原文", once="paper-study")
    with heartbeat(store, trace.started):
        papers, corpus = prepare_study(request, settings, client, store, trace)
    study_papers = STUDY_RESULTS.dump_python(papers, mode="json")
    store.put("study_papers", study_papers)
    if corpus is None:
        reason: StopReason = "insufficient_evidence"
        if store.cancelled():
            reason = "cancelled"
        elif store.active_seconds() >= request.max_active_seconds:
            reason = "time_budget"
        report = Report(
            title="指定论文全文研究",
            question=request.question,
            mode="live",
            status="insufficient_evidence",
            stop_reason=reason,
            study_papers=papers,
        )
        state: State = {"report": report, "plans": (), "results": {}, "reviews": ()}
        ledger = Ledger()
        final = publication_metadata(meta, report, ledger, None, "PaperStudy", (), False)
        export(
            directory,
            final,
            trace,
            artifacts(store, state, ledger, paper=False, seconds=store.active_seconds()),
        )
        return Run(directory.name, directory, report)

    corpus = _clean_corpus(corpus, redactor)
    corpus = corpus.with_retrieval(
        request.retrieval, settings.embedding_model_dir, settings.reranker_model_dir, study=True
    )
    assert corpus.pdf_index
    request = request.model_copy(update={"library_ids": tuple(corpus.pdf_index.versions)})
    store.put_many(
        {
            **_pdf_index_state(corpus),
            "retriever": profile(request.retrieval),
            "request": request.model_dump(mode="json"),
        }
    )
    return drive(
        directory,
        store,
        request,
        corpus=corpus,
        settings=settings,
        client=client,
        redactor=redactor,
    )


def continue_study(
    directory: Path,
    settings: Settings,
    client: httpx.Client,
    choices: dict[str, str],
    *,
    authorized_request: Request | None = None,
    recheck: Callable[[Path, Report, tuple[Plan, ...]], tuple[StudyCandidate, ...]] | None = None,
) -> Run:
    with exclusive_run(directory), closing(RunStore(directory / "run.sqlite3")) as store:
        manifest = read_manifest(directory)
        if "report" not in manifest:
            raise ValueError("研究尚未交付部分报告，请先恢复原运行")
        request = recovery_request(directory, store.db, authorized_request)
        check_recovery_limits(request, settings)
        report = Report.model_validate_json((directory / "report.json").read_bytes())
        if not request.paper_study or not any(p.status == "missing" for p in report.study_papers):
            raise ValueError("该报告没有待补入的指定论文")
        if (
            report.question != request.question
            or report.mode != request.mode
            or tuple(p.identifier for p in report.study_papers) != request.paper_study.identifiers
            or report.study_papers != STUDY_RESULTS.validate_json(store.get("study_papers") or "[]")
        ):
            raise ValueError("已交付的论文清单与检查点不一致，请核对原研究")
        settings.check_mode("live")
        if json.loads(store.get("model_identity") or "null") != model_identity(settings):
            raise ValueError("继续研究需沿用原模型和服务地址")
        if store.has_unconfirmed_models():
            raise ValueError("原任务有结果未确认的模型请求，已保留现有报告")
        _check_retrieval(store, request, manifest)

        plans = PLANS.validate_json((directory / "plan_versions.json").read_bytes())
        remaining = request.max_tools - store.count("local") - store.count("tool")
        if (
            remaining <= 0
            or len(plans) >= request.max_rounds
            or request.max_model_calls - store.count("model") < (3 if plans else 4)
            or store.active_seconds() >= request.max_active_seconds
        ):
            raise ValueError("原任务的剩余预算不足以继续全文研究")

        library = Library(settings.researchos_data_dir)
        reviewed = recheck(directory, report, plans) if recheck else None
        papers, added = continuation_sources(
            report.study_papers, library, choices, reviewed=reviewed
        )
        versions = {
            paper.library_id: paper.sha256
            for paper in papers
            if paper.status in ("local", "downloaded") and paper.library_id and paper.sha256
        }
        redactor = redactor_for(settings)
        original_titles: dict[str, str] = {}
        tables: list[Fixture] = []
        try:
            if request.library_ids:
                _, original_titles, tables = _restore_pdf_corpus(
                    library, request.library_ids, store, redactor, manifest
                )
            fresh = library.corpus(tuple(versions), table_papers=added)
            corpus = LocalCorpus([*tables, *fresh.documents]) if tables else fresh
        except PaperMissing:
            raise ValueError("研究所需的 PDF 已移除，请恢复相同版本后继续") from None
        if not corpus.pdf_index or corpus.pdf_index.versions != versions:
            raise ValueError("确认的 PDF 已变化，请重新检查原文版本")
        if reviewed is not None and any(
            corpus.pdf_index.titles[row.library_id] != row.title
            for row in reviewed
            if row.library_id in added
        ):
            raise ValueError("已确认的论文标题已变化，请刷新后重新选择")
        corpus = _clean_corpus(corpus, redactor, corpus.pdf_index.titles | original_titles)
        corpus = corpus.with_retrieval(
            request.retrieval, settings.embedding_model_dir, settings.reranker_model_dir, study=True
        )

        revision = int(store.get("study_revision") or "0") + 1
        plan = None
        if plans:
            # Use the existing research questions and terms to read only the newly added works.
            queries = {
                (
                    task.query.signature
                    if request.retrieval in ("baseline", "bm25")
                    else query_signature(request, task.query)
                ): task
                for item in reversed(plans)
                for task in item.tasks
            }
            tasks = tuple(queries.values())[: min(4, remaining)]
            plan = Plan(
                version=len(plans) + 1,
                tasks=tuple(
                    task.model_copy(
                        update={
                            "id": f"study-{revision}-{i}",
                            "depends_on": (),
                            "library_ids": added,
                        }
                    )
                    for i, task in enumerate(tasks, 1)
                ),
            )
        request = request.model_copy(update={"library_ids": tuple(versions)})
        approval = json.loads(store.get("approval_decision") or "null")
        waited = float(store.get("study_approval_wait") or 0)
        if approval:
            waited += float(approval["wait_seconds"])
        store.put_many(
            {
                "request": request.model_dump(mode="json"),
                "study_revision": revision,
                "study_continuation_plan": plan.model_dump(mode="json") if plan else None,
                "study_prior_report": report.model_dump(mode="json"),
                "study_papers": STUDY_RESULTS.dump_python(papers, mode="json"),
                **(
                    {"procedure_policy": PROCEDURE_CONTEXT_POLICY}
                    if request.paper_study and request.paper_study.procedure_focus
                    else {}
                ),
                **_pdf_index_state(corpus),
                "retriever": profile(request.retrieval),
                "cancelled": False,
                "study_approval_wait": waited,
            },
            clear=("approval_decision", "paused_at"),
        )
        return drive(
            directory,
            store,
            request,
            corpus=corpus,
            settings=settings,
            client=client,
            redactor=redactor,
            resuming=True,
        )


def _legacy_pdf_matches(corpus: LocalCorpus, store: RunStore) -> bool:
    # Before the full index was pinned we can only check the recorded candidates
    # and pages. Never promote that partial evidence to a full index fingerprint.
    assert corpus.pdf_index
    spans = corpus.pdf_index.passages
    ids = {p.evidence_id for p in spans}
    windows = {(p.doc.id, p.start, p.end): p for p in spans}
    for raw in store.local_results():
        previous = LOCAL_RESULT.validate_json(raw)
        if isinstance(previous, InterruptedSearch):
            continue
        if isinstance(previous, RankedSearch):
            if not ids.issuperset(previous.ranking.candidate_ids):
                return False
            hits = previous.hits
        else:
            hits = previous
        for hit in hits:
            end = hit.end if hit.end is not None else len(hit.document.text)
            span = windows.get((hit.document.id, hit.start, end))
            if not span or span.doc != hit.document or span.section != hit.section:
                return False
    return True


def _check_pdf_index(corpus: LocalCorpus, store: RunStore, manifest: dict[str, object]) -> None:
    saved = store.get("pdf_index_sha256")
    try:
        if saved is None:
            if "pdf_index_sha256" not in manifest and _legacy_pdf_matches(corpus, store):
                return
        else:
            current = corpus.pdf_index_fingerprint()
            # A crash before drive() can leave only the initial queue stub.
            pinned = manifest.get("pdf_index_sha256")
            if "pdf_index_sha256" not in manifest and (
                not manifest
                or manifest.get("status") == "queued"
                or manifest.get("retrieval") == "paper_study"
            ):
                pinned = current
            if json.loads(saved) == current == pinned:
                return
    except ValueError:
        pass  # Never expose private passages from a malformed cache in API errors.
    raise ValueError("PDF 分页、片段或检查点与原研究不一致，请核对原记录或新建研究")


def _restore_pdf_corpus(
    library: Library,
    paper_ids: tuple[str, ...],
    store: RunStore,
    redactor: Redactor,
    manifest: dict[str, object],
) -> tuple[LocalCorpus, dict[str, str], list[Fixture]]:
    versions = json.loads(store.get("pdf_versions") or "{}")
    titles = json.loads(store.get("pdf_titles") or "{}")
    corpus = library.corpus(paper_ids)
    tables = _saved_pdf_tables(store, versions)
    if tables:
        corpus = LocalCorpus([*corpus.documents, *tables])
    if not corpus.pdf_index or corpus.pdf_index.versions != versions:
        raise ValueError("所选 PDF 已更换，请使用当前文件新建研究")
    if (
        not isinstance(titles, dict)
        or titles.keys() != corpus.pdf_index.titles.keys()
        or not all(isinstance(title, str) and title.strip() for title in titles.values())
    ):
        raise ValueError("PDF 标题记录与原研究不一致，请核对原记录或新建研究")
    corpus = _clean_corpus(corpus, redactor, titles)
    _check_pdf_index(corpus, store, manifest)
    return corpus, titles, tables


def resume_run(
    run_id: str,
    runs_dir: Path,
    settings: Settings,
    *,
    decision: Decision | None = None,
    client: httpx.Client | None = None,
    authorized_topic: Request | Literal[False] | None = None,
    authorized_request: Request | None = None,
) -> Run:
    directory = run_directory(runs_dir, run_id)
    database = directory / "run.sqlite3"
    if not database.is_file():
        raise ValueError("该运行创建于持久化功能之前，没有可恢复检查点")
    with exclusive_run(directory), closing(RunStore(database)) as store:
        saved = store.get("request")
        if not saved:
            raise ValueError("运行尚未保存输入，无法恢复")
        # Bind mode, permissions and limits under the same lock as the approval.
        request = recovery_request(directory, store.db, authorized_request)
        # Older task runners used the topic-specific binding.
        if authorized_topic is not None and (request.topic_study or authorized_topic):
            if request != authorized_topic:
                raise ValueError("主题研究的请求已变化，请重新核对资料来源和预算")
        recorded = json.loads(store.get("approval_decision") or "null")
        if recorded is not None and decision and decision != recorded["value"]:
            raise ValueError("审批已提交，不能改写之前的决定")
        manifest = read_manifest(directory)
        study_revision = int(store.get("study_revision") or "0")
        pending_study = study_revision != manifest.get("study_revision", 0)
        if manifest and "report" in manifest and not pending_study:
            if decision and recorded is None:
                raise ValueError("已完成的运行没有待处理审批")
            return Run(
                directory.name,
                directory,
                Report.model_validate_json((directory / "report.json").read_bytes()),
            )
        if request.topic_study and manifest and manifest.get("topic_policy") != TOPIC_POLICY:
            raise ValueError("主题检索策略已改变，请保留原记录并新建研究")
        if not store.cancelled():
            check_recovery_limits(request, settings)
        settings.check_mode(request.mode)
        if request.mode == "live" and json.loads(
            store.get("model_identity") or "null"
        ) != model_identity(settings):
            raise ValueError("恢复需沿用原模型和服务地址")
        if request.paper_study and not request.library_ids:
            if decision:
                raise ValueError("当前运行没有待处理审批")
            store.recover_pending()
            if client is not None:
                return drive_study(directory, store, request, settings, client)
            with httpx.Client(follow_redirects=False, trust_env=False) as transport:
                return drive_study(directory, store, request, settings, transport)
        local = store.get("corpus")
        corpus = LocalCorpus(FIXTURES.validate_json(local)) if local else None
        if request.library_ids:
            try:
                corpus, _, _ = _restore_pdf_corpus(
                    Library(settings.researchos_data_dir),
                    request.library_ids,
                    store,
                    redactor_for(settings),
                    {} if pending_study else manifest,
                )
            except PaperMissing:
                raise ValueError("所选 PDF 已移除，无法继续研究") from None
        if request.retrieval != "baseline" and not (corpus and corpus.is_paper):
            raise ValueError("检查点缺少原论文语料，无法核实检索配置，请新建研究")
        if corpus and corpus.is_paper:
            _check_retrieval(store, request, manifest, frozen_graph=not corpus.pdf_index)
            corpus = corpus.with_retrieval(
                request.retrieval,
                settings.embedding_model_dir,
                settings.reranker_model_dir,
                study=bool(request.paper_study),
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
                memory=None
                if request.library_ids or (request.topic_study and not request.remember)
                else memory_for(settings),
                redactor=redactor_for(settings),
                resuming=True,
                decision=decision,
            )


def _unconfirmed_verify(store: RunStore) -> bool:
    for raw in reversed(store.events()):
        event = json.loads(raw)
        if event["event_type"] in ("report_drafted", "semantic_reviewed"):
            break
        if event["event_type"] == "semantic_review_unavailable":
            return bool(event["public_summary"] == "unknown_operation")
    return False


def _row_context(
    corpus: LocalCorpus, settings: Settings, trace: Trace, store: RunStore
) -> RowContext:
    def read(paper_id: str, version: str) -> bytes | None:
        try:
            return Library(settings.researchos_data_dir).pdf(paper_id, version)[1]
        except (PaperMissing, ValueError, OSError, sqlite3.Error):
            # Never use a replacement PDF to annotate a pinned excerpt.
            return None

    def check() -> None:
        if store.cancelled():
            raise ModelError("cancelled")
        if monotonic() >= trace.deadline:
            raise ModelError("time_budget")

    return RowContext(corpus.documents, read, check=check)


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
                max_context_tokens=request.paper_study.max_context_tokens
                if request.paper_study
                else None,
                critic_output_tokens=2400
                if request.paper_study and request.paper_study.adaptive_at_least(6)
                else 1600,
            )
            if request.topic_study:
                if corpus is not None:
                    raise ValueError("主题研究不能使用冻结语料或本机全文")
                tool_names = request.paper_sources or PAPER_TOOLS
                selected = policy = TopicAdapter(
                    chat,
                    ledger.sources,
                    tuple(json.loads(store.get("memory_hints") or "[]")),
                    request,
                    preferred,
                )
            elif request.library_ids:
                if not corpus or not corpus.pdf_index:
                    raise ValueError("全文索引不可用，无法启动研究")
                pdf_request = request
                if request.paper_study:
                    pdf_request = request.model_copy(
                        update={"max_tools": request.max_tools - store.count("tool")}
                    )
                selected = LibraryAdapter(
                    chat,
                    ledger.sources,
                    pdf_request,
                    corpus.pdf_index.titles,
                    has_tables=bool(corpus.pdf_tables),
                )
                if selected.procedure_focus and not selected.adaptive:
                    selected.row_context = _row_context(corpus, settings, trace, store)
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
    meta: dict[str, object] = {
        "run_id": run_id,
        "thread_id": thread,
        "mode": request.mode,
        "model": chat.model if chat else None,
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
    if request.topic_study:
        meta["topic_policy"] = TOPIC_POLICY
    if request.paper_study:
        meta["library_count"] = len(request.library_ids or ())
        if request.paper_study.procedure_focus:
            if store.get("procedure_policy") is None:
                store.put("procedure_policy", PROCEDURE_CONTEXT_POLICY)
            meta["context_policy"] = PROCEDURE_CONTEXT_POLICY
            if not request.paper_study.adaptive:
                meta["condition_check"] = CONDITION_CHECK_POLICY
        if request.paper_study.adaptive:
            revision = request.paper_study.adaptive_revision or 1
            meta["study_policy"] = f"pdf-adaptive-v{revision}"
        if corpus and corpus.pdf_index:
            meta["study_source_titles"] = corpus.pdf_index.titles
        study_revision = int(store.get("study_revision") or "0")
        if study_revision:
            meta["study_revision"] = study_revision
    else:
        study_revision = 0
    if corpus and corpus.is_paper:
        meta["retriever"] = profile(request.retrieval)
        if corpus.pdf_index and (pin := store.get("pdf_index_sha256")) is not None:
            meta["pdf_index_sha256"] = json.loads(pin)
        if corpus.pdf_index and (budget := store.get("pdf_budget_sha256")) is not None:
            meta["pdf_budget_sha256"] = json.loads(budget)
        if saved_inference := store.get("inference"):
            meta["inference"] = json.loads(saved_inference)
    checkpoint_path = directory / "checkpoints.sqlite3"
    if not checkpoint_path.exists():
        store.put("worker_graph_version", 2)
    with tracing_context(enabled=False), checkpointer(checkpoint_path) as saver:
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
        graph = compile_workflow(
            workflow, saver, legacy_observe=store.get("worker_graph_version") is None
        )
        previous = graph.get_state(config, subgraphs=True) if resuming else None
        if previous and previous.created_at:
            prior = previous.values.get("request")
            if (
                request.paper_study
                and request.paper_study.procedure_focus
                and (not isinstance(prior, Request) or prior.paper_study != request.paper_study)
            ):
                raise ValueError("原文选段设置与图检查点不一致，无法恢复")
            if (request.topic_study or (isinstance(prior, Request) and prior.topic_study)) and (
                prior != request
            ):
                raise ValueError("主题研究的请求与图检查点不一致，无法恢复")
        if study_revision and (continuation := store.get("study_continuation_plan")) != "null":
            if continuation is None or previous is None:
                raise ValueError("继续研究的原运行检查点缺失")
            if previous.values.get("study_revision") != study_revision:
                plan = Plan.model_validate_json(continuation)
                previous_plans = tuple(previous.values["plans"])
                if previous.next or plan.version != len(previous_plans) + 1:
                    raise ValueError("继续研究的原计划和检查点不一致")
                graph.update_state(
                    config,
                    {
                        "request": request,
                        "plans": (*previous_plans, plan),
                        "study_revision": study_revision,
                        "stop_reason": None,
                        "invalid": {},
                        "repairs": 0,
                        "writer_error": None,
                        "comparison_issue": None,
                        "study_action": None,
                        "prior_verified": ReportDraft(),
                        "study_unresolved": (),
                        "prior_study_unresolved": (),
                    },
                    as_node="planner",
                )
                previous = graph.get_state(config, subgraphs=True)
            plan = Plan.model_validate_json(continuation)
            trace.emit(
                "planner",
                "plan_created",
                "沿用原研究问题，阅读补入的原文",
                details=plan.model_dump(mode="json"),
                once=f"plan:{plan.version}",
            )
        if study_revision:
            trace.emit(
                "input",
                "paper_study_continued",
                "已确认新原文，继续原研究",
                details={"revision": study_revision},
                once=f"study-continuation:{study_revision}",
            )
        payload: State | Command[str] | None = None
        # Earlier versions could continue after an unconfirmed plan, selection or review.
        # Do not consume an approval, replay a queued writer or change END.
        if (
            previous
            and previous.next
            in (("approval",), ("writer",), ("verify",), ("planner",), ("publish",))
            and previous.values.get("stop_reason") not in UNCONFIRMED_BEFORE_WRITING
            and (stage := workflow.unconfirmed_stage(cast(State, previous.values), restoring=True))
        ):
            graph.update_state(
                config,
                workflow.stop_before_writing(cast(State, previous.values), stage, legacy=True),
                as_node="critic",
            )
            previous = graph.get_state(config, subgraphs=True)
        elif previous and previous.interrupts:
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
                    "复用完整组的首轮中止记录"
                    if prefix.get("review_error") in UNCONFIRMED_BEFORE_WRITING
                    else "复用完整组的首轮计划、证据与审查",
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
            # An older checkpoint may have already scheduled a rewrite after
            # a verifier timeout. Re-route the saved verification, without
            # invoking the model or changing an already published report.
            if (
                previous
                and previous.next in (("writer",), ("agent",), ("publish",))
                and previous.values.get("invalid")
                and previous.values.get("stop_reason") != "verify_unconfirmed"
                and previous.values.get("stop_reason") not in UNCONFIRMED_BEFORE_WRITING
                and _unconfirmed_verify(store)
            ):
                graph.update_state(
                    config,
                    workflow.stop_unconfirmed_verify(previous.values["repairs"]),
                    as_node="verify",
                )
        else:
            trace.emit("input", "run_started", f"开始 {request.mode} 研究")
            if corpus and corpus.pdf_index:
                count = len(corpus.pdf_index.versions)
                pages = len({(d.pdf.paper_id, d.pdf.page) for d in corpus.documents if d.pdf})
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
                        **({"table_passages": len(corpus.pdf_tables)} if corpus.pdf_tables else {}),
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
    if request.paper_study:
        papers = STUDY_RESULTS.validate_json(store.get("study_papers") or "[]")
        missing = any(paper.status == "missing" for paper in papers)
        changes: dict[str, object] = {"study_papers": papers}
        if missing and report.status == "completed":
            changes.update(status="partial", stop_reason="incomplete_comparison")
        report = state["report"] = report.model_copy(update=changes)
    if request.remember and memory and request.strategy != "A3":
        remember_run(memory, request, state, run_id, redactor)
    final = publication_metadata(
        meta, report, ledger, corpus, type(selected).__name__, tool_names, chat is not None
    )
    seconds = store.active_seconds()
    rows = artifacts(store, state, ledger, paper=bool(corpus and corpus.is_paper), seconds=seconds)
    if "pdf_budget_sha256" in meta:
        # A temporary comparison library disappears on exit. Bind the exact graph
        # outputs before filesystem export so an interrupted save needs no model.
        bundle = dict(rows)
        store.put("pdf_terminal_export", pdf_receipt(store, bundle, final, store.events(), seconds))
        export(directory, final, trace, bundle.items())
    else:
        export(directory, final, trace, rows)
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


def publication_metadata(
    meta: dict[str, object],
    report: Report,
    ledger: Ledger,
    corpus: LocalCorpus | None,
    adapter: str,
    tool_names: tuple[str, ...],
    chat: bool,
) -> dict[str, object]:
    comparison = (
        adapter == LibraryAdapter.__name__
        and corpus
        and corpus.pdf_index
        and len(corpus.pdf_index.versions) > 1
    )
    return {
        **meta,
        "status": report.status,
        "stop_reason": report.stop_reason,
        "adapter": adapter,
        "tools": tool_names,
        **(
            {
                "context_policy": STUDY_CONTEXT_POLICY
                if meta.get("study_policy") == "pdf-adaptive-v4"
                else CONTEXT_POLICY
            }
            if comparison and "context_policy" not in meta
            else {}
        ),
        "prompt_version": meta["topic_policy"]
        if "topic_policy" in meta and chat
        else meta["study_policy"]
        if "study_policy" in meta and chat
        else COMPARISON_PROMPT_VERSION
        if comparison
        else PROMPT_VERSION
        if chat
        else None,
        "dataset_hash": corpus.fingerprint()
        if corpus is not None
        else digest(
            "\n".join(sorted(snapshot.content_hash for snapshot in ledger.snapshots.values()))
        ),
        "report": "report.md",
    }


def export(
    directory: Path, meta: dict[str, object], trace: Trace, rows: Iterable[tuple[str, str]]
) -> None:
    for name, content in rows:
        write_text(directory / name, content)
    finish_export(directory, meta, trace)


def finish_export(directory: Path, meta: dict[str, object], trace: Trace) -> None:
    trace.emit("publish", "artifacts_saved", "已保存报告、计划、证据和事件", once="exported")
    write_json(directory / "manifest.json", {**meta, "finished_at": datetime.now(UTC).isoformat()})


def read_manifest(directory: Path) -> dict[str, object]:
    file = directory / "manifest.json"
    try:
        return cast(dict[str, object], json.loads(retry_sharing_violation(file.read_bytes)))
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
