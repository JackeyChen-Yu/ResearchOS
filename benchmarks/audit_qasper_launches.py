"""Inventory recorded requests for one frozen QASPER plan. No replay or provider access."""

import argparse
import json
import re
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from researchos.contracts import Event
from researchos.evaluation.acceptance import frozen_counts
from researchos.evaluation.batch import digest_json, launch_digest, read_plan, read_record
from researchos.evaluation.dataset import read_rows
from researchos.evaluation.formal import FIELDS, SCHEMA
from researchos.evaluation.launch import launch_history
from researchos.evaluation.progress import Step, batch_status, read_snapshot
from researchos.evaluation.quality import Result, checked_run_ids
from researchos.evaluation.sharing import verify_sharing
from researchos.persistence.sqlite_paths import windows_path

type Record = dict[str, Any]
COUNTS = ("candidate_requests", "judge_requests", "shared_prefix_requests", "total_model_requests")
GAPS = (
    "unknown_operations",
    "model_calls_without_usage",
    "shared_model_calls_without_usage",
    "judge_calls_without_usage",
    "attempts_without_token_totals",
)
PROGRESS = (
    "planned",
    "not_started",
    "generation_unconfirmed",
    "generation_errors",
    "awaiting_score",
    "score_unconfirmed",
    "scored",
    "unknown_request_counts",
)


def regular(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.is_junction():
        raise ValueError("文件不是独立原件")
    return True


def binding(folder: Path, plan: Record, current: str, previous: str | None) -> None:
    launch = read_record(folder / "launch.json")
    if (
        set(launch) != {"batch_sha256", "launch_id", "retry_after", "label_receipt"}
        or launch["batch_sha256"] != plan["batch_sha256"]
        or launch["launch_id"] != current
        or launch["retry_after"] != previous
    ):
        raise ValueError("启动记录或前序不符")
    # Check only receipt structure and plan binding. Do not open labels or decisions.
    doc = launch["label_receipt"]
    if doc is None and not str(plan.get("dataset")).startswith("qasper-v0.3-holdout-"):
        return
    if (
        not isinstance(doc, dict)
        or set(doc) != {*FIELDS, "schema", "confirmed", "receipt_sha256"}
        or doc["schema"] != SCHEMA
        or type(doc["confirmed"]) is not int
        or doc["confirmed"] != plan["tasks"]
        or any(
            not isinstance(doc[k], str) or not re.fullmatch("[a-f0-9]{64}", doc[k]) for k in FIELDS
        )
        or doc["receipt_sha256"]
        != digest_json({k: v for k, v in doc.items() if k != "receipt_sha256"})
        or any(doc[k] != plan[k] for k in ("batch_sha256", "dataset_sha256"))
    ):
        raise ValueError("事前凭据与预算不符")


def judge_missing(folder: Path, row: Result, model: str) -> int | None:
    if not row.semantic_calls:
        return 0
    if not row.review_id or not re.fullmatch("[a-f0-9]{20}", row.review_id):
        raise ValueError("评审记录索引无效")
    root = folder / "judge-traces"
    path = root / f"{row.review_id}.jsonl"
    if root.is_symlink() or root.is_junction():
        raise ValueError("评审索引不可使用链接")
    if not regular(path):
        return None
    events = read_rows(path, Event)
    calls = [e for e in events if e.event_type == "model_finished"]
    if (
        any(e.run_id != row.review_id or e.event_id != i for i, e in enumerate(events, 1))
        or len(calls) != row.semantic_calls
        or any(
            e.node != "grader" or e.usage.get("model_calls") != 1 or e.details.get("model") != model
            for e in calls
        )
    ):
        raise ValueError("评审计次与已导出结果不符")
    return sum(
        any(e.usage.get(k, -1) < 0 for k in ("input_tokens", "output_tokens")) for e in calls
    )


def exported_counts(
    folder: Path, plan: Record, steps: Sequence[Step], *, identities: set[UUID] | None = None
) -> Record:
    """Join the recorded request counts without opening review packets or answers."""
    rows = read_rows(folder / "per_task.jsonl", Result)
    runs = checked_run_ids(rows)
    if identities is not None:
        identities.update(runs)
    manifest = read_record(folder / "manifest.json")
    budgets = manifest["task_budgets"]
    tasks = list(dict.fromkeys(r.task_id for r in rows))
    if digest_json(tasks) != plan["task_order_sha256"] or len(tasks) != plan["tasks"]:
        raise ValueError("题序不符")
    order = sorted(plan["strategies"], key=lambda s: s != "F")
    expected = (
        (task, repeat, strategy)
        for task in tasks
        for repeat in range(1, plan["repeats"] + 1)
        for strategy in order
    )
    counters = []
    sources = {(r.task_id, r.repeat): r.usage for r in rows if r.strategy == "F"}
    reviews = [r.review_id for r in rows if r.review_id]
    if len(set(reviews)) != len(reviews) or set(tasks) != set(budgets):
        raise ValueError("评审记录或逐题预算不一致")
    for row, step, key in zip(rows, steps, expected, strict=True):
        source = sources.get((row.task_id, row.repeat)) if row.strategy == "A1" else None
        counts = frozen_counts(row.usage, source)
        limit = budgets[row.task_id]["max_models"]
        if (
            key != (row.task_id, row.repeat, row.strategy)
            or type(limit) is not int
            or limit <= 0
            or (step.model_calls or 0) + (step.shared_model_calls or 0) > limit
            or row.strategy != step.strategy
            or step.model_calls != counts["model_calls"]
            or step.shared_model_calls != counts["shared_model_calls"]
            or step.judge_calls != row.semantic_calls
            or "semantic_calls" not in row.model_fields_set
            or (step.execution_error and "状态错误" not in row.failures)
        ):
            raise ValueError("逐次请求与进度记录不符")
        counters.append(counts)
    verify_sharing((r, None) for r in rows)
    gaps = [judge_missing(folder, row, manifest["model"]) for row in rows]
    result: Record = {
        "judge_calls_without_usage": None
        if None in gaps
        else sum(v for v in gaps if v is not None),
        "attempts_without_token_totals": sum(
            c["input_tokens"] is None or c["output_tokens"] is None for c in counters
        ),
    }
    for name in (
        "unknown_operations",
        "model_calls_without_usage",
        "shared_model_calls_without_usage",
    ):
        known = [v for c in counters if (v := c[name]) is not None]
        result[name] = sum(known) if len(known) == len(rows) else None
    return result


def attempt(
    folder: Path,
    plan: Record,
    current: str,
    previous: str | None,
    *,
    identities: set[UUID] | None = None,
) -> Record:
    original = launch_digest(folder)
    binding(folder, plan, current, previous)
    batch = regular(folder / "batch.json")
    journal = regular(folder / "progress.json")
    done = regular(folder / "manifest.json")
    if done and not regular(folder / "per_task.jsonl"):
        raise ValueError("逐题记录缺失")
    if batch and digest_json(read_plan(folder / "batch.json")) != digest_json(plan):
        raise ValueError("原计划与运行预算不同")
    if not done and not journal:
        return {"state": "incomplete", "launch_status": "unbound"}
    status = batch_status(folder)
    steps = read_snapshot(folder, plan)
    fields = {
        **{key: status[key] for key in PROGRESS},
        "state": status["state"],
        "launch_status": "verified",
        "known_candidate_requests": status["known_model_requests"],
        "known_judge_requests": sum(s.judge_calls or 0 for s in steps),
        "known_shared_prefix_requests": sum(s.shared_model_calls or 0 for s in steps),
    }
    if done:
        fields.update(exported_counts(folder, plan, steps, identities=identities))
        fields.update(
            candidate_requests=status["new_model_requests"],
            shared_prefix_requests=status["shared_prefix_requests"],
            judge_requests=status["judge_requests"],
            total_model_requests=status["total_model_requests"],
        )
    if not original or launch_digest(folder) != original or batch_status(folder) != status:
        raise ValueError("检查期间记录发生变化")
    return fields


def find_archives(
    roots: Sequence[Path], digest: str, history: tuple[str, ...]
) -> tuple[dict[str, set[Path]], int]:
    matches: dict[str, set[Path]] = {key: set() for key in history}
    unlinked: set[Path] = set()
    for path in roots:
        root = windows_path(path)
        if root.is_symlink() or root.is_junction():
            raise ValueError("请提供原始输出目录")
        if not root.exists():
            continue
        for folder in root.iterdir():
            if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
                continue
            try:
                doc = read_record(folder / "launch.json") if launch_digest(folder) else {}
            except (OSError, ValueError):
                doc = {}
            key = doc.get("launch_id")
            if isinstance(key, str) and key in matches:
                matches[key].add(folder.resolve())
                continue
            # A healthy history prefix cannot reveal a removed tail on its own.
            if doc.get("batch_sha256") == digest:
                unlinked.add(folder.resolve())
                continue
            try:
                batch = folder / "batch.json"
                if regular(batch) and read_record(batch).get("batch_sha256") == digest:
                    unlinked.add(folder.resolve())
            except (OSError, ValueError):
                continue
    return matches, len(unlinked)


def inventory(plan: Path, roots: Sequence[Path]) -> Record:
    plan = windows_path(plan)
    if not regular(plan):
        raise ValueError("计划缺失")
    saved = read_plan(plan)
    digest = saved["batch_sha256"]
    if saved["suite"] != "frozen" or saved["mode"] != "live":
        raise ValueError("只支持冻结的真实模型批次计划")
    history = launch_history(plan, digest)
    matches, unlinked = find_archives(roots, digest, history)
    rows: list[Record] = []
    owners: dict[UUID, str] = {}
    conflicts: set[str] = set()
    previous = None
    for current, folders in matches.items():
        row: Record = {
            "launch_id": current,
            "retry_after": previous,
            "launch_status": "missing",
            "state": "missing",
            **dict.fromkeys(
                (
                    *COUNTS,
                    *PROGRESS,
                    "known_candidate_requests",
                    "known_judge_requests",
                    "known_shared_prefix_requests",
                    *GAPS,
                )
            ),
        }
        if folders:
            try:
                (folder,) = folders
                runs: set[UUID] = set()
                row.update(attempt(folder, saved, current, previous, identities=runs))
                for run in runs:
                    owner = owners.setdefault(run, current)
                    if owner != current:
                        conflicts.update((owner, current))
            except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
                row.update(state="conflict", launch_status="conflict")
        rows.append(row)
        previous = current
    # Neither launch can substantiate a unique charge for the overlapping run.
    for row in rows:
        if row["launch_id"] in conflicts:
            row.update(dict.fromkeys(key for key in row if key not in {"launch_id", "retry_after"}))
            row.update(state="conflict", launch_status="conflict")
    if launch_history(plan, digest) != history or read_plan(plan) != saved:
        raise ValueError("盘点期间预算或启动记录发生变化")
    totals = {}
    for key in COUNTS:
        known = [r[key] for r in rows if type(r[key]) is int]
        totals[key] = sum(known) if rows and not unlinked and len(known) == len(rows) else None
    complete = (
        bool(rows)
        and None not in totals.values()
        and all(r["state"] == "exported" and r["unknown_operations"] == 0 for r in rows)
    )
    unknown = sum(any(r[k] != 0 for k in GAPS) or any(r[k] is None for k in COUNTS) for r in rows)
    return {
        "scope": "recorded_requests_only",
        "batch_sha256": digest,
        "max_total_model_requests_per_launch": saved["max_total_model_requests"],
        "attempts": len(rows),
        "unlinked_archives": unlinked,
        "unknown_usage": unknown,
        "request_counts_complete": complete,
        "billing_verified": False,
        "new_model_requests": 0,
        "launches": rows,
        "totals": totals,
        "accounting_complete": complete and not unknown,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, action="append", required=True)
    args = parser.parse_args(argv)
    try:
        report = inventory(args.plan, args.out_dir)
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
        parser.error("无法核对预算计划、启动历史或输出目录，请保留原件并检查完整性")
    print(json.dumps(report, indent=2, allow_nan=False))
    return int(not report["accounting_complete"])


if __name__ == "__main__":
    raise SystemExit(main())
