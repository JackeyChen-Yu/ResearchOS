"""Compare two frozen live archives by retrieval mode. No generation or re-grading."""

import argparse
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from statistics import fmean
from typing import Annotated, Literal, TypedDict, get_args

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from researchos.contracts import Retriever, Strategy
from researchos.evaluation.acceptance import (
    FAILURES,
    archived_diagnostics,
    checked_recall,
    frozen_counts,
    matched_trace,
)
from researchos.evaluation.batch import BUDGET_KEYS, digest_json, group_index, read_plan
from researchos.evaluation.dataset import FILES, Category, DatasetManifest
from researchos.evaluation.diagnostics import Diagnostic
from researchos.evaluation.judge import HumanReview
from researchos.evaluation.pairing import DRAWS, MIN_GROUPS, paired_success
from researchos.evaluation.progress import batch_status, read_snapshot
from researchos.evaluation.quality import (
    PRIMARY,
    Result,
    checked_run_ids,
    compare_human,
    load_review_archive,
)
from researchos.evaluation.sharing import verify_sharing
from researchos.retrieval import RetrievalTrace
from researchos.tools.hybrid import profile
from researchos.tools.inference import NEURAL, inference_status, recorded_inference
from researchos.tools.local import PAPER_LIMIT

CONTROLS = ("prompt_version", "scoring_version", "endpoint_sha256", "temperature", "judge_enabled")
type Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
type Key = tuple[str, Strategy, int]
type Ratio = tuple[int, int]
RATES = (
    "strict_success",
    "normalized_success",
    "candidate_recall",
    "returned_recall",
    "retrieved_aspects",
    "citation_validity",
)


class RateSummary(TypedDict):
    macro: float | None
    known_numerator: int | None
    known_denominator: int | None
    unknown_attempts: int
    zero_denominators: int


class Plan(BaseModel):
    """Only the metadata needed for matching. No free-form field is copied to stdout."""

    suite: Literal["frozen"]
    retrieval: Literal["frozen_published_papers"]
    version: str
    dataset: DatasetManifest
    model: str
    seed: int
    repeats: int = Field(ge=1, le=5)
    strategies: list[Strategy] = Field(min_length=1)
    retriever: dict[str, object]
    passage_limit: int
    tasks: int = Field(ge=1)
    attempts: int = Field(ge=1)
    task_budgets: dict[str, dict[str, int]]
    prompt_version: str | None = None
    scoring_version: str | None = None
    temperature: float | None = Field(None, ge=0, allow_inf_nan=False)
    endpoint_sha256: Digest | None = None
    judge_enabled: bool | None = None
    batch_sha256: Digest | None = None

    def validate_identity(self) -> Retriever:
        mode = TypeAdapter(Retriever).validate_python(self.retriever.get("mode"))
        if self.passage_limit != PAPER_LIMIT or digest_json(self.retriever) != digest_json(
            profile(mode)
        ):
            raise ValueError("检索版本、模型或返回上限无法核实")
        self.validate_metadata()
        return mode

    def validate_metadata(self) -> None:
        hashes = self.dataset.sha256
        if (
            not all(v.strip() for v in (self.version, self.model, self.dataset.version))
            or set(hashes) != set(FILES)
            or any(not re.fullmatch(r"[a-f0-9]{64}", value) for value in hashes.values())
            or self.dataset.split_counts.get("frozen", 0) < self.tasks
        ):
            raise ValueError("模型或冻结题集信息不完整")
        for name in CONTROLS:
            value = getattr(self, name)
            if name in self.model_fields_set and (
                value is None or isinstance(value, str) and not value.strip()
            ):
                raise ValueError("批次控制字段无效")
        if (
            len(set(self.strategies)) != len(self.strategies)
            or not set(self.strategies).issubset(PRIMARY)
            or self.tasks != len(self.task_budgets)
            or self.attempts != self.tasks * len(self.strategies) * self.repeats
            or any(
                not key or limits.keys() != BUDGET_KEYS or min(limits.values()) <= 0
                for key, limits in self.task_budgets.items()
            )
        ):
            raise ValueError("任务、重复次数、方案或预算声明不完整")


def check_success(row: Result) -> None:
    """Check explicit contradictions only. Legacy fields may be absent."""
    if not (row.success or row.normalized_success):
        return
    known = row.model_fields_set
    if (
        not row.answer_available
        or {"超预算或缺少用量", "引用无法定位", "结论越界"}.intersection(row.failures)
        or (row.success and row.failures)
        or (row.success and "normalized_success" in known and not row.normalized_success)
        or (
            {"citation_valid", "citation_total"} <= known
            and row.citation_valid != row.citation_total
        )
        or (
            row.evidence_required
            and (
                ("citation_total" in known and row.citation_total == 0)
                or ("retrieved" in known and len(row.retrieved) != row.evidence_required)
            )
        )
        or (
            {"matched", "normalized_matched"} <= known
            and not set(row.matched).issubset(row.normalized_matched)
        )
        or (
            row.abstention_expected
            and (not row.success or "abstained" in known and not row.abstained)
        )
    ):
        raise ValueError("通过记录与失败、归一化判定或引文计数矛盾")
    for name, passed in (("matched", row.success), ("normalized_matched", row.normalized_success)):
        if passed and name in known:
            matches = getattr(row, name)
            if len(matches) != row.required or len(set(matches)) != row.required:
                raise ValueError("通过记录与必答点命中不一致")


def budget_status(row: Result, limits: dict[str, int], counts: dict[str, int | None]) -> str:
    """Check each logical budget even when other attempts leave unused headroom."""
    # Shared requests count against the branch. Shared tokens and active time
    # are already included in their recorded totals.
    charged = (counts["input_tokens"] or 0) + (counts["output_tokens"] or 0)
    held = row.usage.get("token_budget_accounted")
    if type(held) is int and held < charged:
        raise ValueError("单次令牌预算记录低于已知的新增令牌用量")
    over = charged > limits["max_tokens"]
    known = (
        counts["external_tool_calls"] == 0
        and counts["unknown_operations"] == 0
        and counts["model_calls_without_usage"] == 0
        and counts["shared_model_calls_without_usage"] == 0
        and counts["input_tokens"] is not None
        and counts["output_tokens"] is not None
    )
    for cap, keys in (
        ("max_models", ("model_calls", "shared_model_calls")),
        ("max_tools", ("local_tool_calls", "shared_local_tool_calls")),
        ("max_rounds", ("rounds",)),
        ("max_tokens", ("token_budget_accounted",)),
        ("max_seconds", ("active_seconds",)),
    ):
        used: int | float = 0
        for key in keys:
            value = row.usage.get(key)
            if type(value) is int and value >= 0:
                used += value
            elif (
                key == "active_seconds" and type(value) is float and isfinite(value) and value >= 0
            ):
                used += value
            elif value is not None and (row.success or row.normalized_success):
                raise ValueError("通过记录的单次预算用量格式无效")
            else:
                known = False
        over |= used > limits[cap]
    if over:
        if (
            row.success
            or row.normalized_success
            or {"状态错误", "超预算或缺少用量"}.isdisjoint(row.failures)
        ):
            raise ValueError("单次尝试超过题目预算，评分与用量不一致")
        return "over_limit"
    return "within_limits" if known else "unknown"


@dataclass(frozen=True)
class Attempt:
    row: Result
    usage: dict[str, int | None]
    rates: dict[str, Ratio]
    budget_status: str
    trace: RetrievalTrace | None
    target_sha256: str | None

    @classmethod
    def read(
        cls,
        row: Result,
        diagnostic: Diagnostic | None,
        plan: Plan,
        mode: Retriever | None,
        source: dict[str, object] | None = None,
    ) -> "Attempt":
        if (
            row.category not in get_args(Category.__value__)
            or row.required < 1
            or row.semantic_calls < 0
            or not isfinite(row.elapsed_seconds)
            or row.elapsed_seconds < 0
        ):
            raise ValueError("题型、评分状态或耗时无效")
        check_success(row)
        counts = frozen_counts(row.usage, source)
        if counts["external_tool_calls"] or (
            (row.success or row.normalized_success) and counts["model_calls"] == 0
        ):
            raise ValueError("用量与冻结题集真实生成不一致")
        counts["judge_calls"] = (
            row.semantic_calls if "semantic_calls" in row.model_fields_set else None
        )
        status = budget_status(row, plan.task_budgets[row.task_id], counts)
        trace = matched_trace(row, diagnostic, mode)
        target_sha256 = None
        rates = {"strict_success": (int(row.success), 1)}
        if "normalized_success" in row.model_fields_set:
            rates["normalized_success"] = (int(row.normalized_success), 1)
        if "状态错误" not in row.failures:
            if diagnostic and trace and (recall := checked_recall(row, diagnostic, trace)):
                rates["candidate_recall"] = (recall.candidate_hits, recall.targets)
                rates["returned_recall"] = (recall.returned_hits, recall.targets)
                rates["returned_aspects"] = (recall.covered, recall.required)
                target_sha256 = digest_json(diagnostic.target_ids)
            fields = row.model_fields_set
            if "retrieved" in fields:
                required = row.required if row.evidence_required is None else row.evidence_required
                if required > row.required or len(set(row.retrieved)) != len(row.retrieved):
                    raise ValueError("证据标注分母或命中记录无效")
                rates["retrieved_aspects"] = (len(row.retrieved), required)
            if row.answer_available and {"citation_valid", "citation_total"} <= fields:
                rates["citation_validity"] = (row.citation_valid, row.citation_total)
        if any(not 0 <= hits <= total for hits, total in rates.values()):
            raise ValueError("指标分子、分母不一致")
        return cls(row, counts, rates, status, trace, target_sha256)

    def detail(self) -> dict[str, object]:
        """Keep held-out cases separate without copying dataset IDs or report metadata."""
        return {
            "success": self.row.success,
            "normalized_success": self.row.normalized_success
            if "normalized_success" in self.rates
            else None,
            "failures": [f if f in FAILURES else "other" for f in self.row.failures],
            "system_error": "状态错误" in self.row.failures,
            "budget_status": self.budget_status,
            "elapsed_seconds": self.row.elapsed_seconds,
            "model_calls": self.usage["model_calls"],
            "shared_model_calls": self.usage["shared_model_calls"],
            "model_calls_without_usage": self.usage["model_calls_without_usage"],
            "shared_model_calls_without_usage": self.usage["shared_model_calls_without_usage"],
            **{
                key: self.rates.get(key)
                for key in (
                    "candidate_recall",
                    "returned_recall",
                    "retrieved_aspects",
                    "citation_validity",
                )
            },
        }


def check_sharing(attempts: dict[Key, Attempt]) -> None:
    verify_sharing((a.row, a.trace) for a in attempts.values())


def check_journal(
    root: Path, plan: Plan, attempts: dict[Key, Attempt]
) -> tuple[str, dict[str, int] | None]:
    """Join the ID-free progress log in execution order, not in JSONL file order."""
    if batch_status(root)["state"] != "exported":
        raise ValueError("运行进度未完成")
    saved = read_plan(root / "batch.json")
    steps = read_snapshot(root, saved)
    # The manifest normally preserves the insertion order. If its object keys
    # were sorted in transit, the original result order can also prove the hash.
    tasks = list(plan.task_budgets)
    if digest_json(tasks) != saved["task_order_sha256"]:
        tasks = list(dict.fromkeys(k[0] for k in attempts))
    if digest_json(tasks) != saved["task_order_sha256"]:
        raise ValueError("无法核实冻结题序与运行进度")
    order = sorted(plan.strategies, key=lambda strategy: strategy != "F")
    keys = (
        (task, strategy, repeat)
        for task in tasks
        for repeat in range(1, plan.repeats + 1)
        for strategy in order
    )
    for step, key in zip(steps, keys, strict=True):
        item = attempts[key]
        if (
            step.strategy != item.row.strategy
            or step.model_calls != item.usage["model_calls"]
            or step.shared_model_calls != item.usage["shared_model_calls"]
            or step.judge_calls != item.usage["judge_calls"]
            or (step.execution_error and "状态错误" not in item.row.failures)
        ):
            raise ValueError("单次运行进度与评分或用量不一致")
    controls = digest_json(
        {k: v for k, v in saved.items() if k not in ("retriever", "batch_sha256", "inference")}
    )
    return controls, group_index(saved, tasks)


def totals(rows: Sequence[Attempt]) -> dict[str, int | None]:
    result: dict[str, int | None] = {}
    for key in (
        "model_calls",
        "shared_model_calls",
        "model_calls_without_usage",
        "shared_model_calls_without_usage",
        "local_tool_calls",
        "shared_local_tool_calls",
        "judge_calls",
        "input_tokens",
        "output_tokens",
        "unknown_operations",
    ):
        known = [value for item in rows if (value := item.usage[key]) is not None]
        result[key] = sum(known) if len(known) == len(rows) else None
    return result


@dataclass(frozen=True)
class Archive:
    plan: Plan
    mode: Retriever | Literal["legacy_lexical_observed"]
    attempts: dict[Key, Attempt]
    controls_sha256: str | None
    inference: dict[str, object] | None
    paper_groups: dict[str, int] | None

    @classmethod
    def read(cls, root: Path, *, human: Sequence[HumanReview] = ()) -> "Archive":
        manifest, entries, packets = load_review_archive(root)
        if human:
            compare_human(entries, packets, human)
        plan = Plan.model_validate(manifest, strict=True)
        mode = plan.validate_identity()
        records = archived_diagnostics(root / "retrieval.jsonl")
        return cls.from_rows(root, manifest, entries, plan, mode, records)

    @classmethod
    def from_rows(
        cls,
        root: Path,
        manifest: dict[str, object],
        entries: Sequence[Result],
        plan: Plan,
        mode: Retriever | Literal["legacy_lexical_observed"],
        records: Mapping[tuple[str, str, int], Diagnostic | None],
    ) -> "Archive":
        """Join the grid after the caller has checked the archive identity."""
        expected = None if mode == "legacy_lexical_observed" else mode
        sources = {(r.task_id, r.repeat): r.usage for r in entries if r.strategy == "F"}
        attempts = {}
        for row in entries:
            key = (row.task_id, row.strategy, row.repeat)
            if (
                key in attempts
                or row.task_id not in plan.task_budgets
                or row.strategy not in plan.strategies
                or not 1 <= row.repeat <= plan.repeats
            ):
                raise ValueError("题目、方案或重复序号未唯一配对")
            source = sources.get((row.task_id, row.repeat)) if row.strategy == "A1" else None
            attempts[key] = Attempt.read(row, records.get(key), plan, expected, source)
        if len(attempts) != plan.attempts:
            raise ValueError("批次缺少评测尝试")
        check_sharing(attempts)
        usage = totals(list(attempts.values()))
        controls, groups = (
            check_journal(root, plan, attempts) if plan.batch_sha256 else (None, None)
        )
        if plan.judge_enabled is False and any(row.semantic_calls for row in entries):
            raise ValueError("裁判用量与声明不一致")
        for name, actual in (
            ("candidate_requests", usage["model_calls"]),
            ("judge_requests", usage["judge_calls"]),
            ("system_errors", sum("状态错误" in row.failures for row in entries)),
            ("shared_prefixes", sum(row.shared_from is not None for row in entries)),
        ):
            if name in manifest and (
                type(manifest[name]) is not type(actual) or manifest[name] != actual
            ):
                raise ValueError("批次用量或失败计数与逐题记录不一致")
        return cls(plan, mode, attempts, controls, recorded_inference(mode, manifest), groups)

    def summary(self) -> dict[str, object]:
        return {
            "retrieval": self.mode,
            "batch_sha256": self.plan.batch_sha256,
            "inference": self.inference,
            "inference_status": inference_status(self.mode, self.inference),
            "usage": totals(list(self.attempts.values())),
        }


def average(values: list[float], repeats: int) -> list[float]:
    return [fmean(values[i : i + repeats]) for i in range(0, len(values), repeats)]


def summarize_rate(rows: list[Attempt], repeats: int, key: str) -> RateSummary:
    known = [item.rates[key] for item in rows if key in item.rates]
    values = [hits / total for hits, total in known if total]
    return {
        "macro": fmean(average(values, repeats)) if len(values) == len(rows) else None,
        "known_numerator": sum(hits for hits, _ in known) if known else None,
        "known_denominator": sum(total for _, total in known) if known else None,
        "unknown_attempts": len(rows) - len(known),
        "zero_denominators": len(known) - len(values),
    }


def alignment(a: Sequence[Attempt], b: Sequence[Attempt], repeats: int, key: str) -> dict[str, int]:
    """Only a measured value with a positive denominator can enter a paired rate."""
    left = {i for i, row in enumerate(a) if key in row.rates and row.rates[key][1] > 0}
    right = {i for i, row in enumerate(b) if key in row.rates and row.rates[key][1] > 0}
    both = left & right
    return {
        "both_valid": len(both),
        "baseline_only": len(left - right),
        "candidate_only": len(right - left),
        "neither_valid": len(a) - len(left | right),
        "complete_tasks": sum(
            all(i in both for i in range(start, start + repeats))
            for start in range(0, len(a), repeats)
        ),
    }


def side(rows: list[Attempt], repeats: int) -> dict[str, object]:
    result: dict[str, object] = {
        "failed_attempts": sum(not item.row.success for item in rows),
        "budget_statuses": dict(Counter(item.budget_status for item in rows)),
        "failure_reasons": dict(
            Counter(
                reason if reason in FAILURES else "other"
                for item in rows
                for reason in item.row.failures
            )
        ),
        "system_errors": sum("状态错误" in item.row.failures for item in rows),
        "mean_seconds": fmean(average([item.row.elapsed_seconds for item in rows], repeats)),
        "usage": totals(rows),
    }
    return result


def paired(
    left: Archive, right: Archive, strategy: Strategy, tasks: list[str]
) -> dict[str, object]:
    repeats = left.plan.repeats
    keys = [(task, strategy, repeat) for task in tasks for repeat in range(1, repeats + 1)]
    a = [left.attempts[key] for key in keys]
    b = [right.attempts[key] for key in keys]
    stats = paired_success(
        {(x.row.task_id, x.row.repeat): x.row.success for x in a},
        {(x.row.task_id, x.row.repeat): x.row.success for x in b},
        left.plan.seed,
        left.paper_groups,
    )
    first, second = side(a, repeats), side(b, repeats)
    deltas: dict[str, float | None] = {}
    for key in RATES:
        left_rate = summarize_rate(a, repeats, key)
        right_rate = summarize_rate(b, repeats, key)
        first[key], second[key] = left_rate, right_rate
        old, new = left_rate["macro"], right_rate["macro"]
        deltas[key] = 100 * (new - old) if old is not None and new is not None else None
    deltas["strict_success"] = stats.success_delta_pp  # Keep both views numerically identical.
    return {
        "tasks": len(tasks),
        "attempts_per_arm": len(keys),
        "baseline": first,
        "candidate": second,
        "strict_delta_pp": stats.success_delta_pp,
        "macro_delta_pp": deltas,
        "alignment": {key: alignment(a, b, repeats, key) for key in RATES},
        **stats.model_dump(mode="json", exclude={"success_delta_pp", "paired_tasks"}),
    }


def checked_labels(*archives: Archive) -> dict[str, tuple[str, int, int | None, str, bool]]:
    """Validate per-question metadata and evidence identities across all attempts."""
    labels: dict[str, tuple[str, int, int | None, str, bool]] = {}
    targets: dict[str, str] = {}
    for archive in archives:
        for item in archive.attempts.values():
            row = item.row
            label = (
                row.category,
                row.required,
                row.evidence_required,
                row.label_status,
                row.abstention_expected,
            )
            if labels.setdefault(row.task_id, label) != label:
                raise ValueError("同一题目的题型或标签元数据不一致")
            if (
                item.target_sha256
                and targets.setdefault(row.task_id, item.target_sha256) != item.target_sha256
            ):
                raise ValueError("同一题目的证据目标或段落映射不一致")
    return labels


def compare(baseline: Path, candidate: Path) -> dict[str, object]:
    try:
        left, right = Archive.read(baseline), Archive.read(candidate)
    except (OSError, ValidationError, KeyError, TypeError):
        raise ValueError("无法读取完整的冻结题集真实评测归档") from None
    if left.mode == right.mode:
        raise ValueError("必须比较两种不同检索方式")
    # A CE stage is specific to reranking. Shared components must agree.
    if left.mode in NEURAL and right.mode in NEURAL:
        a, b = left.inference, right.inference
        if (a is None) != (b is None) or (
            a
            and b
            and any(a.get(key) != b.get(key) for key in (a.keys() | b.keys()) - {"reranker"})
        ):
            raise ValueError("两组共用的本机推理配置缺失或不一致")
    plan = left.plan
    exclude = {"retriever", "batch_sha256"}
    if (
        plan.model_dump(exclude=exclude) != right.plan.model_dump(exclude=exclude)
        or left.controls_sha256 != right.controls_sha256
        or left.paper_groups != right.paper_groups
    ):
        raise ValueError("题集、模型、方案、预算或生成配置不一致")
    labels = checked_labels(left, right)
    runs = checked_run_ids(
        item.row for archive in (left, right) for item in archive.attempts.values()
    )
    tasks = list(left.paper_groups) if left.paper_groups is not None else sorted(plan.task_budgets)
    groups = {
        category: [task for task in tasks if labels[task][0] == category]
        for category in sorted({item[0] for item in labels.values()})
    }
    unavailable = [field for field in CONTROLS if getattr(plan, field) is None]
    if left.paper_groups is None:
        unavailable.append("paper_groups")
    if any(
        inference_status(arm.mode, arm.inference) in ("legacy_unknown", "runtime_unavailable")
        for arm in (left, right)
    ):
        unavailable.append("inference")
    return {
        "comparison_model_requests": 0,
        "run_uuids_checked": len(runs),
        "run_uuids_unavailable": 2 * plan.attempts - len(runs),
        "direction": "candidate_minus_baseline",
        "selected_tasks": plan.tasks,
        "frozen_tasks": plan.dataset.split_counts["frozen"],
        "full_split": plan.tasks == plan.dataset.split_counts["frozen"],
        "repeats": plan.repeats,
        "unavailable_controls": unavailable,
        "leave_one_group_out": {
            "unit": "paper_group",
            "minimum_groups": 2,
            "statistic": "min_max_retained_mean_task_delta_pp",
            "interpretation": "sensitivity_only",
        },
        "bootstrap": {
            "seed": plan.seed,
            "draws": DRAWS,
            "unit": "paper_group",
            "minimum_groups": MIN_GROUPS,
            "statistic": "mean_task_delta_pp",
            "stratified": False,
        },
        "baseline": left.summary(),
        "candidate": right.summary(),
        "strategies": {
            strategy: {
                "overall": paired(left, right, strategy, tasks),
                "by_category": {
                    name: paired(left, right, strategy, ids) for name, ids in groups.items()
                },
                "paired_attempts": [
                    {
                        "case": index,
                        "paper_group": left.paper_groups[task] if left.paper_groups else None,
                        "category": labels[task][0],
                        "repeat": repeat,
                        "baseline": left.attempts[task, strategy, repeat].detail(),
                        "candidate": right.attempts[task, strategy, repeat].detail(),
                    }
                    for index, task in enumerate(tasks, 1)
                    for repeat in range(1, plan.repeats + 1)
                ],
            }
            for strategy in plan.strategies
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = compare(args.baseline, args.candidate)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
