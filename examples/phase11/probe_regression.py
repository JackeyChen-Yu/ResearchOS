"""One fixed local retrieval per mode on legacy QASPER m9. No generation or grading."""

import argparse
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from typing import Any

from researchos.contracts import Retriever, SearchArgs
from researchos.evaluation.dataset import DatasetManifest, FrozenDataset, Label, file_hash
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import digest, passage_evidence_id
from researchos.providers.strategies import fixed_query
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import profile
from researchos.tools.local import LocalCorpus, Ranking

VERSION = "qasper-v0.3-extractive-20-m9"
PINS = json.loads(Path(__file__).with_name("holdout.json").read_bytes())["legacy_m9"]
MODES: tuple[Retriever, ...] = ("baseline", "bm25", "embedding", "rrf", "rerank")
K = 5
type Row = dict[str, Any]


def legacy_dataset(root: Path) -> FrozenDataset:
    # Reject other batches from the manifest alone, before touching their data files.
    manifest = DatasetManifest.model_validate_json((root / "manifest.json").read_bytes())
    if (
        manifest.version != VERSION
        or manifest.sha256 != PINS["files"]
        or manifest.split_counts != {"dev": 0, "frozen": 20}
    ):
        raise ValueError("仅支持原版 20 题 m9 回归集")
    frozen = FrozenDataset.load(root)  # Recomputes all three file hashes.
    groups = {re.sub(r"v\d+$", "", t.topic_group) for t in frozen.tasks}
    if (
        frozen.manifest != manifest
        or len(groups) != PINS["count"]
        or digest("\n".join(sorted(groups))) != PINS["sha256"]
    ):
        raise ValueError("m9 论文分组或清单不一致")
    return frozen


@dataclass(frozen=True)
class Search:
    ranking: Ranking
    setup_ms: float
    search_ms: float


def search(
    base: LocalCorpus, query: SearchArgs, mode: Retriever, model: Path, ranker: Path
) -> Search:
    start = perf_counter()
    corpus = base.with_retrieval(mode, model, ranker)
    ready = perf_counter()
    result = corpus.search_ranked(query)
    done = perf_counter()
    ranking = result.ranking
    if (
        ranking.limit != K
        or ranking.method != ("lexical" if mode == "baseline" else mode)
        or len(set(ranking.candidate_ids)) != len(ranking.candidate_ids)
        or ranking.returned_ids != ranking.candidate_ids[:K]
        or ranking.returned_ids != tuple(passage_evidence_id(h.document) for h in result.hits)
    ):
        raise ValueError("候选排序或实际返回范围不一致")
    return Search(ranking, round((ready - start) * 1000, 3), round((done - ready) * 1000, 3))


def describe(label: Label, ids: Mapping[str, str], result: Search) -> Row:
    """An aspect requires every source group, with alternatives inside a group."""
    ranking = result.ranking
    channels, stage = ranking.channels, ranking.rerank
    pool = ranking.candidate_ids

    def layer(order: Sequence[str]) -> Row:
        counts = measure(label, ids, pool, order)
        if not counts.required or not counts.targets or len(ids) != len(set(ids.values())):
            raise ValueError("缺少有效的回归题证据分母")
        targets = {ids[d] for a in label.aspects for group in a.source_groups for d in group}
        ranks = [rank for rank, key in enumerate(order, 1) if key in targets]
        # No target names, group membership, source IDs, scores or text leave this function.
        return {
            "passages": len(order),
            "target_ranks": ranks + [None] * (counts.targets - len(ranks)),
            "rr": 1 / ranks[0] if ranks else 0.0,
            "target_hits": counts.returned_hits,
            "targets": counts.targets,
            "recall": counts.recall_at_k,
            "covered": counts.covered,
            "required": counts.required,
            "coverage": counts.aspect_coverage,
            "outcome": "complete"
            if counts.covered == counts.required
            else "partial"
            if ranks
            else "miss",
        }

    return {
        "candidates": layer(pool),
        "top_k": layer(ranking.returned_ids),
        "local_searches": 1,
        "encoded_passages": channels.encoded_passages if channels else 0,
        "encoded_queries": channels.encoded_queries if channels else 0,
        "pairs": stage.pairs if stage else 0,
        "rerank_ms": stage.duration_ms if stage else 0.0,
        "setup_ms": result.setup_ms,
        "search_ms": result.search_ms,
    }


def summarize(rows: Sequence[Row]) -> Row:
    """Micro-average passage and aspect counts. Average reciprocal rank over all questions."""
    if not rows:
        raise ValueError("回归题分组为空")
    metrics: Row = {"questions": len(rows)}
    for key in (
        "local_searches",
        "encoded_passages",
        "encoded_queries",
        "pairs",
        "rerank_ms",
        "setup_ms",
        "search_ms",
    ):
        metrics[key] = round(sum(row[key] for row in rows), 3)
    for layer in ("candidates", "top_k"):
        parts = [row[layer] for row in rows]
        counts = {
            key: sum(p[key] for p in parts)
            for key in ("passages", "target_hits", "targets", "covered", "required")
        }
        metrics[layer] = {
            **counts,
            **{
                name: sum(p["outcome"] == name for p in parts)
                for name in ("complete", "partial", "miss")
            },
            "recall": counts["target_hits"] / counts["targets"],
            "coverage": counts["covered"] / counts["required"],
            "mrr": sum(p["rr"] for p in parts) / len(rows),
        }
    return metrics


def probe(dataset: Path, model: Path, ranker: Path) -> Row:
    frozen = legacy_dataset(dataset)
    start = perf_counter()
    embedding.local_encoder(model)
    reranker.local_reranker(ranker)
    load_ms = round((perf_counter() - start) * 1000, 3)
    observations = []
    for task in frozen.tasks:
        base = frozen.corpus_for(task)
        ids = {doc.id: passage_evidence_id(doc) for doc in base.documents}
        query = fixed_query(task.question).query
        results = {mode: search(base, query, mode, model, ranker) for mode in MODES}
        stage = results["rerank"].ranking.rerank
        if not stage or stage.before_ids != results["rrf"].ranking.candidate_ids:
            raise ValueError("重排输入与独立 RRF 候选顺序不一致")
        observations.append((task, ids, results))

    # Decode grader records only once every local search has finished.
    if file_hash(dataset / "grader_only.jsonl") != PINS["files"]["grader_only.jsonl"]:
        raise ValueError("检索期间评分标签已变更")
    labels = frozen.labels()
    tasks: list[Row] = [
        {
            "number": number,
            "category": task.category,
            "documents": len(ids),
            "results": {mode: describe(labels[task.id], ids, results[mode]) for mode in MODES},
        }
        for number, (task, ids, results) in enumerate(observations, 1)
    ]
    return {
        "schema": "regression-probe-v1",
        "mode": "fixed_question_retrieval_only",
        "dataset": VERSION,
        "dataset_sha256": frozen.manifest.sha256,
        "limit": K,
        "paid_requests": 0,
        "local_searches": len(observations) * len(MODES),
        "profiles": {mode: profile(mode) for mode in MODES},
        "model_sha256": {"embedding": embedding.FILES, "reranker": reranker.FILES},
        "runtime": {name: version(name) for name in ("onnxruntime", "tokenizers", "numpy")},
        "model_load_ms": load_ms,
        "summary": {
            group: {
                mode: summarize(
                    [t["results"][mode] for t in tasks if group == "all" or t["category"] == group]
                )
                for mode in MODES
            }
            for group in ("all", "fact_check", "synthesis")
        },
        "tasks": tasks,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "model", "reranker", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("请在已有目录下选择新的输出文件")
    try:
        data = probe(args.dataset, args.model, args.reranker)
        payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(payload + "\n")
    except embedding.EmbeddingError as exc:
        parser.error(str(exc))
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("仅支持校验通过的原版 m9 回归集，请检查输入、检索记录和输出路径")


if __name__ == "__main__":
    main()
