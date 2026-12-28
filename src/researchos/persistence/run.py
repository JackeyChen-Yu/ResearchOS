import json
import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from time import monotonic
from typing import Literal

from researchos.persistence.sqlite_paths import sqlite_path
from researchos.persistence.usage import usage_totals

if sys.platform != "win32":
    from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock

type Category = Literal["local", "tool", "model"]


class RunLockedError(ValueError):
    """Another process or request holds the run's exclusive lock."""


@contextmanager
def exclusive_run(directory: Path) -> Iterator[None]:
    if sys.platform == "win32":
        # An open handle inside a run would prevent the API's atomic directory
        # rename. Windows removes this sibling file when its last handle closes.
        path = directory.with_name(f".{directory.name}.run.lock")
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_TEMPORARY
        try:
            fd = os.open(path, flags)
        except FileExistsError:
            raise RunLockedError("该运行正在由另一个进程执行") from None
        try:
            if not directory.is_dir():
                raise FileNotFoundError("未找到该运行 ID")
            yield
        finally:
            os.close(fd)
    else:
        with (directory / ".run.lock").open("a+b") as lock:
            try:
                flock(lock, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                raise RunLockedError("该运行正在由另一个进程执行") from None
            try:
                yield
            finally:
                flock(lock, LOCK_UN)


@dataclass(frozen=True)
class Operation:
    status: str
    payload: str | None = None


class RunStore:
    """Local business data. The graph checkpointer uses a separate database."""

    def __init__(self, path: Path) -> None:
        self.lock = RLock()
        self.db = sqlite3.connect(sqlite_path(path), timeout=10, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, dedupe TEXT UNIQUE, value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS operations (
                key TEXT PRIMARY KEY, category TEXT NOT NULL, status TEXT NOT NULL,
                payload TEXT, reserved_tokens INTEGER NOT NULL DEFAULT 0,
                input_tokens INTEGER, output_tokens INTEGER
            );
            CREATE INDEX IF NOT EXISTS operation_category ON operations(category);
        """)

    def close(self) -> None:
        self.db.close()

    def put(self, key: str, value: object) -> None:
        self.put_many({key: value})

    def put_many(self, values: dict[str, object], *, clear: tuple[str, ...] = ()) -> None:
        rows = [(key, json.dumps(value, ensure_ascii=False)) for key, value in values.items()]
        with self.lock, self.db:
            self.db.executemany("DELETE FROM state WHERE key=?", ((key,) for key in clear))
            self.db.executemany(
                "INSERT INTO state VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                rows,
            )

    def get(self, key: str) -> str | None:
        with self.lock:
            row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else None

    def cancelled(self) -> bool:
        return self.get("cancelled") == "true"

    def disabled(self, provider: str) -> bool:
        return self.get(f"disabled:{provider}") == "true"

    def count(self, category: Category) -> int:
        with self.lock:
            (count,) = self.db.execute(
                "SELECT COUNT(*) FROM operations WHERE category=?", (category,)
            ).fetchone()
        # Paired trials share a measured prefix. Debit the same logical budget
        # without inventing new operations or charging the provider twice.
        return int(count) + self.shared_counts().get(category, 0)

    def shared_counts(self) -> dict[str, int]:
        raw = self.get("shared_counts")
        return {k: int(v) for k, v in json.loads(raw).items()} if raw else {}

    def get_operation(self, key: str) -> Operation | None:
        with self.lock:
            row = self.db.execute(
                "SELECT status,payload FROM operations WHERE key=?", (key,)
            ).fetchone()
        return Operation(str(row[0]), row[1]) if row else None

    def unconfirmed_request(self, role: Literal["planner", "critic"], version: int) -> bool:
        """A prompt or schema change must not turn a pending request into a fresh one."""
        with self.lock:
            return (
                self.db.execute(
                    "SELECT 1 FROM operations WHERE category='model' "
                    "AND status IN ('unknown','pending') AND key GLOB ? LIMIT 1",
                    (f"model:v1:{role}:{version}:{role}:-:*",),
                ).fetchone()
                is not None
            )

    def has_unconfirmed_models(self) -> bool:
        with self.lock:
            return (
                self.db.execute(
                    "SELECT 1 FROM operations WHERE category='model' "
                    "AND status IN ('pending','unknown') LIMIT 1"
                ).fetchone()
                is not None
            )

    def model_attempts(self, node: str, role: str, task_id: str | None = None) -> dict[str, str]:
        """Physical attempts of this graph step, independent of the prompt digest."""
        prefix = f"model:v1:{node}:{role}:{task_id or '-'}"
        with self.lock:
            rows = self.db.execute(
                "SELECT key,status FROM operations WHERE category='model' ORDER BY rowid"
            )
            # Task IDs can contain colons and LIKE/GLOB wildcards. Only the digest
            # and physical attempt number are fixed suffixes.
            return {str(k): str(v) for k, v in rows if str(k).rsplit(":", 2)[0] == prefix}

    def unconfirmed_selection(self, *, include_pending: bool = False) -> bool:
        """Parallel pending selections may still finish. Only a restart owns stale ones."""
        with self.lock:
            return (
                self.db.execute(
                    "SELECT 1 FROM operations WHERE category='model' "
                    "AND key GLOB 'model:v1:task:*' "
                    "AND (status='unknown' OR (? AND status='pending')) LIMIT 1",
                    (include_pending,),
                ).fetchone()
                is not None
            )

    def local_results(self) -> Iterator[str]:
        """Stream completed local searches from old checkpoints without rerunning them."""
        sql = "SELECT payload FROM operations WHERE category='local' AND status='done'"
        with self.lock, closing(self.db.execute(sql)) as rows:
            for (payload,) in rows:
                yield str(payload)

    def reserve(
        self,
        key: str,
        category: Category,
        limit: int,
        *,
        tokens: int = 0,
        token_limit: int = 0,
    ) -> Operation:
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            previous = self.get_operation(key)
            if previous:
                return previous
            if self.cancelled():
                return Operation("cancelled")
            # Serialize new spending with finish(status="unknown"). In-flight siblings
            # keep their reservations and may still contribute search evidence.
            if category == "model" and self.unconfirmed_selection():
                return Operation("blocked_by_unconfirmed")
            if self.count(category) >= limit:
                return Operation("budget")
            if tokens:
                (held,) = self.db.execute(
                    "SELECT COALESCE(SUM(reserved_tokens), 0) "
                    "FROM operations WHERE category='model'"
                ).fetchone()
                if int(held) + self.shared_counts().get("tokens", 0) + tokens > token_limit:
                    return Operation("token_budget")
            self.db.execute(
                "INSERT INTO operations(key,category,status,reserved_tokens) "
                "VALUES(?,?,'pending',?)",
                (key, category, tokens),
            )
        return Operation("reserved")

    def finish(
        self,
        key: str,
        payload: str,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        status: Literal["done", "unknown"] = "done",
        cache_key: str | None = None,
        disable_provider: str | None = None,
    ) -> None:
        used = (
            input_tokens + output_tokens
            if input_tokens is not None and output_tokens is not None
            else None
        )
        with self.lock, self.db:
            result = self.db.execute(
                """UPDATE operations SET status=?,payload=?,input_tokens=?,output_tokens=?,
                   reserved_tokens=COALESCE(?, reserved_tokens) WHERE key=? AND status='pending'""",
                (status, payload, input_tokens, output_tokens, used, key),
            )
            if result.rowcount != 1:
                raise RuntimeError("操作已结算或未预留")
            for name, value in (
                (cache_key, payload),
                (f"disabled:{disable_provider}" if disable_provider else None, "true"),
            ):
                if name:
                    self.db.execute(
                        "INSERT INTO state VALUES (?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (name, value),
                    )

    def recover_pending(self) -> tuple[int, int]:
        with self.lock, self.db:
            retryable = self.db.execute(
                "DELETE FROM operations WHERE status='pending' AND category='local'"
            ).rowcount
            unknown = self.db.execute(
                "UPDATE operations SET status='unknown' WHERE status='pending'"
            ).rowcount
        return retryable, unknown

    def usage(self) -> dict[str, int | float | None]:
        with self.lock:
            return usage_totals(self.db)

    def events(self) -> list[str]:
        with self.lock:
            return [str(row[0]) for row in self.db.execute("SELECT value FROM events ORDER BY id")]

    def append_event(self, ident: int, payload: str, dedupe: str | None) -> bool:
        with self.lock, self.db:
            return (
                self.db.execute(
                    "INSERT INTO events VALUES(?,?,?) ON CONFLICT(dedupe) DO NOTHING",
                    (ident, dedupe, payload),
                ).rowcount
                == 1
            )

    def active_seconds(self) -> float:
        return float(self.get("active_seconds") or 0)

    def heartbeat(self, started: float) -> None:
        with self.lock:
            elapsed = round(monotonic() - started, 6)
            if elapsed >= self.active_seconds():
                self.put("active_seconds", elapsed)
