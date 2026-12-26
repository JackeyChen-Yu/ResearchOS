import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock
from pathlib import Path
from threading import RLock
from time import monotonic
from typing import Literal

type Category = Literal["local", "tool", "model"]


class RunLockedError(ValueError):
    """Another process or request holds the run's exclusive lock."""


@contextmanager
def exclusive_run(directory: Path) -> Iterator[None]:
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
        self.db = sqlite3.connect(path, timeout=10, check_same_thread=False)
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
        encoded = json.dumps(value, ensure_ascii=False)
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO state VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, encoded),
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
        shared = self.shared_counts()
        model = self.count("model") - shared.get("model", 0)
        with self.lock:
            (known, tokens_in, tokens_out, held) = self.db.execute(
                """SELECT COUNT(input_tokens), COALESCE(SUM(input_tokens),0),
                          COALESCE(SUM(output_tokens),0), COALESCE(SUM(reserved_tokens),0)
                   FROM operations WHERE category='model'"""
            ).fetchone()
            (unknown,) = self.db.execute(
                "SELECT COUNT(*) FROM operations WHERE status='unknown'"
            ).fetchone()
        return {
            "local_tool_calls": self.count("local") - shared.get("local", 0),
            "shared_model_calls": shared.get("model", 0),
            "shared_local_tool_calls": shared.get("local", 0),
            "external_tool_calls": self.count("tool"),
            "model_calls": model,
            "input_tokens": tokens_in if known == model else None,
            "output_tokens": tokens_out if known == model else None,
            "model_calls_without_usage": model - known,
            "token_budget_accounted": held + shared.get("tokens", 0),
            "unknown_operations": unknown,
            "cost": None,
        }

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
