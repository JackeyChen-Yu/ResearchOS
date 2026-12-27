"""Entry point for the macOS app's local research service."""

import argparse
import json
import os
import secrets
import socket
import stat
import sys
from pathlib import Path
from threading import Thread
from time import sleep

from uvicorn import Config, Server

from researchos.api.app import create_app
from researchos.api.preferences import CONNECTION_FILE, FileConnectionStore
from researchos.config import ConfigError, Settings, load_settings

LOCK_NAME = ".desktop.lock"
BUSY_EXIT = 75  # Also handled by the macOS launcher before a session is established.


class DesktopBusyError(RuntimeError):
    """Another desktop service is using this data directory."""


def acquire_desktop_lock(data: Path) -> int:
    """Hold the returned descriptor for the service lifetime, including shutdown.

    Never unlink the file: another opener could otherwise lock a different inode.
    A leftover empty file is harmless; the OS releases ownership on process death.
    """
    path = data / LOCK_NAME
    if sys.platform == "win32":
        flags = os.O_RDWR | os.O_BINARY
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode) or (
                before.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise OSError("无效的数据目录锁文件") from None
            fd = os.open(path, flags)
    else:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("无效的数据目录锁文件")
        if sys.platform == "win32":
            from msvcrt import LK_NBLCK, locking

            # Windows permits a byte-range lock beyond EOF. No marker writes or
            # PID checks are needed, even after a crash.
            try:
                locking(fd, LK_NBLCK, 1)
            except PermissionError:
                raise DesktopBusyError from None
        else:
            from fcntl import LOCK_EX, LOCK_NB, flock

            if info.st_uid != os.geteuid():
                raise OSError("无效的数据目录锁文件")
            try:
                flock(fd, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                raise DesktopBusyError from None
        if not os.path.samestat(info, path.lstat()):
            raise OSError("数据目录锁文件已更换")
        return fd
    except BaseException:
        os.close(fd)
        raise


class DesktopServer(Server):
    def __init__(self, config: Config, port: int, token: str) -> None:
        super().__init__(config)
        self.port = port
        self.token = token

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self.started:
            print(json.dumps({"port": self.port, "token": self.token}), flush=True)

    def watch_launcher(self) -> None:
        # The pipe closes on both normal quit and launcher failure.
        fd = sys.stdin.fileno()
        if sys.platform == "win32" and not sys.stdin.isatty():
            # A pending synchronous pipe read can block the native NumPy loader
            # on Windows. Python 3.12 supports non-blocking reads on Windows pipes.
            os.set_blocking(fd, False)
        while not self.should_exit:
            try:
                os.read(fd, 1)
                break
            except BlockingIOError:
                sleep(0.25)
        self.should_exit = True


def desktop_settings(settings: Settings, data: Path) -> Settings:
    """The app only discovers manually installed weights in its own data directory."""
    return settings.model_copy(
        update={
            "researchos_data_dir": data,
            "embedding_model_dir": settings.embedding_model_dir
            or data / "models" / "multilingual-e5-small",
            "reranker_model_dir": settings.reranker_model_dir or data / "models" / "mmarco-minilm",
        }
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-data", type=Path, required=True)
    parser.add_argument("--web-dir", type=Path, required=True)
    args = parser.parse_args()
    data: Path = args.app_data.resolve()
    web: Path = args.web_dir.resolve()
    if not (web / "index.html").is_file() or not (web / "assets").is_dir():
        print("工作台资源不完整", file=sys.stderr)
        return 2
    os.umask(0o077)
    try:
        data.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = acquire_desktop_lock(data)
    except DesktopBusyError:
        print(
            "此数据目录已由另一个 ResearchOS 实例使用，请返回已有窗口或稍后重试。", file=sys.stderr
        )
        return BUSY_EXIT
    except OSError:
        print("无法锁定 ResearchOS 数据目录，请检查目录权限。", file=sys.stderr)
        return 2
    try:
        return serve(data, web)
    finally:
        os.close(lock)


def serve(data: Path, web: Path) -> int:
    os.chdir(data)
    try:
        settings = desktop_settings(load_settings(), data)
        settings.check_mode("offline")
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    token = secrets.token_urlsafe(32)
    app = create_app(
        settings,
        data / "runs",
        web,
        allowed_hosts=frozenset({"127.0.0.1"}),
        desktop_token=token,
        connection_store=FileConnectionStore(data / CONNECTION_FILE),
    )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port: int = listener.getsockname()[1]
        server = DesktopServer(
            Config(
                app,
                host="127.0.0.1",
                port=port,
                loop="asyncio",
                http="h11",
                ws="none",
                lifespan="on",
                access_log=False,
                timeout_graceful_shutdown=5,
            ),
            port,
            token,
        )
        Thread(target=server.watch_launcher, daemon=True).start()
        server.run(sockets=[listener])
        return int(not server.started)


if __name__ == "__main__":
    sys.exit(main())
