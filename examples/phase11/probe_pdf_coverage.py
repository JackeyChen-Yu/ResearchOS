"""Compare the last paper-coverage step on one pinned, public two-paper regression.

Each search runs once. Earlier per-channel candidate selection and CE batching are
unchanged. Four post-hoc anchors describe this case only, never formal answer quality.
"""

import argparse
import json
from collections.abc import Iterable, Sequence
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from typing import Any, NamedTuple

from researchos.contracts import Retriever, SearchArgs
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.tools.local import Fixture, LocalCorpus, Ranking
from researchos.tools.pdf_index import Passage, cover_papers, extract_pages

SOURCE = Path(__file__).resolve().parents[1] / "phase10"
# Canonical JSON of the complete public case, four ordered queries and post-hoc spans.
PROTOCOL_SHA256 = "10cc88d7d48517b7c5946918913c564cb481acabfbb28fb6651c9a929b20316c"
MODES: tuple[Retriever, ...] = ("bm25", "embedding", "rrf", "rerank")
K = 5
type Row = dict[str, Any]


class Span(NamedTuple):
    paper: int
    page: int
    start: int
    end: int


def inputs(paths: Sequence[Path]) -> tuple[LocalCorpus, list[SearchArgs], list[Span]]:
    case = json.loads((SOURCE / "feedback.json").read_bytes())
    queries = json.loads((SOURCE / "context-queries.json").read_bytes())
    probes = run_path(str(SOURCE / "context_probe.py"))["PROBES"]
    raw = json.dumps([case, queries, probes], sort_keys=True, separators=(",", ":")).encode()
    if sha256(raw).hexdigest() != PROTOCOL_SHA256:
        raise ValueError("公开回归题、检索条件或事后锚点已变化")
    docs: list[Fixture] = []
    numbers = {}
    for i, (paper, path) in enumerate(zip(case["papers"], paths, strict=True), 1):
        data = path.read_bytes()
        digest = sha256(data).hexdigest()
        if digest != paper["sha256"]:
            raise ValueError("PDF 摘要或顺序错误")
        numbers[paper["arxiv"]] = i
        docs.extend(page_documents(digest[:32], paper["title"], digest, extract_pages(data)))
    anchors = [Span(numbers[key], p, a, b) for key, p, a, b in probes.values()]
    return LocalCorpus(docs), [SearchArgs.model_validate(q) for q in queries], anchors


def relevance_order(rank: Ranking, passages: Sequence[Passage]) -> tuple[str, ...]:
    """Undo only the stable first-per-paper promotion, checking the full forward replay."""
    pool, shown, ranks = rank.candidate_ids, rank.returned_ids, rank.relevance_ranks
    index = {p.evidence_id: i for i, p in enumerate(passages)}
    if (
        len(index) != len(passages)
        or len(pool) != len(set(pool))
        or not set(pool) <= index.keys()
        or not shown
        or shown != pool[: rank.limit]
        or len(shown) != len(ranks)
        or len(set(ranks)) != len(ranks)
        or not all(1 <= n <= len(pool) for n in ranks)
    ):
        raise ValueError("候选、返回窗口或覆盖前名次缺失或冲突")
    owners = set()
    for key in pool:
        pdf = passages[index[key]].doc.pdf
        if not pdf:
            raise ValueError("候选窗口缺少论文定位")
        owners.add(pdf.paper_id)
    count = len(owners)
    if count > len(shown):
        raise ValueError("没有记录每篇首个窗口的原始名次")
    # Every promoted first window has an observed original slot. All other
    # windows retain their relative order, so there is exactly one inverse.
    first = dict(zip(ranks[:count], shown[:count], strict=True))
    tail = iter(pool[count:])
    raw = tuple(first[n] if n in first else next(tail) for n in range(1, len(pool) + 1))
    replay = cover_papers([index[key] for key in raw], passages)
    if (
        tuple(passages[i].evidence_id for i in replay) != pool
        or tuple(raw[n - 1] for n in ranks) != shown
    ):
        raise ValueError("覆盖回放或原始名次不一致")
    return raw


def contained(windows: Iterable[Span], anchors: Sequence[Span]) -> int:
    pool = set(windows)
    return sum(
        any(
            w.paper == a.paper and w.page == a.page and w.start <= a.start < a.end <= w.end
            for w in pool
        )
        for a in anchors
    )


def paper_counts(windows: Sequence[Span]) -> list[int]:
    return [sum(w.paper == paper for w in windows) for paper in (1, 2)]


def describe(number: int, rank: Ranking, passages: Sequence[Passage], anchors: list[Span]) -> Row:
    order = relevance_order(rank, passages)
    raw, shown = order[:K], rank.returned_ids
    if rank.limit != K or len(shown) != K:
        raise ValueError("原始前五窗口不完整")
    if rank.channels and set(order) != set(rank.channels.bm25) | set(rank.channels.embedding):
        raise ValueError("候选与通道不一致")
    spans = {}
    owners: dict[str, int] = {}
    for p in passages:
        pdf = p.doc.pdf
        if not pdf:
            raise ValueError("非 PDF 候选")
        paper = owners.setdefault(pdf.paper_id, len(owners) + 1)
        spans[p.evidence_id] = Span(paper, pdf.page, p.start, p.end)
    if len(owners) != 2:
        raise ValueError("只允许原双论文案例")
    ranks = {key: n for n, key in enumerate(order, 1)}

    def arm(keys: tuple[str, ...]) -> Row:
        windows = [spans[key] for key in keys]
        return {
            "paper_counts": paper_counts(windows),
            "papers": len({w.paper for w in windows}),
            "contained": contained(windows, anchors),
            "windows": [{**spans[key]._asdict(), "rank": ranks[key]} for key in keys],
        }

    pool = [spans[key] for key in order]
    promoted = [ranks[key] for key in shown if key not in raw]
    removed = [ranks[key] for key in raw if key not in shown]
    return {
        "number": number,
        "k": K,
        "candidates": len(pool),
        "candidate_paper_counts": paper_counts(pool),
        "candidate_contained": contained(pool, anchors),
        "relevance": arm(raw),
        "display": arm(shown),
        "overlap": len(set(raw) & set(shown)),
        "changed_positions": sum(a != b for a, b in zip(raw, shown, strict=True)),
        "change": "replacement" if promoted else "reorder_only" if raw != shown else "unchanged",
        "promoted_ranks": promoted,
        "removed_ranks": removed,
    }


def summarize(rows: list[Row], anchors: list[Span]) -> Row:
    def arm(name: str) -> Row:
        windows = [
            Span(w["paper"], w["page"], w["start"], w["end"])
            for row in rows
            for w in row[name]["windows"]
        ]
        return {
            "paper_counts": paper_counts(windows),
            "both_papers": sum(row[name]["papers"] == 2 for row in rows),
            "unique_windows": len(set(windows)),
            "contained": contained(windows, anchors),
        }

    return {
        "relevance": arm("relevance"),
        "display": arm("display"),
        "changes": {
            key: sum(row["change"] == key for row in rows)
            for key in ("unchanged", "reorder_only", "replacement")
        },
        "overlap": sum(row["overlap"] for row in rows),
        "changed_positions": sum(row["changed_positions"] for row in rows),
        "promoted_ranks": [n for row in rows for n in row["promoted_ranks"]],
        "removed_ranks": [n for row in rows for n in row["removed_ranks"]],
    }


def run(paths: Sequence[Path], models: Path) -> Row:
    base, queries, anchors = inputs(paths)
    if (
        len(queries) != 4
        or any(q.limit != K for q in queries)
        or len(set(anchors)) != 4
        or not base.pdf_index
        or len(base.pdf_index.versions) != 2
    ):
        raise ValueError("原始回归条件不完整")
    papers = list(base.pdf_index.versions)
    lengths = {
        (papers.index(doc.pdf.paper_id) + 1, doc.pdf.page): len(doc.text)
        for doc in base.documents
        if doc.pdf
    }
    if any(not 0 <= a.start < a.end <= lengths.get((a.paper, a.page), 0) for a in anchors):
        raise ValueError("事后锚点超出物理页范围")
    runs = {}
    for mode in MODES:
        corpus = base.with_retrieval(
            mode, models / "multilingual-e5-small", models / "mmarco-minilm"
        )
        rows = []
        for i, query in enumerate(queries, 1):
            found = corpus.search_ranked(query)
            rank = found.ranking
            ledger = Ledger()
            if (
                rank.method != ("pdf_bm25" if mode == "bm25" else mode)
                or rank.returned_ids != tuple(ledger.register_pdf(str(i), h) for h in found.hits)
                or not all(ledger.verifies(key) for key in rank.returned_ids)
                or rank.relevance_ranks != tuple(h.relevance_rank for h in found.hits)
            ):
                raise ValueError("实际返回与原始 PDF 定位不一致")
            rows.append(describe(i, rank, base.pdf_index.passages, anchors))
        runs[mode] = {"searches": rows, "summary": summarize(rows, anchors)}
    return {
        "schema": "pdf-coverage-v1",
        "scope": "one_public_regression",
        "post_hoc": True,
        "formal_evaluation": False,
        "generation_repeated": False,
        "paid_requests": 0,
        "papers": 2,
        "queries": len(queries),
        "k": K,
        "anchors": [a._asdict() for a in anchors],
        "runs": runs,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("pdf", type=Path, nargs=2)
    parser.add_argument("--models", type=Path, default=Path(".researchos/models"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.output.exists() or args.output.is_symlink():
            raise FileExistsError
        data = run(args.pdf, args.models)
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            print(json.dumps(data, indent=2, allow_nan=False), file=stream)
    except FileExistsError:
        parser.error("输出已存在，拒绝覆盖")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        parser.error("无法核实固定输入、模型、窗口或输出，请检查本机文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
