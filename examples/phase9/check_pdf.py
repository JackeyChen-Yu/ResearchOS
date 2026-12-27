"""Public, local PDF smoke test. No answer generation or relevance grading."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi.testclient import TestClient

from researchos.api.app import create_app
from researchos.config import Settings
from researchos.contracts import SearchArgs
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import Library
from researchos.tools.embedding import MODEL_ID
from researchos.tools.pdf_index import extract_pages
from researchos.tools.reranker import MODEL_ID as RERANK_ID

PDF_HASH = "0778dadbd82bcb56728f010aaed63a2e9b2476d17c50ce91278462cd808316aa"
QUERY = "用于过滤拼写错误的逻辑回归分类器使用了哪些特征？"


def check(pdf: Path, model: Path) -> dict:
    raw = pdf.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PDF_HASH:
        raise ValueError("请使用记录中指定版本的公开论文 arXiv:1911.12893")
    pages = extract_pages(raw)
    result = {}
    with TemporaryDirectory() as temp:
        root = Path(temp)
        config = Settings(_env_file=None, researchos_data_dir=root, embedding_model_dir=model)
        with TestClient(create_app(config, root / "runs"), base_url="http://127.0.0.1") as api:
            item = (
                api.post(
                    "/api/library/import",
                    params={"title": "GitHub Typo Corpus"},
                    headers={"Content-Type": "application/pdf"},
                    content=raw,
                )
                .raise_for_status()
                .json()
            )
            for mode in ("baseline", "embedding", "rrf"):
                start = perf_counter()
                response = (
                    api.post(
                        "/api/library/search",
                        json={
                            "paper_ids": [item["id"]],
                            "query": QUERY,
                            "limit": 5,
                            "pdf_versions": {item["id"]: PDF_HASH},
                            "retrieval": mode,
                        },
                    )
                    .raise_for_status()
                    .json()
                )
                elapsed = round((perf_counter() - start) * 1000, 3)
                spans = []
                for hit in response["hits"]:
                    page, left, right = hit["page"], hit["start"], hit["end"]
                    if (
                        hit["sha256"] != PDF_HASH
                        or hit["paper_id"] != item["id"]
                        or not 1 <= page <= len(pages)
                        or not 0 <= left < right <= len(pages[page - 1])
                        or pages[page - 1][left:right] != hit["excerpt"]
                    ):
                        raise ValueError("PDF 引文定位错误")
                    spans.append([page, left, right])
                if mode != "baseline" and not spans:
                    raise ValueError("语义检索未返回候选")
                result[mode] = {"api_ms": elapsed, "verified_spans": spans}
    return {
        "arxiv": "1911.12893",
        "sha256": PDF_HASH,
        "pages": len(pages),
        "query": QUERY,
        "model": MODEL_ID,
        "searches": result,
    }


def check_rerank(pdf: Path, model: Path, ranker: Path) -> dict:
    raw = pdf.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PDF_HASH:
        raise ValueError("PDF 与原对照版本不一致")
    pages = extract_pages(raw)
    query = SearchArgs(terms=(QUERY,), match="any", limit=5)
    with TemporaryDirectory() as temp:
        library = Library(Path(temp))
        item = library.put_pdf(raw, title="GitHub Typo Corpus")
        corpus = library.corpus((item.id,)).with_retrieval("rerank", model, ranker)
        start = perf_counter()
        result = corpus.search_ranked(query)
        elapsed = round((perf_counter() - start) * 1000, 3)
        rank = result.ranking
        stage = rank.rerank
        if not stage or stage.pairs < query.limit or not corpus.pdf_index:
            raise ValueError("重排候选不足")
        rows = {p.evidence_id: p for p in corpus.pdf_index.passages}

        def spans(keys: tuple[str, ...]) -> list[list[int]]:
            out = []
            for key in keys:
                p = rows[key]
                meta = p.doc.pdf
                if (
                    not meta
                    or meta.paper_id != item.id
                    or meta.sha256 != PDF_HASH
                    or not 1 <= meta.page <= len(pages)
                    or not 0 <= p.start < p.end <= len(pages[meta.page - 1])
                    or pages[meta.page - 1][p.start : p.end] != p.doc.text[p.start : p.end]
                ):
                    raise ValueError("候选片段无法定位至 PDF 原文")
                out.append([meta.page, p.start, p.end])
            return out

        before = spans(stage.before_ids[: query.limit])
        after = spans(rank.candidate_ids)[: query.limit]
        ledger = Ledger()
        returned = tuple(ledger.register_pdf("check", hit) for hit in result.hits)
        if returned != rank.returned_ids or not all(ledger.verifies(key) for key in returned):
            raise ValueError("重排命中与证据账本不一致")
        return {
            "arxiv": "1911.12893",
            "sha256": PDF_HASH,
            "pages": len(pages),
            "query": QUERY,
            "model": MODEL_ID,
            "reranker": RERANK_ID,
            "pairs": stage.pairs,
            "rerank_ms": stage.duration_ms,
            "search_ms": elapsed,
            "rrf_spans": before,
            "rerank_spans": after,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf", type=Path)
    parser.add_argument(
        "--model", type=Path, default=Path(".researchos/models/multilingual-e5-small")
    )
    parser.add_argument("--reranker", type=Path)
    args = parser.parse_args()
    result = (
        check_rerank(args.pdf, args.model, args.reranker)
        if args.reranker
        else check(args.pdf, args.model)
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
