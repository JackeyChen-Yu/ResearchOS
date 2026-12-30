"""Locate candidate passages in one archived study PDF. Never add or change evidence."""

import argparse
import json
import sys
from collections.abc import Sequence
from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
from pathlib import Path
from typing import Any, NoReturn

from researchos.evidence.ledger import pdf_page_identity, pdf_source_id
from researchos.persistence.library import page_documents
from researchos.persistence.redact import Redactor
from researchos.tools.fulltext import MAX_PDF_BYTES
from researchos.tools.papers import study_identifier
from researchos.tools.pdf_index import EXTRACTION_VERSION, PDFIndex, extract_pages, terms
from researchos.topic_registry import read_materials


def _local(path: Path) -> Path:
    path = path.absolute()
    if (
        path.drive.startswith("\\\\")
        or path.as_posix().startswith("//")
        or path.is_symlink()
        or path.is_junction()
        or path.resolve() != path
    ):
        raise ValueError("请选择本机普通路径")
    return path


def inspect_gap(
    run_dir: Path, pdf: Path, phrases: Sequence[str], *, limit: int = 5, text: bool = False
) -> dict[str, Any]:
    if (
        type(limit) is not int
        or not 1 <= limit <= 10
        or type(text) is not bool
        or not 1 <= len(phrases) <= 8
        or any(not 1 <= len(p) <= 160 or Redactor().text(p) != p for p in phrases)
    ):
        raise ValueError("查询参数无效")
    groups = [tuple(terms(p)) for p in phrases]
    words = tuple(dict.fromkeys(word for group in groups for word in group))
    if not all(groups) or len(set(groups)) != len(groups) or sum(map(len, groups)) > 48:
        raise ValueError("请使用不同的词组，总计最多 48 个词元")
    run_dir, pdf = _local(run_dir), _local(pdf)
    if pdf.suffix.lower() != ".pdf" or not pdf.is_file():
        raise ValueError("需要 PDF")
    for name in ("report.json", "sources.jsonl", "snapshots.jsonl", "evidence.jsonl"):
        path = _local(run_dir / name)
        if not path.is_file() or path.stat().st_size > 32_000_000:
            raise ValueError("缺少研究文件或文件过大")
    report, ledger = read_materials(run_dir)
    with pdf.open("rb") as stream:
        data = stream.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        raise ValueError("PDF 过大")
    sha = sha256(data).hexdigest()
    matches = [
        p for p in report.study_papers if p.status in {"local", "downloaded"} and p.sha256 == sha
    ]
    if len(matches) != 1 or not (key := matches[0].library_id):
        raise ValueError("指定 PDF 版本与本次研究不符")
    paper = matches[0]
    _, version = study_identifier(paper.identifier)
    source_id = pdf_source_id(key, sha)
    if (
        (version and paper.version and version != paper.version)
        or any(
            s.library_id == key and (s.content_hash != sha or s.source_id != source_id)
            for s in ledger.sources.values()
        )
        or any(p.library_id == key and p.sha256 != sha for p in report.study_papers)
    ):
        raise ValueError("论文版本冲突")
    # Keep parser diagnostics (which can include PDF content) off the CLI.
    with redirect_stderr(StringIO()):
        pages = extract_pages(data)
    index = PDFIndex(list(page_documents(key, paper.title or key, sha, pages)))
    scores = index.bm25.search(words)
    exact: dict[int, list[int]] = {}
    for i in scores:
        passage = index.passages[i]
        tokens = " " + " ".join(terms(passage.doc.text[passage.start : passage.end])) + " "
        exact[i] = [n for n, group in enumerate(groups, 1) if " " + " ".join(group) + " " in tokens]
    # Prioritize complete token sequences before cutting the BM25 list.
    order = sorted(scores, key=lambda i: (-len(exact[i]), -scores[i], i))
    cited = {r.evidence.evidence_id: r.number for r in report.references}
    hits: list[dict[str, Any]] = []
    for i in order[:limit]:
        p = index.passages[i]
        meta = p.doc.pdf
        if meta is None:
            raise ValueError("缺少页码")
        span = p.doc.text[p.start : p.end]
        hit: dict[str, Any] = {
            "page": meta.page,
            "start": p.start,
            "end": p.end,
            "matched_phrases": exact[i],
            "status": "not_registered",
        }
        if evidence := ledger.evidence.get(p.evidence_id):
            loc = evidence.locator
            if (
                evidence.source_id != source_id
                or evidence.snapshot_id != pdf_page_identity(p.doc)[2]
                or ledger.snapshots[evidence.snapshot_id].text != p.doc.text
                or loc.page != meta.page
                or loc.table_index is not None
                or (loc.start, loc.end) != (p.start, p.end)
                or evidence.exact_span != span
            ):
                raise ValueError("原文定位不一致")
            hit.update(status="registered_uncited", evidence_id=evidence.evidence_id)
            if evidence.evidence_id in cited:
                hit.update(status="cited", reference=cited[evidence.evidence_id])
        if text:
            if Redactor().text(span) != span:
                raise ValueError("片段含敏感内容")
            hit["text"] = span
        hits.append(hit)
    return {
        "pdf_sha256": sha,
        "library_id": key,
        "extraction_version": EXTRACTION_VERSION,
        "candidate_count": len(order),
        "hits": hits,
        "model_requests": 0,
        "external_requests": 0,
    }


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise ValueError("参数无效")


def main(argv: Sequence[str] | None = None) -> int:
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--pdf", required=True, type=Path)
    parser.add_argument("--phrase", required=True, action="append", help="单词或短语，可重复")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--text", action="store_true", help="在输出中包含所选原文片段")
    try:
        args = parser.parse_args(argv)
        result = inspect_gap(args.run_dir, args.pdf, args.phrase, limit=args.limit, text=args.text)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, OverflowError):
        print("请核对归档、所选论文的 PDF 版本、检索词及敏感信息。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
