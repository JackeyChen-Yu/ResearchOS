from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from shutil import rmtree
from threading import RLock
from uuid import uuid4

import httpx

from researchos.config import Settings
from researchos.contracts import Request
from researchos.persistence.run import RunStore, exclusive_run
from researchos.service import (
    Decision,
    execute,
    redactor_for,
    reserve_run_directory,
    resume_run,
)
from researchos.storage import write_json
from researchos.tools.local import LocalCorpus, default_corpus


class BusyError(ValueError):
    """The requested execution is already queued or running."""


class Jobs:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="researchos-web")
        self.lock = RLock()
        self.running: dict[str, Future[None]] = {}

    def active(self, run_id: str) -> bool:
        with self.lock:
            pending = self.running.get(run_id)
            return pending is not None and not pending.done()

    def _submit(self, directory: Path, settings: Settings, action: Callable[[], object]) -> None:
        with self.lock:
            if self.active(directory.name):
                raise BusyError("运行已在队列中或正在执行")
            if not directory.is_dir():
                raise FileNotFoundError("该研究记录已删除")
            error = directory / "api_error.json"
            error.unlink(missing_ok=True)

            def work() -> None:
                try:
                    action()
                except (ValueError, OSError) as exc:
                    write_json(error, {"message": redactor_for(settings).text(str(exc))})
                except Exception as exc:
                    write_json(error, {"message": f"执行失败（{type(exc).__name__}）"})

            future = self.pool.submit(work)
            self.running[directory.name] = future

            def finished(_future: Future[None]) -> None:
                with self.lock:
                    if self.running.get(directory.name) is _future:
                        del self.running[directory.name]

            future.add_done_callback(finished)

    def start(
        self, request: Request, settings: Settings, *, corpus: LocalCorpus | None = None
    ) -> Path:
        redactor = redactor_for(settings)
        request = Request.model_validate(redactor.value(request.model_dump(mode="json")))
        directory = reserve_run_directory(self.root)
        write_json(directory / "request.json", request.model_dump(mode="json"))
        write_json(
            directory / "manifest.json",
            {
                "run_id": directory.name,
                "status": "queued",
                "mode": request.mode,
                "model": settings.llm_model if request.mode == "live" else None,
            },
        )
        # This also lets an immediate cancel reach the durable flag before a worker starts.
        with closing(RunStore(directory / "run.sqlite3")):
            pass

        def start() -> None:
            if request.mode == "offline":
                execute(
                    request,
                    self.root,
                    corpus=LocalCorpus.load(default_corpus()),
                    settings=settings,
                    reserved_directory=directory,
                )
            else:
                with httpx.Client(follow_redirects=False, trust_env=False) as client:
                    execute(
                        request,
                        self.root,
                        settings=settings,
                        client=client,
                        corpus=corpus,
                        reserved_directory=directory,
                    )

        self._submit(directory, settings, start)
        return directory

    def resume(self, directory: Path, decision: Decision | None, settings: Settings) -> None:
        self._submit(
            directory,
            settings,
            lambda: resume_run(
                directory.name,
                self.root,
                settings,
                decision=decision,
            ),
        )

    def delete(self, directory: Path) -> None:
        with self.lock:
            if self.active(directory.name):
                raise BusyError("请停止运行，等待当前请求结束后再删除")
            removed = self.root / f".removed-{uuid4()}"
            # A separate CLI process may hold the run lock when this API has no worker.
            with exclusive_run(directory):
                directory.rename(removed)
        rmtree(removed)

    def close(self) -> None:
        with self.lock:
            pending = tuple(self.running)
        for run_id in pending:
            db = self.root / run_id / "run.sqlite3"
            if db.is_file():
                with closing(RunStore(db)) as store:
                    store.put("cancelled", True)
        self.pool.shutdown(wait=True, cancel_futures=False)
