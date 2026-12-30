import json
import os
import re
import sqlite3
import stat
import sys
from collections.abc import Callable, Iterator
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, get_args
from unicodedata import normalize

from researchos.api.claim_receipts import _unique_fields as _unique_fields
from researchos.api.claim_receipts import check_claim_receipts
from researchos.api.usage import public_usage, remaining_budget
from researchos.contracts import Event, Report, Request
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import markdown
from researchos.evidence.table_attribution import table_warnings
from researchos.persistence.artifacts import body
from researchos.persistence.model_audit import audit_model_calls
from researchos.persistence.redact import Redactor
from researchos.persistence.run import exclusive_run
from researchos.persistence.sqlite_paths import sqlite_path
from researchos.persistence.usage import readonly_ledger, recorded_usage
from researchos.service import read_manifest, run_directory
from researchos.storage import read_rows, retry_sharing_violation
from researchos.tools.pdf_index import WINDOW
from researchos.topic_registry import read_materials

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
HistoryStatus = Literal[
    "queued",
    "running",
    "completed",
    "partial",
    "insufficient_evidence",
    "awaiting_approval",
    "failed",
    "incomplete",
]
HistorySource = Literal["library", "online", "offline"]


def user_run(root: Path, run_id: str) -> Path:
    directory = run_directory(root, run_id)
    if directory.is_symlink() or directory.resolve().parent != root.resolve():
        raise FileNotFoundError("未找到该运行 ID")
    return directory


def select(directory: Path, sql: str, values: tuple[int, ...] = ()) -> list[tuple[Any, ...]]:
    try:
        with readonly_ledger(directory) as conn:
            return conn.execute(sql, values).fetchall()
    except (FileNotFoundError, sqlite3.OperationalError):
        # During the queue-to-running handoff the schema can still be initializing.
        return []


def events_after(directory: Path, after: int = 0) -> list[Event]:
    if sqlite_path(directory / "run.sqlite3").is_file():
        try:
            return [
                Event.model_validate_json(raw)
                for (raw,) in select(
                    directory, "SELECT value FROM events WHERE id > ? ORDER BY id", (after,)
                )
            ]
        except (OSError, sqlite3.DatabaseError, ValueError):
            # An exported timeline may still be intact after a ledger failure.
            pass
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
        return json.loads(retry_sharing_violation(path.read_bytes))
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
    if request and request.paper_study and status in ("partial", "insufficient_evidence"):
        try:
            revision = select(directory, "SELECT value FROM state WHERE key='study_revision'")
            if revision and json.loads(revision[0][0]) != manifest.get("study_revision", 0):
                status = "incomplete"
        except (OSError, sqlite3.DatabaseError, TypeError, ValueError):
            pass  # The exported report can still be read if the ledger is unavailable.
    # report.json precedes the Markdown export, final manifest and release of the run lock.
    ready = status not in ("running", "queued") and (directory / "report.json").is_file()
    if request and request.paper_study and status == "incomplete":
        ready = False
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
            task_view: dict[str, object] = {
                "task_id": event.task_id,
                "status": "running"
                if event.event_type == "worker_started"
                else ("skipped" if event.event_type == "task_skipped" else event.public_summary),
                "reason": event.public_summary
                if event.event_type == "task_skipped"
                else (event.details.get("error_code")),
            }
            if request and request.topic_study and event.event_type == "worker_merged":
                for key in ("source_ids", "evidence_ids"):
                    if key in event.details:
                        task_view[key] = event.details[key]
            latest[event.task_id] = task_view
    exported = {}
    if header["status"] not in ("queued", "running", "awaiting_approval", "incomplete"):
        try:
            exported = _history_record(directory / "usage.json", directory.lstat()) or {}
        except (OSError, ValueError, RecursionError):
            pass
    ledger = recorded_usage(directory)
    usage = public_usage(ledger, exported)
    audit = None
    if header["mode"] == "live" and header["status"] not in ("queued", "running") and ledger:
        audit = audit_model_calls(directory, ledger, exported, rows)
    try:
        cancelled = bool(
            select(directory, "SELECT value FROM state WHERE key='cancelled' AND value='true'")
        )
    except (OSError, sqlite3.DatabaseError, ValueError):
        cancelled = False
    return {
        **header,
        **(
            {
                "topic_study": True,
                "topic_options": request.model_dump(
                    include={
                        "report_language",
                        "max_tools",
                        "max_rounds",
                        "max_model_calls",
                        "require_approval",
                    }
                ),
            }
            if request and request.topic_study
            else {}
        ),
        **(
            {"adaptive_revision": request.paper_study.adaptive_revision or 1}
            if request and request.paper_study and request.paper_study.adaptive
            else {}
        ),
        **({"parent_run_id": request.parent_run_id} if request and request.parent_run_id else {}),
        "plans": plans,
        "tasks": read_json(directory / "task_results.json", latest),
        "gap": gap,
        "usage": usage,
        "model_audit": audit,
        "source_count": source_count,
        "library_count": len(request.library_ids or ())
        if request and not request.paper_study
        else header.get("library_count", 0),
        "publication_years": request.publication_years if request else None,
        "publication_dates": request.publication_dates if request else None,
        "research_date": request.research_date if request else None,
        "paper_sort": request.paper_sort if request else None,
        "paper_sources": request.paper_sources if request else None,
        "remaining": remaining_budget(request, usage) if request else None,
        "error": read_json(directory / "api_error.json"),
        "cancel_requested": cancelled,
    }


def recent_runs(root: Path) -> Iterator[Path]:
    folders = []
    try:
        root_info = root.lstat()
        if not stat.S_ISDIR(root_info.st_mode) or _reparse(root_info):
            return
        with os.scandir(root) as entries:
            for entry in entries:
                if not re.fullmatch("[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", entry.name):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue  # A concurrent deletion can move a folder during the scan.
                if stat.S_ISDIR(info.st_mode) and not _reparse(info):
                    folders.append((info.st_mtime_ns, entry.name))
    except (FileNotFoundError, NotADirectoryError):
        return
    folders.sort(reverse=True)
    for _, name in folders:
        yield root / name


def history_source(request: Request | None, retrieval: object) -> HistorySource | None:
    if not request or "mode" not in request.model_fields_set:
        return None  # The Request default is not evidence of a legacy run's origin.
    if request.library_ids or request.paper_study:
        return "library"
    if request.mode == "offline":
        return "offline"
    if retrieval not in (None, "online_papers"):
        return None
    return "online"


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _regular(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and not _reparse(info) and info.st_nlink == 1


def _checked_bytes(path: Path, parent: os.stat_result, limit: int) -> bytes | None:
    """Read only the checked file, even across concurrent replacement."""
    try:
        before = path.lstat()
    except FileNotFoundError:
        return None
    if not _regular(before) or before.st_size > limit:
        raise ValueError("历史文件不可用")
    if sys.platform == "win32":
        flags = os.O_BINARY
    else:
        flags = os.O_NOFOLLOW | os.O_NONBLOCK
    fd = retry_sharing_violation(lambda: os.open(path, os.O_RDONLY | flags))
    with os.fdopen(fd, "rb") as stream:
        current = os.fstat(fd)
        if (
            not _regular(current)
            or not os.path.samestat(before, current)
            or not os.path.samestat(parent, path.parent.lstat())
            or current.st_size != before.st_size
        ):
            raise ValueError("历史文件已更改")
        payload = stream.read(current.st_size + 1)
    if len(payload) != current.st_size:
        raise ValueError("历史文件写入未完成")
    return payload


def _history_record(path: Path, parent: os.stat_result) -> dict[str, object] | None:
    payload = _checked_bytes(path, parent, 256 * 1024)
    if payload is None:
        return None
    record = json.loads(payload, object_pairs_hook=_unique_fields)
    if not isinstance(record, dict):
        raise ValueError("历史记录格式错误")
    return record


def _report_ready(folder: Path, status: str) -> bool:
    if status in ("running", "queued"):
        return False
    try:
        return _regular((folder / "report.json").lstat())
    except OSError:
        return False


def _history_status(
    folder: Path, parent: os.stat_result, active: bool, header: dict[str, object]
) -> str:
    """Avoid creating or following an archive's .run.lock on POSIX during listing."""
    if active or header.get("status") not in ("queued", "running"):
        return run_status(folder, active, header)
    if sys.platform == "win32":
        return run_status(folder, active, header)
    else:
        from fcntl import LOCK_NB, LOCK_SH, flock

        try:
            fd = os.open(folder / ".run.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return "incomplete"
        with os.fdopen(fd, "rb"):
            if not _regular(os.fstat(fd)) or not os.path.samestat(parent, folder.lstat()):
                raise ValueError("历史运行锁不可用")
            try:
                flock(fd, LOCK_SH | LOCK_NB)
            except BlockingIOError:
                return "running"
        return "incomplete"


def history_items(
    root: Path,
    active: Callable[[str], bool],
    scrub: Redactor,
    query: str,
    status: HistoryStatus | None,
    source: HistorySource | None,
) -> Iterator[dict[str, object]]:
    terms = set(normalize("NFKC", query).casefold().split())
    for folder in recent_runs(root):
        try:
            parent = folder.lstat()
            if not stat.S_ISDIR(parent.st_mode) or _reparse(parent):
                continue
            header = _history_record(folder / "manifest.json", parent) or {}
            if header.get("run_id", folder.name) != folder.name:
                continue
            if header.get("status", "incomplete") not in get_args(HistoryStatus):
                continue
            state = _history_status(folder, parent, active(folder.name), header)
            if status and status != state:
                continue
            raw_request = _history_record(folder / "request.json", parent)
            if (not header and raw_request is None) or not os.path.samestat(parent, folder.lstat()):
                continue
            request = Request.model_validate(raw_request) if raw_request is not None else None
        except (OSError, ValueError, RecursionError):
            continue  # A damaged archive must not hide the rest of the history.
        origin = history_source(request, header.get("retrieval"))
        if source and source != origin:
            continue
        question = scrub.text(request.question) if request else ""
        raw = header.get("model")
        model = scrub.text(raw) if isinstance(raw, str) and len(raw) <= 240 else None
        if model and (
            not model.isprintable() or "://" in model or model.startswith(("/", "~", "\\"))
        ):
            model = None
        if terms:
            text = normalize("NFKC", question + " " + (model or "")).casefold()
            if not all(term in text for term in terms):
                continue
        finished = header.get("finished_at")
        try:
            if isinstance(finished, str):
                datetime.fromisoformat(finished)
            else:
                finished = None
        except ValueError:
            finished = None
        mode = request.mode if request else header.get("mode", "offline")
        yield {
            "run_id": folder.name,
            "status": state,
            "mode": mode if mode in ("offline", "live", "papers") else None,
            "question": question,
            "report_ready": _report_ready(folder, state),
            "finished_at": finished,
            "model": model,
            "source": origin,
            "library_count": len(request.library_ids or ())
            if request and not request.paper_study
            else header.get("library_count", 0),
        }


_MATERIALS = ("report.json", "sources.jsonl", "snapshots.jsonl", "evidence.jsonl")
_RUN_FILES = (*_MATERIALS[1:], "request.json", "manifest.json", "run.sqlite3", "retrieval.json")


def checked_materials(directory: Path) -> tuple[Report, Ledger]:
    """Verify the saved report and exact citation spans, including PDF-only reports."""
    report, ledger, checked = _checked_report(directory)
    if not checked:
        raise ValueError("本次报告缺少可核对的主张摘要，仅供阅读")
    return report, ledger


def _checked_report(
    directory: Path, *, require_receipt: bool = False
) -> tuple[Report, Ledger, bool]:
    parent = directory.lstat()
    if not stat.S_ISDIR(parent.st_mode) or _reparse(parent):
        raise ValueError("归档目录不可用")
    files = [directory / name for name in _MATERIALS]
    before = [file.lstat() for file in files]
    if not all(map(_regular, before)):
        raise ValueError("原始研究资料不可用")
    manifest = _history_record(directory / "manifest.json", parent)
    report, ledger = read_materials(directory)
    if manifest is not None and (
        manifest.get("run_id") != directory.name
        or manifest.get("status") != report.status
        or manifest.get("mode") != report.mode
        or manifest.get("stop_reason", report.stop_reason) != report.stop_reason
    ):
        raise ValueError("报告与运行清单不一致")
    checked = True
    if report.mode == "live" and (
        report.library_titles or any(ref.source.library_id for ref in report.references)
    ):
        log = _checked_bytes(directory / "events.jsonl", parent, 32 * 1024**2)
        checked = check_claim_receipts(directory, report, log, require_receipt=require_receipt)
    for file, saved in zip(files, before, strict=True):
        after = file.lstat()
        if (
            not _regular(after)
            or not os.path.samestat(saved, after)
            or saved.st_size != after.st_size
            or saved.st_mtime_ns != after.st_mtime_ns
        ):
            raise ValueError("核验期间研究资料已变化")
    if not os.path.samestat(parent, directory.lstat()) or manifest != _history_record(
        directory / "manifest.json", parent
    ):
        raise ValueError("核验期间研究归档已变化")
    return report, ledger, checked


def report_actions_allowed(directory: Path, report: Report, ledger: Ledger) -> bool:
    """A complete citation export can be read without permission to send it to a model."""
    if report.mode == "offline":
        return True
    try:
        parent = directory.lstat()
        header = _history_record(directory / "manifest.json", parent) or {}
        request = Request.model_validate(_history_record(directory / "request.json", parent))
        with readonly_ledger(directory) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            rows = db.execute(
                "SELECT key,value FROM state WHERE key IN "
                "('request','thread_id','ledger','pdf_versions','pdf_titles',"
                "'study_papers','study_revision','pdf_index_sha256')"
            ).fetchall()
        state = dict(rows)
        saved = Request.model_validate_json(state["request"])
        stored = Ledger()
        stored.restore(json.loads(state["ledger"]))
        required = {"user_id", "project_id", "question", "mode"}
        if (
            len(state) != len(rows)
            or not required <= request.model_fields_set
            or not required <= saved.model_fields_set
            or (request.user_id, request.project_id) != ("local", "default")
            or request.question != report.question
            or request.mode != report.mode
            or header.get("run_id") != directory.name
            or not header.get("thread_id")
            or header["thread_id"] != json.loads(state["thread_id"])
            or header.get("mode") != report.mode
            or header.get("status") != report.status
            or header.get("stop_reason", report.stop_reason) != report.stop_reason
            or stored.sources != ledger.sources
            or stored.snapshots != ledger.snapshots
            or stored.evidence != ledger.evidence
        ):
            return False
        if request.paper_study:
            if not saved.library_ids:
                # The acquisition-only report has its own first-PDF permission.
                return False
            resolved = [p for p in report.study_papers if p.status in ("local", "downloaded")]
            if (
                saved.model_copy(update={"library_ids": None}) != request
                or tuple(p.library_id for p in resolved) != (saved.library_ids or ())
                or json.loads(state["study_papers"])
                != [p.model_dump(mode="json") for p in report.study_papers]
                or json.loads(state.get("study_revision", "0")) != header.get("study_revision", 0)
            ):
                return False
        elif saved != request or report.study_papers:
            return False
        if saved.library_ids:
            versions, titles = json.loads(state["pdf_versions"]), json.loads(state["pdf_titles"])
            return (
                header.get("retrieval") == "library_pdf"
                and header.get("pdf_index_sha256") == json.loads(state["pdf_index_sha256"])
                and set(saved.library_ids) == versions.keys() == titles.keys()
                and sorted(titles.values()) == sorted(report.library_titles)
                and all(
                    s.library_id
                    and versions[s.library_id] == s.content_hash
                    and titles[s.library_id] == s.title
                    for s in ledger.sources.values()
                )
                and all(
                    versions[p.library_id] == p.sha256 and titles[p.library_id] == p.title
                    for p in (report.comparison.papers if report.comparison else ())
                )
            )
        return not report.library_titles and not any(s.library_id for s in ledger.sources.values())
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        LookupError,
        AttributeError,
        RecursionError,
    ):
        return False


def _report_bytes(report: Report) -> bytes:
    return body(report.model_dump(mode="json")).encode()


def citation_export(directory: Path, fmt: str, *, attachment: bool) -> tuple[bytes, bool, bool]:
    """Return the checked bytes directly. Never reopen an unchecked attachment by path."""
    parent = directory.lstat()
    if not stat.S_ISDIR(parent.st_mode) or _reparse(parent):
        raise ValueError("归档目录不可用")
    if not any(os.path.lexists(directory / name) for name in _RUN_FILES):
        # Legacy loose downloads have neither run metadata nor a citation ledger.
        # They may be copied out, but can never authorize a new research job.
        raw = _checked_bytes(directory / f"report.{fmt}", parent, 32 * 1024**2)
        if raw is None or any(os.path.lexists(directory / name) for name in _RUN_FILES):
            raise ValueError("报告不可用")
        if not attachment:
            return (
                _report_bytes(Report.model_validate_json(raw)),
                False,
                False,
            )
        return raw, False, False
    report, ledger, checked = _checked_report(directory)
    if fmt == "json":
        interactive = (
            checked and not attachment and report_actions_allowed(directory, report, ledger)
        )
        return _report_bytes(report), checked, interactive
    usage = _history_record(directory / "usage.json", parent) or {}
    counters = ("local_tool_calls", "external_tool_calls", "model_calls")
    totals = [usage.get(k) for k in counters]
    values = [v for v in totals if type(v) is int and v >= 0]
    if len(values) != len(counters):
        raise ValueError("归档用量不完整")
    return markdown(report, *values).encode(), checked, False


def _linked_table_warnings(
    directory: Path, identifier: str, card: Ledger, report_sha256: str
) -> dict[str, object] | None:
    """Bind the advisory to the exact displayed edition, claim and page snapshot."""
    try:
        report, ledger, checked = _checked_report(directory, require_receipt=True)
        item = card.evidence[identifier]
        if (
            not checked
            or report.mode != "live"
            or not report.library_titles
            or report.status not in ("completed", "partial")
            or sha256(_report_bytes(report)).hexdigest() != report_sha256
            or not report_actions_allowed(directory, report, ledger)
            or ledger.evidence.get(identifier) != item
            or ledger.snapshots.get(item.snapshot_id) != card.snapshots[item.snapshot_id]
        ):
            return None
        refs = [ref for ref in report.references if ref.evidence.evidence_id == identifier]
        if (
            len(refs) != 1
            or refs[0].evidence != item
            or refs[0].source != card.citation_source(identifier)
        ):
            return None
        claims = tuple(report.iter_claims())
        if len({claim.claim_id for claim in claims}) != len(claims):
            return None
        warnings = table_warnings(
            (claim for claim in claims if claim.evidence_ids == (identifier,)),
            ledger.evidence,
            ledger.snapshots,
        )
        if warnings:
            return {
                "report_sha256": report_sha256,
                "items": [{"claim_id": key, "message": text} for key, text in warnings.items()],
            }
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
        RecursionError,
    ):
        # Optional diagnostics cannot block historical evidence or context reads.
        return None
    return None


def evidence_view(
    directory: Path, identifier: str, *, context: bool = False, report_sha256: str | None = None
) -> dict[str, object]:
    ledger = Ledger()
    rows = select(directory, "SELECT value FROM state WHERE key='ledger'")
    if rows:
        ledger.restore(json.loads(rows[0][0]))
    else:
        from researchos.contracts import Evidence, Snapshot, Source

        if not (directory / "evidence.jsonl").is_file():
            raise FileNotFoundError("证据尚不可用")
        ledger.evidence.update(
            (v.evidence_id, v) for v in read_rows(directory / "evidence.jsonl", Evidence)
        )
        ledger.sources.update(
            (v.source_id, v) for v in read_rows(directory / "sources.jsonl", Source)
        )
        if (directory / "snapshots.jsonl").is_file():
            ledger.snapshots.update(
                (v.snapshot_id, v) for v in read_rows(directory / "snapshots.jsonl", Snapshot)
            )
    evidence = ledger.evidence.get(identifier)
    if evidence is None or evidence.source_id not in ledger.sources:
        raise FileNotFoundError("未找到该证据")
    verified = ledger.verifies(identifier)
    source = ledger.citation_source(identifier) if verified else ledger.sources[evidence.source_id]
    displayed = source.model_dump(mode="json")
    if not verified and evidence.scope == "abstract":
        displayed["canonical_url"] = None
    result: dict[str, object] = {
        "evidence": evidence.model_dump(mode="json"),
        "source": displayed,
        "verified": verified,
    }
    # Use only the ledger's verified physical page, even if the library PDF has changed.
    if verified and source.library_id and evidence.locator.page is not None:
        if (
            report_sha256
            and re.fullmatch("[0-9a-f]{64}", report_sha256)
            and evidence.locator.table_index is None
        ):
            warnings = _linked_table_warnings(directory, identifier, ledger, report_sha256)
            if warnings:
                result["table_warnings"] = warnings
        page = ledger.snapshots[evidence.snapshot_id].text
        start, end = evidence.locator.start, evidence.locator.end
        if start > 0 or end < len(page):
            result["context_available"] = True
            if context:
                result["context"] = {
                    "before": page[max(0, start - WINDOW) : start],
                    "after": page[end : end + WINDOW],
                }
    return result
