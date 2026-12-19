import csv
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

from researchos.contracts import Event, Request
from researchos.evidence.ledger import Ledger
from researchos.persistence.run import exclusive_run
from researchos.service import read_manifest, run_directory

TERMINAL = frozenset(
    {
        "completed",
        "partial",
        "insufficient_evidence",
        "awaiting_approval",
        "failed",
        "incomplete",
    }
)


def user_run(root: Path, run_id: str) -> Path:
    directory = run_directory(root, run_id)
    if directory.is_symlink() or directory.resolve().parent != root.resolve():
        raise FileNotFoundError("未找到该运行 ID")
    return directory


def select(directory: Path, sql: str, values: tuple[int, ...] = ()) -> list[tuple[Any, ...]]:
    db = directory / "run.sqlite3"
    if not db.is_file():
        return []
    try:
        with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            return conn.execute(sql, values).fetchall()
    except sqlite3.OperationalError:
        # During the queue-to-running handoff the schema can still be initializing.
        return []


def events_after(directory: Path, after: int = 0) -> list[Event]:
    if (directory / "run.sqlite3").is_file():
        return [
            Event.model_validate_json(raw)
            for (raw,) in select(
                directory, "SELECT value FROM events WHERE id > ? ORDER BY id", (after,)
            )
        ]
    events = directory / "events.jsonl"
    if not events.is_file():
        return []
    return [
        item
        for line in events.read_text(encoding="utf-8").splitlines()
        if (item := Event.model_validate_json(line)).event_id > after
    ]


def read_json(path: Path, fallback: Any = None) -> Any:
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return fallback


def run_status(directory: Path, active: bool, manifest: dict[str, object] | None = None) -> str:
    saved = manifest if manifest is not None else read_manifest(directory)
    status = str(saved.get("status", "incomplete"))
    if active and status in TERMINAL:
        return "running"
    if not active and status in ("running", "queued"):
        try:
            with exclusive_run(directory):
                return "incomplete"
        except ValueError:
            return "running"
    return status


def run_header(directory: Path, active: bool) -> tuple[dict[str, object], Request | None]:
    manifest = read_manifest(directory)
    request_data = read_json(directory / "request.json")
    request = Request.model_validate(request_data) if request_data is not None else None
    status = run_status(directory, active, manifest)
    # report.json precedes the Markdown export, final manifest and release of the run lock.
    ready = status not in ("running", "queued") and (directory / "report.json").is_file()
    return {
        **manifest,
        "run_id": directory.name,
        "status": status,
        "mode": request.mode if request else manifest.get("mode", "offline"),
        "question": request.question if request else "",
        "report_ready": ready,
    }, request


def run_view(directory: Path, active: bool) -> dict[str, object]:
    header, request = run_header(directory, active)
    rows = events_after(directory)
    plans = read_json(directory / "plan_versions.json")
    if plans is None:
        plans = [event.details for event in rows if event.event_type == "plan_created"]
    latest: dict[str, object] = {}
    gap = None
    source_count = 0
    for event in rows:
        if event.event_type == "worker_merged":
            count = event.details.get("source_count")
            if isinstance(count, int):
                source_count = count
        if event.event_type == "evidence_reviewed":
            gap = event.details.get("gap")
        if event.task_id and event.event_type in (
            "worker_started",
            "worker_merged",
            "task_skipped",
        ):
            latest[event.task_id] = {
                "task_id": event.task_id,
                "status": "running"
                if event.event_type == "worker_started"
                else ("skipped" if event.event_type == "task_skipped" else event.public_summary),
                "reason": event.public_summary
                if event.event_type == "task_skipped"
                else (event.details.get("error_code")),
            }
    usage = read_json(directory / "usage.json")
    if usage is None:
        counts = dict(
            select(directory, "SELECT category, COUNT(*) FROM operations GROUP BY category")
        )
        usage = {
            "local_tool_calls": counts.get("local", 0),
            "external_tool_calls": counts.get("tool", 0),
            "model_calls": counts.get("model", 0),
        }
    return {
        **header,
        "plans": plans,
        "tasks": read_json(directory / "task_results.json", latest),
        "gap": gap,
        "usage": usage,
        "source_count": source_count,
        "publication_years": request.publication_years if request else None,
        "publication_dates": request.publication_dates if request else None,
        "research_date": request.research_date if request else None,
        "paper_sort": request.paper_sort if request else None,
        "paper_sources": request.paper_sources if request else None,
        "remaining": {
            "rounds": request.max_rounds,
            "tools": max(
                0,
                request.max_tools
                - sum(
                    int(usage.get(name, 0)) for name in ("external_tool_calls", "local_tool_calls")
                ),
            ),
            "models": max(0, request.max_model_calls - int(usage.get("model_calls", 0))),
        }
        if request
        else None,
        "error": read_json(directory / "api_error.json"),
        "cancel_requested": bool(
            select(directory, "SELECT value FROM state WHERE key='cancelled' AND value='true'")
        ),
    }


def recent_runs(root: Path) -> Iterator[Path]:
    if not root.is_dir():
        return
    for directory in sorted(root.iterdir(), key=lambda item: item.stat().st_mtime, reverse=True):
        if (
            directory.is_dir()
            and re.fullmatch("[0-9a-f-]{36}", directory.name)
            and not directory.is_symlink()
        ):
            yield directory


def evidence_view(directory: Path, identifier: str) -> dict[str, object]:
    ledger = Ledger()
    rows = select(directory, "SELECT value FROM state WHERE key='ledger'")
    if rows:
        ledger.restore(json.loads(rows[0][0]))
    else:
        from researchos.contracts import Evidence, Snapshot, Source
        from researchos.evaluation.dataset import read_rows

        if not (directory / "evidence.jsonl").is_file():
            raise FileNotFoundError("证据尚不可用")
        ledger.evidence.update(
            (v.evidence_id, v) for v in read_rows(directory / "evidence.jsonl", Evidence)
        )
        ledger.sources.update(
            (v.source_id, v) for v in read_rows(directory / "sources.jsonl", Source)
        )
        ledger.snapshots.update(
            (v.snapshot_id, v) for v in read_rows(directory / "snapshots.jsonl", Snapshot)
        )
    evidence = ledger.evidence.get(identifier)
    if evidence is None or evidence.source_id not in ledger.sources:
        raise FileNotFoundError("未找到该证据")
    return {
        "evidence": evidence.model_dump(mode="json"),
        "source": ledger.sources[evidence.source_id].model_dump(mode="json"),
        "verified": ledger.verifies(identifier),
    }


def evaluation_paths(root: Path) -> Iterator[Path]:
    if root.is_dir():
        for folder in sorted(root.iterdir(), reverse=True):
            if not folder.is_symlink() and (folder / "manifest.json").is_file():
                yield folder


def evaluation_view(root: Path, identifier: str) -> dict[str, object]:
    if not re.fullmatch(r"[A-Za-z0-9-]{1,100}", identifier):
        raise FileNotFoundError("未找到该评测")
    directory = root / identifier
    manifest = read_manifest(directory)
    if not manifest or directory.is_symlink():
        raise FileNotFoundError("未找到该评测")
    metrics_path = directory / "metrics.csv"
    with metrics_path.open(encoding="utf-8", newline="") as handle:
        metrics = list(csv.DictReader(handle))
    records_path = directory / "per_task.jsonl"
    records = [json.loads(line) for line in records_path.read_text(encoding="utf-8").splitlines()]
    return {"id": identifier, "manifest": manifest, "metrics": metrics, "records": records}
