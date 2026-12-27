import errno
import json
import os
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from sys import platform
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic, sleep

from pydantic import BaseModel

from researchos.config import MAX_ACTIVE_SECONDS
from researchos.contracts import Contract, Event
from researchos.persistence.redact import Redactor
from researchos.persistence.run import RunStore


def retry_sharing_violation[T](operation: Callable[[], T]) -> T:
    # On Windows, concurrent status polling and atomic replacement can
    # briefly deny each other access. Retry only the conflicting file operation.
    if platform == "win32":
        for delay in (0.005, 0.01, 0.02, 0.04):
            try:
                return operation()
            except PermissionError as exc:
                # CRT open() sometimes reports EACCES without a Win32 code.
                code = getattr(exc, "winerror", None)
                if code not in (5, 32, 33) and not (code is None and exc.errno == errno.EACCES):
                    raise
                sleep(delay)
    return operation()


def publish_new_file(source: Path, dest: Path) -> None:
    """Publish a complete same-volume file, refusing an existing destination."""
    if os.name == "nt":
        source.rename(dest)
    else:
        # POSIX rename would replace an existing result.
        os.link(source, dest)
        source.unlink()


def write_text(path: Path, text: str) -> None:
    stream = NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
    )
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(text)
        retry_sharing_violation(lambda: temporary.replace(path))
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path: Path, value: object) -> None:
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def write_jsonl(path: Path, rows: Iterable[BaseModel]) -> None:
    write_text(path, "".join(row.model_dump_json() + "\n" for row in rows))


def read_rows[T: Contract](path: Path, schema: type[T]) -> tuple[T, ...]:
    # JSON strings may contain NEL and Unicode line/paragraph separators. Only
    # physical line endings delimit JSONL records. Avoid a second full-file copy.
    with path.open("r", encoding="utf-8-sig") as stream:
        return tuple(schema.model_validate_json(line) for line in stream if line.strip())


class Trace:
    def __init__(
        self,
        run_id: str,
        path: Path,
        store: RunStore | None = None,
        *,
        redactor: Redactor | None = None,
        max_seconds: int = MAX_ACTIVE_SECONDS,
    ) -> None:
        self.run_id = run_id
        self.path = path
        self.store = store
        self.redactor = redactor or Redactor()
        rows = store.events() if store else []
        if rows:
            write_text(path, "\n".join(rows) + "\n")
        self._event_id = len(rows)
        self._lock = Lock()
        self.started = monotonic() - (store.active_seconds() if store else 0)
        self.deadline = self.started + max_seconds

    def emit(
        self,
        node: str,
        event_type: str,
        summary: str,
        *,
        task_id: str | None = None,
        started: float | None = None,
        usage: dict[str, int] | None = None,
        details: dict[str, object] | None = None,
        once: str | None = None,
    ) -> None:
        with self._lock:
            event = Event(
                event_id=self._event_id + 1,
                run_id=self.run_id,
                node=node,
                event_type=event_type,
                task_id=task_id,
                timestamp=datetime.now(UTC),
                duration_ms=0 if started is None else round((monotonic() - started) * 1000, 3),
                usage=usage or {},
                public_summary=self.redactor.text(summary),
                details=clean_details(self.redactor, details),
            )
            payload = event.model_dump_json()
            if self.store:
                self.store.heartbeat(self.started)
                if not self.store.append_event(event.event_id, payload, once):
                    return
            self._event_id += 1
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(payload + "\n")


def clean_details(redactor: Redactor, details: dict[str, object] | None) -> dict[str, object]:
    value = redactor.value(details or {})
    assert isinstance(value, dict)
    return value
