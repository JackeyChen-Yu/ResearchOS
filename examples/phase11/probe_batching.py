"""Measure CE score and ordering sensitivity to batch size on the m9 development set."""

import argparse
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from itertools import combinations
from math import ceil
from pathlib import Path
from time import perf_counter
from typing import Any

from probe_queries import PREFIX
from probe_regression import VERSION, K, legacy_dataset

from researchos.evaluation.dataset import Label
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import passage_evidence_id
from researchos.providers.strategies import fixed_query
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import HybridIndex, profile, query_inputs
from researchos.tools.local import LocalCorpus

ARMS = ("batch", "single")
GROUPS = {"fact_check": 12, "synthesis": 8}
type Row = dict[str, Any]
type Order = tuple[str, ...]


@dataclass
class CountedScorer:
    """Keep production length buckets. Only split at the inference boundary."""

    inner: reranker.Reranker
    single: bool
    calls: int = 0
    pairs: int = 0

    def _call(self, query: str, passages: Sequence[str]) -> list[float]:
        values = self.inner.score(query, passages)
        if len(values) != len(passages):
            raise ValueError("Cross-encoder pair count changed")
        self.calls += 1
        self.pairs += len(passages)
        return values

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if self.single:
            return [self._call(query, [text])[0] for text in passages]
        return self._call(query, passages)


@dataclass(frozen=True)
class Trial:
    order: Order
    scores: dict[str, float]
    ms: float
    score_calls: int


@dataclass(frozen=True)
class Observation:
    ids: dict[str, str]
    pool: Order
    rrf_ms: float
    trials: dict[str, Trial]


def observe(
    corpus: LocalCorpus,
    question: str,
    encoder: embedding.Encoder,
    scorer: reranker.Reranker,
    number: int,
) -> Observation:
    if not question.startswith(PREFIX) or corpus.pdf_index or reranker.BATCH != 8 or K != 5:
        raise ValueError("Unexpected development controls")
    query = fixed_query(question).query
    _, short = query_inputs(query, pdf=False)
    ids = {doc.id: passage_evidence_id(doc) for doc in corpus.documents}
    if not short or len(ids) != len(corpus.documents) or len(ids) != len(set(ids.values())):
        raise ValueError("Invalid input or ambiguous passage identity")
    index = HybridIndex(corpus.documents, None, "rrf", encoder)
    start = perf_counter()
    result = index.search(query)
    ms = round((perf_counter() - start) * 1000, 3)
    rank = result.ranking
    pool, channels = rank.candidate_ids, rank.channels
    if (
        rank.method != "rrf"
        or rank.limit != K
        or not pool
        or not channels
        or channels.encoded_queries != 1
        or channels.encoded_passages != len(ids)
        or len(set(pool)) != len(pool)
        or set(pool) != set(channels.bm25) | set(channels.embedding)
        or rank.returned_ids != pool[:K]
        or rank.returned_ids != tuple(passage_evidence_id(h.document) for h in result.hits)
    ):
        raise ValueError("Inconsistent RRF pool")
    trials = {}
    for arm in ARMS if number % 2 else ARMS[::-1]:
        counter = CountedScorer(scorer, single=arm == "single")
        # rerank_candidates sorts in place. Each tie must start in the original RRF order.
        positions = [index.positions[key] for key in pool]
        scores, stage = index.rerank_candidates(positions, short, counter)
        order = tuple(index.ids[i] for i in positions)
        if (
            stage.before_ids != pool
            or stage.pairs != len(pool)
            or counter.pairs != len(pool)
            or counter.calls != (len(pool) if counter.single else ceil(len(pool) / reranker.BATCH))
            or scores.keys() != set(pool)
            or order != tuple(sorted(pool, key=lambda key: -scores[key]))
        ):
            raise ValueError("Inconsistent scoring calls, pairs or stable order")
        trials[arm] = Trial(order, scores, stage.duration_ms, counter.calls)
    return Observation(ids, pool, ms, trials)


def describe(number: int, category: str, label: Label, obs: Observation) -> Row:
    targets = {obs.ids[d] for a in label.aspects for group in a.source_groups for d in group}
    pool = measure(label, obs.ids, obs.pool, obs.pool)
    if not pool.targets or not pool.required:
        raise ValueError("Missing evidence denominators")

    def ranks(order: Order) -> list[int]:
        return [i for i, key in enumerate(order, 1) if key in targets]

    arms = {}
    for key, trial in obs.trials.items():
        counts = measure(label, obs.ids, obs.pool, trial.order[:K])
        arms[key] = {
            "pairs": len(trial.order),
            "score_calls": trial.score_calls,
            "ms": trial.ms,
            "ranks": ranks(trial.order),
            "hits": counts.returned_hits,
            "covered": counts.covered,
        }
    batch, single = (obs.trials[k] for k in ARMS)
    # Compare logits by passage, not by sorted position. Count all inversions
    # of the final stable orders, including changes caused by a tie.
    differences = [abs(batch.scores[k] - single.scores[k]) for k in obs.pool]
    position = {key: i for i, key in enumerate(single.order)}
    moved = [position[key] != i for i, key in enumerate(batch.order)]
    common = set(batch.order[:K]).intersection(single.order[:K])
    n = len(obs.pool)
    return {
        "number": number,
        "category": category,
        "documents": len(obs.ids),
        "targets": pool.targets,
        "required": pool.required,
        "pool": n,
        "pool_ranks": ranks(obs.pool),
        "pool_covered": pool.covered,
        "order": list(arms),
        "rrf_ms": obs.rrf_ms,
        "changed_scores": sum(d != 0 for d in differences),
        "max_abs_change": max(differences),
        "changed_ranks": sum(moved),
        "order_pairs": n * (n - 1) // 2,
        "inversions": sum(position[a] > position[b] for a, b in combinations(batch.order, 2)),
        "top5_overlap": len(common),
        "changed_top5_positions": sum(moved[:K]),
        "shared_targets_at_k": len(common & targets),
        "arms": arms,
    }


def summarize(rows: list[Row]) -> Row:
    if not rows:
        raise ValueError("Missing development group")
    total = {
        name: sum(row[name] for row in rows)
        for name in (
            "pool",
            "targets",
            "required",
            "changed_scores",
            "changed_ranks",
            "order_pairs",
            "inversions",
            "top5_overlap",
            "changed_top5_positions",
            "shared_targets_at_k",
        )
    }
    arms = {}
    for key in ARMS:
        entries = [row["arms"][key] for row in rows]
        arm = {
            k: sum(item[k] for item in entries) for k in ("pairs", "score_calls", "hits", "covered")
        }
        arms[key] = {
            **arm,
            "ms": round(sum(item["ms"] for item in entries), 3),
            "recall": arm["hits"] / total["targets"],
            "coverage": arm["covered"] / total["required"],
        }
    return {
        "questions": len(rows),
        **total,
        "top5_slots": sum(min(K, row["pool"]) for row in rows),
        "max_abs_change": max(row["max_abs_change"] for row in rows),
        "rrf_ms": round(sum(row["rrf_ms"] for row in rows), 3),
        "questions_with_score_change": sum(row["changed_scores"] > 0 for row in rows),
        "questions_with_rank_change": sum(row["changed_ranks"] > 0 for row in rows),
        "questions_with_top5_change": sum(
            row["top5_overlap"] < min(K, row["pool"]) for row in rows
        ),
        "questions_with_top5_position_change": sum(
            row["changed_top5_positions"] > 0 for row in rows
        ),
        "arms": arms,
    }


def probe(dataset: Path, model: Path, ranker: Path) -> Row:
    frozen = legacy_dataset(dataset)
    if Counter(task.category for task in frozen.tasks) != GROUPS or reranker.BATCH != 8 or K != 5:
        raise ValueError("Unexpected development controls")
    start = perf_counter()
    e5 = embedding.local_encoder(model)
    ce = reranker.local_reranker(ranker)
    ready = perf_counter()
    reranker.pair_scores(ce, "retrieval", ["A synthetic text for model warmup."])
    warm = perf_counter()
    observations = []
    for i, task in enumerate(frozen.tasks, 1):
        observations.append(observe(frozen.corpus_for(task), task.question, e5, ce, i))
        print(f"Completed {i}/{len(frozen.tasks)}", flush=True)
    end = perf_counter()
    # Only now decode the pinned annotations. No arm sees any target information.
    labels = frozen.labels()
    tasks = [
        describe(i, task.category, labels[task.id], obs)
        for i, (task, obs) in enumerate(zip(frozen.tasks, observations, strict=True), 1)
    ]
    return {
        "schema": "m9-ce-batching-v1",
        "mode": "development_retrieval_only",
        "dataset": VERSION,
        "dataset_sha256": frozen.manifest.sha256,
        "profiles": {k: profile(k) for k in ("rrf", "rerank")},
        "model_sha256": {"embedding": embedding.FILES, "reranker": reranker.FILES},
        "runtime": {k: version(k) for k in ("onnxruntime", "tokenizers", "numpy")},
        "query_policy": "fixed_query_terms",
        "batch_size": reranker.BATCH,
        "limit": K,
        "model_load_ms": round((ready - start) * 1000, 3),
        "warmup_ms": round((warm - ready) * 1000, 3),
        "warmup": {"kind": "synthetic_cross_encoder_pair", "pairs": 1, "excluded": True},
        "retrieval_ms": round((end - warm) * 1000, 3),
        "paid_requests": 0,
        "passages_encoded": sum(len(obs.ids) for obs in observations),
        "rrf_calls": len(observations),
        "ce_calls": sum(len(obs.trials) for obs in observations),
        "pairs": sum(len(trial.order) for obs in observations for trial in obs.trials.values()),
        "tasks": tasks,
        "summary": {
            group: summarize([t for t in tasks if group == "all" or t["category"] == group])
            for group in ("all", *GROUPS)
        },
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("dataset", "model", "reranker", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("请指定已有目录中的新文件。")
    try:
        report = probe(args.dataset, args.model, args.reranker)
        body = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            out.write(body + "\n")
    except (ValueError, KeyError, TypeError, OSError, PackageNotFoundError):
        parser.error("请核对开发题、模型、批次设置和输出路径。")


if __name__ == "__main__":
    main()
