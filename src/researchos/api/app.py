import asyncio
import mimetypes
import secrets
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from hashlib import sha256
from itertools import islice
from pathlib import Path
from sys import maxsize
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi import Request as HTTPRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.middleware.base import RequestResponseEndpoint

from researchos.api.conversation import conversation_routes
from researchos.api.evidence_coverage import EvidenceCoverage, evidence_coverage
from researchos.api.jobs import BusyError, Jobs
from researchos.api.library import PDFVersions, library_errors, library_routes, selected_pdfs
from researchos.api.preferences import (
    Connection,
    ConnectionRevision,
    ConnectionStore,
    Preferences,
    connection_routes,
)
from researchos.api.reading_history import HISTORY_ERRORS, ReadingHistory, reading_history
from researchos.api.study_confirmation import STUDY_ERRORS, may_attach_first_pdf, review_study
from researchos.api.submissions import SubmissionKey, Submissions
from researchos.api.supplement import Supplement, supplement_target
from researchos.api.views import (
    TERMINAL,
    HistorySource,
    HistoryStatus,
    _history_record,
    citation_export,
    events_after,
    evidence_view,
    history_items,
    run_status,
    run_view,
    select,
    user_run,
)
from researchos.config import (
    DEFAULT_DESKTOP_ROUNDS,
    DEFAULT_DESKTOP_SEARCHES,
    MAX_RESEARCH_ROUNDS,
    Mode,
    ModelBudget,
    RoundBudget,
    Settings,
    ToolBudget,
)
from researchos.contracts import (
    ComparisonPaper,
    Contract,
    LibraryID,
    LibraryIDs,
    PaperSort,
    PaperStudy,
    PaperTool,
    Report,
    Request,
    ResearchOutput,
    Retriever,
)
from researchos.paper_study import StudyCandidate
from researchos.persistence.library import Library
from researchos.persistence.memory import Memory, Scope
from researchos.persistence.run import RunLockedError
from researchos.persistence.usage import readonly_ledger
from researchos.publication_dates import DateRange, relative_publication_dates, validate_date_range
from researchos.recovery import check_recovery_limits, recovery_request
from researchos.service import (
    Decision,
    ProcedurePolicyError,
    cancel_run,
    check_procedure_policy,
    read_manifest,
    redactor_for,
)
from researchos.tools import embedding, reranker
from researchos.tools.local import LocalCorpus, retrieval_models
from researchos.topic_registry import ReadingSuggestion, read_registry, reading_suggestions

LOCAL = frozenset({"localhost", "127.0.0.1", "::1"})
DESKTOP_HEADER = "x-researchos-desktop"
DESKTOP_COOKIE = "researchos_desktop"


class ReadingList(Contract):
    run_id: str
    question: str
    suggestions: tuple[ReadingSuggestion, ...]
    other_candidates: tuple[ReadingSuggestion, ...] = ()


class CreateRun(Contract):
    question: str = Field(min_length=1, max_length=4000)
    mode: Mode = "offline"
    max_tools: ToolBudget | None = None
    max_rounds: RoundBudget | None = None
    max_model_calls: ModelBudget | None = None
    require_approval: bool = False
    allow_external: bool = False
    output: ResearchOutput = "report"
    paper_sources: tuple[PaperTool, ...] | None = Field(None, min_length=1, max_length=2)
    publication_years: (
        tuple[Annotated[int, Field(ge=1800, le=2100)], Annotated[int, Field(ge=1800, le=2100)]]
        | None
    ) = None
    publication_dates: DateRange | None = None
    paper_sort: PaperSort | None = None
    report_language: Literal["zh", "en"] = "zh"
    library_ids: LibraryIDs | None = None
    pdf_versions: PDFVersions | None = None
    library_titles: dict[LibraryID, Annotated[str, Field(min_length=1, max_length=500)]] | None = (
        Field(None, min_length=1, max_length=3)
    )
    retrieval: Retriever = "baseline"
    paper_study: PaperStudy | None = None
    topic_study: bool = Field(False, strict=True)


class ResumeRun(Contract):
    decision: Decision | None = None
    allow_external: bool = False


class ContinueStudy(Contract):
    allow_external: bool = False
    reviewed_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    choices: dict[LibraryID, Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]] = Field(
        default_factory=dict,
        max_length=3,
    )


def enabled_sources(profile: Connection) -> tuple[PaperTool, ...]:
    sources: tuple[PaperTool, ...] = ("search_arxiv",) if profile.arxiv_enabled else ()
    if profile.openalex_enabled:
        sources += ("search_openalex",)
    return sources


def local_hostname(authority: str) -> str | None:
    try:
        return urlsplit(f"//{authority}").hostname
    except ValueError:
        return None


def create_app(
    settings: Settings,
    runs_dir: Path,
    web_dir: Path | None = None,
    *,
    allowed_hosts: frozenset[str] = LOCAL,
    desktop_token: str | None = None,
    connection_store: ConnectionStore | None = None,
) -> FastAPI:
    runs_dir = runs_dir.resolve()
    jobs = Jobs(runs_dir)
    submissions = Submissions()
    preferences = Preferences(settings, connection_store)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await asyncio.to_thread(jobs.close)

    app = FastAPI(title="ResearchOS", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.include_router(connection_routes(preferences))

    @app.middleware("http")
    async def local_only(request: HTTPRequest, call_next: RequestResponseEndpoint) -> Response:
        host = request.headers.get("host", "")
        if local_hostname(host) not in allowed_hosts:
            return JSONResponse({"detail": "服务仅接受本地主机名"}, status_code=400)
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{host}":
            return JSONResponse({"detail": "仅允许同源访问"}, status_code=403)
        bootstrap = False
        if desktop_token is not None:
            token = desktop_token.encode()
            bootstrap = (
                request.method == "GET"
                and request.url.path == "/"
                and secrets.compare_digest(request.headers.get(DESKTOP_HEADER, "").encode(), token)
            )
            if not bootstrap and not secrets.compare_digest(
                request.cookies.get(DESKTOP_COOKIE, "").encode(), token
            ):
                return JSONResponse({"detail": "请从 ResearchOS 应用打开工作台"}, status_code=403)
        response = await call_next(request)
        if bootstrap and response.status_code == 200:
            response.set_cookie(
                DESKTOP_COOKIE, desktop_token or "", httponly=True, samesite="strict"
            )
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: HTTPRequest, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            {"detail": [{"loc": error["loc"], "msg": error["msg"]} for error in exc.errors()]},
            status_code=422,
        )

    def lookup(run_id: str) -> Path:
        try:
            return user_run(runs_dir, run_id)
        except (ValueError, OSError):
            raise HTTPException(404, "未找到运行") from None

    app.include_router(conversation_routes(lookup, preferences))
    app.include_router(library_routes(settings.researchos_data_dir, lookup, preferences))

    def access(mode: Mode, allow_external: bool, current: Settings) -> None:
        if mode != "offline" and not allow_external:
            raise HTTPException(400, "联网运行需要确认发送研究问题和检索词")
        try:
            current.check_mode(mode)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/activity")
    def activity() -> Response:
        return JSONResponse(
            {"pending_runs": jobs.pending_count()}, headers={"Cache-Control": "no-store"}
        )

    @app.get("/api/config")
    def config() -> dict[str, object]:
        modes = ["baseline"]
        if embedding.available(settings.embedding_model_dir):
            modes.extend(["embedding", "rrf"])
            if reranker.available(settings.reranker_model_dir):
                modes.append("rerank")
        return {
            "mode": "live",
            "desktop": desktop_token is not None,
            "retrieval_modes": modes,
            "max_tools": settings.max_tool_calls,
            "max_rounds": settings.max_rounds,
            "max_model_calls": settings.max_model_calls,
            "max_estimated_tokens": settings.max_estimated_tokens,
            "default_rounds": DEFAULT_DESKTOP_ROUNDS,
            "round_limit": MAX_RESEARCH_ROUNDS,
            "default_tools": min(DEFAULT_DESKTOP_SEARCHES, settings.max_tool_calls),
        }

    def check_retriever(mode: Retriever, current: Settings) -> None:
        try:
            retrieval_models(mode, current.embedding_model_dir, current.reranker_model_dir)
        except embedding.EmbeddingError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/runs")
    def list_runs(
        q: Annotated[str, Query(max_length=4000)] = "",
        status: HistoryStatus | None = None,
        source: HistorySource | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> list[dict[str, object]]:
        if offset > maxsize - limit:
            return []
        matches = history_items(
            runs_dir, jobs.active, redactor_for(preferences.settings()), q, status, source
        )
        return list(islice(matches, offset, offset + limit))

    @app.get("/api/submission")
    def receipt(submission: SubmissionKey = None) -> Response:
        if not submission:
            raise HTTPException(400, "缺少提交编号")
        result = submissions.receipt(submission)
        if result["status"] == "accepted":
            try:
                user_run(runs_dir, result["run_id"])
            except (ValueError, OSError):
                result = {"status": "unavailable"}
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/runs", status_code=202)
    def start(
        data: CreateRun,
        connection_revision: ConnectionRevision = None,
        submission: SubmissionKey = None,
    ) -> dict[str, str]:
        return submissions.submit(
            submission, lambda: enqueue(data, connection_revision=connection_revision)
        )

    @app.post(
        "/api/runs/{run_id}/supplement", status_code=202, dependencies=[Depends(library_errors)]
    )
    def supplement(
        run_id: str,
        data: Supplement,
        connection_revision: ConnectionRevision = None,
        submission: SubmissionKey = None,
    ) -> dict[str, str]:
        return submissions.submit(
            submission, lambda: add_supplement(run_id, data, connection_revision)
        )

    def add_supplement(
        run_id: str, data: Supplement, connection_revision: str | None
    ) -> dict[str, str]:
        directory = lookup(run_id)
        if jobs.active(directory.name):
            raise HTTPException(409, "请等待原研究结束后再补查")
        parent, target = supplement_target(directory, data)
        return enqueue(
            CreateRun(
                question=data.question(parent.question),
                mode="live",
                library_ids=(data.library_id,),
                pdf_versions={data.library_id: target.sha256},
                retrieval=parent.retrieval,
                report_language=parent.report_language,
                require_approval=parent.require_approval,
                allow_external=data.allow_external,
                max_model_calls=4,
                max_tools=2,
                max_rounds=1,
            ),
            connection_revision=connection_revision,
            origin=(directory.name, target),
        )

    def enqueue(
        data: CreateRun,
        *,
        connection_revision: str | None,
        origin: tuple[str, ComparisonPaper] | None = None,
    ) -> dict[str, str]:
        if data.topic_study and (
            data.mode != "live"
            or data.output != "report"
            or data.library_ids
            or data.paper_study
            or origin
        ):
            raise HTTPException(422, "主题研究只能用于联网研究报告，请单独选择资料范围")
        mode: Mode = "offline" if data.mode == "offline" else "live"
        # Use the same checked snapshot for the model, credentials and paper sources.
        profile = preferences.current(revision=connection_revision if mode != "offline" else None)
        current = preferences.settings(profile)
        access(mode, data.allow_external, current)
        cap = min(data.max_model_calls or settings.max_model_calls, settings.max_model_calls)
        if mode == "live" and cap < 4:
            raise HTTPException(422, "模型研究至少需要 4 次模型请求额度")
        if (data.pdf_versions or data.library_titles) and not data.library_ids:
            raise HTTPException(422, "请同时指定要研究的 PDF")
        if data.retrieval != "baseline" and not (data.library_ids or data.paper_study):
            raise HTTPException(422, "请选择全文 PDF 或指定论文后使用检索策略")
        sources = enabled_sources(profile)
        if data.paper_study:
            if (
                data.mode != "live"
                or data.output != "report"
                or data.library_ids
                or data.paper_sources
                or data.publication_dates
                or data.publication_years
                or data.paper_sort
            ):
                raise HTTPException(422, "指定论文研究使用全文报告和单独的资料范围")
            if not set(data.paper_study.sources) <= set(sources):
                raise HTTPException(422, "请选择已启用的资料来源")
            check_retriever(data.retrieval, current)
            request = Request(
                question=data.question,
                mode="live",
                paper_study=data.paper_study,
                retrieval=data.retrieval,
                report_language=data.report_language,
                max_tools=min(data.max_tools or DEFAULT_DESKTOP_SEARCHES, settings.max_tool_calls),
                max_rounds=data.max_rounds or DEFAULT_DESKTOP_ROUNDS,
                max_model_calls=cap,
                require_approval=data.require_approval,
                max_estimated_tokens=settings.max_estimated_tokens,
                max_concurrency=settings.max_concurrency,
                max_active_seconds=settings.max_active_seconds,
            )
            directory = jobs.start(request, current)
            return {"run_id": directory.name, "status": "queued"}
        if data.library_ids:
            if (
                data.mode != "live"
                or data.output != "report"
                or data.paper_sources
                or data.publication_dates
                or data.publication_years
                or data.paper_sort
            ):
                raise HTTPException(422, "所选 PDF 仅支持全文研究，不可混用外部检索条件")
            titles = data.library_titles
            if titles is not None and titles.keys() != set(data.library_ids):
                raise HTTPException(409, "确认的论文与所选 PDF 不一致，请重新确认")
            library = Library(settings.researchos_data_dir)
            if origin:
                # Verify the bytes even on a parsed-page cache hit. A replacement may
                # itself be unreadable, so check the digest before extracting text.
                library.pdf(origin[1].library_id, origin[1].sha256)
            corpus = selected_pdfs(library, data.library_ids, data.pdf_versions)
            # The file hash survives a rename. Check the same frozen corpus that
            # jobs.start receives, without re-reading the library or storing another copy.
            if titles is not None and (
                corpus.pdf_index is None or corpus.pdf_index.titles != titles
            ):
                raise HTTPException(409, "论文标题已变化，请刷新论文库并重新确认所选论文")
            if origin:
                # Only the title shown in the confirmation dialog was approved for sending.
                title = origin[1].title
                if any(doc.title != title for doc in corpus.documents):
                    corpus = LocalCorpus(
                        [doc.model_copy(update={"title": title}) for doc in corpus.documents]
                    )
            check_retriever(data.retrieval, current)
            request = Request(
                question=data.question,
                mode="live",
                library_ids=data.library_ids,
                parent_run_id=origin[0] if origin else None,
                retrieval=data.retrieval,
                max_tools=min(data.max_tools or 8, settings.max_tool_calls),
                max_rounds=data.max_rounds or min(3, settings.max_rounds),
                max_model_calls=min(cap, 8) if data.max_model_calls is None else cap,
                require_approval=data.require_approval,
                report_language=data.report_language,
                max_estimated_tokens=settings.max_estimated_tokens,
                max_concurrency=settings.max_concurrency,
                max_active_seconds=settings.max_active_seconds,
            )
            directory = jobs.start(request, current, corpus=corpus)
            return {"run_id": directory.name, "status": "queued"}
        selected_sources = data.paper_sources or sources
        if mode == "live" and not selected_sources:
            raise HTTPException(422, "请在设置中启用至少一个资料来源")
        if not set(selected_sources) <= set(sources) or len(set(selected_sources)) != len(
            selected_sources
        ):
            raise HTTPException(422, "请选择已启用的资料来源")
        years = data.publication_years
        if years and years[0] > years[1]:
            raise HTTPException(422, "起始年份必须早于或等于结束年份")
        today = date.today()
        dates = data.publication_dates
        if dates:
            try:
                validate_date_range(dates)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            years = None
        elif years is None and mode == "live":
            dates = relative_publication_dates(data.question, today)
        recent = dates is not None or any(
            term in data.question.casefold()
            for term in ("最近", "近期", "最新", "recent", "latest")
        )
        popular = any(
            term in data.question.casefold()
            for term in ("很火", "热门", "热度", "popular", "most cited")
        )
        if recent and dates is None and years is None and mode == "live":
            years = (today.year - 1, today.year)
        sort = data.paper_sort or (
            "citations"
            if popular and "search_openalex" in selected_sources
            else ("recent" if recent else "relevance")
        )
        if data.topic_study and sort == "citations":
            if "search_openalex" not in selected_sources:
                raise HTTPException(422, "按引用次数排序的主题研究需要启用并选择 OpenAlex")
            selected_sources = ("search_openalex",)
        searches = data.max_tools or (
            min(DEFAULT_DESKTOP_SEARCHES, settings.max_tool_calls)
            if mode == "live"
            else settings.max_tool_calls
        )
        request = Request(
            question=data.question,
            mode=mode,
            output="literature" if data.mode == "papers" else data.output,
            topic_study=data.topic_study,
            paper_sources=selected_sources if mode == "live" else None,
            publication_years=years if mode == "live" else None,
            publication_dates=dates if mode == "live" else None,
            research_date=today if mode == "live" else None,
            paper_sort=sort,
            report_language=data.report_language,
            max_tools=min(searches, settings.max_tool_calls),
            max_rounds=data.max_rounds
            or (DEFAULT_DESKTOP_ROUNDS if mode == "live" else settings.max_rounds),
            max_model_calls=cap,
            require_approval=data.require_approval,
            max_estimated_tokens=settings.max_estimated_tokens,
            max_concurrency=settings.max_concurrency,
            max_active_seconds=settings.max_active_seconds,
        )
        directory = jobs.start(request, current)
        return {"run_id": directory.name, "status": "queued"}

    @app.get("/api/runs/{run_id}")
    def details(run_id: str) -> dict[str, object]:
        directory = lookup(run_id)
        return run_view(directory, jobs.active(directory.name))

    @app.get("/api/pending-deletions")
    def pending_deletions() -> Response:
        try:
            keys = jobs.pending_deletions()
        except OSError:
            raise HTTPException(500, "无法检查待清理的研究文件") from None
        return JSONResponse(keys, headers={"Cache-Control": "no-store"})

    @app.delete("/api/pending-deletions/{run_id}", status_code=204)
    def retry_deletion(run_id: str) -> Response:
        try:
            jobs.retry_deletion(run_id)
        except FileNotFoundError:
            raise HTTPException(404, "未找到待清理的文件，请刷新历史记录") from None
        except ValueError:
            raise HTTPException(409, "当前无法清理这项记录，请刷新后重试") from None
        except OSError:
            raise HTTPException(500, "本地文件仍未清理完成，请检查文件占用和权限") from None
        return Response(status_code=204)

    @app.delete("/api/runs/{run_id}", status_code=204)
    def delete(run_id: str) -> Response:
        directory = lookup(run_id)
        try:
            jobs.delete(directory)
        except FileNotFoundError:
            raise HTTPException(404, "未找到运行") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        except OSError:
            raise HTTPException(
                500, "清理未完成。请关闭此对话框，在研究历史中检查待清理文件。"
            ) from None
        return Response(status_code=204)

    @app.get("/api/runs/{run_id}/events")
    async def stream(
        request: HTTPRequest,
        run_id: str,
        last_event_id: Annotated[str | None, Header()] = None,
        after: Annotated[int, Query(ge=0)] = 0,
    ) -> StreamingResponse:
        directory = lookup(run_id)
        try:
            cursor = max(after, int(last_event_id or 0))
        except ValueError:
            raise HTTPException(400, "无效的 Last-Event-ID") from None

        async def feed() -> AsyncIterator[str]:
            current = cursor
            idle = 0
            while not await request.is_disconnected():
                if not directory.is_dir():
                    return
                for item in await asyncio.to_thread(events_after, directory, current):
                    current = item.event_id
                    yield f"id: {current}\ndata: {item.model_dump_json()}\n\n"
                status = await asyncio.to_thread(run_status, directory, jobs.active(directory.name))
                if status in TERMINAL:
                    # Include events committed between the first read and the terminal manifest.
                    for item in await asyncio.to_thread(events_after, directory, current):
                        current = item.event_id
                        yield f"id: {current}\ndata: {item.model_dump_json()}\n\n"
                    yield "event: settled\ndata: {}\n\n"
                    return
                idle += 1
                if idle % 40 == 0:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(0.25)

        return StreamingResponse(
            feed(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    def checked_checkpoint(directory: Path) -> Request:
        try:
            with readonly_ledger(directory) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                saved = recovery_request(directory, db)
                if saved.paper_study:
                    metadata = _history_record(directory / "manifest.json", directory.lstat())
                    check_procedure_policy(db, saved, metadata or {})
        except ProcedurePolicyError as exc:
            raise HTTPException(409, str(exc)) from None
        except (OSError, sqlite3.Error, ValueError):
            raise HTTPException(409, "研究请求与检查点不一致或不可用，无法继续") from None
        return saved

    def check_limits(saved: Request, current: Settings) -> None:
        try:
            check_recovery_limits(saved, current)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/runs/{run_id}/resume", status_code=202)
    def resume(
        run_id: str, data: ResumeRun, connection_revision: ConnectionRevision = None
    ) -> dict[str, str]:
        directory = lookup(run_id)
        active = jobs.active(directory.name)
        if active:
            raise HTTPException(409, "运行已在队列中或正在执行")
        saved = checked_checkpoint(directory)
        view = run_view(directory, active)
        if view["status"] in ("running", "queued"):
            raise HTTPException(409, "运行已在队列中或正在执行")
        if view["report_ready"] or not (directory / "run.sqlite3").is_file():
            raise HTTPException(409, "该运行当前没有可恢复的检查点")
        if view.get("topic_policy") and not saved.topic_study:
            raise HTTPException(409, "主题研究的请求与检查点不一致，无法恢复")
        profile = preferences.current(
            revision=connection_revision if saved.mode != "offline" else None
        )
        current = preferences.settings(profile)
        access(saved.mode, data.allow_external, current)
        if not view["cancel_requested"]:
            check_limits(saved, current)
            if not (view["status"] == "awaiting_approval" and data.decision == "deny"):
                # Resolved studies now only use the original pinned local PDFs.
                sources = saved.paper_sources or ()
                if saved.topic_study and not sources:
                    sources = ("search_arxiv", "search_openalex")
                if saved.paper_study and not saved.library_ids:
                    sources = saved.paper_study.sources
                if saved.mode != "offline" and not set(sources) <= set(enabled_sources(profile)):
                    raise HTTPException(409, "原研究的资料来源已停用，请核对设置后再恢复")
        check_retriever(saved.retrieval, current)
        if view["status"] == "awaiting_approval" and not (
            data.decision or view["cancel_requested"]
        ):
            raise HTTPException(409, "需要选择批准或拒绝")
        try:
            jobs.resume(directory, data.decision, current, authorized_request=saved)
        except FileNotFoundError:
            raise HTTPException(404, "未找到运行") from None
        except BusyError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"run_id": directory.name, "status": "queued"}

    @app.post("/api/runs/{run_id}/cancel", status_code=202)
    def cancel(run_id: str) -> dict[str, object]:
        directory = lookup(run_id)
        try:
            return cancel_run(runs_dir, directory.name)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/runs/{run_id}/reading-suggestions")
    def reading_list(run_id: str, response: Response) -> ReadingList:
        """Project local discoveries only. Never grant permission to fetch or generate."""
        directory = lookup(run_id)
        response.headers["Cache-Control"] = "no-store"
        try:
            manifest = read_manifest(directory)
            if (
                jobs.active(directory.name)
                or manifest.get("run_id") != directory.name
                or manifest.get("status") not in ("completed", "partial", "insufficient_evidence")
                or not manifest.get("topic_policy")
            ):
                raise HTTPException(409, "需要已交付的主题研究报告")
            saved = Request.model_validate_json((directory / "request.json").read_bytes())
            if not saved.topic_study or (saved.user_id, saved.project_id) != ("local", "default"):
                raise HTTPException(409, "当前工作台无法使用这份研究记录")
            registry = read_registry(directory)
            if registry.question != saved.question:
                raise ValueError("运行问题不一致")
            inventory = reading_suggestions(registry, include_remaining=True)
            return ReadingList(
                run_id=directory.name,
                question=saved.question,
                suggestions=inventory[:3],
                other_candidates=inventory[3:],
            )
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            raise HTTPException(409, "选读资料不完整或不一致，请检查原始研究记录") from None

    @app.get("/api/runs/{run_id}/reading-history")
    def previous_citations(run_id: str, response: Response) -> ReadingHistory:
        directory = lookup(run_id)
        response.headers["Cache-Control"] = "no-store"
        try:
            return reading_history(directory, jobs.active)
        except HISTORY_ERRORS:
            raise HTTPException(409, "无法核对同题归档，请检查本机研究记录并刷新") from None

    @app.get("/api/runs/{run_id}/study-sources")
    def local_study_sources(run_id: str, response: Response) -> tuple[StudyCandidate, ...]:
        directory = lookup(run_id)
        if jobs.active(directory.name) or not (directory / "report.json").is_file():
            raise HTTPException(409, "请等待研究报告生成")
        try:
            review = review_study(directory, Library(settings.researchos_data_dir))
        except STUDY_ERRORS:
            raise HTTPException(409, "无法核对原研究与指定论文，请检查原始归档") from None
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-ResearchOS-Study-Selection"] = review.stamp
        return review.candidates

    @app.get("/api/runs/{run_id}/previous-study-report")
    def previous_study_report(run_id: str) -> Response:
        rows = select(lookup(run_id), "SELECT value FROM state WHERE key='study_prior_report'")
        if not rows:
            raise HTTPException(404, "没有上一份研究报告")
        report = Report.model_validate_json(rows[0][0])
        return Response(
            report.model_dump_json(),
            media_type="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="previous-study-report.json"',
            },
        )

    @app.post("/api/runs/{run_id}/continue-study", status_code=202)
    def add_study_sources(
        run_id: str,
        data: ContinueStudy,
        connection_revision: ConnectionRevision = None,
        submission: SubmissionKey = None,
    ) -> dict[str, str]:
        def enqueue_continuation() -> dict[str, str]:
            directory = lookup(run_id)
            current = preferences.settings(revision=connection_revision)
            access("live", data.allow_external, current)
            saved = checked_checkpoint(directory)
            if not saved.paper_study:
                raise HTTPException(409, "仅指定论文研究可以补入原文")
            if not run_view(directory, jobs.active(directory.name))["report_ready"]:
                raise HTTPException(409, "请等待研究报告生成")
            check_limits(saved, current)
            check_retriever(saved.retrieval, current)
            try:
                review = review_study(directory, Library(current.researchos_data_dir))
                if review.publication.request != saved:
                    raise ValueError("原研究请求已变化")
                choices = review.confirm(data.choices, data.reviewed_sha256)
            except STUDY_ERRORS:
                raise HTTPException(409, "原研究或待补论文已变化，请刷新后重新确认") from None
            try:
                jobs.continue_study(
                    directory, current, choices, authorized_request=saved, review=review
                )
            except BusyError as exc:
                raise HTTPException(409, str(exc)) from None
            return {"run_id": directory.name, "status": "queued"}

        return submissions.submit(submission, enqueue_continuation)

    @app.get("/api/runs/{run_id}/report", response_model=None)
    def report(
        run_id: str,
        format: Annotated[str, Query(pattern=r"^(json|md)$")] = "json",
        download: bool = False,
    ) -> Response:
        directory = lookup(run_id)
        path = directory / f"report.{format}"
        if jobs.active(directory.name) or not path.is_file() or path.is_symlink():
            raise HTTPException(409, "报告尚未生成")
        attachment = download or format == "md"
        try:
            content, checked, interactive = citation_export(
                directory, format, attachment=attachment
            )
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            raise HTTPException(409, "报告结构或引用不一致，请检查原始运行记录") from None
        headers = {
            "Cache-Control": "no-store",
            "X-ResearchOS-Citations": "checked" if checked else "unverified-standalone",
        }
        if attachment:
            headers["Content-Disposition"] = (
                f'attachment; filename="researchos-{directory.name}.{format}"'
            )
        else:
            headers["X-ResearchOS-Report-Access"] = "interactive" if interactive else "read-only"
            if checked and not interactive and may_attach_first_pdf(directory, content):
                headers["X-ResearchOS-Report-Access"] = "continue-only"
            if interactive:
                headers["X-ResearchOS-Report-Digest"] = sha256(content).hexdigest()
            if desktop_token is not None:
                headers["X-ResearchOS-Native-Downloads"] = "1"
        return Response(
            content=content,
            media_type="application/json" if format == "json" else "text/markdown",
            headers=headers,
        )

    @app.get("/api/runs/{run_id}/evidence-coverage")
    def coverage(
        run_id: str,
        report_sha256: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")],
        response: Response,
    ) -> EvidenceCoverage:
        directory = lookup(run_id)
        if jobs.active(directory.name):
            raise HTTPException(409, "研究仍在进行，请在报告生成后重试")
        response.headers["Cache-Control"] = "no-store"
        try:
            return evidence_coverage(directory, report_sha256)
        except RunLockedError:
            raise HTTPException(409, "研究正在更新，请稍后重试") from None
        except (OSError, sqlite3.Error, LookupError, ValueError, TypeError, RecursionError):
            raise HTTPException(409, "无法核对当前报告与检索记录，请重新加载报告") from None

    @app.get("/api/runs/{run_id}/evidence/{identifier}")
    def evidence(
        run_id: str,
        identifier: str,
        response: Response,
        context: bool = False,
        report_sha256: Annotated[str | None, Header(alias="X-ResearchOS-Report-Digest")] = None,
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        try:
            directory = lookup(run_id)
            if report_sha256 and jobs.active(directory.name):
                report_sha256 = None
            return evidence_view(
                directory, identifier, context=context, report_sha256=report_sha256
            )
        except FileNotFoundError as exc:
            # A legacy archive may have only some of its JSONL files. Filesystem
            # exceptions include the local account and full path by default.
            message = "证据来源文件缺失，请检查原始运行记录" if exc.filename else str(exc)
            raise HTTPException(404, message) from None
        except OSError:
            raise HTTPException(409, "无法读取证据文件，请检查原始运行记录") from None
        except (ValueError, KeyError, TypeError):
            raise HTTPException(409, "证据记录不完整或格式不一致") from None

    @app.get("/api/memory")
    def memory() -> dict[str, object]:
        db = settings.researchos_data_dir / "memory.sqlite3"
        scope = Scope("local", "default")
        if not db.is_file():
            return {
                "automatic_reuse": settings.enable_long_term_memory,
                "preferences": {},
                "experiences": [],
            }
        store = Memory(db)
        return {
            "automatic_reuse": settings.enable_long_term_memory,
            "preferences": store.preferences(scope),
            "experiences": [item.model_dump(mode="json") for item in store.experiences(scope)],
        }

    @app.delete("/api/memory/{identifier}")
    def delete_memory(identifier: str) -> dict[str, bool]:
        db = settings.researchos_data_dir / "memory.sqlite3"
        try:
            return {
                "deleted": db.is_file() and Memory(db).delete(Scope("local", "default"), identifier)
            }
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    index = web_dir / "index.html" if web_dir else None
    if web_dir and index and index.is_file():
        # Some Windows registries map .mjs to text/plain, blocking the PDF.js module worker.
        mimetypes.add_type("text/javascript", ".mjs")
        app.mount("/assets", StaticFiles(directory=web_dir / "assets"), name="workbench-assets")

        @app.get("/", include_in_schema=False)
        def workbench() -> FileResponse:
            return FileResponse(
                index,
                headers={
                    "Content-Security-Policy": (
                        "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; "
                        "worker-src 'self'; font-src 'self' data: blob:; "
                        "img-src 'self' data: blob:; "
                        "connect-src 'self'; object-src 'none'; frame-ancestors 'none'"
                    ),
                },
            )

    else:

        @app.get("/", include_in_schema=False)
        def build_hint() -> JSONResponse:
            return JSONResponse(
                {"detail": "工作台尚未构建，请在 web/ 运行 npm ci 和 npm run build"}, 503
            )

    return app


def serve(host: str, port: int, settings: Settings, runs_dir: Path, web_dir: Path) -> None:
    import uvicorn

    if host not in LOCAL:
        raise ValueError("Phase 5 单用户工作台仅允许监听 127.0.0.1、localhost 或 ::1")
    if not 1 <= port <= 65535:
        raise ValueError("端口号需为 1–65535")
    uvicorn.run(create_app(settings, runs_dir, web_dir), host=host, port=port)
