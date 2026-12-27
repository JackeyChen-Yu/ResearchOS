"""Cross the E5 and cross-encoder query forms on the pinned m9 development papers only."""

import argparse
import json
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import perf_counter
from typing import Any

from probe_regression import VERSION, K, legacy_dataset

from researchos.evaluation.dataset import Label
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import passage_evidence_id
from researchos.providers.strategies import fixed_query
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import DEPTH, RRF_K, HybridIndex, profile, query_inputs
from researchos.tools.local import TOKEN, LocalCorpus

PROTOCOL = Path(__file__).with_name("query_protocol.json")
PREFIX = "Answer in English with citations to the supplied passages. "
CE = ("s00", "s01", "s10", "s11")
ARMS = ("r0", "r1", *CE)
type Row = dict[str, Any]
type Order = tuple[str, ...]


@dataclass
class InputForm:
    """Only change the actual E5 query. Tokenizer and passage inputs stay in production code."""

    encoder: embedding.Encoder
    terms: str
    text: str

    def encode(self, texts: Sequence[str], *, query: bool) -> list[tuple[float, ...]]:
        if query:
            if tuple(texts) != (self.terms,):
                raise ValueError("Unexpected dense query")
            texts = [self.text]
        return self.encoder.encode(texts, query=query)


@dataclass(frozen=True)
class Trial:
    order: Order
    ms: float


@dataclass(frozen=True)
class Observation:
    ids: dict[str, str]
    truncated: bool
    pool: dict[str, Trial]
    ranked: dict[str, Trial]
    encoded: int


def observe(
    corpus: LocalCorpus,
    question: str,
    encoder: embedding.Encoder,
    scorer: reranker.Reranker,
    number: int,
) -> Observation:
    if not question.startswith(PREFIX) or not question.removeprefix(PREFIX).strip():
        raise ValueError("Missing fixed question prefix")
    original = question.removeprefix(PREFIX)
    query = fixed_query(question).query
    terms, short = query_inputs(query, pdf=False)
    inputs = (short, original)
    ids = {doc.id: passage_evidence_id(doc) for doc in corpus.documents}
    if corpus.pdf_index or not short or len(ids) != len(set(ids.values())):
        raise ValueError("Invalid passage input")
    adapter = InputForm(encoder, short, short)
    index = HybridIndex(corpus.documents, None, "rrf", adapter)
    sparse = None
    pool: dict[str, Trial] = {}
    encoded = 0
    for i in (0, 1) if number % 2 else (1, 0):
        adapter.text = inputs[i]
        start = perf_counter()
        result = index.search(query)
        ms = round((perf_counter() - start) * 1000, 3)
        rank = result.ranking
        ch = rank.channels
        if (
            not ch
            or not rank.candidate_ids
            or rank.limit != K
            or ch.encoded_queries != 1
            or ch.encoded_passages != (0 if pool else len(ids))
            or (sparse is not None and ch.bm25 != sparse)
            or len(set(rank.candidate_ids)) != len(rank.candidate_ids)
            or set(rank.candidate_ids) != set(ch.bm25) | set(ch.embedding)
            or rank.candidate_ids[:K] != rank.returned_ids
            or rank.returned_ids != tuple(passage_evidence_id(h.document) for h in result.hits)
        ):
            raise ValueError("Inconsistent RRF observation")
        sparse = ch.bm25
        encoded += ch.encoded_passages
        pool[f"r{i}"] = Trial(rank.candidate_ids, ms)
    ranked = {}
    offset = (number - 1) % len(CE)
    for key in CE[offset:] + CE[:offset]:
        original_order = pool["r" + key[1]].order
        positions = [index.positions[ident] for ident in original_order]
        _, stage = index.rerank_candidates(positions, inputs[int(key[2])], scorer)
        output = tuple(index.ids[p] for p in positions)
        if (
            stage.before_ids != original_order
            or stage.pairs != len(original_order)
            or len(output) != stage.pairs
            or set(output) != set(original_order)
        ):
            raise ValueError("Rerank changed the candidate set")
        ranked[key] = Trial(output, stage.duration_ms)
    truncated = len(set(TOKEN.findall(original.casefold()))) > len(terms)
    return Observation(ids, truncated, pool, ranked, encoded)


def describe(number: int, category: str, label: Label, observation: Observation) -> Row:
    ids = observation.ids
    targets = {ids[d] for a in label.aspects for group in a.source_groups for d in group}
    arms: Row = {}
    observed: dict[str, set[str]] = {}
    for key, trial in (observation.pool | observation.ranked).items():
        order = trial.order
        top = order[:K]
        counts = measure(label, ids, order, top)
        ranks = [i for i, item in enumerate(order, 1) if item in targets]
        if not counts.required or not counts.targets or counts.candidate_hits != len(ranks):
            raise ValueError("Invalid evidence denominators")
        arms[key] = {
            "pool": len(order),
            "ranks": ranks,
            "pool_covered": measure(label, ids, order, order).covered,
            "hits": counts.returned_hits,
            "covered": counts.covered,
            "ms": trial.ms,
        }
        observed[key] = set(top) & targets
    # A tied hit count can hide changes to the actual evidence. Persist counts only.
    both = {
        f"{left}_{right}": len(observed[left] & observed[right])
        for i, left in enumerate(ARMS)
        for right in ARMS[i + 1 :]
    }
    short, full = (set(observation.pool[k].order) for k in ("r0", "r1"))
    return {
        "number": number,
        "category": category,
        "documents": len(ids),
        "terms_truncated": observation.truncated,
        "targets": len(targets),
        "required": counts.required,
        "order": list(arms),
        "arms": arms,
        "shared_pool": len(short & full),
        "shared_targets_in_pool": len(short & full & targets),
        "shared_targets_at_k": both,
    }


def probe(dataset: Path, model: Path, ranker: Path) -> Row:
    raw = PROTOCOL.read_bytes()
    plan = json.loads(raw)
    if (plan["dataset"], plan["limit"], plan["arms"], plan["rrf_channel_depth"], plan["rrf_k"]) != (
        VERSION,
        K,
        list(ARMS),
        DEPTH,
        RRF_K,
    ):
        raise ValueError("Unexpected development protocol")
    frozen = legacy_dataset(dataset)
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
    # Never load labels into a retrieval arm. Pinned labels are decoded only now.
    labels = frozen.labels()
    tasks = [
        describe(i, task.category, labels[task.id], obs)
        for i, (task, obs) in enumerate(zip(frozen.tasks, observations, strict=True), 1)
    ]
    return {
        "schema": plan["schema"],
        "protocol_sha256": sha256(raw).hexdigest(),
        "dataset_sha256": frozen.manifest.sha256,
        "profiles": {k: profile(k) for k in ("rrf", "rerank")},
        "model_sha256": {"embedding": embedding.FILES, "reranker": reranker.FILES},
        "runtime": {k: version(k) for k in ("onnxruntime", "tokenizers", "numpy")},
        "batch_size": reranker.BATCH,
        "model_load_ms": round((ready - start) * 1000, 3),
        "warmup_ms": round((warm - ready) * 1000, 3),
        "retrieval_ms": round((end - warm) * 1000, 3),
        "paid_requests": 0,
        "passages_encoded": sum(obs.encoded for obs in observations),
        "rrf_calls": sum(len(obs.pool) for obs in observations),
        "ce_calls": sum(len(obs.ranked) for obs in observations),
        "pairs": sum(len(t.order) for obs in observations for t in obs.ranked.values()),
        "tasks": tasks,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("dataset", "model", "reranker", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("请指定已有目录中的新文件。")
    try:
        result = probe(args.dataset, args.model, args.reranker)
        body = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            out.write(body + "\n")
    except (ValueError, KeyError, TypeError, OSError, PackageNotFoundError):
        parser.error("请核对开发题、模型、实验方案和输出路径。")


if __name__ == "__main__":
    main()
