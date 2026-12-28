"""Freeze reviewed QASPER changes from a private revision file and a pinned v1 snapshot."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import Field, TypeAdapter
from review_qasper_labels import (
    HOLDOUT_V2_VERSION,
    Alignment,
    holdout_metadata,
    question,
)

from researchos.contracts import Contract
from researchos.evaluation.batch import read_record
from researchos.evaluation.dataset import Aspect, FrozenDataset, file_hash, freeze
from researchos.storage import write_json

BASE_VERSION = "qasper-v0.3-holdout-v1-14-m9"


class Change(Contract):
    question: str | None = Field(default=None, min_length=1, max_length=4000)
    aspects: tuple[Aspect, ...] | None = Field(default=None, min_length=1)


def revise(base_path: Path, revision: Path, output: Path) -> dict[str, object]:
    base = FrozenDataset.load(base_path)
    pinned = holdout_metadata(BASE_VERSION)
    alignment_raw = (base_path / "alignment.json").read_bytes()
    alignment_sha = sha256(alignment_raw).hexdigest()
    if base.manifest.model_dump(mode="json") != pinned["dataset"] or (
        alignment_sha != pinned["alignment_sha256"]
    ):
        raise ValueError("需要原版 14 题冻结集及其来源映射")
    alignment = Alignment.model_validate_json(alignment_raw)
    revision_sha = file_hash(revision)
    changes = TypeAdapter(dict[str, Change]).validate_python(read_record(revision))
    if not changes or not changes.keys() <= {task.id for task in base.tasks}:
        raise ValueError("修订文件引用了未知题目或没有改动")
    if revision_sha != file_hash(revision):
        raise ValueError("读取时修订文件发生变化")

    labels = base.labels()
    revised_tasks = []
    revised_labels = []
    changed_ids = []
    for task, source in zip(base.tasks, alignment.tasks, strict=True):
        label = labels[task.id]
        new_task, new_label = task, label
        if change := changes.get(task.id):
            if change.question is not None:
                new_task = task.model_copy(update={"question": change.question})
            if change.aspects is not None:
                new_label = label.model_copy(update={"aspects": change.aspects})
            if new_task == task and new_label == label:
                raise ValueError("修订文件包含未改变的题目")
            changed_ids.append(task.id)
        question(
            new_task,
            new_label,
            source,
            base.corpora[task.corpus_id].documents,
            allow_review_anchor=True,
        )
        revised_tasks.append(new_task)
        revised_labels.append(new_label)

    if output.exists() or output.is_symlink():
        raise FileExistsError("新版冻结目录已存在")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        staging = Path(tmp) / "dataset"
        revised = freeze(
            staging,
            tuple(revised_tasks),
            tuple(base.corpora[task.corpus_id] for task in base.tasks),
            tuple(revised_labels),
            version=HOLDOUT_V2_VERSION,
        )
        revised.validate_grading()
        if revised.manifest.sha256["corpora.jsonl"] != base.manifest.sha256["corpora.jsonl"]:
            raise ValueError("修订必须保留同一份论文语料")
        (staging / "alignment.json").write_bytes(alignment_raw)
        audit = {
            "dataset": revised.manifest.model_dump(mode="json"),
            "archive_sha256": pinned["archive_sha256"],
            "alignment_sha256": alignment_sha,
            "base_dataset": base.manifest.version,
            "revision_sha256": revision_sha,
            "revised_task_ids": changed_ids,
            "categories": pinned["categories"],
        }
        write_json(staging / "holdout.json", audit)
        staging.rename(output)
    return audit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--revision", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(revise(args.base, args.revision, args.output), sort_keys=True))
    except (OSError, ValueError, KeyError):
        parser.error("无法冻结修订版，请核对原题集、修订文件和新输出目录")
