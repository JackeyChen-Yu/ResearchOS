"""Freeze a paper-disjoint QASPER v0.3 subset. Print only aggregate metadata."""

import argparse
import json
from collections import Counter
from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from build_qasper import (
    ARCHIVE_SHA256,
    HOLDOUT_SEED,
    TARGETS,
    Candidate,
    candidates,
    freeze_sample,
    legacy_sample,
    paper_key,
)
from build_qasper_memory import build as build_memory

from researchos.evaluation.dataset import FrozenDataset, file_hash
from researchos.storage import write_json

# The historical m9 snapshot is pinned in examples/phase9/qasper-06.json.
LEGACY_SHA256 = {
    "public.jsonl": "2ae8620b758fc1d925b96cce8c1af32b77ff0dd59af8aa8db3ab844844a11e8d",
    "corpora.jsonl": "88c24bbad9e4e498ad840f3b77b9644f3191ece6932240e367cc9bc19ceb8c6b",
    "grader_only.jsonl": "93d7595ce8ddab4355db9ee6130672e0088a07a115ebfd299af5334dd556ef98",
}
PDF_PAPERS = frozenset({"2210.03629", "2303.11366"})  # ReAct and Reflexion
# Pinned at the first Phase 11 reconstruction. No prior memory archive hash is public.
MEMORY_PAPERS_SHA256 = "dea115468459959020c12cc37f4e8c13fb2ff8680cd2befaa565925933e11b47"
EXPECTED = {"fact_check": 12, "synthesis": 2}


def papers(dataset: FrozenDataset) -> frozenset[str]:
    return frozenset(paper_key(task.topic_group) for task in dataset.tasks)


def summary(keys: frozenset[str]) -> dict[str, int | str]:
    """SHA-256 over sorted canonical arXiv IDs, joined with LF and no trailing LF."""
    return {"count": len(keys), "sha256": sha256("\n".join(sorted(keys)).encode()).hexdigest()}


def select(pool: Iterable[Candidate]) -> tuple[list[Candidate], dict[str, int]]:
    """Reserve the scarce multi-passage papers first, then retain the shuffled order."""
    options: dict[str, dict[str, tuple[int, Candidate]]] = {key: {} for key in TARGETS}
    for index, row in enumerate(pool):
        options[row.category].setdefault(paper_key(row.paper_id), (index, row))
    chosen: dict[str, tuple[int, Candidate]] = {}
    for category in ("synthesis", "fact_check"):
        remaining = TARGETS[category]
        for key, value in options[category].items():
            if key in chosen:
                continue
            chosen[key] = value
            remaining -= 1
            if not remaining:
                break
    return [row for _, row in sorted(chosen.values())], {
        key: len(items) for key, items in options.items()
    }


def build(archive: Path, output: Path, max_models: int = 9) -> dict[str, object]:
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        old_path = Path(tmp) / "legacy"
        memory_path = Path(tmp) / "memory"
        legacy = freeze_sample(legacy_sample(archive), old_path, 9)
        if legacy.manifest.sha256 != LEGACY_SHA256:
            raise ValueError("Historical QASPER m9 snapshot changed")
        build_memory(archive, memory_path)
        memory = FrozenDataset.load(memory_path)
        old_keys, memory_keys = papers(legacy), papers(memory)
        if summary(memory_keys)["sha256"] != MEMORY_PAPERS_SHA256 or len(memory.tasks) != 12:
            raise ValueError("Could not reconstruct the memory experiment paper groups")

    excluded = old_keys | memory_keys | PDF_PAPERS
    sample, eligible = select(candidates(archive, HOLDOUT_SEED, excluded))
    counts: Counter[str] = Counter(row.category for row in sample)
    if counts != EXPECTED:
        raise ValueError(f"Unexpected holdout counts for v1: {dict(counts)}")
    selected = frozenset(paper_key(row.paper_id) for row in sample)
    if len(selected) != len(sample) or selected & excluded:
        raise ValueError("Holdout paper groups are not unique and disjoint")
    dataset = freeze_sample(sample, output, max_models, holdout=True)
    audit = {
        "dataset": dataset.manifest.model_dump(mode="json"),
        "archive_sha256": ARCHIVE_SHA256,
        "alignment_sha256": file_hash(output / "alignment.json"),
        "seed": HOLDOUT_SEED,
        "targets": TARGETS,
        "eligible_papers": eligible,
        "categories": dict(counts),
        "shortfall": {key: target - counts[key] for key, target in TARGETS.items()},
        "paper_key": "arXiv ID without version",
        "legacy_m9": {**summary(old_keys), "files": legacy.manifest.sha256},
        # No historical file hashes were published for the separate memory experiment.
        "memory_reconstructed": {**summary(memory_keys), "files": memory.manifest.sha256},
        "react_reflexion": summary(PDF_PAPERS),
        "excluded": summary(excluded),
        "selected": summary(selected),
        "overlap": len(selected & excluded),
    }
    write_json(output / "holdout.json", audit)
    return audit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-models", type=int, default=9, choices=range(4, 25))
    args = parser.parse_args()
    print(json.dumps(build(args.archive, args.output, args.max_models), sort_keys=True))
