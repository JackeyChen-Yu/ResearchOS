"""Resolve one missing comparison cell against the parent run's saved PDF scope."""

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException
from pydantic import StrictBool

from researchos.api.views import _history_record, checked_materials
from researchos.contracts import (
    DIMENSION_LABELS,
    ComparisonPaper,
    Contract,
    Dimension,
    LibraryID,
    Report,
    Request,
)
from researchos.evidence.ledger import Ledger
from researchos.paper_study import STUDY_RESULTS
from researchos.persistence.run import exclusive_run
from researchos.persistence.usage import readonly_ledger


class Supplement(Contract):
    library_id: LibraryID
    field: Dimension
    allow_external: StrictBool = False

    def question(self, original: str) -> str:
        text = (
            f"请只补查所选论文的「{DIMENSION_LABELS[self.field]}」，引用支持结论的原文。"
            "若未找到依据，请明确说明。以下原研究问题仅作背景。\n" + original
        )
        return text if len(text) <= 4000 else text[:3999] + "…"


def _resolved_parent(
    directory: Path,
    parent: Request,
    report: Report,
    papers: dict[str, ComparisonPaper],
    header: dict[str, object],
    ledger: Ledger,
) -> Request:
    # request.json records consent before acquisition. Only the ledger has the
    # final PDF selection, including any later confirmed study continuation.
    # A readable export is not permission to start a billable child. Check the
    # original scope and resolution even for a direct multi-PDF library request.
    with readonly_ledger(directory) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        rows = db.execute(
            "SELECT key, value FROM state WHERE key IN "
            "('request','pdf_versions','pdf_titles','study_papers','study_revision',"
            "'thread_id','retriever','pdf_index_sha256','ledger')"
        ).fetchall()
    state: dict[str, str] = dict(rows)
    saved = Request.model_validate_json(state["request"])
    archived = Ledger()
    archived.restore(json.loads(state["ledger"]))
    retriever = json.loads(state["retriever"])
    index = json.loads(state["pdf_index_sha256"])
    thread = json.loads(state["thread_id"])
    versions = {key: row.sha256 for key, row in papers.items()}
    titles = {key: row.title for key, row in papers.items()}
    if (
        len(rows) != len(state)
        or not isinstance(thread, str)
        or not thread
        or header.get("thread_id") != thread
        or not isinstance(index, str)
        or not re.fullmatch("[0-9a-f]{64}", index)
        or header.get("pdf_index_sha256") != index
        or not isinstance(retriever, dict)
        or retriever.get("mode") != parent.retrieval
        or header.get("retriever") != retriever
        or json.loads(state["pdf_versions"]) != versions
        or json.loads(state["pdf_titles"]) != titles
        or archived.sources != ledger.sources
        or archived.snapshots != ledger.snapshots
        or archived.evidence != ledger.evidence
        or not _SCOPE_KEYS <= saved.model_fields_set
    ):
        raise ValueError("PDF 快照已变化")

    if not parent.paper_study:
        if (
            report.study_papers
            or "study_papers" in state
            or "study_source_titles" in header
            or "study_revision" in state
            or "study_revision" in header
            or saved != parent
        ):
            raise ValueError("原始研究范围不一致")
        return parent

    sources = STUDY_RESULTS.validate_json(state["study_papers"])
    resolved = tuple(p for p in sources if p.status in ("local", "downloaded"))
    revision = json.loads(state.get("study_revision", "0"))
    if (
        parent.library_ids is not None
        or saved.model_copy(update={"library_ids": None}) != parent
        or tuple(p.identifier for p in sources) != parent.paper_study.identifiers
        or sources != report.study_papers
        or tuple(p.library_id for p in resolved) != saved.library_ids
        or {p.library_id: p.sha256 for p in resolved} != versions
        or header.get("study_source_titles", titles) != titles
        or type(revision) is not int
        or type(header.get("study_revision", 0)) is not int
        or revision < 0
        or revision != header.get("study_revision", 0)
    ):
        raise ValueError("指定论文与已解析的原文不一致")
    return saved


_SCOPE_KEYS = {
    "user_id",
    "project_id",
    "mode",
    "question",
    "strategy",
    "retrieval",
    "output",
    "require_approval",
    "report_language",
}


def supplement_target(directory: Path, data: Supplement) -> tuple[Request, ComparisonPaper]:
    try:
        with exclusive_run(directory):
            # run_header() fills missing display fields from defaults and the
            # directory name. Authorization must use exactly what was recorded.
            folder = directory.lstat()
            header = _history_record(directory / "manifest.json", folder) or {}
            request = _history_record(directory / "request.json", folder)
            parent = Request.model_validate(request)
            finished = header.get("finished_at")
            if (
                not _SCOPE_KEYS <= parent.model_fields_set
                or (parent.user_id, parent.project_id) != ("local", "default")
                or parent.mode != "live"
                or parent.output != "report"
                or parent.strategy != "F"
                or parent.parent_run_id is not None
                or header.get("run_id") != directory.name
                or header.get("mode") != parent.mode
                or header.get("strategy") != parent.strategy
                or header.get("retrieval") != "library_pdf"
                or header.get("tools") != ["search_local"]
                or header.get("status") not in ("completed", "partial", "insufficient_evidence")
                or not isinstance(finished, str)
                or datetime.fromisoformat(finished).tzinfo is None
            ):
                raise ValueError("缺少原始研究身份或完整运行范围")
            report, ledger = checked_materials(directory)
            if not report.comparison:
                raise HTTPException(409, "该报告没有可补查的论文对比表")
            papers = {row.library_id: row for row in report.comparison.papers}
            parent = _resolved_parent(directory, parent, report, papers, header, ledger)
            if header != _history_record(directory / "manifest.json", folder) or request != (
                _history_record(directory / "request.json", folder)
            ):
                raise ValueError("原研究记录已变化")
    except (OSError, ValueError, KeyError, TypeError, RecursionError, sqlite3.DatabaseError):
        raise HTTPException(409, "无法核对原研究范围或本机账本，不能发起补查") from None

    if (
        header.get("status") != report.status
        or header.get("stop_reason") != report.stop_reason
        or report.mode != parent.mode
        or report.question != parent.question
        or set(parent.library_ids or ()) != set(papers)
        or len(papers) != len(report.comparison.papers)
    ):
        raise HTTPException(409, "原报告与研究记录不一致，无法补查")
    target = papers.get(data.library_id)
    if target is None:
        raise HTTPException(422, "请选择原报告中的论文")
    if data.field in target.cells:
        raise HTTPException(409, "该项已有依据，请选择缺少依据的单元格")
    return parent, target
