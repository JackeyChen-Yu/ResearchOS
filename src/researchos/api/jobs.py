import os
import stat
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from shutil import rmtree
from threading import RLock
from uuid import UUID

import httpx

from researchos.api.study_confirmation import StudyReview
from researchos.config import Settings
from researchos.contracts import Request
from researchos.persistence.run import RunStore, exclusive_run
from researchos.persistence.sqlite_paths import windows_path
from researchos.providers.topic import TOPIC_POLICY
from researchos.service import (
    Decision,
    continue_study,
    execute,
    initialize_study,
    redactor_for,
    reserve_run_directory,
    resume_run,
)
from researchos.storage import write_json
from researchos.tools.local import LocalCorpus, default_corpus

REMOVING = ".removing-"


class BusyError(ValueError):
    """The requested execution is already queued or running."""


def _plain_directory(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or _reparse(info):
        raise ValueError("研究目录不是普通目录")
    return info


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _require_absent(path: Path) -> None:
    try:
        path.lstat()  # A dangling link also occupies the name.
    except FileNotFoundError:
        return
    raise BusyError("同名研究记录或清理任务已存在")


def _check_contents(directory: Path) -> None:
    folders = [directory]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for item in entries:
                child = Path(item.path)
                info = child.lstat()  # DirEntry.stat lacks a link count on Windows.
                if stat.S_ISDIR(info.st_mode) and not _reparse(info):
                    folders.append(child)
                elif _reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("研究目录中存在链接或特殊文件，无法安全清理")


@contextmanager
def _deletion_lock(path: Path, run_id: str, *, inspect: bool) -> Iterator[None]:
    # Keep the lock outside the files rmtree may unlink before finishing.
    if sys.platform == "win32":
        sibling = path.with_name(f"{REMOVING}{run_id}.lock")
        if inspect:
            _require_absent(sibling)
            yield
            return
        try:
            fd = os.open(sibling, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_TEMPORARY)
        except FileExistsError:
            raise BusyError("该研究正在清理") from None
    else:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if sys.platform != "win32":
            from fcntl import LOCK_EX, LOCK_NB, flock

            try:
                flock(fd, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                raise BusyError("该研究正在清理") from None
            if not os.path.samestat(os.fstat(fd), path.lstat()):
                raise ValueError("研究目录已更换")
        yield
    finally:
        os.close(fd)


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

    def pending_count(self) -> int:
        """Only count work that this particular engine would interrupt on quit."""
        with self.lock:
            return sum(not task.done() for task in self.running.values())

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
                **({"topic_policy": TOPIC_POLICY} if request.topic_study else {}),
                "mode": request.mode,
                "model": settings.llm_model if request.mode == "live" else None,
            },
        )
        # This also lets an immediate cancel reach the durable flag before a worker starts.
        with closing(RunStore(directory / "run.sqlite3")) as store:
            if request.paper_study:
                initialize_study(directory, store, request, settings)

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

    def resume(
        self,
        directory: Path,
        decision: Decision | None,
        settings: Settings,
        *,
        authorized_request: Request,
    ) -> None:
        self._submit(
            directory,
            settings,
            lambda: resume_run(
                directory.name,
                self.root,
                settings,
                decision=decision,
                authorized_request=authorized_request,
            ),
        )

    def continue_study(
        self,
        directory: Path,
        settings: Settings,
        choices: dict[str, str],
        *,
        authorized_request: Request,
        review: StudyReview,
    ) -> None:
        def work() -> None:
            with httpx.Client(follow_redirects=False, trust_env=False) as client:
                continue_study(
                    directory,
                    settings,
                    client,
                    choices,
                    authorized_request=authorized_request,
                    recheck=review.recheck,
                )

        self._submit(directory, settings, work)

    def _deletion_root(self) -> Path:
        # Even a short run path can exceed MAX_PATH only after the rename
        # adds ".removing-" to every descendant. Use one namespace for all
        # checks, locks, renames, inspection and removal, without resolving links.
        root = windows_path(self.root)
        if root != self.root and any(
            part.endswith((" ", ".")) and part != ".." for part in self.root.parts
        ):
            # A literal extended name could denote a different directory.
            raise ValueError("研究目录路径不一致")
        return root

    def _check_directory(self, directory: Path, *, inspect: bool = False) -> os.stat_result:
        root = self._deletion_root()
        _plain_directory(root)
        info = _plain_directory(directory)
        resolved = directory.resolve(strict=True)
        if resolved.parent != root.resolve(strict=True) or resolved.name != directory.name:
            raise ValueError("研究目录路径不一致")
        # On a case-insensitive volume resolve() may retain the requested spelling.
        # Inspection already uses the actual names from scandir. Check again on deletion.
        if not inspect:
            with os.scandir(root) as entries:
                if not any(item.name == directory.name for item in entries):
                    raise ValueError("研究目录名称不匹配")
        return info

    @contextmanager
    def _deletion(self, run_id: str, *, retry: bool, inspect: bool = False) -> Iterator[Path]:
        if len(run_id) != 36 or str(UUID(run_id)) != run_id:
            raise ValueError("运行 ID 必须是规范 UUID")
        root = self._deletion_root()
        original = root / run_id
        removed = root / f"{REMOVING}{run_id}"
        directory = removed if retry else original
        before = self._check_directory(directory, inspect=inspect)
        with _deletion_lock(directory, run_id, inspect=inspect):
            if self.active(run_id):
                raise BusyError("请停止运行，等待当前请求结束后再删除")
            _require_absent(original if retry else removed)
            _check_contents(directory)
            if not retry:
                # Hold the queue and CLI locks only until the original name disappears.
                with self.lock, exclusive_run(original):
                    if self.active(run_id):
                        raise BusyError("请停止运行，等待当前请求结束后再删除")
                    _require_absent(removed)
                    if not os.path.samestat(before, self._check_directory(original)):
                        raise ValueError("研究目录已更换")
                    original.rename(removed)
            _require_absent(original)
            if not os.path.samestat(before, self._check_directory(removed, inspect=inspect)):
                raise ValueError("研究目录已更换")
            yield removed

    def delete(self, directory: Path) -> None:
        if directory.parent != self.root:
            raise ValueError("研究目录不在当前工作区")
        with self._deletion(directory.name, retry=False) as removed:
            rmtree(removed)

    def pending_deletions(self) -> list[str]:
        pending = []
        try:
            root = self._deletion_root()
            _plain_directory(root)
            with os.scandir(root) as entries:
                for item in entries:
                    if not item.name.startswith(REMOVING):
                        continue
                    run_id = item.name.removeprefix(REMOVING)
                    try:
                        with self._deletion(run_id, retry=True, inspect=True):
                            pending.append(run_id)
                    except (OSError, ValueError):
                        continue
        except (FileNotFoundError, NotADirectoryError, ValueError):
            return []
        return sorted(pending)

    def retry_deletion(self, run_id: str) -> None:
        with self._deletion(run_id, retry=True) as removed:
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
