import asyncio
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from itertools import islice
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi import Request as HTTPRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.middleware.base import RequestResponseEndpoint

from researchos.api.conversation import conversation_routes
from researchos.api.jobs import BusyError, Jobs
from researchos.api.library import PDFVersions, library_routes, selected_pdfs
from researchos.api.preferences import ConnectionStore, Preferences, connection_routes
from researchos.api.views import (
    TERMINAL,
    events_after,
    evidence_view,
    recent_runs,
    run_header,
    run_status,
    run_view,
    user_run,
)
from researchos.config import (
    DEFAULT_DESKTOP_ROUNDS,
    DEFAULT_DESKTOP_SEARCHES,
    MAX_RESEARCH_ROUNDS,
    Mode,
    Settings,
)
from researchos.contracts import (
    Contract,
    LibraryIDs,
    PaperSort,
    PaperTool,
    Report,
    Request,
    ResearchOutput,
)
from researchos.persistence.library import Library
from researchos.persistence.memory import Memory, Scope
from researchos.publication_dates import DateRange, relative_publication_dates, validate_date_range
from researchos.service import Decision, cancel_run

LOCAL = frozenset({"localhost", "127.0.0.1", "::1"})
DESKTOP_HEADER = "x-researchos-desktop"
DESKTOP_COOKIE = "researchos_desktop"


class CreateRun(Contract):
    question: str = Field(min_length=1, max_length=4000)
    mode: Mode = "offline"
    max_tools: int | None = Field(None, ge=1, le=18)
    max_rounds: int | None = Field(None, ge=1, le=MAX_RESEARCH_ROUNDS)
    max_model_calls: int | None = Field(None, ge=1, le=24)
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


class ResumeRun(Contract):
    decision: Decision | None = None
    allow_external: bool = False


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

    @app.get("/api/config")
    def config() -> dict[str, object]:
        return {
            "mode": "live",
            "desktop": desktop_token is not None,
            "max_tools": settings.max_tool_calls,
            "max_rounds": settings.max_rounds,
            "max_model_calls": settings.max_model_calls,
            "max_estimated_tokens": settings.max_estimated_tokens,
            "default_rounds": DEFAULT_DESKTOP_ROUNDS,
            "round_limit": MAX_RESEARCH_ROUNDS,
            "default_tools": min(DEFAULT_DESKTOP_SEARCHES, settings.max_tool_calls),
        }

    @app.get("/api/runs")
    def list_runs(
        q: Annotated[str, Query(max_length=4000)] = "",
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> list[dict[str, object]]:
        items = []
        keys = ("run_id", "status", "mode", "question", "report_ready", "finished_at", "model")
        headers = (
            run_header(folder, jobs.active(folder.name))[0] for folder in recent_runs(runs_dir)
        )
        matches = (
            view
            for view in headers
            if q.strip().casefold() in str(view.get("question", "")).casefold()
        )
        for view in islice(matches, offset, offset + limit):
            items.append({key: view.get(key) for key in keys})
        return items

    @app.post("/api/runs", status_code=202)
    def start(data: CreateRun) -> dict[str, str]:
        profile = preferences.current()
        current = preferences.settings(profile)
        mode: Mode = "offline" if data.mode == "offline" else "live"
        access(mode, data.allow_external, current)
        cap = min(data.max_model_calls or settings.max_model_calls, settings.max_model_calls)
        if mode == "live" and cap < 4:
            raise HTTPException(422, "模型研究至少需要 4 次模型请求额度")
        if data.pdf_versions and not data.library_ids:
            raise HTTPException(422, "请同时指定要研究的 PDF")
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
            corpus = selected_pdfs(
                Library(settings.researchos_data_dir), data.library_ids, data.pdf_versions
            )
            request = Request(
                question=data.question,
                mode="live",
                library_ids=data.library_ids,
                max_tools=min(data.max_tools or 8, settings.max_tool_calls),
                max_rounds=data.max_rounds or 3,
                max_model_calls=min(cap, 8) if data.max_model_calls is None else cap,
                require_approval=data.require_approval,
                report_language=data.report_language,
                max_estimated_tokens=settings.max_estimated_tokens,
                max_concurrency=settings.max_concurrency,
                max_active_seconds=settings.max_active_seconds,
            )
            directory = jobs.start(request, current, corpus=corpus)
            return {"run_id": directory.name, "status": "queued"}
        sources: tuple[PaperTool, ...] = ("search_arxiv",) if profile.arxiv_enabled else ()
        if profile.openalex_enabled:
            sources += ("search_openalex",)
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
        request = Request(
            question=data.question,
            mode=mode,
            output="literature" if data.mode == "papers" else data.output,
            paper_sources=selected_sources if mode == "live" else None,
            publication_years=years if mode == "live" else None,
            publication_dates=dates if mode == "live" else None,
            research_date=today if mode == "live" else None,
            paper_sort=sort,
            report_language=data.report_language,
            max_tools=data.max_tools
            or (
                min(DEFAULT_DESKTOP_SEARCHES, settings.max_tool_calls)
                if mode == "live"
                else settings.max_tool_calls
            ),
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
            raise HTTPException(500, "清理本地研究文件失败，请刷新历史记录") from None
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

    @app.post("/api/runs/{run_id}/resume", status_code=202)
    def resume(run_id: str, data: ResumeRun) -> dict[str, str]:
        directory = lookup(run_id)
        active = jobs.active(directory.name)
        view = run_view(directory, active)
        if active or view["status"] in ("running", "queued"):
            raise HTTPException(409, "运行已在队列中或正在执行")
        if view["report_ready"] or not (directory / "run.sqlite3").is_file():
            raise HTTPException(409, "该运行当前没有可恢复的检查点")
        saved = Request.model_validate_json((directory / "request.json").read_bytes())
        current = preferences.settings()
        access(saved.mode, data.allow_external, current)
        if view["status"] == "awaiting_approval" and not (
            data.decision or view["cancel_requested"]
        ):
            raise HTTPException(409, "需要选择批准或拒绝")
        try:
            jobs.resume(directory, data.decision, current)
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

    @app.get("/api/runs/{run_id}/report", response_model=None)
    def report(
        run_id: str,
        format: Annotated[str, Query(pattern=r"^(json|md)$")] = "json",
        download: bool = False,
    ) -> Report | FileResponse:
        directory = lookup(run_id)
        path = directory / f"report.{format}"
        if not path.is_file():
            raise HTTPException(409, "报告尚未生成")
        if format == "json" and not download:
            return Report.model_validate_json(path.read_bytes())
        return FileResponse(
            path,
            media_type="application/json" if format == "json" else "text/markdown",
            filename=f"researchos-{directory.name}.{format}",
        )

    @app.get("/api/runs/{run_id}/evidence/{identifier}")
    def evidence(run_id: str, identifier: str) -> dict[str, object]:
        try:
            return evidence_view(lookup(run_id), identifier)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from None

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
