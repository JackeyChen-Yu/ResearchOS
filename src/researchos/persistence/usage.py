"""Count actual operations separately from shared work and reserved tokens."""

import json
import math
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from researchos.persistence.sqlite_paths import readonly_uri, sqlite_path

MAX_SAFE_INTEGER = 2**53 - 1


def display_count(value: object) -> int | None:
    """Only expose exact nonnegative counts representable in the web client."""
    return value if type(value) is int and 0 <= value <= MAX_SAFE_INTEGER else None


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def _shared(db: sqlite3.Connection) -> dict[str, int]:
    row = db.execute("SELECT value FROM state WHERE key='shared_counts'").fetchone()
    if not row:
        return {}
    data = json.loads(row[0])
    if not isinstance(data, dict) or not all(_count(v) for v in data.values()):
        raise ValueError("共享用量无效")
    if data.get("model_calls_without_usage", 0) > data.get("model", 0):
        raise ValueError("共享请求计数不一致")
    return data


def usage_totals(db: sqlite3.Connection) -> dict[str, int | float | None]:
    """Caller holds the run lock or a read transaction. Never load operation payloads."""
    shared = _shared(db)
    counts = {"local": 0, "tool": 0, "model": 0}
    missing = pending = pending_model = unknown = 0
    tokens_in = tokens_out = held = 0
    # At most a few dozen rows per run. Check both components per operation
    # before addition so a partial row can't become a real zero via SQL SUM.
    for category, status, reserved, prompt, completion in db.execute(
        "SELECT category,status,reserved_tokens,input_tokens,output_tokens FROM operations"
    ):
        if category not in counts or status not in ("pending", "done", "unknown"):
            raise ValueError("操作账本格式无效")
        counts[category] += 1
        if category == "local":
            continue
        pending += status == "pending"
        unknown += status == "unknown"
        if category == "model":
            if not _count(reserved):
                raise ValueError("模型预算记录无效")
            held += reserved
            pending_model += status == "pending"
            if status == "done" and _count(prompt) and _count(completion):
                tokens_in += prompt
                tokens_out += completion
            else:
                missing += 1
    reused = shared.get("model", 0)
    return {
        "local_tool_calls": counts["local"],
        "shared_model_calls": reused,
        "shared_model_calls_without_usage": shared.get("model_calls_without_usage")
        if reused
        else 0,
        "shared_local_tool_calls": shared.get("local", 0),
        "external_tool_calls": counts["tool"],
        "model_calls": counts["model"],
        "input_tokens": None if missing else tokens_in,
        "output_tokens": None if missing else tokens_out,
        "model_calls_without_usage": missing,
        "token_budget_accounted": held + shared.get("tokens", 0),
        "unknown_operations": unknown,
        "pending_operations": pending,
        "pending_model_calls": pending_model,
        "cost": None,
    }


def _regular(path: Path) -> None:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("账本路径不可用")


@contextmanager
def readonly_ledger(directory: Path) -> Iterator[sqlite3.Connection]:
    """Never initialize missing tables or ignore a committed WAL."""
    db = sqlite_path(directory / "run.sqlite3")
    _regular(db)
    uri = readonly_uri(db)
    for suffix in ("-shm", "-journal", "-wal"):
        try:
            _regular(db.with_name(db.name + suffix))
        except FileNotFoundError:
            if suffix == "-wal":
                # A closed archive must remain readable without creating sidecars.
                uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as conn:
        conn.execute("BEGIN")
        yield conn


def recorded_usage(directory: Path) -> dict[str, object]:
    """Read one snapshot. An unavailable ledger and an empty ledger are distinct."""
    try:
        with readonly_ledger(directory) as db:
            values: dict[str, object] = dict(usage_totals(db))
            row = db.execute("SELECT value FROM state WHERE key='active_seconds'").fetchone()
            if row:
                try:
                    elapsed = float(row[0])
                except (ValueError, TypeError, OverflowError):
                    return values
                if math.isfinite(elapsed) and elapsed >= 0:
                    values["active_seconds"] = elapsed
            return values
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError, RecursionError):
        return {}
