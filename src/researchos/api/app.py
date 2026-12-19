import asyncio
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from itertools import chain, islice
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi import Request as HTTPRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.middleware.base import RequestResponseEndpoint

from researchos.api.jobs import BusyError, Jobs
from researchos.api.views import (
    TERMINAL,
    evaluation_paths,
    evaluation_view,
    events_after,
    evidence_view,
    recent_runs,
    run_header,
    run_status,
    run_view,
    user_run,
)
from researchos.config import Mode, Settings
from researchos.contracts import Contract, Report, Request
from researchos.persistence.memory import Memory, Scope
from researchos.service import Decision, cancel_run, read_manifest

LOCAL = frozenset({"localhost", "127.0.0.1", "::1"})
DESKTOP_HEADER = "x-researchos-desktop"
DESKTOP_COOKIE = "researchos_desktop"


class CreateRun(Contract):
    question: str = Field(min_length=1, max_length=4000)
    mode: Mode = "offline"
    max_tools: int | None = Field(None, ge=1, le=18)
    max_rounds: int | None = Field(None, ge=1, le=3)
    max_model_calls: int | None = Field(None, ge=1, le=24)
    require_approval: bool = False
    allow_external: bool = False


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
    bundled_evaluations: Path | None = None,
) -> FastAPI:
    runs_dir = runs_dir.resolve()
    evaluations = runs_dir / "evaluations"
    jobs = Jobs(runs_dir, settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await asyncio.to_thread(jobs.close)

    app = FastAPI(title="ResearchOS", lifespan=lifespan, docs_url=None, redoc_url=None)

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

    def access(mode: Mode, allow_external: bool) -> None:
        if mode != "offline" and not allow_external:
            raise HTTPException(400, "联网运行需要确认发送研究问题和检索词")
        try:
            settings.check_mode(mode)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/config")
    def config() -> dict[str, object]:
        return {
            "mode": "offline",
            "desktop": desktop_token is not None,
            "max_tools": settings.max_tool_calls,
            "max_rounds": settings.max_rounds,
            "max_model_calls": settings.max_model_calls,
            "max_estimated_tokens": settings.max_estimated_tokens,
        }

    @app.get("/api/runs")
    def list_runs() -> list[dict[str, object]]:
        items = []
        keys = ("run_id", "status", "mode", "question", "report_ready", "finished_at")
        for folder in islice(recent_runs(runs_dir), 20):
            view, _ = run_header(folder, jobs.active(folder.name))
            items.append({key: view.get(key) for key in keys})
        return items

    @app.post("/api/runs", status_code=202)
    def start(data: CreateRun) -> dict[str, str]:
        access(data.mode, data.allow_external)
        cap = data.max_model_calls or settings.max_model_calls
        if data.mode == "live" and cap < 4:
            raise HTTPException(422, "模型研究至少需要 4 次模型请求额度")
        request = Request(
            question=data.question,
            mode=data.mode,
            max_tools=data.max_tools or settings.max_tool_calls,
            max_rounds=data.max_rounds or settings.max_rounds,
            max_model_calls=cap,
            require_approval=data.require_approval,
            max_estimated_tokens=settings.max_estimated_tokens,
            max_concurrency=settings.max_concurrency,
            max_active_seconds=settings.max_active_seconds,
        )
        directory = jobs.start(request)
        return {"run_id": directory.name, "status": "queued"}

    @app.get("/api/runs/{run_id}")
    def details(run_id: str) -> dict[str, object]:
        directory = lookup(run_id)
        return run_view(directory, jobs.active(directory.name))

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
        access(saved.mode, data.allow_external)
        if view["status"] == "awaiting_approval" and not (
            data.decision or view["cancel_requested"]
        ):
            raise HTTPException(409, "需要选择批准或拒绝")
        try:
            jobs.resume(directory, data.decision)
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

    @app.get("/api/evaluations")
    def list_evaluations() -> list[dict[str, object]]:
        archive_roots = [evaluations]
        if bundled_evaluations is not None:
            archive_roots.append(bundled_evaluations)
        paths: dict[str, Path] = {}
        for directory in chain.from_iterable(map(evaluation_paths, archive_roots)):
            paths.setdefault(directory.name, directory)
        return [
            {
                "id": directory.name,
                **read_manifest(directory),
                "bundled": directory.parent != evaluations,
            }
            for directory in islice(paths.values(), 30)
        ]

    @app.get("/api/evaluations/{identifier}")
    def evaluation(identifier: str) -> dict[str, object]:
        try:
            return evaluation_view(evaluations, identifier)
        except FileNotFoundError:
            if bundled_evaluations is not None:
                try:
                    return evaluation_view(bundled_evaluations, identifier)
                except FileNotFoundError:
                    pass
            raise HTTPException(404, "未找到评测归档") from None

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
