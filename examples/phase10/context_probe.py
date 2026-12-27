"""Locate four post-hoc passages for this single public regression. No generation or grading."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from researchos.contracts import SearchArgs, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.tools.hybrid import profile
from researchos.tools.local import LocalCorpus
from researchos.tools.pdf_index import CONTEXT_POLICY, extract_pages, select_pdf_evidence

HERE = Path(__file__).resolve().parent

# Physical page, [start, end) in the pinned PDF extraction. These do not enter retrieval.
PROBES = {
    "observation": ["2210.03629", 3, 2543, 2830],
    "thought": ["2210.03629", 3, 3327, 3800],
    "memory": ["2303.11366", 5, 99, 501],
    "reset": ["2303.11366", 5, 3237, 3668],
}


def inspect_mode(corpus, queries, names):
    ledger, queues, candidates, steps = Ledger(), [], set(), []
    spans = {
        p.evidence_id: [names[p.doc.pdf.paper_id], p.doc.pdf.page, p.start, p.end]
        for p in corpus.pdf_index.passages
    }
    for number, query in enumerate(queries, 1):
        result = corpus.search_ranked(query)
        ids = tuple(ledger.register_pdf(str(number), h) for h in result.hits)
        rank = result.ranking
        if rank.returned_ids != ids or not all(ledger.verifies(k) for k in ids):
            raise ValueError("检索结果无法在原 PDF 中定位")
        queues.append(
            TaskResult(
                task_id=str(number),
                status="completed",
                evidence_ids=ids,
                relevance_ranks=rank.relevance_ranks,
            )
        )
        candidates.update(rank.candidate_ids)
        steps.append(
            {
                "candidates": len(rank.candidate_ids),
                "ranks_before_promotion": list(rank.relevance_ranks),
                "encoded_passages": rank.channels.encoded_passages if rank.channels else 0,
                "encoded_queries": rank.channels.encoded_queries if rank.channels else 0,
                "reranked_pairs": rank.rerank.pairs if rank.rerank else 0,
            }
        )

    entries = ledger.independent(tuple(ledger.evidence))

    def selection(group):
        return [spans[e.evidence_id] for e in select_pdf_evidence(entries, group, 8)]

    old = selection([q.model_copy(update={"relevance_ranks": ()}) for q in queues])
    new = selection(queues)
    pools = {
        "candidate": [spans[k] for k in candidates],
        "returned": [spans[k] for k in ledger.evidence],
        "legacy_context": old,
        "ranked_context": new,
    }
    return {
        "searches": steps,
        "unique_windows": {k: len(v) for k, v in pools.items()},
        "contained": {
            name: [tag for tag, span in PROBES.items() if contains(pool, span)]
            for name, pool in pools.items()
        },
        "legacy_context": old,
        "ranked_context": new,
    }


def contains(pool, target):
    paper, page, start, end = target
    return any(paper == k and page == n and a <= start < end <= b for k, n, a, b in pool)


def run(paths, models):
    case = json.loads((HERE / "feedback.json").read_bytes())
    queries = [
        SearchArgs.model_validate(q)
        for q in json.loads((HERE / "context-queries.json").read_bytes())
    ]
    docs, names = [], {}
    for paper, path in zip(case["papers"], paths, strict=True):
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != paper["sha256"]:
            raise ValueError("PDF 摘要或顺序错误")
        key = paper["sha256"][:32]
        names[key] = paper["arxiv"]
        docs.extend(page_documents(key, paper["title"], paper["sha256"], extract_pages(raw)))
    base = LocalCorpus(docs)
    runs = {}
    for mode in ("bm25", "embedding", "rrf", "rerank"):
        corpus = base.with_retrieval(
            mode, models / "multilingual-e5-small", models / "mmarco-minilm"
        )
        runs[mode] = {"retriever": profile(mode), **inspect_mode(corpus, queries, names)}
    check = json.loads((HERE / "feedback-regression.json").read_bytes())["local_check"]
    if (
        runs["bm25"]["legacy_context"] != check["original_writer_spans"]
        or runs["bm25"]["ranked_context"] != check["reselected_spans"]
    ):
        raise ValueError("BM25 选段与归档回归不一致")
    return {
        "case": case["id"],
        "context_policy": CONTEXT_POLICY,
        "post_hoc_spans": PROBES,
        "paid_requests": 0,
        "generation_repeated": False,
        "runs": runs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, nargs=2)
    parser.add_argument("--models", type=Path, default=Path(".researchos/models"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    data = run(args.pdf, args.models)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            print(json.dumps(data, indent=2, ensure_ascii=False), file=out)
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
