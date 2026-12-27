"""Reopen historical PDF locations, then search the two same files with one direct query."""

import argparse
import csv
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from researchos.contracts import SearchArgs
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import Library
from researchos.tools.hybrid import profile
from researchos.tools.pdf_index import extract_pages

ROOT = Path(__file__).resolve().parent


def check(paths: list[Path], models: Path) -> dict:
    case = json.loads((ROOT / "feedback.json").read_bytes())
    pages = {}
    with TemporaryDirectory() as temp:
        store = Library(Path(temp))
        ids = {}
        for src, path in zip(case["papers"], paths, strict=True):
            raw = path.read_bytes()
            if sha256(raw).hexdigest() != src["sha256"]:
                raise ValueError("PDF 与原始回归版本不一致")
            item = store.put_pdf(raw, title=src["title"])
            ids[item.id] = src["arxiv"]
            pages[src["arxiv"]] = extract_pages(raw)
        corpus = store.corpus(tuple(ids))
        with (ROOT.parent / "phase8" / "citations.csv").open(encoding="utf-8") as stream:
            archive = list(csv.DictReader(stream))
        index = corpus.pdf_index
        if not index:
            raise ValueError("未获得 PDF 索引")
        spans = set()
        for p in index.passages:
            meta = p.doc.pdf
            paper = ids[meta.paper_id]
            if pages[paper][meta.page - 1][p.start : p.end] != p.doc.text[p.start : p.end]:
                raise ValueError("新窗口与 PDF 不符")
            spans.add((paper, meta.page, p.start, p.end))
        checked = []
        for row in archive:
            paper = row["arxiv_id"]
            page, start, end = (int(row[key]) for key in ("pdf_page", "start", "end"))
            text = pages[paper][page - 1][start:end]
            if (
                row["file_sha256"]
                != next(p["sha256"] for p in case["papers"] if p["arxiv"] == paper)
                or sha256(text.encode()).hexdigest() != row["excerpt_sha256"]
            ):
                raise ValueError("历史原文或文件版本不一致")
            checked.append(
                {
                    "number": int(row["number"]),
                    "excerpt_verified": True,
                    "same_window_today": (paper, page, start, end) in spans,
                }
            )
        query = SearchArgs(terms=(case["question"],), match="any", limit=5)
        searches = []
        for method in ("baseline", "rrf", "rerank"):
            start = perf_counter()
            engine = corpus.with_retrieval(
                method, models / "multilingual-e5-small", models / "mmarco-minilm"
            )
            prepared = perf_counter()
            result = engine.search_ranked(query)
            finished = perf_counter()
            rank = result.ranking
            ledger = Ledger()
            positions = []
            for key, hit in zip(rank.returned_ids, result.hits, strict=True):
                if ledger.register_pdf("direct", hit) != key or not ledger.verifies(key):
                    raise ValueError("当前引文未通过账本校验")
                meta = hit.document.pdf
                positions.append([ids[meta.paper_id], meta.page, hit.start, hit.end])
            searches.append(
                {
                    "profile": profile(method),
                    "setup_ms": round((prepared - start) * 1000, 3),
                    "search_ms": round((finished - prepared) * 1000, 3),
                    "rerank_ms": rank.rerank.duration_ms if rank.rerank else None,
                    "candidates": len(rank.candidate_ids),
                    "verified_spans": positions,
                }
            )
        return {
            "case": case["id"],
            "direct_question": True,
            "paid_requests": 0,
            "pages": {key: len(items) for key, items in pages.items()},
            "windows": len(spans),
            "historical_citations": checked,
            "searches": searches,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", nargs=2, type=Path)
    parser.add_argument("--models", type=Path, default=Path(".researchos/models"))
    args = parser.parse_args()
    print(json.dumps(check(args.pdf, args.models), ensure_ascii=False, indent=2))
