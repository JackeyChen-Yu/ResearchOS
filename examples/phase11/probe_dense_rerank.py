"""Separate list filtering, stable tie order and fresh CE scoring on legacy m9 only."""

import argparse
import json
import re
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

import probe_lineage as lineage
from probe_queries import PREFIX
from probe_regression import VERSION, K, legacy_dataset
from view_probe import read_trial

from researchos.evaluation.batch import digest_json
from researchos.evaluation.dataset import Label
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import passage_evidence_id
from researchos.providers.strategies import fixed_query
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import DEPTH, RRF_K, HybridIndex, profile, query_inputs
from researchos.tools.inference import inference_fields, inference_status
from researchos.tools.local import LocalCorpus

SOURCE = Path(__file__).with_name("m9-lineage.json")
type Row = dict[str, Any]
type Order = tuple[str, ...]


@dataclass(frozen=True)
class Trial:
    original: lineage.Observation
    filtered: Order
    retied: Order
    dense_ce: Order
    changed_scores: int
    full_pairs: int
    dense_pairs: int


def _score(
    index: HybridIndex, order: Order, text: str, scorer: reranker.Reranker
) -> tuple[Order, dict[str, float], int]:
    positions = [index.positions[key] for key in order]
    scores, step = index.rerank_candidates(positions, text, scorer)
    actual = tuple(index.ids[i] for i in positions)
    if (
        step.before_ids != order
        or step.pairs != len(order)
        or scores.keys() != set(order)
        or actual != tuple(sorted(order, key=lambda key: -scores[key]))
    ):
        raise ValueError("Unexpected scoring input or unstable tie order")
    return actual, scores, step.pairs


def observe(
    base: LocalCorpus, question: str, model: Path, scorer: reranker.Reranker, expected: str
) -> Trial:
    if base.pdf_index or not question.startswith(PREFIX):
        raise ValueError("Unexpected development input")
    query = fixed_query(question).query
    _, text = query_inputs(query, pdf=False)
    corpus = base.with_retrieval("rrf", model)
    index = corpus.index
    found = corpus.search_ranked(query)
    rank = found.ranking
    pool, channels = rank.candidate_ids, rank.channels
    ids = {doc.id: passage_evidence_id(doc) for doc in base.documents}
    if (
        not index
        or not text
        or query.match != "any"
        or rank.method != "rrf"
        or rank.limit != K
        or not channels
        or channels.depth != DEPTH
        or channels.rrf_k != RRF_K
        or channels.encoded_queries != 1
        or channels.encoded_passages != len(ids)
        or len(channels.embedding) != min(DEPTH, len(ids))
        or len(set(channels.embedding)) != len(channels.embedding)
        or len(set(pool)) != len(pool)
        or set(pool) != set(channels.bm25) | set(channels.embedding)
        or rank.returned_ids != pool[:K]
        or rank.returned_ids != tuple(passage_evidence_id(h.document) for h in found.hits)
    ):
        raise ValueError("Inconsistent RRF channels or returned order")
    dense = channels.embedding
    full, scores, pairs = _score(index, pool, text, scorer)
    if digest_json([channels.bm25, dense, pool, full]) != expected:
        raise ValueError("Original channel, RRF or CE order differs from lineage")
    original = lineage.Observation(ids, channels.bm25, dense, pool, full)

    # Filtering keeps the original full-pool logits AND the RRF tie break.
    # Stable sorting those logits from E5 order isolates any tie-only motion.
    members = set(dense)
    filtered = tuple(key for key in full if key in members)
    retied = tuple(sorted(dense, key=lambda key: -scores[key]))
    # Only this last arm recomputes logits in production length buckets.
    fresh, rescored, dense_pairs = _score(index, dense, text, scorer)
    changed = sum(scores[key] != rescored[key] for key in dense)
    return Trial(original, filtered, retied, fresh, changed, pairs, dense_pairs)


def describe(number: int, category: str, label: Label, trial: Trial, reference: Row) -> Row:
    original = trial.original
    if digest_json(lineage.describe(number, category, label, original)) != digest_json(reference):
        raise ValueError("Source task, target flags or aspect paths differ")
    slots = {key: i for i, key in enumerate(original.before, 1)}

    def covered(order: Order) -> int:
        return measure(label, original.ids, original.dense, order[:K]).covered

    return {
        "number": number,
        "dense_ce": [slots[key] for key in trial.dense_ce],
        "filtered_covered": covered(trial.filtered),
        "dense_covered": covered(trial.dense_ce),
        "changed_scores": trial.changed_scores,
        "retied": [slots[key] for key in trial.retied] if trial.retied != trial.filtered else [],
        "retied_covered": covered(trial.retied),
    }


def probe(dataset: Path, model: Path, ranker: Path) -> Row:
    frozen = legacy_dataset(dataset)
    config = inference_fields("rerank")
    source = SOURCE.read_bytes()
    # Before retrieval extract only ordered digests, never target flags or reference
    # coverage. Validate the complete source object after all searches finish.
    orders = re.findall(rb'"order_sha256"\s*:\s*"([0-9a-f]{64})"', source)
    if (
        len(orders) != len(frozen.tasks)
        or Counter(t.category for t in frozen.tasks) != {"fact_check": 12, "synthesis": 8}
        or (K, DEPTH, RRF_K, embedding.BATCH, reranker.BATCH) != (5, 32, 60, 8, 8)
        or inference_status("rerank", config["inference"]) != "recorded"
    ):
        raise ValueError("Invalid development controls")
    scorer = reranker.local_reranker(ranker)
    trials = []
    for i, (task, digest) in enumerate(zip(frozen.tasks, orders, strict=True), 1):
        trials.append(
            observe(frozen.corpus_for(task), task.question, model, scorer, digest.decode())
        )
        print(f"Completed {i}/{len(frozen.tasks)}", flush=True)

    reference = read_trial(source)
    rows = reference.pop("tasks")
    expected = {
        "schema": "m9-lineage-v1",
        "mode": "development_retrieval_only",
        "dataset": VERSION,
        "dataset_sha256": frozen.manifest.sha256,
        "model_sha256": {"embedding": embedding.FILES, "reranker": reranker.FILES},
        "profile": profile("rerank"),
        **config,
        "query_policy": "fixed_query_terms",
        "k": K,
        "paid_requests": 0,
        "local_searches": len(trials),
    }
    if inference_fields("rerank") != config or digest_json(expected) != digest_json(reference):
        raise ValueError("Source dataset, model or inference controls differ")
    labels = frozen.labels()
    return {
        "schema": "m9-dense-rerank-v1",
        "lineage_sha256": sha256(source).hexdigest(),
        "mode": "development_retrieval_only",
        "query_policy": "fixed_query_terms",
        "k": K,
        "batch_size": reranker.BATCH,
        "paid_requests": 0,
        "local_searches": len(trials),
        "full_pairs": sum(t.full_pairs for t in trials),
        "dense_pairs": sum(t.dense_pairs for t in trials),
        "tasks": [
            describe(i, task.category, labels[task.id], trial, row)
            for i, (task, trial, row) in enumerate(zip(frozen.tasks, trials, rows, strict=True), 1)
        ],
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("dataset", "model", "reranker", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists() or args.output.is_symlink() or not args.output.parent.is_dir():
        parser.error("请指定已有目录中的新文件。")
    try:
        data = probe(args.dataset, args.model, args.reranker)
        body = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            out.write(body + "\n")
    except (ValueError, TypeError, KeyError, OSError):
        parser.error("请核对旧开发题、模型、检索记录、分批配置及输出路径。")


if __name__ == "__main__":
    main()
