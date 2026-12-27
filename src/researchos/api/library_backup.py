"""Local archive transfer with explicit preview and no retained upload or database copy."""

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from tempfile import TemporaryFile
from typing import IO, Annotated

from fastapi import APIRouter, Header, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from researchos.persistence.library import Library
from researchos.persistence.library_backup import (
    MAX_ARCHIVE,
    Plan,
    backup_summary,
    restore_backup,
    write_backup,
)

_CHUNK = 256 * 1024
_TOO_LARGE = "备份文件不能超过 2 GiB。"


class BackupDownload(StreamingResponse):
    """Close the temporary stream even if a client disconnects before the first byte."""

    def __init__(self, stream: IO[bytes]) -> None:
        self.stream = stream
        now = datetime.now(UTC).strftime("%Y%m%d-%H%M%SZ")
        name = f"ResearchOS-library-{now}.zip"
        super().__init__(
            self.chunks(),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
                "Cache-Control": "private, no-store",
                "Content-Length": str(os.fstat(stream.fileno()).st_size),
            },
        )

    def chunks(self) -> Iterator[bytes]:
        while chunk := self.stream.read(_CHUNK):
            yield chunk

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.stream.close()


def download_backup(store: Library, revision: str | None) -> BackupDownload:
    if not revision:
        raise HTTPException(400, "请先预览论文库备份。")
    stream = TemporaryFile(mode="w+b")
    try:
        write_backup(store, stream, revision)
        return BackupDownload(stream)
    except BaseException:
        stream.close()
        raise


def backup_routes(store: Library) -> APIRouter:
    router = APIRouter()

    @router.get("/backup")
    def preview() -> dict[str, int | str]:
        return backup_summary(store)

    async def upload(
        request: Request, approval: str | None, *, conflict_titles: bool = False
    ) -> Plan:
        if request.headers.get("content-type", "").split(";")[0].lower() != "application/zip":
            raise HTTPException(415, "请选择 ResearchOS 论文库备份 ZIP。")
        size = request.headers.get("content-length")
        if size and (not size.isdecimal() or len(size) > 10 or int(size) > MAX_ARCHIVE):
            raise HTTPException(413, _TOO_LARGE)
        received = 0
        with TemporaryFile(mode="w+b") as stream:
            async for part in request.stream():
                received += len(part)
                if received > MAX_ARCHIVE:
                    raise HTTPException(413, _TOO_LARGE)
                await run_in_threadpool(stream.write, part)
            return await run_in_threadpool(
                restore_backup, store, stream, approval, conflict_titles=conflict_titles
            )

    @router.post("/restore/preview")
    async def inspect(request: Request, conflict_titles: bool = False) -> Plan:
        return await upload(request, None, conflict_titles=conflict_titles)

    @router.post("/restore")
    async def restore(
        request: Request,
        approval: Annotated[str, Header(alias="X-ResearchOS-Backup", pattern=r"^[a-f0-9]{64}$")],
    ) -> Plan:
        return await upload(request, approval)

    return router
