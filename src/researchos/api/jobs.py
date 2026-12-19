from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import RLock

import httpx

from researchos.config import Settings
from researchos.contracts import Request
from researchos.persistence.run import RunStore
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
    def __init__(self, root: Path, settings: Settings) -> None:
        self.root = root
        self.settings = settings
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="researchos-web")
        self.lock = RLock()
        self.running: dict[str, Future[None]] = {}

    def active(self, run_id: str) -> bool:
        with self.lock:
            pending = self.running.get(run_id)
            return pending is not None and not pending.done()

    def _submit(self, directory: Path, action: Callable[[], object]) -> None:
        with self.lock:
            if self.active(directory.name):
                raise BusyError("运行已在队列中或正在执行")
            error = directory / "api_error.json"
            error.unlink(missing_ok=True)

            def work() -> None:
                try:
                    action()
                except (ValueError, OSError) as exc:
                    write_json(error, {"message": redactor_for(self.settings).text(str(exc))})
                except Exception as exc:
                    write_json(error, {"message": f"执行失败（{type(exc).__name__}）"})

            future = self.pool.submit(work)
            self.running[directory.name] = future

            def finished(_future: Future[None]) -> None:
                with self.lock:
                    if self.running.get(directory.name) is _future:
                        del self.running[directory.name]

            future.add_done_callback(finished)

    def start(self, request: Request) -> Path:
        redactor = redactor_for(self.settings)
        request = Request.model_validate(redactor.value(request.model_dump(mode="json")))
        directory = reserve_run_directory(self.root)
        write_json(directory / "request.json", request.model_dump(mode="json"))
        write_json(
            directory / "manifest.json",
            {
                "run_id": directory.name,
                "status": "queued",
                "mode": request.mode,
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
                    settings=self.settings,
                    reserved_directory=directory,
                )
            else:
                with httpx.Client(follow_redirects=False, trust_env=False) as client:
                    execute(
                        request,
                        self.root,
                        settings=self.settings,
                        client=client,
                        reserved_directory=directory,
                    )

        self._submit(directory, start)
        return directory

    def resume(self, directory: Path, decision: Decision | None) -> None:
        self._submit(
            directory,
            lambda: resume_run(
                directory.name,
                self.root,
                self.settings,
                decision=decision,
            ),
        )

    def close(self) -> None:
        with self.lock:
            pending = tuple(self.running)
        for run_id in pending:
            db = self.root / run_id / "run.sqlite3"
            if db.is_file():
                with closing(RunStore(db)) as store:
                    store.put("cancelled", True)
        self.pool.shutdown(wait=True, cancel_futures=False)
