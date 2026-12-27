"""Save the outcome of each scoring step before confirming progress on disk."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from researchos.evaluation.batch import BUDGET_KEYS, digest_json
from researchos.evaluation.dataset import PublicTask, read_rows
from researchos.evaluation.diagnostics import Diagnostic
from researchos.evaluation.progress import read_snapshot
from researchos.evaluation.scoring import ReviewPacket
from researchos.storage import write_json

if TYPE_CHECKING:
    from researchos.evaluation.quality import Result


def part_name(index: int) -> str:
    return f"{index + 1:06}.json"


def payload(
    batch: str,
    index: int,
    model: str,
    task: PublicTask | Mapping[str, object],
    entry: "Result",
    packet: ReviewPacket | None,
) -> dict[str, Any]:
    # Diagnostic is intentionally excluded from per_task.jsonl. Persist it
    # separately to keep reconstruction independent of the current scorer.
    return {
        "schema": "score-part-v1",
        "batch_sha256": batch,
        "position": index + 1,
        "model": model,
        "budget": task.model_dump(mode="json", include=BUDGET_KEYS)
        if isinstance(task, PublicTask)
        else dict(task),
        "result": entry.model_dump(mode="json"),
        "diagnostic": entry.diagnostic.model_dump(mode="json") if entry.diagnostic else None,
        "packet": packet.model_dump(mode="json") if packet else None,
    }


def verify_scores(
    root: Path,
    plan: Mapping[str, Any],
    manifest: Mapping[str, Any],
    entries: Sequence["Result"],
    packets: Mapping[str, ReviewPacket],
) -> None:
    """Rejoin the committed score payload without requiring private working copies."""
    steps = read_snapshot(root, plan)
    if "report_files" not in plan and not any(step.score_sha256 for step in steps):
        return  # Older progress logs never recorded score digests.
    budgets = manifest.get("task_budgets")
    model = manifest.get("model")
    if (
        not isinstance(budgets, dict)
        or not isinstance(model, str)
        or len(steps) != plan["attempts"]
    ):
        raise ValueError("无法核对评分分片与预算")
    try:
        details = read_rows(root / "retrieval.jsonl", Diagnostic)
    except ValueError:
        raise ValueError("检索诊断格式错误，无法核对评分分片") from None
    if len(details) != len(entries) or len(entries) != len(steps):
        raise ValueError("评分分片与逐题记录数量不一致")
    for i, (step, row, detail) in enumerate(zip(steps, entries, details, strict=True)):
        budget = budgets.get(row.task_id)
        if (
            not isinstance(budget, dict)
            or set(budget) != BUDGET_KEYS
            or step.strategy != row.strategy
        ):
            raise ValueError("评分分片与逐题预算或方案不一致")
        entry = row.model_copy(update={"diagnostic": detail})
        packet = packets.get(row.review_id) if row.review_id else None
        saved = payload(plan["batch_sha256"], i, model, budget, entry, packet)
        if digest_json(saved) != step.score_sha256:
            raise ValueError("逐题记录、检索诊断或盲审包与已确认的评分分片不一致")


def save_part(
    output: Path,
    batch: str,
    index: int,
    model: str,
    task: PublicTask,
    entry: "Result",
    packet: ReviewPacket | None,
) -> str:
    body = payload(batch, index, model, task, entry, packet)
    checksum = digest_json(body)
    path = output / "score-parts" / part_name(index)
    if path.is_symlink() or path.exists() or path.parent.is_symlink() or path.parent.is_junction():
        raise ValueError("评分分片已存在或目录发生变化，请保留原记录")
    write_json(path, body)
    return checksum
