"""Replay the four recorded qasper-06 queries only. No answers, judges or remote calls."""

import argparse
import json
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

from researchos.contracts import SearchArgs
from researchos.evaluation.dataset import FrozenDataset
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import passage_evidence_id
from researchos.tools.embedding import local_encoder
from researchos.tools.hybrid import profile

RECORD = Path(__file__).with_name("qasper-06.json")


def compare(dataset: Path, model: Path) -> dict:
    saved = json.loads(RECORD.read_bytes())
    frozen = FrozenDataset.load(dataset)
    if saved["dataset"]["sha256"] != frozen.manifest.sha256:
        raise ValueError("冻结输入不一致")
    task = next(t for t in frozen.tasks if t.id == "qasper-06")
    base = frozen.corpus_for(task)
    doc_ids = {p.id: passage_evidence_id(p) for p in base.documents}
    steps = saved["diagnostic"]["trace"]["searches"]
    queries = [
        SearchArgs(terms=check["terms"], match="any", limit=step["limit"])
        for check, step in zip(saved["checks"], steps, strict=True)
    ]
    start = perf_counter()
    local_encoder(model)
    load_ms = round((perf_counter() - start) * 1000, 3)
    runs = {}
    for mode in ("baseline", "bm25", "embedding", "rrf"):
        start = perf_counter()
        corpus = base.with_retrieval(mode, model)
        setup_ms = round((perf_counter() - start) * 1000, 3)
        rows = []
        for query, step in zip(queries, steps, strict=True):
            start = perf_counter()
            ranking = corpus.search_ranked(query).ranking
            elapsed = round((perf_counter() - start) * 1000, 3)
            if mode == "baseline" and (
                list(ranking.candidate_ids) != step["candidate_ids"]
                or list(ranking.returned_ids) != step["returned_ids"]
            ):
                raise ValueError("原有检索顺序与实测记录不一致")
            rows.append((ranking, elapsed))
        runs[mode] = (setup_ms, rows)

    # Label isolation follows the live evaluation contract.
    label = frozen.labels()[task.id]
    targets = sorted({d for a in label.aspects for g in a.source_groups for d in g})
    results = {}
    by_id = {value: doc for doc, value in doc_ids.items()}
    for mode, (setup_ms, rows) in runs.items():
        candidates, returned = set(), set()
        checks = []
        for ranking, elapsed in rows:
            candidates.update(ranking.candidate_ids)
            returned.update(ranking.returned_ids)
            positions = {key: n for n, key in enumerate(ranking.candidate_ids, 1)}
            channels = ranking.channels
            checks.append(
                {
                    "ms": elapsed,
                    "candidates": len(positions),
                    "target_ranks": {key: positions.get(doc_ids[key]) for key in targets},
                    "returned": [by_id[key] for key in ranking.returned_ids],
                    "encoded_passages": channels.encoded_passages if channels else 0,
                    "encoded_queries": channels.encoded_queries if channels else 0,
                }
            )
        results[mode] = {
            "profile": profile(mode),
            "setup_ms": setup_ms,
            "search_ms": round(sum(c["ms"] for c in checks), 3),
            "unique_candidates": len(candidates),
            "unique_returned": len(returned),
            "recall": measure(label, doc_ids, candidates, returned).model_dump(),
            "queries": checks,
        }
    return {
        "source_sha256": sha256(RECORD.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "task": task.id,
        "label_status": label.status,
        "mode": "recorded_queries_only",
        "document_count": len(base.documents),
        "limits": [q.limit for q in queries],
        "paid_requests": 0,
        "model_load_ms": load_ms,
        "runtime": {p: version(p) for p in ("onnxruntime", "tokenizers", "numpy")},
        "results": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, default=Path("runs/qasper-frozen"))
    parser.add_argument(
        "--model", type=Path, default=Path(".researchos/models/multilingual-e5-small")
    )
    args = parser.parse_args()
    print(json.dumps(compare(args.dataset, args.model), indent=2))
