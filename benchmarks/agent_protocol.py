"""ResearchOS Research Agent Benchmark v1. Contracts only, no model or dataset on import."""

from collections import Counter
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from researchos.contracts import Retriever
from researchos.evaluation.batch import digest_json, group_index, read_record
from researchos.evaluation.dataset import FrozenDataset
from researchos.evaluation.scoring import SCORING_VERSION

SPEC = Path(__file__).with_name("agent_protocol.json")
SPEC_V2 = SPEC.with_name("agent_protocol_v2.json")
type ProtocolVersion = Literal["researchos-research-agent-v1", "researchos-research-agent-v2"]
type Suite = Literal["m9-dev", "m9-holdout"]
type Arm = Literal["F", "A1", "B1", "B0"]
type Category = Literal["fact_check", "synthesis"]
type Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
type Count = Annotated[int, Field(ge=0)]
type Positive = Annotated[int, Field(gt=0)]
type Record = dict[str, Any]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class Limits(Contract):
    max_models: Positive
    max_tools: Positive
    max_rounds: Positive
    max_tokens: Positive
    max_seconds: Positive


class Cohort(Contract):
    dataset: str
    categories: dict[Category, Positive]
    review_required: bool


class Protocol(Contract):
    protocol: ProtocolVersion
    scoring: Literal["phase11-v4"]
    primary: Literal["strict_success"]
    candidate: Literal["F"]
    controls: list[Arm]
    seed: int
    repeats: int = Field(ge=1, le=5)
    passage_limit: Literal[5]
    temperature: Literal[0]
    judge_enabled: Literal[False]
    limits: Limits
    suites: dict[Suite, Cohort]

    @model_validator(mode="after")
    def check_design(self) -> Self:
        if (
            self.controls != ["A1", "B1", "B0"]
            or set(self.suites) != {"m9-dev", "m9-holdout"}
            or self.suites["m9-dev"].review_required
            or not self.suites["m9-holdout"].review_required
            or self.scoring != SCORING_VERSION
        ):
            raise ValueError("协议的对照组、评分版本或独立复核要求不匹配")
        return self

    @property
    def arms(self) -> list[Arm]:
        return [self.candidate, *self.controls]

    def envelope(self, suite: Suite) -> dict[str, int]:
        questions = sum(self.suites[suite].categories.values())
        attempts = questions * self.repeats * len(self.arms)
        return {
            "tasks": questions,
            "split_tasks": questions,
            "attempts": attempts,
            "max_model_requests": attempts * self.limits.max_models,
            "max_judge_requests": 0,
            "max_total_model_requests": attempts * self.limits.max_models,
            "max_local_searches": attempts * self.limits.max_tools,
            "max_estimated_tokens": attempts * self.limits.max_tokens,
            "max_external_retrieval_requests": 0,
        }


class Case(Contract):
    task: str = Field(pattern=r"^qasper-(?:holdout-)?\d{2}$")
    category: Category
    paper_group: Positive


class Registration(Contract):
    """A commitment to controls, not evidence of prior registration or permission to run."""

    protocol: Protocol
    suite: Suite
    batch_sha256: Digest
    dataset_sha256: Digest
    model_sha256: Digest
    endpoint_sha256: Digest
    prompt_version: str
    retrieval: Retriever
    inference_sha256: Digest | None
    cases: list[Case]

    @model_validator(mode="after")
    def check_cases(self) -> Self:
        expected = self.protocol.suites[self.suite]
        prefix = "qasper-holdout-" if expected.review_required else "qasper-"
        if (
            Counter(case.category for case in self.cases) != expected.categories
            or any(
                case.task != f"{prefix}{index:02d}" or case.paper_group != index
                for index, case in enumerate(self.cases, 1)
            )
            or (self.retrieval in {"embedding", "rrf", "rerank"})
            != (self.inference_sha256 is not None)
        ):
            raise ValueError("题目顺序、论文分组、题型或推理设置与标准协议不一致")
        return self

    def fingerprint(self) -> str:
        return digest_json(self.model_dump(mode="json"))


class RegistrationFile(Contract):
    registration: Registration
    registration_sha256: Digest
    execution_authorized: Literal[False]

    @model_validator(mode="after")
    def binding(self) -> Self:
        if self.registration.fingerprint() != self.registration_sha256:
            raise ValueError("登记摘要不匹配")
        return self


def protocol(version: ProtocolVersion = "researchos-research-agent-v1") -> Protocol:
    raw = read_record(SPEC_V2 if version == "researchos-research-agent-v2" else SPEC)
    spec = Protocol.model_validate(raw)
    if spec.protocol != version or digest_json(raw) != digest_json(spec.model_dump(mode="json")):
        raise ValueError("协议版本或字段类型不匹配")
    return spec


def check_controls(spec: Protocol, suite: Suite, batch: Record) -> None:
    cohort = spec.suites[suite]
    expected = {
        **spec.envelope(suite),
        "dataset": cohort.dataset,
        "mode": "live",
        "suite": "frozen",
        "scoring_version": spec.scoring,
        "seed": spec.seed,
        "repeats": spec.repeats,
        "judge_enabled": spec.judge_enabled,
        "temperature": spec.temperature,
        "passage_limit": spec.passage_limit,
        "categories": cohort.categories,
    }
    arms = batch.get("strategies")
    if (
        not isinstance(arms, list)
        or not all(isinstance(arm, str) for arm in arms)
        or sorted(arms) != sorted(spec.arms)
        or digest_json({k: batch.get(k) for k in expected}) != digest_json(expected)
    ):
        raise ValueError("批次需遵循指定完整题集、方案、重复次数和独立预算")


def register(dataset: Path, suite: Suite, batch: Record) -> Registration:
    """Read a native preview or archived batch. No provider, search, label decisions or pytest."""
    from build_qasper_holdout import LEGACY_SHA256
    from check_qasper_batch import validate_plan
    from review_qasper_labels import HOLDOUT_V2_VERSION, holdout_metadata

    header = read_record(dataset / "manifest.json")
    version = header["version"]
    spec = (
        protocol("researchos-research-agent-v2")
        if suite == "m9-holdout" and version == HOLDOUT_V2_VERSION
        else protocol()
    )
    check_controls(spec, suite, batch)
    fields = {k: v for k, v in batch.items() if k != "batch_sha256"}
    if "report_files" not in fields or digest_json(fields) != batch.get("batch_sha256"):
        raise ValueError("需要含报告清单且摘要完整的原始计划")
    if suite == "m9-dev":
        if header.get("sha256") != LEGACY_SHA256:
            raise ValueError("开发集文件摘要不匹配")
    elif header != holdout_metadata(version)["dataset"]:
        raise ValueError("独立集清单不匹配")
    # The native loader verifies file digests. Do not load labels into any agent-facing record.
    data = FrozenDataset.load(dataset)
    if digest_json(data.manifest.model_dump(mode="json")) != digest_json(header):
        raise ValueError("读取时题集清单发生变化")
    mode = validate_plan(data, batch, archived=True)
    ordered = [t.id for t in data.tasks]
    groups = group_index(batch, ordered)
    limits = spec.limits.model_dump()
    if not groups or any(t.model_dump(include=set(limits)) != limits for t in data.tasks):
        raise ValueError("须固定每题预算，并按原始论文分组")
    return Registration.model_validate(
        {
            "protocol": spec,
            "suite": suite,
            "batch_sha256": batch["batch_sha256"],
            "dataset_sha256": batch["dataset_sha256"],
            "model_sha256": batch["model_sha256"],
            "endpoint_sha256": batch["endpoint_sha256"],
            "prompt_version": batch["prompt_version"],
            "retrieval": mode,
            "inference_sha256": digest_json(batch["inference"]) if "inference" in batch else None,
            "cases": [
                {"task": t.id, "category": t.category, "paper_group": groups[t.id]}
                for t in data.tasks
            ],
        }
    )
