"""Validate A1's first-round source in paired results and recovered exports."""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

from researchos.evaluation.acceptance import frozen_counts
from researchos.evaluation.quality import Result
from researchos.retrieval import RetrievalTrace


@dataclass(frozen=True)
class _Record:
    row: Result
    usage: dict[str, int | None]
    trace: RetrievalTrace | None


def verify_sharing(rows: Iterable[tuple[Result, RetrievalTrace | None]]) -> None:
    attempts = {}
    for row, trace in rows:
        identity = (row.task_id, row.strategy, row.repeat)
        if identity in attempts:
            raise ValueError("同一题、方案与重复序号出现多次")
        counts = frozen_counts(row.usage)
        for counter in ("model_calls", "shared_model_calls"):
            missing_key = f"{counter}_without_usage"
            total, absent = counts[counter], counts[missing_key]
            if (row.usage.get(missing_key) is not None and absent is None) or (
                total is not None and absent is not None and absent > total
            ):
                raise ValueError("缺失用量与模型请求数不一致")
        attempts[identity] = _Record(row, counts, trace)
    for (task, strategy, repeat), item in attempts.items():
        source = item.row.shared_from
        full = attempts.get((task, "F", repeat))
        if (
            strategy == "A1"
            and full
            and not source
            and "shared_from" in item.row.model_fields_set
            and "状态错误" not in item.row.failures
        ):
            raise ValueError("A1 缺少同题 F 的共享首轮来源")
        if not (
            source
            or item.usage["shared_model_calls"]
            or item.usage["shared_local_tool_calls"]
            or (item.trace and any(s.shared for s in item.trace.searches))
        ):
            continue
        if strategy != "A1" or not full:
            raise ValueError("仅同批 F 与 A1 可共享首轮")
        # Read the recorded parent directory name only. Never open an archive-supplied path.
        for name in (full.row.report, full.row.trace):
            if source and name and PurePosixPath(name.replace("\\", "/")).parent.name != source:
                raise ValueError("共享首轮与该题的 F 尝试不一致")
        for key in ("model_calls", "local_tool_calls", "model_calls_without_usage"):
            count, shared = full.usage[key], item.usage[f"shared_{key}"]
            if count is not None and shared is not None and shared > count:
                raise ValueError("共享用量超过原始 F 尝试")
        calls, missing = full.usage["model_calls"], full.usage["model_calls_without_usage"]
        used, absent = (
            item.usage["shared_model_calls"],
            item.usage["shared_model_calls_without_usage"],
        )
        if (
            calls is not None
            and missing is not None
            and used is not None
            and absent is not None
            and used - absent > calls - missing
        ):
            raise ValueError("共享已知用量的请求数超过原始 F 尝试")
        if full.trace and item.trace:
            prefix = tuple(
                s.model_copy(update={"shared": True}) for s in full.trace.searches if s.round == 1
            )
            if item.trace.searches != prefix:
                raise ValueError("共享检索与同题 F 的首轮记录不一致")
