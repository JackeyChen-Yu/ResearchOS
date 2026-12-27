"""One versus three papers using only the pinned legacy development sample."""

import argparse
import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

from probe_lineage import Observation, Order, describe, observe
from probe_regression import VERSION, K, legacy_dataset

from researchos.evaluation.dataset import Label
from researchos.evaluation.pairing import paper_groups
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import passage_evidence_id
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import DEPTH, RRF_K, profile
from researchos.tools.inference import inference_fields
from researchos.tools.local import Fixture, LocalCorpus

type Row = dict[str, Any]
PROTOCOL_SHA = "e12446faceba22df223f3cc81303a2c2d696182c30f62afad504c55744dbe9fe"
HERE = Path(__file__).resolve().parent
METHODS = ("bm25", "embedding", "rrf", "rerank")


def protocol() -> Row:
    raw = (HERE / "pool_protocol.json").read_bytes()
    if sha256(raw).hexdigest() != PROTOCOL_SHA:
        raise ValueError("Protocol mismatch")
    return cast(Row, json.loads(raw))


def controls() -> Row:
    spec = protocol()
    raw = (HERE / "m9-lineage.json").read_bytes()
    if sha256(raw).hexdigest() != spec["control_sha256"]:
        raise ValueError("Reference mismatch")
    return cast(Row, json.loads(raw))


@dataclass(frozen=True)
class Expanded:
    corpus: LocalCorpus
    # The published results use ranks only. Internally keep the original annotation
    # keys mapped to *new* evidence IDs, as the corpus-local fixture IDs collide.
    anchor_ids: dict[str, str]
    members: tuple[int, ...]


def expand(corpora: list[LocalCorpus], anchor: int) -> Expanded:
    size = len(corpora)
    fingerprints = [c.fingerprint() for c in corpora]
    if size < 3 or not 0 <= anchor < size or len(set(fingerprints)) != size:
        raise ValueError("Invalid paper set")
    ranks = {key: i for i, key in enumerate(sorted(fingerprints), 1)}
    members = tuple(
        sorted(((anchor + offset) % size for offset in range(3)), key=lambda i: fingerprints[i])
    )
    docs = []
    ids = {}
    for n in members:
        prefix = f"p{ranks[fingerprints[n]]:02d}-"
        for doc in sorted(corpora[n].documents, key=lambda d: d.id):
            if doc.pdf or doc.source_type != "paper":
                raise ValueError("Expected paper passages")
            new = Fixture.model_validate({**doc.model_dump(), "id": prefix + doc.id})
            docs.append(new)
            if n == anchor:
                ids[doc.id] = passage_evidence_id(new)
    if not ids or len({passage_evidence_id(doc) for doc in docs}) != len(docs):
        raise ValueError("Ambiguous passage IDs")
    return Expanded(LocalCorpus(docs), ids, members)


def orders(obs: Observation) -> tuple[Order, ...]:
    return obs.sparse, obs.dense, obs.before, obs.after


def metrics(label: Label, targets: list[str], ids: dict[str, str], pool: Order) -> Row:
    if len(pool) != len(set(pool)):
        raise ValueError("Repeated candidate")
    top = pool[:K]
    counts = measure(label, ids, pool, top)
    anchor = set(ids.values())
    ranks = {key: i for i, key in enumerate(pool, 1)}
    local = {key: i for i, key in enumerate((k for k in pool if k in anchor), 1)}
    if counts.targets != len(targets) or not targets or not counts.required:
        raise ValueError("Invalid control evidence")
    return {
        "candidates": len(pool),
        "anchor_candidates": len(local),
        "other_top": [i for i, key in enumerate(top, 1) if key not in anchor],
        "ranks": [[ranks[ids[t]], local[ids[t]]] if ids[t] in ranks else None for t in targets],
        "covered": counts.covered,
    }


def probe(dataset: Path, model: Path, ranker: Path) -> Row:
    frozen = legacy_dataset(dataset)
    config = inference_fields("rerank")
    spec = protocol()
    if (
        paper_groups(frozen, frozen.tasks) != list(range(1, 21))
        or (K, DEPTH, RRF_K, embedding.BATCH, reranker.BATCH) != (5, 32, 60, 8, 8)
        or list(METHODS) != spec["modes"]
    ):
        raise ValueError("Unexpected development settings")
    corpora = [frozen.corpus_for(t) for t in frozen.tasks]
    trials = []
    for i, task in enumerate(frozen.tasks):
        expanded = expand(corpora, i)
        control = observe(corpora[i], task.question, model, ranker)
        mixed = observe(expanded.corpus, task.question, model, ranker)
        if set(control.ids) != set(expanded.anchor_ids) or not set(
            expanded.anchor_ids.values()
        ) <= set(mixed.ids.values()):
            raise ValueError("Lost anchor")
        trials.append((control, mixed, expanded))
        print(f"Completed {i + 1}/20 pairs", flush=True)

    # Decode labels and archived reference only when ALL searches have finished.
    labels = frozen.labels()
    ref = controls()
    if (
        config != inference_fields("rerank")
        or config["inference"] != ref["inference"]
        or profile("rerank") != ref["profile"]
        or ref["model_sha256"] != {"embedding": embedding.FILES, "reranker": reranker.FILES}
    ):
        raise ValueError("Inference settings differ from archived control")
    rows = []
    for n, (task, (single, multi, expanded), prior) in enumerate(
        zip(frozen.tasks, trials, ref["tasks"], strict=True), 1
    ):
        label = labels[task.id]
        if describe(n, task.category, label, single) != prior:
            raise ValueError("Single-paper control disagrees with archive")
        targets = sorted(
            {key for aspect in label.aspects for group in aspect.source_groups for key in group}
        )
        rows.append(
            {
                "number": n,
                "members": [i + 1 for i in expanded.members],
                "documents": len(multi.ids),
                "targets": len(targets),
                "required": prior["required"],
                "order_sha256": sha256(
                    json.dumps(orders(multi), separators=(",", ":")).encode()
                ).hexdigest(),
                "methods": {
                    method: {
                        "original": metrics(label, targets, single.ids, left),
                        "three_papers": metrics(label, targets, expanded.anchor_ids, right),
                    }
                    for method, left, right in zip(
                        METHODS, orders(single), orders(multi), strict=True
                    )
                },
            }
        )
    return {
        "schema": "m9-pool-v1",
        "protocol_sha256": PROTOCOL_SHA,
        "dataset": VERSION,
        "dataset_sha256": frozen.manifest.sha256,
        "profile": profile("rerank"),
        "model_sha256": ref["model_sha256"],
        **config,
        "mode": "development_retrieval_only",
        "paid_requests": 0,
        "local_searches": 2 * len(trials),
        "tasks": rows,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("dataset", "model", "reranker", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args(argv)
    if args.output.exists() or args.output.is_symlink() or not args.output.parent.is_dir():
        parser.error("请指定新文件，确保所在目录存在。")
    try:
        data = probe(args.dataset, args.model, args.reranker)
        body = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
        with args.output.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(body + "\n")
    except (OSError, ValueError, TypeError, KeyError):
        parser.error("请检查 m9 开发集、旧对照和推理配置。")


if __name__ == "__main__":
    main()
