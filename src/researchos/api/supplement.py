"""Resolve one missing comparison cell against the parent run's saved PDF scope."""

import json
from pathlib import Path

from fastapi import HTTPException
from pydantic import StrictBool

from researchos.api.views import run_header, select
from researchos.contracts import (
    DIMENSION_LABELS,
    ComparisonPaper,
    Contract,
    Dimension,
    LibraryID,
    Report,
    Request,
)
from researchos.persistence.run import exclusive_run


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


def supplement_target(directory: Path, data: Supplement) -> tuple[Request, ComparisonPaper]:
    try:
        with exclusive_run(directory):
            if any(
                (directory / name).is_symlink()
                for name in ("request.json", "report.json", "manifest.json", "run.sqlite3")
            ):
                raise HTTPException(409, "原报告不可用")
            header, parent = run_header(directory, False)
            if not parent or not header["report_ready"]:
                raise HTTPException(409, "原研究尚未完成或报告不可用")
            report = Report.model_validate_json((directory / "report.json").read_bytes())
            saved = select(directory, "SELECT value FROM state WHERE key='pdf_versions'")
            versions = json.loads(saved[0][0]) if saved else None
    except (OSError, ValueError):
        raise HTTPException(409, "原报告暂不可用，请检查研究记录") from None

    if not report.comparison or not parent.library_ids:
        raise HTTPException(409, "该报告没有可补查的论文对比表")
    papers = {row.library_id: row for row in report.comparison.papers}
    if (
        header["status"] != report.status
        or parent.mode != "live"
        or report.mode != parent.mode
        or report.question != parent.question
        or set(parent.library_ids) != set(papers)
        or len(papers) != len(report.comparison.papers)
        or (versions is not None and versions != {k: v.sha256 for k, v in papers.items()})
    ):
        raise HTTPException(409, "原报告与研究记录不一致，无法补查")
    target = papers.get(data.library_id)
    if target is None:
        raise HTTPException(422, "请选择原报告中的论文")
    if data.field in target.cells:
        raise HTTPException(409, "该项已有依据，请选择缺少依据的单元格")
    return parent, target
