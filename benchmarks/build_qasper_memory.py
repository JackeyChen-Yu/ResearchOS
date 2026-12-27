"""Freeze pairs of different questions about the same real QASPER paper."""

import argparse
import json
import re
import tarfile
from itertools import combinations
from pathlib import Path
from random import Random

from build_qasper import (
    ARCHIVE_SHA256,
    EXCLUDED_TOPIC,
    SEED,
    agreed_spans,
    gold_aspects,
    paragraph_sources,
)

from researchos.evaluation.dataset import Corpus, Label, PublicTask, file_hash, freeze
from researchos.storage import write_json

PAIR_COUNT = 6
MODEL_LIMIT = 9


def build(archive: Path, output: Path) -> None:
    if file_hash(archive) != ARCHIVE_SHA256:
        raise ValueError("QASPER archive does not match the upstream checksum")
    with tarfile.open(archive, "r:gz") as bundle:
        member = bundle.extractfile("qasper-test-v0.3.json")
        assert member is not None
        papers = json.load(member)

    paper_ids = sorted(papers)
    Random(SEED).shuffle(paper_ids)
    tasks, corpora, labels = [], [], []
    mapping: list[dict[str, object]] = []
    for paper_id in paper_ids:
        paper = papers[paper_id]
        if not re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", paper_id) or EXCLUDED_TOPIC.search(
            paper["title"]
        ):
            continue
        docs = paragraph_sources(paper_id, paper)
        eligible = []
        if not docs:
            continue
        for question in sorted(paper["qas"], key=lambda item: item["question_id"]):
            if EXCLUDED_TOPIC.search(question["question"]):
                continue
            spans = agreed_spans(question)
            if not spans or len(spans) > 4 or any(len(span) > 100 for span in spans):
                continue
            if aspects := gold_aspects(question, docs, spans):
                eligible.append((question, set(spans), aspects))
        selected = next(
            (
                (first, second)
                for first, second in combinations(eligible, 2)
                if first[1].isdisjoint(second[1])
                and any(
                    set(left.source_groups[0]) & set(right.source_groups[0])
                    for left in first[2]
                    for right in second[2]
                )
            ),
            None,
        )
        if selected is None:
            sections = {doc.id: doc.title.rsplit(" · ", 1)[0] for doc in docs}
            selected = next(
                (
                    (first, second)
                    for first, second in combinations(eligible, 2)
                    if first[1].isdisjoint(second[1])
                    and {
                        sections[source] for a in first[2] for source in a.source_groups[0]
                    }.intersection(
                        sections[source] for a in second[2] for source in a.source_groups[0]
                    )
                ),
                None,
            )
        if selected is None:
            continue
        pair_id = f"memory-{len(mapping) + 1:02d}"
        corpora.append(Corpus(id=pair_id, documents=docs))
        pair = []
        for turn, (question, _, aspects) in enumerate(selected, 1):
            task_id = f"{pair_id}-t{turn}"
            tasks.append(
                PublicTask(
                    id=task_id,
                    topic_group=paper_id,
                    split="frozen",
                    category="fact_check",
                    question=f'In the paper "{paper["title"]}", {question["question"].strip()} '
                    "Answer in English with citations to the supplied passages.",
                    corpus_id=pair_id,
                    report_language="en",
                    max_models=MODEL_LIMIT,
                    max_rounds=2,
                    max_tokens=120_000,
                )
            )
            labels.append(Label(id=task_id, status="draft", aspects=aspects))
            pair.append({"task_id": task_id, "question_id": question["question_id"]})
        mapping.append({"pair_id": pair_id, "paper_id": paper_id, "turns": pair})
        if len(mapping) == PAIR_COUNT:
            break
    if len(mapping) != PAIR_COUNT:
        raise ValueError(f"Expected {PAIR_COUNT} related QASPER pairs, found {len(mapping)}")
    freeze(
        output,
        tuple(tasks),
        tuple(corpora),
        tuple(labels),
        version="qasper-v0.3-memory-6-pairs-m9",
        provenance="published_papers",
    )
    write_json(
        output / "pairs.json",
        {
            "source": "https://huggingface.co/datasets/allenai/qasper",
            "archive_sha256": ARCHIVE_SHA256,
            "license": "CC BY 4.0",
            "seed": SEED,
            "pairs": mapping,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.archive, args.output)
