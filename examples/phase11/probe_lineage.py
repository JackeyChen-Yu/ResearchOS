"""Track E5, RRF and CE evidence in a single local search per legacy m9 task."""

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from probe_queries import PREFIX
from probe_regression import VERSION, K, legacy_dataset, search

from researchos.evaluation.dataset import Label
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import passage_evidence_id
from researchos.providers.strategies import fixed_query
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import DEPTH, RRF_K, profile, query_inputs
from researchos.tools.inference import inference_fields, inference_status
from researchos.tools.local import LocalCorpus
from researchos.tools.ranking import rrf

type Row = dict[str, Any]
type Order = tuple[str, ...]


@dataclass(frozen=True)
class Observation:
    ids: dict[str, str]
    sparse: Order
    dense: Order
    before: Order
    after: Order


def observe(base: LocalCorpus, question: str, model: Path, ranker: Path) -> Observation:
    """Read the actual channels and before/after orders from one production call."""
    query = fixed_query(question).query
    if (
        not question.startswith(PREFIX)
        or base.pdf_index
        or query.match != "any"
        or query.limit != K
        or not query_inputs(query, pdf=False)[1]
    ):
        raise ValueError("Unexpected development input")
    ids = {doc.id: passage_evidence_id(doc) for doc in base.documents}
    # Production resolves equal RRF scores by index position (sorted fixture ID).
    positions = {ids[doc]: i for i, doc in enumerate(sorted(ids))}
    if not ids or len(base.documents) != len(ids) or len(ids) != len(positions):
        raise ValueError("Ambiguous passage identity")
    rank = search(base, query, "rerank", model, ranker).ranking
    channels, stage = rank.channels, rank.rerank
    if not channels or not stage:
        raise ValueError("Missing retrieval channels or rerank record")
    sparse, dense = channels.bm25, channels.embedding
    pool = set(sparse) | set(dense)
    if (
        channels.depth != DEPTH
        or channels.rrf_k != RRF_K
        or channels.encoded_queries != 1
        or channels.encoded_passages != len(ids)
        or len(dense) != min(len(ids), DEPTH)
        or len(sparse) > DEPTH
        or len(set(sparse)) != len(sparse)
        or len(set(dense)) != len(dense)
        or not pool <= positions.keys()
        or stage.pairs != len(pool)
        or len(rank.candidate_ids) != len(pool)
        or set(rank.candidate_ids) != pool
    ):
        raise ValueError("Inconsistent candidate pool")
    scores = rrf((sparse, dense), k=RRF_K)
    expected = tuple(sorted(scores, key=lambda key: (-scores[key], positions[key])))
    if stage.before_ids != expected:
        raise ValueError("RRF order or tie break changed")
    return Observation(ids, sparse, dense, stage.before_ids, rank.candidate_ids)


def describe(number: int, category: str, label: Label, obs: Observation) -> Row:
    """Keep one anonymous row per RRF slot. Labels never enter the search."""
    pool = measure(label, obs.ids, obs.before, obs.before)
    if (
        not pool.targets
        or not pool.required
        or len({a.id for a in label.aspects}) != len(label.aspects)
    ):
        raise ValueError("Invalid evidence denominators")
    groups = [
        [{obs.ids[doc] for doc in group} for group in a.source_groups]
        for a in label.aspects
        if a.source_groups
    ]
    targets = {key for aspect in groups for group in aspect for key in group}

    def covered(order: Order) -> set[int]:
        hits = set(order)
        found = {
            i
            for i, aspect in enumerate(groups)
            if all(hits.intersection(group) for group in aspect)
        }
        counts = measure(label, obs.ids, obs.before, order)
        if counts.covered != len(found) or counts.returned_hits != len(targets & hits):
            raise ValueError("Inconsistent passage or aspect counts")
        return found

    # An aspect may require several groups. Different passages within a
    # group can meet the same requirement in different stages.
    arms = [covered(order[:K]) for order in (obs.dense, obs.before, obs.after)]
    paths = dict.fromkeys((f"{n:03b}" for n in range(8)), 0)
    for i in range(pool.required):
        paths["".join("1" if i in found else "0" for found in arms)] += 1
    outside = pool.required - len(covered(obs.before))
    if not 0 <= outside <= paths["000"]:
        raise ValueError("Inconsistent outside-pool count")

    sparse, dense, ce = (
        {key: i for i, key in enumerate(order, 1)} for order in (obs.sparse, obs.dense, obs.after)
    )
    orders = [obs.sparse, obs.dense, obs.before, obs.after]
    return {
        "number": number,
        "category": category,
        "documents": len(obs.ids),
        "targets": pool.targets,
        "required": pool.required,
        "order_sha256": sha256(json.dumps(orders, separators=(",", ":")).encode()).hexdigest(),
        "pool": [[sparse.get(key), dense.get(key), ce[key], key in targets] for key in obs.before],
        "aspect_paths": paths,
        "outside_aspects": outside,
    }


def probe(dataset: Path, model: Path, ranker: Path) -> Row:
    frozen = legacy_dataset(dataset)
    config = inference_fields("rerank")
    if (
        Counter(t.category for t in frozen.tasks) != {"fact_check": 12, "synthesis": 8}
        or (K, DEPTH, RRF_K, embedding.BATCH, reranker.BATCH) != (5, 32, 60, 8, 8)
        or inference_status("rerank", config["inference"]) != "recorded"
    ):
        raise ValueError("Unexpected development or inference controls")
    observations = []
    for i, task in enumerate(frozen.tasks, 1):
        observations.append(observe(frozen.corpus_for(task), task.question, model, ranker))
        print(f"Completed {i}/{len(frozen.tasks)}", flush=True)
    if inference_fields("rerank") != config:
        raise ValueError("Inference configuration changed")
    # FrozenDataset.labels rechecks the original grader digest before parsing.
    labels = frozen.labels()
    return {
        "schema": "m9-lineage-v1",
        "mode": "development_retrieval_only",
        "dataset": VERSION,
        "dataset_sha256": frozen.manifest.sha256,
        # Both production loaders check their pinned file hashes before inference.
        "model_sha256": {"embedding": embedding.FILES, "reranker": reranker.FILES},
        "profile": profile("rerank"),
        **config,
        "query_policy": "fixed_query_terms",
        "k": K,
        "paid_requests": 0,
        "local_searches": len(observations),
        "tasks": [
            describe(i, task.category, labels[task.id], obs)
            for i, (task, obs) in enumerate(zip(frozen.tasks, observations, strict=True), 1)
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
    except (ValueError, KeyError, TypeError, OSError):
        parser.error("请核对旧开发题、模型文件、本机推理配置、排序记录和输出路径。")


if __name__ == "__main__":
    main()
