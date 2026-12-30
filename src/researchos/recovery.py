"""Verify a resumable request before authorization and again under the run lock."""

import json
import sqlite3
from pathlib import Path

from researchos.config import Settings
from researchos.contracts import Request
from researchos.paper_study import STUDY_RESULTS

_MISMATCH = "研究请求与检查点不一致，请核对原记录，不能继续执行"


def recovery_request(
    directory: Path, db: sqlite3.Connection, authorized: Request | None = None
) -> Request:
    """The public request predates PDF acquisition. Only resolved IDs may be added."""
    try:
        path = directory / "request.json"
        if path.is_symlink() or not path.is_file():
            raise ValueError
        public = Request.model_validate_json(path.read_bytes())
        rows = db.execute(
            "SELECT key,value FROM state WHERE key IN ('request','study_papers','pdf_versions')"
        ).fetchall()
        state = dict(rows)
        stored = Request.model_validate_json(state["request"])
        if len(state) != len(rows):
            raise ValueError
        if stored.paper_study and stored.library_ids:
            papers = STUDY_RESULTS.validate_json(state["study_papers"])
            resolved = [p for p in papers if p.status in ("local", "downloaded")]
            if (
                tuple(p.identifier for p in papers) != stored.paper_study.identifiers
                or tuple(p.library_id for p in resolved) != stored.library_ids
                or {p.library_id: p.sha256 for p in resolved} != json.loads(state["pdf_versions"])
            ):
                raise ValueError
            if public.library_ids is None:
                public = public.model_copy(update={"library_ids": stored.library_ids})
        if stored != public:
            raise ValueError
    except (OSError, sqlite3.Error, LookupError, ValueError, TypeError, RecursionError):
        raise ValueError(_MISMATCH) from None
    if authorized is not None and authorized != stored:
        raise ValueError("研究请求已变化，请重新核对资料来源和预算")
    return stored


def check_recovery_limits(request: Request, settings: Settings) -> None:
    """Do not silently change an existing run's signed limits or reset its usage."""
    # max_rounds is a default. Desktop requests allow 1–6 rounds and default to 4.
    if request.mode == "offline":
        return
    if (
        request.max_tools > settings.max_tool_calls
        or request.max_active_seconds > settings.max_active_seconds
        or request.max_concurrency > settings.max_concurrency
        or (
            request.mode == "live"
            and (
                request.max_model_calls > settings.max_model_calls
                or request.max_estimated_tokens > settings.max_estimated_tokens
            )
        )
    ):
        raise ValueError("原研究预算超过当前服务上限，已保留原记录，请核对设置或新建研究")
