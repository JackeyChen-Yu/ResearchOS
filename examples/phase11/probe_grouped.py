"""Controlled duplicate requests on four archived development queries. No generation."""

import argparse
import json
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from typing import TypedDict

from researchos.contracts import SearchArgs
from researchos.evaluation.dataset import FrozenDataset
from researchos.tools.embedding import Encoder, local_encoder
from researchos.tools.grouped_search import FrozenSearches
from researchos.tools.hybrid import HybridIndex, profile, query_inputs
from researchos.tools.local import LocalCorpus, RankedSearch
from researchos.tools.reranker import Reranker, local_reranker

RECORD = Path(__file__).resolve().parents[1] / "phase9" / "qasper-06.json"


@dataclass
class Meter:
    encoder: Encoder
    ranker: Reranker
    queries: int = 0
    passages: int = 0
    pairs: int = 0

    def encode(self, texts: Sequence[str], *, query: bool) -> list[tuple[float, ...]]:
        rows = self.encoder.encode(texts, query=query)
        if query:
            self.queries += len(rows)
        else:
            self.passages += len(rows)
        return rows

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        scores = self.ranker.score(query, passages)
        self.pairs += len(scores)
        return scores


def fingerprint(result: RankedSearch) -> str:
    # Includes hit texts, scores and every ordered candidate ID, excludes costs.
    payload = result.model_dump_json(
        exclude={
            "search_ms": True,
            "ranking": {
                "reused": True,
                "channels": {"encoded_passages", "encoded_queries"},
                "rerank": {"duration_ms", "pairs"},
            },
        }
    )
    return sha256(payload.encode()).hexdigest()


class Counts(TypedDict):
    requests: int
    reused: int
    encoded_queries: int
    encoded_passages: int
    scored_pairs: int
    result_sha256: list[str]


def replay(base: LocalCorpus, inputs: list[SearchArgs], meter: Meter, *, grouped: bool) -> Counts:
    corpus = LocalCorpus(list(base.documents))
    corpus.index = HybridIndex(corpus.documents, None, "rerank", meter, meter)
    searches = FrozenSearches(corpus) if grouped else None
    results = [
        searches.search(query, lambda: None) if searches else corpus.search_ranked(query)
        for query in inputs
    ]
    records = [result.ranking for result in results]
    if (
        any(r.channels is None or r.rerank is None for r in records)
        or meter.queries != sum(r.channels.encoded_queries for r in records if r.channels)
        or meter.passages != sum(r.channels.encoded_passages for r in records if r.channels)
        or meter.pairs != sum(r.rerank.pairs for r in records if r.rerank)
    ):
        raise ValueError("检索记录与模型实际处理的数量不一致")
    return {
        "requests": len(results),
        "reused": sum(r.reused for r in records),
        "encoded_queries": meter.queries,
        "encoded_passages": meter.passages,
        "scored_pairs": meter.pairs,
        "result_sha256": [fingerprint(result) for result in results],
    }


def probe(dataset: Path, models: Path) -> dict[str, object]:
    record = json.loads(RECORD.read_bytes())
    frozen = FrozenDataset.load(dataset)
    if record["dataset"]["sha256"] != frozen.manifest.sha256:
        raise ValueError("仅使用既有第 6 题开发数据")
    base = frozen.corpus_for(next(t for t in frozen.tasks if t.id == "qasper-06"))
    # Duplicate each input deliberately. The historical workload had four
    # distinct queries, so it would receive no benefit from this optimization.
    queries = [
        SearchArgs(terms=check["terms"], match="any", limit=k)
        for check in record["checks"]
        for k in (2, 5)
    ]
    if len(queries) != 8 or len({query_inputs(q, pdf=False) for q in queries}) != 4:
        raise ValueError("应有四条不同的原始查询")
    encoder = local_encoder(models / "multilingual-e5-small")
    ranker = local_reranker(models / "mmarco-minilm")
    direct = replay(base, queries, Meter(encoder, ranker), grouped=False)
    grouped = replay(base, queries, Meter(encoder, ranker), grouped=True)
    if (
        direct["result_sha256"] != grouped["result_sha256"]
        or direct["encoded_queries"] != 8
        or grouped["encoded_queries"] != 4
        or grouped["reused"] != 4
        or direct["scored_pairs"] != 2 * grouped["scored_pairs"]
        or direct["encoded_passages"] != grouped["encoded_passages"]
        or grouped["encoded_passages"] != len(base.documents)
    ):
        raise ValueError("同输入复用后，排序、分数或处理量未通过核对")
    return {
        "protocol": "development-q6-duplicate-input-v1",
        "synthetic_repetition": True,
        "original_unique_queries": 4,
        "limits_per_input": [2, 5],
        "dataset_sha256": frozen.manifest.sha256,
        "profile": profile("rerank"),
        "runtime": {p: version(p) for p in ("onnxruntime", "tokenizers", "numpy")},
        "direct": direct,
        "grouped": grouped,
        "paid_requests": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("runs/qasper-frozen"))
    parser.add_argument("--models", type=Path, default=Path(".researchos/models"))
    args = parser.parse_args()
    print(json.dumps(probe(args.dataset, args.models), indent=2))
