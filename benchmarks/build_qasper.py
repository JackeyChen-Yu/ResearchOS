"""Freeze a deterministic extractive subset of the official QASPER v0.3 test set."""

import argparse
import json
import re
import tarfile
from collections import Counter
from pathlib import Path
from random import Random
from typing import Any

from pydantic import HttpUrl

from researchos.evaluation.dataset import Aspect, Corpus, Label, PublicTask, file_hash, freeze
from researchos.storage import write_json
from researchos.tools.local import Fixture

ARCHIVE_SHA256 = "72a52a41193e2838b8074f80ac074b94f956b84886c36a61c58a7df4171bdd72"
SEED = 2026
TARGETS = {"fact_check": 12, "synthesis": 8}
EXCLUDED_TOPIC = re.compile(
    r"\b(?:adversarial|attack|cryptograph\w*|vulnerab\w*|malware|phishing|clinical|biomed\w*)\b",
    re.I,
)


def normalized(text: str) -> str:
    return " ".join(text.casefold().split())


def span_pattern(span: str) -> str:
    return r"(?<!\w)" + r"\s+".join(re.escape(token) for token in span.split()) + r"(?!\w)"


def agreed_spans(question: dict[str, Any]) -> tuple[str, ...]:
    votes = Counter(
        tuple(
            sorted(
                {
                    normalized(span)
                    for span in annotation["answer"]["extractive_spans"]
                    if span.strip()
                }
            )
        )
        for annotation in question["answers"]
    )
    if not votes:
        return ()
    spans, count = votes.most_common(1)[0]
    return spans if count >= 2 and count * 2 > len(question["answers"]) else ()


def paragraph_sources(paper_id: str, paper: dict[str, Any]) -> tuple[Fixture, ...]:
    url = HttpUrl(f"https://arxiv.org/abs/{paper_id}")
    paragraphs = [("Abstract", paper["abstract"])]
    paragraphs.extend(
        (section["section_name"] or "Body", paragraph)
        for section in paper["full_text"]
        for paragraph in section["paragraphs"]
    )
    if any(len(text) > 4000 for _, text in paragraphs):
        return ()
    return tuple(
        Fixture(
            id=f"p{index:03d}",
            title=f"{paper['title']} · {section} · {index}",
            text=text,
            tags=(),
            source_type="paper",
            canonical_url=url,
        )
        for index, (section, text) in enumerate(paragraphs)
        if text.strip()
    )


def gold_aspects(
    question: dict[str, Any], documents: tuple[Fixture, ...], spans: tuple[str, ...]
) -> tuple[Aspect, ...]:
    evidence = {
        normalized(paragraph)
        for item in question["answers"]
        if tuple(
            sorted(
                {normalized(span) for span in item["answer"]["extractive_spans"] if span.strip()}
            )
        )
        == spans
        for paragraph in item["answer"]["evidence"]
    }
    supporting = tuple(doc for doc in documents if normalized(doc.text) in evidence)
    aspects = []
    for index, span in enumerate(spans, 1):
        pattern = span_pattern(span)
        source_ids = tuple(doc.id for doc in supporting if re.search(pattern, normalized(doc.text)))
        if not source_ids:
            return ()
        aspects.append(Aspect(id=f"span-{index}", patterns=(pattern,), source_groups=(source_ids,)))
    return tuple(aspects)


def build(archive: Path, output: Path, max_models: int) -> None:
    if file_hash(archive) != ARCHIVE_SHA256:
        raise ValueError("QASPER archive does not match the upstream checksum")
    with tarfile.open(archive, "r:gz") as bundle:
        member = bundle.extractfile("qasper-test-v0.3.json")
        assert member is not None
        papers = json.load(member)
    paper_ids = sorted(papers)
    random = Random(SEED)
    random.shuffle(paper_ids)
    tasks, corpora, labels, mapping = [], [], [], []
    counts: Counter[str] = Counter()
    for paper_id in paper_ids:
        paper = papers[paper_id]
        if not re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", paper_id) or EXCLUDED_TOPIC.search(
            paper["title"]
        ):
            continue
        docs = paragraph_sources(paper_id, paper)
        if not docs:
            continue
        for question in sorted(paper["qas"], key=lambda item: item["question_id"]):
            question_text = question["question"].strip()
            if not question_text or EXCLUDED_TOPIC.search(question_text):
                continue
            spans = agreed_spans(question)
            if not spans or len(spans) > 4 or any(len(span) > 100 for span in spans):
                continue
            aspects = gold_aspects(question, docs, spans)
            if not aspects:
                continue
            common = set.intersection(*(set(aspect.source_groups[0]) for aspect in aspects))
            category = "fact_check" if common else "synthesis"
            if counts[category] >= TARGETS[category]:
                continue
            task_id = f"qasper-{len(tasks) + 1:02d}"
            tasks.append(
                PublicTask(
                    id=task_id,
                    topic_group=paper_id,
                    split="frozen",
                    category=category,
                    question="Answer in English with citations to the supplied passages. "
                    + question_text,
                    corpus_id=task_id,
                    report_language="en",
                    max_models=max_models,
                    max_rounds=2,
                    max_tokens=120_000,
                )
            )
            corpora.append(Corpus(id=task_id, documents=docs))
            labels.append(Label(id=task_id, status="draft", aspects=aspects))
            mapping.append(
                {
                    "id": task_id,
                    "paper_id": paper_id,
                    "question_id": question["question_id"],
                    "paragraphs": len(docs),
                    "category": category,
                }
            )
            counts[category] += 1
            break
        if counts == TARGETS:
            break
    if counts != TARGETS:
        raise ValueError(f"Not enough eligible tasks: {dict(counts)}")
    freeze(
        output,
        tuple(tasks),
        tuple(corpora),
        tuple(labels),
        version=f"qasper-v0.3-extractive-20-m{max_models}",
        provenance="published_papers",
    )
    write_json(
        output / "alignment.json",
        {
            "source": "https://huggingface.co/datasets/allenai/qasper",
            "archive_sha256": ARCHIVE_SHA256,
            "license": "CC BY 4.0",
            "seed": SEED,
            "source_paper": "https://aclanthology.org/2021.naacl-main.365/",
            "tasks": mapping,
        },
    )
    print(json.dumps(dict(counts), sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-models", type=int, default=12)
    args = parser.parse_args()
    build(args.archive, args.output, args.max_models)
