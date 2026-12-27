"""Replay a fixed two-paper reading session, without a server or generative model."""

import argparse
import json
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns
from typing import Any

from probe_pdf_coverage import PROTOCOL_SHA256, inputs

from researchos.api.library import PreviewVectors
from researchos.contracts import Retriever
from researchos.evidence.ledger import Ledger
from researchos.tools.embedding import MODEL_ID, local_encoder
from researchos.tools.inference import inference_fields
from researchos.tools.local import LocalCorpus, RankedSearch

# Paper selection in original order, 1-based query in the pinned protocol, method.
STEPS: tuple[tuple[str, int, Retriever], ...] = (
    ("A", 1, "rrf"),
    ("B", 2, "rrf"),
    ("AB", 3, "rrf"),
    ("A", 4, "embedding"),
    ("B", 3, "embedding"),
    ("AB", 4, "embedding"),
    ("AB", 1, "rrf"),
)
type Record = dict[str, Any]


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def result_hash(result: RankedSearch) -> str:
    # Compare the complete ranking, per-channel order, original pages, scores and excerpts.
    payload = result.model_dump(
        mode="json",
        exclude={"search_ms": True, "ranking": {"channels": {"encoded_passages"}}},
    )
    return digest(payload)


def run(paths: Sequence[Path], models: Path, latest_only: bool) -> Record:
    base, queries, _ = inputs(paths)
    if not base.pdf_index or len(base.pdf_index.versions) != 2 or len(queries) != 4:
        raise ValueError("公开回归输入不完整")
    owners = dict(zip(base.pdf_index.versions, "AB", strict=True))
    folder = models / "multilingual-e5-small"
    local_encoder(folder)  # Exclude loading and validating the model from both timings.
    preview = PreviewVectors()
    rows = []
    previous = ""
    for selected, number, mode in STEPS:
        docs = [d for d in base.documents if d.pdf and owners[d.pdf.paper_id] in selected]
        if latest_only and previous != selected:
            preview.clear()
        previous = selected
        start = perf_counter_ns()
        corpus = LocalCorpus(docs).with_retrieval(mode, folder)
        preview.attach(corpus.index, preview.generation)
        result = corpus.search_ranked(queries[number - 1])
        elapsed = perf_counter_ns() - start
        rank = result.ranking
        counts = rank.channels
        ledger = Ledger()
        if (
            not corpus.index
            or not counts
            or counts.encoded_queries != 1
            or counts.encoded_passages not in (0, len(corpus.index.ids))
            or rank.method != mode
            or len(result.hits) != 5
            or rank.returned_ids != tuple(ledger.register_pdf(str(number), h) for h in result.hits)
            or not all(ledger.verifies(key) for key in rank.returned_ids)
        ):
            raise ValueError("实际查找记录不完整")
        rows.append(
            dict(
                selection=selected,
                query_number=number,
                method=mode,
                windows=len(corpus.index.ids),
                elapsed_ms=round(elapsed / 1e6, 3),
                encoded_passages=counts.encoded_passages,
                encoded_queries=counts.encoded_queries,
                results_sha256=result_hash(result),
            )
        )
    return dict(
        schema="pdf-preview-v1",
        protocol_sha256=digest([PROTOCOL_SHA256, STEPS]),
        policy="latest" if latest_only else "bounded",
        model=MODEL_ID,
        **inference_fields("embedding"),
        formal_evaluation=False,
        paid_requests=0,
        searches=rows,
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("pdf", type=Path, nargs=2)
    parser.add_argument("--models", type=Path, default=Path(".researchos/models"))
    parser.add_argument("--latest-only", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.output.exists() or args.output.is_symlink():
            raise FileExistsError
        record = run(args.pdf, args.models, args.latest_only)
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            print(json.dumps(record, allow_nan=False, indent=2), file=stream)
    except (ValueError, OSError, RuntimeError, KeyError):
        parser.error("请检查两篇原始公开论文、模型和输出路径")


if __name__ == "__main__":
    main()
