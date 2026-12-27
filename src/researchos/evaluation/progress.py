"""Atomic, ID-free progress snapshots. Inspection never resumes or sends a request."""

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import Field, StrictBool, StrictInt, model_validator

from researchos.contracts import Contract, Strategy
from researchos.evaluation.acceptance import public_counts
from researchos.evaluation.batch import (
    digest_json,
    launch_digest,
    read_plan,
    read_record,
    verify_binding,
)
from researchos.evaluation.judge import MAX_JUDGE_CALLS
from researchos.storage import write_json

type Count = Annotated[StrictInt, Field(ge=0)]


class Step(Contract):
    strategy: Strategy
    phase: Literal["generating", "awaiting_score", "scoring", "scored"] = "generating"
    execution_error: StrictBool | None = None
    model_calls: Count | None = None
    shared_model_calls: Count | None = None
    judge_calls: Count | None = None
    score_sha256: str | None = Field(
        None, pattern=r"^[a-f0-9]{64}$", exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def check_step(self) -> Self:
        if (self.execution_error is None) != (self.phase == "generating"):
            raise ValueError("尝试状态不一致")
        if (self.judge_calls is not None) != (self.phase == "scored"):
            raise ValueError("评审计数不完整")
        if self.score_sha256 is not None and self.phase != "scored":
            raise ValueError("评分未确认")
        if self.phase == "generating" and (
            self.model_calls is not None or self.shared_model_calls is not None
        ):
            raise ValueError("未完成的调用没有最终用量")
        return self


class Snapshot(Contract):
    batch_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    launch_sha256: str | None = Field(
        None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda v: v is None
    )
    steps: tuple[Step, ...]


class Journal:
    """Candidates finish in fixed order, then the same order is used for grading."""

    def __init__(self, path: Path, plan: Mapping[str, Any]):
        self.path = path / "progress.json"
        self.batch = plan["batch_sha256"]
        self.launch = launch_digest(path)
        self.steps: list[Step] = []
        self.save()

    def save(self) -> None:
        state = Snapshot(
            batch_sha256=self.batch, launch_sha256=self.launch, steps=tuple(self.steps)
        ).model_dump(mode="json")
        write_json(self.path, {**state, "snapshot_sha256": digest_json(state)})

    def start(self, strategy: Strategy) -> None:
        self.steps.append(Step(strategy=strategy))
        self.save()

    def finish(self, failed: bool, usage: Mapping[str, object]) -> None:
        counts = public_counts(usage)
        self.steps[-1] = Step(
            strategy=self.steps[-1].strategy,
            phase="awaiting_score",
            execution_error=failed,
            model_calls=counts["model_calls"],
            shared_model_calls=counts["shared_model_calls"],
        )
        self.save()

    def score(
        self,
        index: int,
        calls: int | None = None,
        usage: Mapping[str, object] | None = None,
        *,
        score_sha256: str | None = None,
    ) -> None:
        old = self.steps[index]
        phase = "scoring" if calls is None else "scored"
        fields = old.model_dump()
        if usage is not None:
            counts = public_counts(usage)
            for key in ("model_calls", "shared_model_calls"):
                fields[key] = counts[key]
        self.steps[index] = Step.model_validate(
            {**fields, "phase": phase, "judge_calls": calls, "score_sha256": score_sha256}
        )
        self.save()


def read_snapshot(path: Path, plan: Mapping[str, Any]) -> tuple[Step, ...]:
    try:
        data = read_record(path / "progress.json")
        checksum = data.pop("snapshot_sha256", None)
        if checksum != digest_json(data):
            raise ValueError
        state = Snapshot.model_validate(data)
        order = sorted(plan["strategies"], key=lambda s: s != "F")
        total = plan["attempts"]
        if (
            not order
            or type(total) is not int
            or total <= 0
            or total != plan["tasks"] * plan["repeats"] * len(order)
            or state.batch_sha256 != plan["batch_sha256"]
            or state.launch_sha256 != launch_digest(path)
            or len(state.steps) > total
        ):
            raise ValueError
        seen_unscored = False
        for index, row in enumerate(state.steps):
            if row.strategy != order[index % len(order)]:
                raise ValueError
            if row.phase == "generating" and index != len(state.steps) - 1:
                raise ValueError
            if row.phase in ("scoring", "scored") and (seen_unscored or len(state.steps) != total):
                raise ValueError
            if row.phase != "scored":
                seen_unscored = True
            if row.judge_calls and (not plan["judge_enabled"] or row.judge_calls > MAX_JUDGE_CALLS):
                raise ValueError
            if row.shared_model_calls and (row.strategy != "A1" or "F" not in order):
                raise ValueError
        if any(s.phase == "generating" for s in state.steps) and any(
            s.phase in ("scoring", "scored") for s in state.steps
        ):
            raise ValueError
        return state.steps
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("批次进度记录缺失、不完整或与冻结计划不一致") from None


def batch_status(path: Path) -> dict[str, object]:
    plan = read_plan(path / "batch.json")
    done = (path / "manifest.json").is_file()
    if done:
        manifest = read_record(path / "manifest.json")
        verify_binding(path, manifest)
    steps = read_snapshot(path, plan)
    scored = sum(s.phase == "scored" for s in steps)
    if done and scored != plan["attempts"]:
        raise ValueError("批次清单与已评分尝试数不一致")
    digests = sum(s.score_sha256 is not None for s in steps)
    if done and (digests or "report_files" in plan) and digests != scored:
        raise ValueError("评分分片摘要不完整")
    unknown = sum(s.model_calls is None for s in steps)
    known = sum(s.model_calls or 0 for s in steps)
    shared = sum(s.shared_model_calls or 0 for s in steps)
    judges = sum(s.judge_calls or 0 for s in steps)
    judge_unknown = plan["judge_enabled"] and any(s.phase == "scoring" for s in steps)
    if known > plan["max_model_requests"] or judges > plan["max_judge_requests"]:
        raise ValueError("记录的请求量超过预览上限")
    if done:
        for field, actual in (
            ("candidate_requests", None if unknown else known),
            ("judge_requests", judges),
        ):
            if field not in manifest or digest_json(manifest[field]) != digest_json(actual):
                raise ValueError("批次清单与实际用量不一致")
    return {
        "state": "exported" if done else "unfinished",
        "batch_sha256": plan["batch_sha256"],
        "planned": plan["attempts"],
        "not_started": plan["attempts"] - len(steps),
        "generation_unconfirmed": sum(s.phase == "generating" for s in steps),
        "generation_errors": sum(s.execution_error is True for s in steps),
        "awaiting_score": sum(s.phase == "awaiting_score" for s in steps),
        "score_unconfirmed": sum(s.phase == "scoring" for s in steps),
        "scored": scored,
        "recorded_score_digests": digests,
        "report_hash_status": (
            "legacy_unbound" if "report_files" not in plan else "matched" if done else "pending"
        ),
        "known_model_requests": known,
        "unknown_request_counts": unknown,
        "new_model_requests": None if unknown else known,
        "shared_prefix_requests": None
        if any(s.shared_model_calls is None for s in steps)
        else shared,
        "judge_requests": None if judge_unknown else judges,
        "total_model_requests": None if unknown or judge_unknown else known + judges,
        "max_total_model_requests": plan["max_total_model_requests"],
        "inspection_model_requests": 0,
    }
