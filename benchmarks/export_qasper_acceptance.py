"""Export or verify a public, anonymous view of one frozen live archive. No model calls."""

import argparse
import json
import re
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any, get_args

from build_qasper_holdout import LEGACY_SHA256
from check_qasper_batch import inspect_batch
from compare_live_runs import Archive, Attempt, Plan, checked_labels, side, summarize_rate, totals
from pydantic import Field

from researchos.contracts import StopReason
from researchos.evaluation.acceptance import FAILURES
from researchos.evaluation.batch import FILES, REPORT_FILES, digest_json
from researchos.evaluation.dataset import file_hash, read_rows
from researchos.evaluation.diagnostics import Diagnostic
from researchos.evaluation.judge import HumanReview
from researchos.evaluation.quality import compare_human, load_review_archive
from researchos.evaluation.scoring import SUPPORTED_SCORING, V3
from researchos.persistence.sqlite_paths import windows_path

type Record = dict[str, Any]
RATIOS = (
    "strict_success",
    "normalized_success",
    "candidate_recall",
    "returned_recall",
    "returned_aspects",
    "retrieved_aspects",
    "citation_validity",
)
USAGE = (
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
)


class LegacyPlan(Plan):
    # Only for the pinned pre-profile development archive. No inferred profile.
    retriever: dict[str, object] = Field(default_factory=dict)


def observed_lexical(item: Attempt, diagnostic: Diagnostic) -> Attempt:
    """Verify each list before computing unique passage hits, never aspect groups."""
    trace = item.trace
    if (
        not trace
        or not trace.searches
        or diagnostic.rerank is not None
        or diagnostic.recall is not None
        or item.usage["local_tool_calls"] is None
        or item.usage["shared_local_tool_calls"] is None
        or item.usage["external_tool_calls"] != 0
    ):
        raise ValueError("缺少可核对的旧版检索轨迹")
    orders, hits = [], set[str]()
    for step in trace.searches:
        order = {key: n for n, key in enumerate(step.candidate_ids, 1)}
        if (
            step.method != "lexical"
            or step.channels is not None
            or step.relevance_ranks
            or step.limit > 5
            or len(order) != len(step.candidate_ids)
            or step.returned_ids != step.candidate_ids[: step.limit]
            or not set(step.merged_ids) <= set(step.returned_ids)
        ):
            raise ValueError("旧版候选或实际返回记录不符")
        orders.append(order)
        hits.update(step.returned_ids)
    targets = set(diagnostic.target_ids.values())
    if (
        not hits
        or not targets
        or any(not re.fullmatch("ev-[0-9a-f]{16}", key) for key in targets)
        or diagnostic.outcomes.keys() != diagnostic.target_ids.keys()
        or diagnostic.counts != dict(Counter(diagnostic.outcomes.values()))
        or diagnostic.ranks
        != {doc: tuple(r.get(key) for r in orders) for doc, key in diagnostic.target_ids.items()}
    ):
        raise ValueError("旧版目标映射、名次或返回记录不足")
    pool = {key for order in orders for key in order}
    rates = dict(item.rates)
    rates["candidate_recall"] = (len(pool & targets), len(targets))
    rates["returned_recall"] = (len(hits & targets), len(targets))
    return replace(item, rates=rates, target_sha256=digest_json(diagnostic.target_ids))


def legacy_archive(root: Path, reviews: tuple[HumanReview, ...]) -> Archive:
    manifest, entries, packets = load_review_archive(root)
    if reviews:
        compare_human(entries, packets, reviews)
    plan = LegacyPlan.model_validate(manifest, strict=True)
    plan.validate_metadata()
    if (
        {"retriever", "batch_sha256", "inference", "launch_sha256", "scoring_version"}
        & manifest.keys()
        or (root / "launch.json").exists()
        or plan.version != "phase7-v1"
        or plan.passage_limit != 5
        or plan.dataset.version != "qasper-v0.3-extractive-20-m9"
        or plan.dataset.sha256 != LEGACY_SHA256
        or plan.dataset.split_counts != {"dev": 0, "frozen": 20}
        or any(not re.fullmatch(r"qasper-(?:0[1-9]|1[0-9]|20)", key) for key in plan.task_budgets)
    ):
        raise ValueError("仅可显式核对无检索配置的早期 m9 开发档案")
    rows = read_rows(root / "retrieval.jsonl", Diagnostic)
    records: dict[tuple[str, str, int], Diagnostic] = {
        (d.task_id, d.strategy, d.repeat): d for d in rows
    }
    if len(records) != len(rows) or len(records) != len(entries):
        raise ValueError("旧版轨迹与逐题记录无法一一核对")
    source = Archive.from_rows(root, manifest, entries, plan, "legacy_lexical_observed", records)
    return replace(
        source,
        attempts={
            key: observed_lexical(item, records[key]) for key, item in source.attempts.items()
        },
    )


def fingerprint(root: Path) -> str:
    """Commit to the top-level archive, including absent optional legacy files."""
    hashes: dict[str, str | None] = {}
    for name in ("manifest.json", "batch.json", "launch.json", *FILES, *REPORT_FILES):
        path = root / name
        if path.is_symlink() or path.is_junction() or (path.exists() and not path.is_file()):
            raise ValueError("归档文件无效")
        hashes[name] = file_hash(path) if path.exists() else None
    return digest_json(hashes)


def detail(item: Attempt, number: int, group: int | None, decisions: dict[str, bool]) -> Record:
    row = item.row
    return {
        "number": number,
        "paper_group": group,
        "category": row.category,  # Archive.read checked the enum and the entire attempt grid.
        "strategy": row.strategy,
        "repeat": row.repeat,
        "success": row.success,
        "failures": [f if f in FAILURES else "other" for f in row.failures],
        "stop_reason": row.stop_reason if row.stop_reason in get_args(StopReason) else None,
        "system_error": "状态错误" in row.failures,
        "writer_failed": row.writer_failed,
        "budget_status": item.budget_status,
        "ratios": {key: item.rates.get(key) for key in RATIOS},
        "elapsed_seconds": row.elapsed_seconds,
        "usage": {key: item.usage[key] for key in USAGE},
        "label_status": row.label_status
        if row.label_status in ("draft", "human_reviewed")
        else None,
        "sampled": True if row.review_id else row.review_sampled,
        "packet_available": bool(row.review_id),
        "human_success": decisions.get(row.review_id) if row.review_id else None,
    }


def summarize(items: list[Attempt], decisions: dict[str, bool]) -> Record:
    # Items are contiguous by question, with a complete strategy × repeat grid.
    tasks = len({item.row.task_id for item in items})
    repeats = len(items) // tasks
    stats: Record = side(items, repeats)
    packets = sum(bool(item.row.review_id) for item in items)
    missing = sum(bool(i.row.review_sampled and not i.row.review_id) for i in items)
    reviewed = [i.row for i in items if i.row.review_id in decisions]
    status = "pending"
    if reviewed:
        status = "complete" if len(reviewed) == packets and not missing else "partial"
    return {
        "questions": tasks,
        "attempts": len(items),
        **{
            key: stats[key]
            for key in (
                "failed_attempts",
                "failure_reasons",
                "budget_statuses",
                "system_errors",
                "mean_seconds",
            )
        },
        "writer_failures": sum(i.row.writer_failed for i in items),
        "ratios": {key: summarize_rate(items, repeats, key) for key in RATIOS},
        "usage": {key: stats["usage"][key] for key in USAGE},
        "usage_unknown_attempts": {key: sum(i.usage[key] is None for i in items) for key in USAGE},
        "blind_review": {
            "status": status,
            "packets": packets,
            "sampled_without_packet": missing,
            "reviewed": len(reviewed),
            "pending_packets": packets - len(reviewed),
            "passed": sum(decisions[r.review_id or ""] for r in reviewed) if reviewed else None,
            "rule_disagreements": sum(decisions[r.review_id or ""] != r.success for r in reviewed)
            if reviewed
            else None,
        },
    }


def inspection(source: Archive, audit: Record) -> Record:
    """A check of provenance and accounting only, independent of answer review."""
    scope = "archive_only" if source.plan.batch_sha256 else "legacy"
    if audit:
        if audit["batch_sha256"] != source.plan.batch_sha256:
            raise ValueError("验收与导出并非同一批次")
        scope = "not_ready"
        if (
            source.plan.scoring_version in SUPPORTED_SCORING
            and audit["published_holdout"] is True
            and audit["archive_checked"] is True
            and audit["ready"] is True
            and audit["label_receipt_status"] == "present"
            and audit["label_review_matches"] is True
            and audit["runs_with_checked_ledger"] == source.plan.attempts
            and audit["judge_calls_without_usage"] == 0
            and audit["inference_status"] in ("recorded", "not_applicable")
            and audit["report_hash_status"]
            == audit["report_replay_status"]
            == audit["score_binding_status"]
            == "matched"
        ):
            scope = "historical_checked" if source.plan.scoring_version == V3 else "formal_checked"
    return {
        "scope": scope,
        **(
            {"scoring_version": source.plan.scoring_version}
            if source.plan.scoring_version in SUPPORTED_SCORING
            else {}
        ),
        "identity_verified": False,
        "authorization_verified": False,
        "chronology_verified": False,
        **{
            k: audit.get(k)
            for k in (
                "published_holdout",
                "confirmed",
                "pending",
                "issues",
                "label_receipt_status",
                "label_review_matches",
                "runs_with_checked_ledger",
                "runs_without_ledger",
                "report_hash_status",
                "report_replay_status",
                "score_binding_status",
                "inference_status",
            )
        },
    }


def costs(items: list[Attempt], audit: Record) -> Record:
    usage = totals(items)
    calls, judges = usage["model_calls"], usage["judge_calls"]
    result = {
        "new_requests": calls + judges
        if calls is not None and judges is not None and usage["unknown_operations"] == 0
        else None,
        "candidate_requests": calls,
        "shared_requests": usage["shared_model_calls"],
        "judge_requests": judges,
        "judge_calls_without_usage": audit.get(
            "judge_calls_without_usage", 0 if judges == 0 else None
        ),
    }
    for key in ("input_tokens", "output_tokens"):
        candidate = usage[key]
        judge = audit.get(f"judge_{key}", 0 if judges == 0 else None)
        result[f"candidate_{key}"] = candidate
        result[f"judge_{key}"] = judge
        result[f"total_{key}"] = (
            candidate + judge
            if candidate is not None and judge is not None and usage["unknown_operations"] == 0
            else None
        )
    return result


def export(
    archive: Path,
    *,
    dataset: Path | None = None,
    reviewer: str | None = None,
    plan: Path | None = None,
    review: Path | None = None,
    human: Path | None = None,
    legacy_lexical: bool = False,
) -> Record:
    if legacy_lexical and any(v is not None for v in (dataset, reviewer, plan, review)):
        raise ValueError("旧开发检索不可用于正式验收")
    root = windows_path(archive.resolve())
    before = fingerprint(root)
    reviews = read_rows(human, HumanReview) if human else ()
    source = legacy_archive(root, reviews) if legacy_lexical else Archive.read(root, human=reviews)
    checked_labels(source)
    decisions = {r.review_id: r.success for r in reviews}
    audit: Record = {}
    if dataset and reviewer and plan:
        audit = inspect_batch(dataset, reviewer, plan, review=review, archive=archive)
    elif any(v is not None for v in (dataset, reviewer, plan, review)):
        raise ValueError("完整核对应同时提供数据、复核人及预算")
    if fingerprint(root) != before:
        raise ValueError("导出时归档发生变化")
    groups = source.paper_groups
    tasks = list(groups or source.plan.task_budgets)
    numbers = {task: n for n, task in enumerate(tasks, 1)}
    items = [
        source.attempts[task, strategy, repeat]
        for task in tasks
        for strategy in source.plan.strategies
        for repeat in range(1, source.plan.repeats + 1)
    ]
    return {
        "schema": "qasper-acceptance-v1",
        "archive_sha256": before,
        "inspection": inspection(source, audit),
        "export_model_requests": 0,
        "retrieval": source.mode,
        **(
            {
                "legacy_observation": {
                    "method": "lexical",
                    "profile_verified": False,
                    "recall_basis": "observed_unique_targets",
                    "searches": sum(len(i.trace.searches) for i in items if i.trace),
                }
            }
            if legacy_lexical
            else {}
        ),
        "passage_limit": source.plan.passage_limit,
        "frozen_questions": source.plan.dataset.split_counts["frozen"],
        "repeats": source.plan.repeats,
        "elapsed_includes_shared_prefix": True,
        "costs": costs(items, audit),
        "overall": summarize(items, decisions),
        "strategies": {
            strategy: summarize([i for i in items if i.row.strategy == strategy], decisions)
            for strategy in source.plan.strategies
        },
        "attempts": [
            detail(i, numbers[i.row.task_id], groups[i.row.task_id] if groups else None, decisions)
            for i in items
        ],
    }


def _encode(report: Record) -> bytes:
    return (
        json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n"
    ).encode("utf-8")


def _original_v3(report: Record) -> bytes:
    # Only reproduce the historical layout from a checked v3 plan and its archive.
    # Never use metadata from the file being verified to choose the scoring rule.
    info = report["inspection"].copy()
    if info.pop("scoring_version", None) != V3 or info["scope"] == "legacy":
        raise ValueError("不支持按旧格式核验")
    if info["scope"] == "historical_checked":
        info["scope"] = "formal_checked"
    return _encode({**report, "inspection": info})


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--reviewer")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--review", type=Path, help="独立留出集标签确认文件")
    parser.add_argument("--human", type=Path, help="生成后答案盲评 JSONL")
    parser.add_argument("--legacy-lexical", action="store_true", help="仅核对旧 m9 词法检索记录")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--output", type=Path)
    action.add_argument("--verify", type=Path)
    args = parser.parse_args(argv)
    try:
        report = export(
            args.archive,
            dataset=args.dataset,
            reviewer=args.reviewer,
            plan=args.plan,
            review=args.review,
            human=args.human,
            legacy_lexical=args.legacy_lexical,
        )
        raw = _encode(report)
        historical_format = False
        if args.verify:
            existing = args.verify.read_bytes()
            if existing != raw:
                raw = _original_v3(report)
                if existing != raw:
                    raise ValueError("导出不一致")
                historical_format = True
        else:
            if args.output.resolve().is_relative_to(args.archive.resolve()):
                raise ValueError("不可写入原档案内")
            with args.output.open("xb") as stream:
                stream.write(raw)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        parser.error("归档、核验材料或导出文件不一致，或输出路径不可用。请使用归档外的新文件")
    print(
        json.dumps(
            {
                "verified": args.verify is not None,
                "scoring_version": report["inspection"].get("scoring_version"),
                "historical_format": historical_format,
                "archive_sha256": report["archive_sha256"],
                "export_sha256": sha256(raw).hexdigest(),
                "scope": report["inspection"]["scope"],
                "blind_review": report["overall"]["blind_review"]["status"],
                "attempts": report["overall"]["attempts"],
                "export_model_requests": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
