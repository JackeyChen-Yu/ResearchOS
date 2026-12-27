"""Compare E5 vectors computed jointly versus by paper for the pinned m9 expansions."""

import argparse
import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from pool_report import FILE, RECORD_SHA, analyze, transitions
from probe_pool import HERE, Expanded, expand, metrics
from probe_regression import K, legacy_dataset
from view_probe import require

from researchos.contracts import SearchArgs
from researchos.evaluation.pairing import paper_groups
from researchos.evidence.ledger import passage_evidence_id
from researchos.providers.strategies import fixed_query
from researchos.tools import embedding
from researchos.tools.hybrid import DEPTH, profile
from researchos.tools.inference import inference_fields
from researchos.tools.local import LocalCorpus

type Row = dict[str, Any]
type Order = tuple[str, ...]
type Matrix = tuple[tuple[float, ...], ...]
PIN = "c84dfe0d435053af0097a2cfd7211f293412105d6eb66b0a77459313aa0d71cb"


def control() -> Row:
    raw = (HERE / "blocks_protocol.json").read_bytes()
    require(sha256(raw).hexdigest() == PIN and json.loads(raw)["record"] == RECORD_SHA)
    data = FILE.read_bytes()
    analyze(data)
    ref: Row = json.loads(data)
    require(embedding.FILES == ref["model_sha256"]["embedding"])
    current = profile("embedding")
    require(all(current[k] == ref["profile"][k] for k in ("version", "channel_depth", "embedding")))
    return ref


@dataclass(frozen=True)
class Dense:
    candidates: Order
    matrix: Matrix


def retrieve(
    base: LocalCorpus, model: Path, query: SearchArgs, reuse: Matrix | None = None
) -> Dense:
    stage = base.with_retrieval("embedding", model)
    index = stage.index
    if not index or query.match != "any" or query.limit != K:
        raise ValueError("Expected E5 and fixed terms")
    if reuse is not None:
        require(len(reuse) == len(index.rows))
        index.vectors.rows = reuse
    rank = stage.search_ranked(query).ranking
    channels = rank.channels
    matrix = index.vectors.rows
    if not channels or matrix is None:
        raise ValueError("Missing matrix")
    require(
        tuple(index.ids)
        == tuple(passage_evidence_id(doc) for doc in sorted(base.documents, key=lambda d: d.id))
    )
    require(
        channels.encoded_queries == 1
        and channels.encoded_passages == (len(matrix) if reuse is None else 0)
    )
    require(
        len(rank.candidate_ids) == min(len(matrix), DEPTH)
        and rank.candidate_ids == channels.embedding
    )
    require(rank.returned_ids == rank.candidate_ids[:K])
    return Dense(rank.candidate_ids, matrix)


def compose(source: list[LocalCorpus], archives: list[Dense], trial: Expanded) -> Matrix:
    original = [d for i in trial.members for d in sorted(source[i].documents, key=lambda d: d.id)]
    matrix = tuple(v for i in trial.members for v in archives[i].matrix)
    ordered = sorted(trial.corpus.documents, key=lambda d: d.id)
    require(len(matrix) == len(ordered))
    for raw, mixed in zip(original, ordered, strict=True):
        require(
            raw.id == mixed.id.split("-", 1)[1] and raw == mixed.model_copy(update={"id": raw.id})
        )
    return matrix


def compare(
    single: Dense, joint: Dense, blocked: Dense, anchor: dict[str, str], expanded: dict[str, str]
) -> Row:
    original = {v: k for k, v in anchor.items()}
    mapping = {v: k for k, v in expanded.items()}
    expected = tuple(original[k] for k in single.candidates)
    projected = [
        tuple(mapping[k] for k in arm.candidates if k in mapping) for arm in (joint, blocked)
    ]
    require(projected[1] == expected[: len(projected[1])])
    a, b = joint.candidates, blocked.candidates
    return {
        "different_vectors": sum(x != y for x, y in zip(joint.matrix, blocked.matrix, strict=True)),
        "joint_anchor_prefix_changed": projected[0] != expected[: len(projected[0])],
        "blocked_anchor_prefix_checked": len(projected[1]),
        "candidate_swaps": len(set(a) - set(b)),
        "top_swaps": len(set(a[:K]) - set(b[:K])),
        "top_order_changed": a[:K] != b[:K],
        "orders_sha256": sha256(json.dumps([a, b], separators=(",", ":")).encode()).hexdigest(),
    }


def probe(dataset: Path, model: Path) -> Row:
    frozen = legacy_dataset(dataset)
    config = inference_fields("embedding")
    require(paper_groups(frozen, frozen.tasks) == list(range(1, 21)))
    sources = [frozen.corpus_for(t) for t in frozen.tasks]
    queries = [fixed_query(t.question).query for t in frozen.tasks]
    cached = [retrieve(s, model, q) for s, q in zip(sources, queries, strict=True)]
    trials = []
    for i, q in enumerate(queries):
        expanded = expand(sources, i)
        joint = retrieve(expanded.corpus, model, q)
        by_paper = retrieve(expanded.corpus, model, q, compose(sources, cached, expanded))
        anchor = {d.id: passage_evidence_id(d) for d in sources[i].documents}
        row = compare(cached[i], joint, by_paper, anchor, expanded.anchor_ids)
        trials.append((row, anchor, expanded.anchor_ids, joint.candidates, by_paper.candidates))
        print(f"Completed {i + 1}/20", flush=True)

    ref = control()
    require(config == inference_fields("embedding"))
    require(config["inference"] == {k: v for k, v in ref["inference"].items() if k != "reranker"})
    labels = frozen.labels()
    rows = []
    for i, (t, trial, old) in enumerate(zip(frozen.tasks, trials, ref["tasks"], strict=True)):
        row, anchor, ids, order, blocked = trial
        label = labels[t.id]
        targets = sorted(
            {key for aspect in label.aspects for g in aspect.source_groups for key in g}
        )
        control_arm = old["methods"]["embedding"]
        require(metrics(label, targets, anchor, cached[i].candidates) == control_arm["original"])
        joint_arm = metrics(label, targets, ids, order)
        require(joint_arm == control_arm["three_papers"])
        projected = metrics(label, targets, ids, blocked)
        rows.append(
            {
                "number": i + 1,
                **row,
                "blocked": projected,
                "joint_to_blocked": transitions(joint_arm, projected),
            }
        )
    return {
        "schema": "m9-blocks-v1",
        "protocol_sha256": PIN,
        "reference_sha256": RECORD_SHA,
        "profile": profile("embedding"),
        **config,
        "paid_requests": 0,
        "mode": "development_retrieval_only",
        "local_searches": 60,
        "encoded_passages": {
            "standalone": sum(len(t.matrix) for t in cached),
            "joint": sum(r["documents"] for r in ref["tasks"]),
            "reused_extra": 0,
        },
        "tasks": rows,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("dataset", "model", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists() or args.output.is_symlink() or not args.output.parent.is_dir():
        parser.error("请在现有目录使用新的文件名。")
    try:
        data = probe(args.dataset, args.model)
        body = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
        with args.output.open("x", encoding="utf8", newline="\n") as out:
            out.write(body + "\n")
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("请检查原 m9 目录、模型和运行环境，或与单篇及三篇对照不一致。")


if __name__ == "__main__":
    main()
