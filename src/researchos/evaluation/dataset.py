import json
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import Field

from researchos.contracts import Contract
from researchos.storage import write_json, write_jsonl
from researchos.tools.local import Fixture, LocalCorpus

type Split = Literal["dev", "frozen"]
type Category = Literal["comparison", "fact_check", "synthesis", "conflict_or_insufficient"]
type ClaimKind = Literal["fact", "inference", "proposal", "limitation"]
type Provenance = Literal["fictitious", "published_papers"]
FILES = ("public.jsonl", "corpora.jsonl", "grader_only.jsonl")


class PublicTask(Contract):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    topic_group: str = Field(min_length=1)
    split: Split
    category: Category
    question: str = Field(min_length=1, max_length=4000)
    corpus_id: str
    report_language: Literal["zh", "en"] = Field("zh", exclude_if=lambda value: value == "zh")
    max_tools: int = Field(6, ge=1, le=18)
    max_rounds: int = Field(3, ge=1, le=3)
    max_models: int = Field(18, ge=4, le=24)
    max_tokens: int = Field(250_000, ge=2000, le=2_000_000)
    max_seconds: int = Field(120, ge=1, le=180)


class Corpus(Contract):
    id: str
    documents: tuple[Fixture, ...]


class Aspect(Contract):
    id: str
    patterns: tuple[str, ...] = Field(min_length=1)
    source_groups: tuple[tuple[str, ...], ...] = ()
    kinds: tuple[ClaimKind, ...] = ("fact", "inference")
    summary_only: bool = False


class Label(Contract):
    id: str
    status: Literal["draft", "human_reviewed"]
    aspects: tuple[Aspect, ...] = Field(min_length=1)
    forbidden: tuple[str, ...] = ()
    abstention_expected: bool = False


class DatasetManifest(Contract):
    version: str
    provenance: Provenance = "fictitious"
    sha256: dict[str, str]
    split_counts: dict[str, int]


@dataclass(frozen=True)
class FrozenDataset:
    root: Path
    manifest: DatasetManifest
    tasks: tuple[PublicTask, ...]
    corpora: dict[str, Corpus]

    @classmethod
    def load(cls, root: Path) -> "FrozenDataset":
        manifest = DatasetManifest.model_validate_json((root / "manifest.json").read_bytes())
        if set(manifest.sha256) != set(FILES):
            raise ValueError("冻结清单不完整")
        for name, expected in manifest.sha256.items():
            if file_hash(root / name) != expected:
                raise ValueError(f"冻结数据校验失败：{name}")
        tasks = read_rows(root / "public.jsonl", PublicTask)
        corpora = unique(read_rows(root / "corpora.jsonl", Corpus))
        unique(tasks)
        split_counts = {
            split: sum(task.split == split for task in tasks) for split in ("dev", "frozen")
        }
        if split_counts != manifest.split_counts:
            raise ValueError("分组题数与冻结清单不一致")
        dev = {item.topic_group for item in tasks if item.split == "dev"}
        frozen = {item.topic_group for item in tasks if item.split == "frozen"}
        if dev & frozen:
            raise ValueError("开发集和冻结集的主题分组重叠")
        if any(task.corpus_id not in corpora for task in tasks):
            raise ValueError("公开任务引用了未知语料")
        source_type = "paper" if manifest.provenance == "published_papers" else "fictitious"
        if any(
            doc.source_type != source_type
            for corpus in corpora.values()
            for doc in corpus.documents
        ):
            raise ValueError("语料来源与冻结清单不一致")
        return cls(root, manifest, tasks, corpora)

    def labels(self) -> dict[str, Label]:
        labels = unique(read_rows(self.root / "grader_only.jsonl", Label))
        if labels.keys() != {task.id for task in self.tasks}:
            raise ValueError("题目与评分标签 ID 不匹配")
        return labels

    def corpus_for(self, task: PublicTask) -> LocalCorpus:
        return LocalCorpus(list(self.corpora[task.corpus_id].documents))


def read_rows[T: Contract](path: Path, schema: type[T]) -> tuple[T, ...]:
    return tuple(
        schema.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )


def unique[T: PublicTask | Corpus | Label](rows: Iterable[T]) -> dict[str, T]:
    result = {}
    for row in rows:
        if row.id in result:
            raise ValueError(f"数据包含重复 ID：{row.id}")
        result[row.id] = row
    return result


def file_hash(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def default_dataset() -> Path:
    package = Path(__file__).resolve().parents[1]
    bundled = package / "data" / "benchmark-v1"
    return bundled if bundled.is_dir() else package.parents[1] / "benchmarks" / "v1"


def freeze(
    output: Path,
    tasks: tuple[PublicTask, ...],
    corpora: tuple[Corpus, ...],
    labels: tuple[Label, ...],
    *,
    version: str,
    provenance: Provenance = "fictitious",
) -> FrozenDataset:
    if output.exists() and any(output.iterdir()):
        raise ValueError("输出目录已存在数据，请为新版本选择新目录")
    output.mkdir(parents=True, exist_ok=True)
    write_jsonl(output / FILES[0], tasks)
    write_jsonl(output / FILES[1], corpora)
    write_jsonl(output / FILES[2], labels)
    manifest = DatasetManifest(
        version=version,
        provenance=provenance,
        sha256={name: file_hash(output / name) for name in FILES},
        split_counts={
            split: sum(task.split == split for task in tasks) for split in ("dev", "frozen")
        },
    )
    write_json(output / "manifest.json", json.loads(manifest.model_dump_json()))
    dataset = FrozenDataset.load(output)
    dataset.labels()
    return dataset
