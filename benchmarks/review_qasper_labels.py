"""Prepare or check independent manual QASPER label reviews without running a model."""

import argparse
import json
import re
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, TypedDict

from build_qasper import ARCHIVE_SHA256, normalized, span_pattern
from local_workspace import write_workspace
from pydantic import ConfigDict, Field

from researchos.contracts import Contract
from researchos.evaluation.batch import read_record
from researchos.evaluation.dataset import Aspect, FrozenDataset, Label, PublicTask, file_hash
from researchos.tools.local import Fixture

TEMPLATE = Path(__file__).with_name("qasper_labels.html")
SLOT = "__QASPER_LABELS__"
HOLDOUT = TEMPLATE.parents[1] / "examples/phase11/holdout.json"
HOLDOUT_V2 = HOLDOUT.with_name("holdout-v2.json")
HOLDOUT_V2_VERSION = "qasper-v0.3-holdout-v2-14-m9"


class Source(Contract):
    id: str
    paper_id: str = Field(pattern=r"^\d{4}\.\d{4,5}(v\d+)?$")
    question_id: str = Field(min_length=1)
    paragraphs: int = Field(strict=True, ge=1)
    category: Literal["fact_check", "synthesis"]


class Alignment(Contract):
    source: Literal["https://huggingface.co/datasets/allenai/qasper"]
    archive_sha256: str
    license: Literal["CC BY 4.0"]
    seed: int
    source_paper: Literal["https://aclanthology.org/2021.naacl-main.365/"]
    tasks: tuple[Source, ...]


class Decision(Contract):
    model_config = ConfigDict(str_strip_whitespace=False)
    task_sha256: str
    decision: Literal["pending", "confirmed", "issue"]
    note: str


class Review(Contract):
    model_config = ConfigDict(str_strip_whitespace=False)
    schema_id: Literal["qasper-labels-v1"]
    status: Literal["reviewed"]
    batch_sha256: str
    rows: tuple[Decision, ...]


class Question(TypedDict):
    task_sha256: str
    question: str
    source: dict[str, object]
    aspects: list[dict[str, object]]
    passages: dict[str, dict[str, str]]


class Workspace(TypedDict):
    dataset_sha256: str
    batch_sha256: str
    reviewer: str
    published_holdout: bool
    questions: list[Question]


def fingerprint(value: object) -> str:
    canonical = json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()


def holdout_metadata(version: str) -> dict[str, Any]:
    path = HOLDOUT_V2 if version == HOLDOUT_V2_VERSION else HOLDOUT
    return read_record(path)


def display_aspect(
    aspect: Aspect, docs: dict[str, Fixture], *, allow_review_anchor: bool = False
) -> dict[str, object]:
    # The published revision may name a literal evidence anchor for a rubric with
    # acceptable paraphrases. Compile only a pattern derived from literal text here.
    (pattern,) = aspect.patterns
    (ids,) = aspect.source_groups
    if aspect.review_anchor is None:
        body = pattern.removeprefix(r"(?<!\w)").removesuffix(r"(?!\w)")
        span = re.sub(r"\\(.)", r"\1", body.replace(r"\s+", " "))
        if span_pattern(span) != pattern:
            raise ValueError("不支持的抽取式评分方面")
    elif allow_review_anchor:
        span = aspect.review_anchor
    else:
        raise ValueError("仅已冻结的修订版可使用单独的复核锚点")
    if (
        not 1 <= len(span) <= 100
        or span != normalized(span)
        or aspect.summary_only
        or aspect.kinds != ("fact", "inference")
        or not ids
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("不支持的抽取式评分方面")
    literal = re.compile(span_pattern(span))
    if any(key not in docs or not literal.search(normalized(docs[key].text)) for key in ids):
        raise ValueError("评分方面与冻结证据段落不一致")
    return {"id": aspect.id, "span": span, "pattern": pattern, "evidence_ids": list(ids)}


def question(
    task: PublicTask,
    label: Label,
    source: Source,
    documents: tuple[Fixture, ...],
    *,
    allow_review_anchor: bool = False,
) -> Question:
    docs = {doc.id: doc for doc in documents}
    if (
        source.id != task.id
        or source.paper_id != task.topic_group
        or source.category != task.category
        or source.paragraphs != len(docs)
        or len(docs) != len(documents)
        or any(
            str(doc.canonical_url) != f"https://arxiv.org/abs/{source.paper_id}"
            for doc in documents
        )
        or task.split != "frozen"
        or task.report_language != "en"
        or label.status != "draft"
        or label.abstention_expected
        or label.forbidden
        or len({a.id for a in label.aspects}) != len(label.aspects)
    ):
        raise ValueError("题目、标签或来源与 QASPER 草稿不一致")
    aspects = [
        display_aspect(aspect, docs, allow_review_anchor=allow_review_anchor)
        for aspect in label.aspects
    ]
    cited = {key for a in label.aspects for key in a.source_groups[0]}
    passages = {key: {"title": docs[key].title, "text": docs[key].text} for key in sorted(cited)}
    origin = source.model_dump(mode="json")
    return {
        "task_sha256": fingerprint(
            [task.model_dump(mode="json"), label.model_dump(mode="json"), origin, passages]
        ),
        "question": task.question,
        "source": origin,
        "aspects": aspects,
        "passages": passages,
    }


def prepare(root: Path, reviewer: str) -> Workspace:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}", reviewer):
        raise ValueError("评审代号无效")
    data = FrozenDataset.load(root)
    labels = data.labels()
    raw = (root / "alignment.json").read_bytes()
    alignment = Alignment.model_validate_json(raw)
    if (
        not re.fullmatch(r"qasper-v0\.3-(holdout-v[12]|extractive)-\d+-m\d+", data.manifest.version)
        or alignment.archive_sha256 != ARCHIVE_SHA256
    ):
        raise ValueError("需要 QASPER v0.3 单篇冻结集")
    published = holdout_metadata(data.manifest.version)
    alignment_hash = sha256(raw).hexdigest()
    manifest = data.manifest.model_dump(mode="json")
    matches = (
        published["dataset"] == manifest
        and published["alignment_sha256"] == alignment_hash
        and published["archive_sha256"] == ARCHIVE_SHA256
    )
    questions = [
        question(
            task,
            labels[task.id],
            source,
            data.corpora[task.corpus_id].documents,
            allow_review_anchor=matches and data.manifest.version == HOLDOUT_V2_VERSION,
        )
        for task, source in zip(data.tasks, alignment.tasks, strict=True)
    ]
    dataset = fingerprint([file_hash(root / "manifest.json"), manifest, alignment_hash])
    batch = fingerprint(
        ["qasper-labels-v1", reviewer, dataset, [q["task_sha256"] for q in questions]]
    )
    return {
        "dataset_sha256": dataset,
        "batch_sha256": batch,
        "reviewer": reviewer,
        "published_holdout": matches,
        "questions": questions,
    }


def distinct_fields(items: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("复核记录含重复字段")
    return obj


def check(work: Workspace, raw: bytes) -> dict[str, object]:
    doc = Review.model_validate(
        json.loads(raw.decode("utf-8-sig"), object_pairs_hook=distinct_fields)
    )
    expected = {item["task_sha256"] for item in work["questions"]}
    if (
        doc.batch_sha256 != work["batch_sha256"]
        or len(doc.rows) != len(expected)
        or {row.task_sha256 for row in doc.rows} != expected
    ):
        raise ValueError("复核与本批次、题目或评审代号不一致")
    confirmed = sum(row.decision == "confirmed" for row in doc.rows)
    issues = sum(row.decision == "issue" for row in doc.rows)
    return {
        "review_sha256": sha256(raw).hexdigest(),
        "confirmed": confirmed,
        "issues": issues,
        "pending": len(doc.rows) - confirmed - issues,
        "eligible_for_formal_evaluation": work["published_holdout"] and confirmed == len(doc.rows),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True, help="含 alignment.json 的冻结题集")
    parser.add_argument("--reviewer", required=True, help="评审代号，限 1–48 位字母数字及 _ -")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--workspace", type=Path, help="新建私有 .local.html 工作页")
    mode.add_argument("--review", type=Path, help="只读核对人工结果及绑定，不验证身份或判断内容")
    args = parser.parse_args(argv)
    try:
        work = prepare(args.dataset, args.reviewer)
        result: dict[str, object] = {
            "scope": "qasper_label_review_only",
            "questions": len(work["questions"]),
            "dataset_sha256": work["dataset_sha256"],
            "batch_sha256": work["batch_sha256"],
            "published_holdout": work["published_holdout"],
            "real_model_calls": 0,
        }
        if args.workspace:
            write_workspace(TEMPLATE, SLOT, work, args.workspace)
            result.update(status="draft", local_only=True, eligible_for_formal_evaluation=False)
        else:
            result.update(check(work, args.review.read_bytes()))
    except FileExistsError:
        parser.error("工作页已存在，请选择新的 .local.html 文件")
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        # Validation errors can otherwise echo paths, held-out text and private comments.
        parser.error("请检查冻结题集、来源对齐、评审代号和文件格式。复核必须逐题完整且属于本批次")
    print(json.dumps(result, ensure_ascii=False))
    return int(bool(args.review) and not result["eligible_for_formal_evaluation"])


if __name__ == "__main__":
    raise SystemExit(main())
