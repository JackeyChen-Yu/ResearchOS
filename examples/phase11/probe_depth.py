"""Rerank four prefixes of one fixed RRF search per legacy m9 development question."""

import argparse
import json
from dataclasses import dataclass
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import perf_counter
from typing import Any

from probe_regression import VERSION, K, legacy_dataset

from researchos.contracts import SearchArgs
from researchos.evaluation.dataset import Label
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import passage_evidence_id
from researchos.providers.strategies import fixed_query
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import profile, query_inputs
from researchos.tools.local import LocalCorpus
from researchos.tools.reranker import Reranker

REFERENCE = Path(__file__).with_name("m9-regression.json")
DEPTHS = ("8", "16", "32", "full")
GROUPS = ("all", "fact_check", "synthesis")
type Row = dict[str, Any]
type Order = tuple[str, ...]


@dataclass(frozen=True)
class Trial:
    prefix: Order
    returned: Order
    rerank_ms: float


@dataclass(frozen=True)
class Observation:
    ids: dict[str, str]
    pool: Order
    rrf: Row
    trials: dict[str, Trial]


def observe(
    base: LocalCorpus, query: SearchArgs, model: Path, ranker: Reranker, number: int
) -> Observation:
    """No labels here. Even identical short prefixes are independently scored."""
    start = perf_counter()
    corpus = base.with_retrieval("rrf", model)
    ready = perf_counter()
    result = corpus.search_ranked(query)
    done = perf_counter()
    index = corpus.index
    ranking = result.ranking
    pool, channels = ranking.candidate_ids, ranking.channels
    ids = {doc.id: passage_evidence_id(doc) for doc in base.documents}
    if (
        index is None
        or index.pdf is not None
        or not pool
        or channels is None
        or ranking.method != "rrf"
        or ranking.limit != K
        or channels.encoded_passages != len(ids)
        or channels.encoded_queries != 1
        or len(set(pool)) != len(pool)
        or set(pool) != set(channels.bm25) | set(channels.embedding)
        or ranking.returned_ids != pool[:K]
        or ranking.returned_ids != tuple(passage_evidence_id(hit.document) for hit in result.hits)
    ):
        raise ValueError("RRF 候选与检索记录不一致")
    rrf = {
        "setup_ms": round((ready - start) * 1000, 3),
        "search_ms": round((done - ready) * 1000, 3),
        "encoded_passages": channels.encoded_passages,
        "encoded_queries": channels.encoded_queries,
    }
    _, text = query_inputs(query, pdf=False)
    offset = (number - 1) % len(DEPTHS)
    trials = {}
    for key in DEPTHS[offset:] + DEPTHS[:offset]:
        prefix = pool if key == "full" else pool[: int(key)]
        order = [index.positions[ident] for ident in prefix]
        _, step = index.rerank_candidates(order, text, ranker)
        ranked = tuple(index.ids[i] for i in order)
        if (
            step.before_ids != prefix
            or step.pairs != len(prefix)
            or set(ranked) != set(prefix)
            or len(ranked) != len(prefix)
        ):
            raise ValueError("重排前缀或配对数不一致")
        trials[key] = Trial(prefix, ranked[:K], step.duration_ms)
    return Observation(ids, pool, rrf, trials)


def describe(number: int, category: str, label: Label, obs: Observation) -> Row:
    targets = {obs.ids[d] for a in label.aspects for g in a.source_groups for d in g}

    def stage(order: Order) -> Row:
        result = measure(label, obs.ids, obs.pool, order)
        if not result.targets or not result.required:
            raise ValueError("缺少目标段落或必答点")
        ranks = [i for i, key in enumerate(order, 1) if key in targets]
        return {
            "passages": len(order),
            "target_ranks": ranks + [None] * (result.targets - len(ranks)),
            "target_hits": result.returned_hits,
            "targets": result.targets,
            "recall": result.recall_at_k,
            "covered": result.covered,
            "required": result.required,
            "coverage": result.aspect_coverage,
            "outcome": "complete"
            if result.covered == result.required
            else "partial"
            if ranks
            else "miss",
            "rr": 1 / ranks[0] if ranks else 0.0,
        }

    return {
        "number": number,
        "category": category,
        "documents": len(obs.ids),
        "pool_size": len(obs.pool),
        "order": list(obs.trials),
        "rrf": {**obs.rrf, "candidates": stage(obs.pool), "top_k": stage(obs.pool[:K])},
        "depths": {
            depth: {
                "pairs": len(trial.prefix),
                "rerank_ms": trial.rerank_ms,
                "prefix": stage(trial.prefix),
                "top_k": stage(trial.returned),
            }
            for depth in DEPTHS
            for trial in (obs.trials[depth],)
        },
    }


def summarize(rows: list[Row]) -> Row:
    """Sum counts and elapsed times; average reciprocal rank by question."""

    def stage(items: list[Row]) -> Row:
        counts = {
            k: sum(item[k] for item in items)
            for k in ("passages", "target_hits", "targets", "covered", "required")
        }
        return {
            **counts,
            **{
                k: sum(item["outcome"] == k for item in items)
                for k in ("complete", "partial", "miss")
            },
            "recall": counts["target_hits"] / counts["targets"],
            "coverage": counts["covered"] / counts["required"],
            "mrr": sum(item["rr"] for item in items) / len(items),
        }

    def arm(items: list[Row], pool: str, counters: tuple[str, ...]) -> Row:
        return {
            **{k: round(sum(item[k] for item in items), 3) for k in counters},
            pool: stage([item[pool] for item in items]),
            "top_k": stage([item["top_k"] for item in items]),
        }

    if not rows:
        raise ValueError("开发题分组为空")
    return {
        "questions": len(rows),
        "rrf": arm(
            [row["rrf"] for row in rows],
            "candidates",
            ("setup_ms", "search_ms", "encoded_passages", "encoded_queries"),
        ),
        "depths": {
            key: arm([row["depths"][key] for row in rows], "prefix", ("pairs", "rerank_ms"))
            for key in DEPTHS
        },
    }


def comparison(report: Row, raw: bytes) -> Row:
    """Compare only what the historical, ID-free record actually establishes."""
    source = json.loads(raw)
    controls = all(
        source[k] == report[k] for k in ("dataset", "dataset_sha256", "model_sha256", "limit")
    ) and all(source["profiles"][k] == report["profiles"][k] for k in ("rrf", "rerank"))
    same_rrf = same_full = True
    for row, old in zip(report["tasks"], source["tasks"], strict=True):
        aligned = all(row[k] == old[k] for k in ("number", "category", "documents"))
        same_rrf &= aligned and all(
            row["rrf"][k] == old["results"]["rrf"][k] for k in ("candidates", "top_k")
        )
        same_full &= aligned and all(
            row["depths"]["full"][k] == old["results"]["rerank"][k] for k in ("pairs", "top_k")
        )
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "same_controls": controls,
        "same_rrf": same_rrf,
        "same_full_top_k": same_full,
    }


def probe(dataset: Path, model: Path, ranker: Path) -> Row:
    frozen = legacy_dataset(dataset)
    start = perf_counter()
    embedding.local_encoder(model)
    ce = reranker.local_reranker(ranker)
    loaded = perf_counter()
    reranker.pair_scores(ce, "retrieval", ["A synthetic text for model warmup."])
    warm = perf_counter()
    observations = [
        observe(frozen.corpus_for(task), fixed_query(task.question).query, model, ce, i)
        for i, task in enumerate(frozen.tasks, 1)
    ]
    # labels() rechecks the pinned file hash after every arm has finished.
    labels = frozen.labels()
    tasks = [
        describe(i, task.category, labels[task.id], obs)
        for i, (task, obs) in enumerate(zip(frozen.tasks, observations, strict=True), 1)
    ]
    report: Row = {
        "schema": "rerank-depth-v1",
        "mode": "fixed_question_retrieval_only",
        "dataset": VERSION,
        "dataset_sha256": frozen.manifest.sha256,
        "limit": K,
        "depths": list(DEPTHS),
        "profiles": {k: profile(k) for k in ("rrf", "rerank")},
        "model_sha256": {"embedding": embedding.FILES, "reranker": reranker.FILES},
        "runtime": {k: version(k) for k in ("onnxruntime", "tokenizers", "numpy")},
        "batch_size": reranker.BATCH,
        "query_policy": "fixed_query",
        "order": "cyclic_left_by_question",
        "paid_requests": 0,
        "local_searches": len(observations),
        "rerank_calls": sum(len(obs.trials) for obs in observations),
        "model_load_ms": round((loaded - start) * 1000, 3),
        "warmup": {
            "kind": "synthetic_cross_encoder_pair",
            "pairs": 1,
            "rerank_ms": round((warm - loaded) * 1000, 3),
            "excluded": True,
        },
        "tasks": tasks,
        "summary": {
            k: summarize([t for t in tasks if k == "all" or t["category"] == k]) for k in GROUPS
        },
    }
    report["reference"] = comparison(report, REFERENCE.read_bytes())
    return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("dataset", "model", "reranker", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("请在已有目录下选择新文件")
    try:
        report = probe(args.dataset, args.model, args.reranker)
        body = json.dumps(report, allow_nan=False, indent=2)
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(body + "\n")
    except (OSError, ValueError, KeyError, TypeError, PackageNotFoundError):
        parser.error("请核对 m9 开发集、模型、历史对照与输出位置")


if __name__ == "__main__":
    main()
