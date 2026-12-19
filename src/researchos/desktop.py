"""Entry point for the macOS app's local research service."""

import argparse
import json
import os
import secrets
import socket
import sys
from hashlib import sha256
from pathlib import Path
from threading import Thread

from uvicorn import Config, Server

from researchos.api.app import create_app
from researchos.api.preferences import KeychainVault
from researchos.config import ConfigError, load_settings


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
        os.read(sys.stdin.fileno(), 1)
        self.should_exit = True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-data", type=Path, required=True)
    parser.add_argument("--web-dir", type=Path, required=True)
    parser.add_argument("--launcher", type=Path)
    args = parser.parse_args()
    data: Path = args.app_data.resolve()
    web: Path = args.web_dir.resolve()
    if not (web / "index.html").is_file() or not (web / "assets").is_dir():
        print("工作台资源不完整", file=sys.stderr)
        return 2
    os.umask(0o077)
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chdir(data)
    try:
        settings = load_settings().model_copy(update={"researchos_data_dir": data})
        settings.check_mode("offline")
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    token = secrets.token_urlsafe(32)
    vault = (
        KeychainVault(args.launcher, sha256(os.fsencode(data)).hexdigest())
        if args.launcher
        else None
    )
    app = create_app(
        settings,
        data / "runs",
        web,
        allowed_hosts=frozenset({"127.0.0.1"}),
        desktop_token=token,
        connection_vault=vault,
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
