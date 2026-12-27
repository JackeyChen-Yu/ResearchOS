"""Replay the recorded qasper-06 searches, comparing two orders of each fixed pool."""

import argparse
import json
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

from researchos.contracts import SearchArgs
from researchos.evaluation.dataset import FrozenDataset, file_hash
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import passage_evidence_id
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import profile
from researchos.tools.local import RankedSearch
from researchos.tools.ranking import rrf

RECORD = Path(__file__).with_name("qasper-06.json")
CONTROL = RECORD.with_name("qasper-06-retrieval.json")
TASK = "qasper-06"
K = 5


def read_record(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    return json.loads(raw), sha256(raw).hexdigest()


def paired_orders(result: RankedSearch, by_id: dict[str, str]) -> dict:
    """Verify the retained RRF order and the actual hits from a single search."""
    ranking = result.ranking
    channels, stage = ranking.channels, ranking.rerank
    if not channels or channels.rrf_k is None or not stage or ranking.method != "rerank":
        raise ValueError("缺少融合或重排记录")
    scores = rrf((channels.bm25, channels.embedding), k=channels.rrf_k)
    original = tuple(sorted(scores, key=lambda key: (-scores[key], by_id[key])))
    pool = set(channels.bm25) | set(channels.embedding)
    if (
        stage.before_ids != original
        or stage.pairs != len(pool)
        or len(ranking.candidate_ids) != len(pool)
        or set(ranking.candidate_ids) != pool
        or ranking.limit != K
        or ranking.returned_ids != ranking.candidate_ids[:K]
        or tuple(passage_evidence_id(hit.document) for hit in result.hits) != ranking.returned_ids
    ):
        raise ValueError("通道并集、融合顺序、重排候选或返回片段不一致")
    # Keep only public passage numbers, with no query, body, answer or file path.
    return {
        "candidates": len(pool),
        "bm25": [by_id[key] for key in channels.bm25],
        "embedding": [by_id[key] for key in channels.embedding],
        "before": {"order": [by_id[key] for key in original]},
        "after": {"order": [by_id[key] for key in ranking.candidate_ids]},
        "encoded_passages": channels.encoded_passages,
        "encoded_queries": channels.encoded_queries,
        "pairs": stage.pairs,
        "rerank_ms": stage.duration_ms,
    }


def compare(dataset: Path, model: Path, reranker_dir: Path) -> dict:
    saved, source_hash = read_record(RECORD)
    frozen = FrozenDataset.load(dataset)
    if saved["dataset"]["sha256"] != frozen.manifest.sha256:
        raise ValueError("冻结输入与第 6 题原始记录不一致")
    task = next(t for t in frozen.tasks if t.id == TASK)
    base = frozen.corpus_for(task)
    doc_ids = {p.id: passage_evidence_id(p) for p in base.documents}
    by_id = {value: doc for doc, value in doc_ids.items()}
    steps = saved["diagnostic"]["trace"]["searches"]
    if saved["diagnostic"]["task_id"] != TASK or len(steps) != 4:
        raise ValueError("需使用第 6 题的四次检索记录")
    start = perf_counter()
    corpus = base.with_retrieval("rerank", model, reranker_dir)
    setup_ms = round((perf_counter() - start) * 1000, 3)
    rows = []
    for check, step in zip(saved["checks"], steps, strict=True):
        if step["limit"] != K or (step["round"], step["task"]) != (check["round"], check["task"]):
            raise ValueError("查询顺序或上限不符")
        query = SearchArgs(terms=check["terms"], match="any", limit=K)
        start = perf_counter()
        result = corpus.search_ranked(query)
        elapsed = round((perf_counter() - start) * 1000, 3)
        rows.append(
            {
                "round": step["round"],
                "task": step["task"],
                "search_ms": elapsed,
                **paired_orders(result, by_id),
            }
        )

    # Only after all four searches may the scorer read the labels and reference metrics.
    label = frozen.labels()[TASK]
    groups = [aspect.source_groups for aspect in label.aspects]
    targets = sorted({doc for aspect in groups for group in aspect for doc in group})
    previous, control_hash = read_record(CONTROL)
    prior = previous["results"]["rrf"]
    if (
        previous["task"] != TASK
        or previous["source_sha256"] != source_hash
        or previous["limits"] != [K] * len(rows)
        or any(profile("rrf").get(key) != val for key, val in prior["profile"].items())
    ):
        raise ValueError("历史 RRF 语料、查询或检索参数不一致")
    candidates: set[str] = set()
    returned: dict[str, set[str]] = {"before": set(), "after": set()}
    for row, control in zip(rows, prior["queries"], strict=True):
        pool = set(row["before"]["order"])
        row["missing_targets"] = sorted(set(targets) - pool)
        candidates.update(doc_ids[d] for d in pool)
        for arm, hits in returned.items():
            order = row[arm]["order"]
            ranks = {d: i for i, d in enumerate(order, 1)}
            row[arm]["target_ranks"] = {d: ranks.get(d) for d in targets}
            row[arm]["returned"] = order[:K]
            hits.update(doc_ids[d] for d in order[:K])
        if (
            row["candidates"] != control["candidates"]
            or row["before"]["target_ranks"] != control["target_ranks"]
            or row["before"]["returned"] != control["returned"]
        ):
            raise ValueError("重排前的候选数、目标名次或前五段与历史 RRF 记录不符")
    summaries = {
        arm: {
            "unique_returned": len(hits),
            "recall": measure(label, doc_ids, candidates, hits).model_dump(),
        }
        for arm, hits in returned.items()
    }
    if len(candidates) != prior["unique_candidates"] or any(
        prior[key] != value for key, value in summaries["before"].items()
    ):
        raise ValueError("重排前的去重召回与历史 RRF 记录不符")
    return {
        "task": TASK,
        "mode": "recorded_queries_only",
        "source_sha256": {RECORD.name: source_hash, CONTROL.name: control_hash},
        "dataset_sha256": frozen.manifest.sha256,
        "model_sha256": {
            "embedding": {name: file_hash(model / name) for name in embedding.FILES},
            "reranker": {name: file_hash(reranker_dir / name) for name in reranker.FILES},
        },
        "runtime": {p: version(p) for p in ("onnxruntime", "tokenizers", "numpy")},
        "profile": profile("rerank"),
        "label_status": label.status,
        "source_groups": groups,
        "document_count": len(base.documents),
        "limit": K,
        "unique_candidates": len(candidates),
        "missing_targets": [d for d in targets if doc_ids[d] not in candidates],
        **summaries,
        "setup_ms": setup_ms,
        "search_ms": round(sum(row["search_ms"] for row in rows), 3),
        "rerank_ms": round(sum(row["rerank_ms"] for row in rows), 3),
        "local_searches": len(rows),
        "encoded_passages": sum(row["encoded_passages"] for row in rows),
        "encoded_queries": sum(row["encoded_queries"] for row in rows),
        "pairs": sum(row["pairs"] for row in rows),
        "paid_requests": 0,
        "queries": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("runs/qasper-frozen"))
    parser.add_argument(
        "--model", type=Path, default=Path(".researchos/models/multilingual-e5-small")
    )
    parser.add_argument("--reranker", type=Path, default=Path(".researchos/models/mmarco-minilm"))
    args = parser.parse_args()
    print(json.dumps(compare(args.dataset, args.model, args.reranker), indent=2, allow_nan=False))
