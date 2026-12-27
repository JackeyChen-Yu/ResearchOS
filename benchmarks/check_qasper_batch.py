"""Check a complete QASPER plan and label decisions, optionally writing a pre-run receipt.

Structural checks cannot prove reviewer identity, authorization or execution chronology.
"""

import argparse
import json
import re
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter
from review_qasper_labels import check, prepare

from researchos.contracts import Event, Plan, Report, Request, Retriever, TaskResult
from researchos.evaluation.acceptance import public_counts
from researchos.evaluation.batch import (
    FILES,
    REPORT_FILES,
    digest_json,
    group_index,
    preview,
    read_plan,
    read_record,
    save_plan,
    task_budgets,
)
from researchos.evaluation.dataset import FrozenDataset, PublicTask, file_hash, read_rows
from researchos.evaluation.diagnostics import Diagnostic
from researchos.evaluation.formal import inspect_receipt, receipt
from researchos.evaluation.judge import MAX_JUDGE_CALLS, stratify
from researchos.evaluation.progress import batch_status, read_snapshot
from researchos.evaluation.quality import (
    PRIMARY,
    REVIEW_ID_SCHEME,
    Attempt,
    Result,
    load_review_archive,
    paired,
    public_request,
    render_reports,
    score,
)
from researchos.evaluation.scoring import (
    V3,
    CitationAudit,
    ReviewPacket,
    budget_matches,
    packet,
    writer_failed,
)
from researchos.evidence.ledger import passage_evidence_id
from researchos.persistence.model_audit import audit_model_calls
from researchos.persistence.sqlite_paths import windows_path
from researchos.persistence.usage import recorded_usage
from researchos.retrieval import RetrievalTrace, search_steps
from researchos.tools.inference import inference_status, recorded_inference


def validate_plan(
    data: FrozenDataset, plan: dict[str, Any], *, archived: bool = False
) -> Retriever:
    mode = TypeAdapter(Retriever).validate_python(plan["retriever"]["mode"])
    model = plan["model"]
    if (
        type(plan["seed"]) is not int
        or not set(plan["strategies"]).issubset(PRIMARY)
        or not all(
            re.fullmatch("[0-9a-f]{64}", plan[k]) for k in ("model_sha256", "endpoint_sha256")
        )
        or (
            model is not None
            and (
                not isinstance(model, str)
                or not model.strip()
                or sha256(model.encode()).hexdigest() != plan["model_sha256"]
            )
        )
    ):
        raise ValueError("计划身份不完整")
    # Rebuild every public field from the entire published split. No local settings or key.
    expected = preview(
        data,
        data.tasks,
        plan["strategies"],
        suite="frozen",
        seed=plan["seed"],
        repeats=plan["repeats"],
        retrieval=mode,
        settings=None,
        judge=plan["judge_enabled"],
    )
    for field in ("model", "model_sha256", "endpoint_sha256", "batch_sha256"):
        expected[field] = plan[field]
    if archived:
        # A completed archive can be inspected on a different machine.
        if plan.get("scoring_version") == V3:
            expected["scoring_version"] = V3
        if "report_files" not in plan:
            expected.pop("report_files")
        expected.pop("inference", None)
        if config := recorded_inference(mode, plan):
            expected["inference"] = config
        if "paper_groups" not in plan and "report_files" not in plan:
            expected.pop("paper_groups")  # Older budgets did not commit this grouping.
    if digest_json(expected) != digest_json(plan):
        raise ValueError("冻结题序、版本或预算不一致")
    return mode


def require_files(directory: Path, *names: str) -> None:
    for name in names:
        path = directory / name
        if not path.is_file() or path.resolve() != path:
            raise ValueError("归档文件缺失或链接到其他位置")


def run_directory(root: Path, row: Result) -> Path:
    # Never open a path supplied by an archive. Reconstruct the exact production layout.
    trace = (row.trace or "").replace("\\", "/")
    ident = str(UUID(PurePosixPath(trace).parent.name))
    directory = root / "tasks" / row.task_id / row.strategy / str(row.repeat) / ident
    prefix = directory.relative_to(root).as_posix()
    if (
        trace != f"{prefix}/events.jsonl"
        or (row.report or "").replace("\\", "/") != f"{prefix}/report.json"
        or directory.resolve() != directory
    ):
        raise ValueError("归档运行目录与尝试不对应")
    require_files(
        directory,
        "manifest.json",
        "request.json",
        "report.json",
        "events.jsonl",
        "plan_versions.json",
        "task_results.json",
        "usage.json",
        "retrieval.json",
        "sources.jsonl",
        "snapshots.jsonl",
        "evidence.jsonl",
    )
    return directory


def verify_usage(
    directory: Path,
    row: Result,
    task: PublicTask,
    model: str,
    shared: str | None,
    trace: RetrievalTrace,
) -> bool:
    usage = row.usage
    events = read_rows(directory / "events.jsonl", Event)
    models = [e for e in events if e.event_type == "model_finished"]
    prefix = [e.details for e in events if e.event_type == "shared_first_round"]
    counts = public_counts(usage)
    plans = TypeAdapter(tuple[Plan, ...]).validate_json(
        (directory / "plan_versions.json").read_bytes()
    )
    results = TypeAdapter(dict[str, TaskResult]).validate_json(
        (directory / "task_results.json").read_bytes()
    )
    if (
        not events
        or events[-1].event_type != "artifacts_saved"
        or any(e.event_id != i or e.run_id != directory.name for i, e in enumerate(events, 1))
        or digest_json(json.loads((directory / "usage.json").read_bytes())) != digest_json(usage)
        or not budget_matches(task, usage)
        or any(v is None for v in counts.values())
        or counts["unknown_operations"]
        or counts["model_calls_without_usage"]
        or counts["external_tool_calls"]
        or not models
        and row.success
        or len(plans) != counts["rounds"]
        or search_steps(events, plans, results) != tuple(s for s in trace.searches if not s.shared)
        or len(models) != counts["model_calls"]
        or any(e.usage.get("model_calls") != 1 or e.details.get("model") != model for e in models)
        or any(
            counts[k] != sum(e.usage[k] for e in models) for k in ("input_tokens", "output_tokens")
        )
        or counts["local_tool_calls"] != sum(e.usage.get("local_tool_calls", 0) for e in events)
        or row.shared_from != shared
        or len(prefix) != int(shared is not None)
    ):
        raise ValueError("用量、事件与单题预算无法核对")
    source = prefix[0] if prefix else {}
    held = source.get("tokens", 0)
    # Legacy logs omitted this counter. The source F has already passed the
    # complete per-request usage check, so its prefix cannot have gaps.
    missing = usage.get("shared_model_calls_without_usage", 0)
    prefix_missing = source.get("model_calls_without_usage", 0)
    if (
        source.get("source_run") != shared
        or source.get("model", 0) != counts["shared_model_calls"]
        or source.get("local", 0) != counts["shared_local_tool_calls"]
        or type(missing) is not int
        or type(prefix_missing) is not int
        or missing != 0
        or prefix_missing != 0
        or type(held) is not int
        or held < 0
        or held + sum(e.usage["input_tokens"] + e.usage["output_tokens"] for e in models)
        != usage["token_budget_accounted"]
    ):
        raise ValueError("共享用量或来源不一致")
    # A portable export need not include a private database. When the original
    # ledger is available, bind each exported event to its own reservation.
    database = directory / "run.sqlite3"
    if not database.is_file() and not database.is_symlink():
        return False
    ledger = recorded_usage(directory)
    audit = audit_model_calls(directory, ledger, usage, events) if ledger else None
    if (
        not audit
        or audit["status"] != "matched"
        or any(
            ledger.get(k) != usage.get(k)
            for k in (
                "local_tool_calls",
                "external_tool_calls",
                "unknown_operations",
                "shared_model_calls",
                "shared_local_tool_calls",
                "token_budget_accounted",
            )
        )
        or ledger.get("pending_operations") != 0
        or ledger.get("shared_model_calls_without_usage") not in (0, None)
    ):
        raise ValueError("请求账本与逐次事件或导出用量不一致")
    return True


def verify_judge(
    root: Path, row: Result, model: str, enabled: bool, review: ReviewPacket | None
) -> list[Event]:
    known = {item.evidence_id for item in review.evidence} if review else set()
    pairs = {
        (item.claim_id, key)
        for item in (review.claims if review else ())
        for key in item.evidence_ids
        if key in known
    }
    if not enabled or not pairs:
        if (
            row.semantic_calls
            or row.semantic_supported
            or row.semantic_judged
            or row.semantic_error is not None
        ):
            raise ValueError("未启用评审或没有可判断的引用对")
    elif (
        not 0 <= row.semantic_calls <= MAX_JUDGE_CALLS
        or not 0 <= row.semantic_supported <= row.semantic_judged
        or (row.semantic_error is not None and row.semantic_judged)
        or (
            row.semantic_error is None
            and (not row.semantic_calls or row.semantic_judged != len(pairs))
        )
    ):
        raise ValueError("评审计数不符合盲审包或请求上限")
    if not row.review_id:
        return []
    if not re.fullmatch(r"[0-9a-f]{20}", row.review_id):
        raise ValueError("缺少可复核的盲审摘要")
    name = f"judge-traces/{row.review_id}.jsonl"
    if not row.semantic_calls and not (root / name).exists():
        return []
    require_files(root, name)
    events = read_rows(root / name, Event)
    calls = [e for e in events if e.event_type == "model_finished"]
    if (
        len(calls) != row.semantic_calls
        or any(e.run_id != row.review_id or e.event_id != i for i, e in enumerate(events, 1))
        or any(
            e.node != "grader"
            or e.usage.get("model_calls") != 1
            or e.details.get("model") != model
            or any(e.usage.get(k, 0) < 0 for k in ("input_tokens", "output_tokens"))
            for e in calls
        )
    ):
        raise ValueError("评审请求与盲审包不符")
    return calls


def usage_totals(entries: list[Result], judge_calls: list[Event]) -> dict[str, int | None]:
    """Count new requests only. Shared prefixes already belong to the original run."""
    missing = sum(
        not {"input_tokens", "output_tokens"} <= event.usage.keys() for event in judge_calls
    )
    totals: dict[str, int | None] = {"judge_calls_without_usage": missing}
    for key in ("input_tokens", "output_tokens"):
        # verify_usage requires complete per-request usage from each candidate.
        candidate = sum(int(str(row.usage[key])) for row in entries)
        judges = sum(event.usage[key] for event in judge_calls) if not missing else None
        totals[f"candidate_{key}"] = candidate
        totals[f"judge_{key}"] = judges
        totals[f"total_{key}"] = None if judges is None else candidate + judges
    return totals


def verify_run(
    directory: Path,
    row: Result,
    diagnostic: Diagnostic,
    task: PublicTask,
    data: FrozenDataset,
    plan: dict[str, Any],
    model: str,
    mode: Retriever,
    blinded: ReviewPacket | None,
) -> RetrievalTrace:
    meta = read_record(directory / "manifest.json")
    request = Request.model_validate_json((directory / "request.json").read_bytes())
    report = Report.model_validate_json((directory / "report.json").read_bytes())
    documents = data.corpora[task.corpus_id].documents
    if (
        request != public_request(task, row.strategy, "live", mode)
        or meta["run_id"] != directory.name
        or meta["mode"] != report.mode
        or report.mode != "live"
        or meta["strategy"] != row.strategy
        or meta["model"] != model
        or meta["prompt_version"] != plan["prompt_version"]
        or not meta["finished_at"]
        or meta["retrieval"] != "frozen_published_papers"
        or meta["retriever"] != plan["retriever"]
        or recorded_inference(mode, meta) != plan.get("inference")
        or meta["dataset_hash"] != data.corpus_for(task).fingerprint()
        or meta["status"] != report.status
        or report.question != task.question
        or writer_failed(report) != row.writer_failed
        or not (
            meta["stop_reason"] == row.stop_reason == report.stop_reason == diagnostic.stop_reason
        )
    ):
        raise ValueError("运行清单与冻结输入不符")
    ledger = CitationAudit.load(directory, documents)
    if (
        any(ledger.origin(key) is None for key in ledger.ledger.evidence)
        or any(
            ledger.citation(report, ref.evidence.evidence_id) is None for ref in report.references
        )
        or (
            blinded
            and blinded
            != packet(blinded.review_id, report, ledger, scoring_version=plan["scoring_version"])
        )
    ):
        raise ValueError("证据、盲审包与原文不符")
    trace = RetrievalTrace.model_validate_json((directory / "retrieval.json").read_bytes())
    known = {passage_evidence_id(doc) for doc in documents}
    if (
        not diagnostic.corpus_matches
        or trace != diagnostic.trace
        or not trace.complete_ranking
        or sum(s.shared for s in trace.searches) != row.usage["shared_local_tool_calls"]
        or sum(not s.shared for s in trace.searches) != row.usage["local_tool_calls"]
        or any(
            step.method != ("lexical" if mode == "baseline" else mode)
            or step.limit > plan["passage_limit"]
            or not known.issuperset(step.candidate_ids)
            or step.returned_ids != step.candidate_ids[: step.limit]
            or step.merged_ids != step.returned_ids
            or not ledger.ledger.evidence.keys() >= set(step.merged_ids)
            for step in trace.searches
        )
    ):
        raise ValueError("候选、检索结果或证据来源不一致")
    return trace


def verify_archive(
    root: Path,
    data: FrozenDataset,
    plan: dict[str, Any],
    mode: Retriever,
) -> dict[str, object]:
    root = windows_path(root.resolve())
    require_files(root, "batch.json", "manifest.json", *FILES)
    manifest, entries, packets = load_review_archive(root)
    progress = batch_status(root)
    steps = read_snapshot(root, plan)
    if (
        progress["state"] != "exported"
        or manifest["batch_sha256"] != plan["batch_sha256"]
        or manifest["task_budgets"] != task_budgets(data.tasks)
        or manifest["system_errors"] != 0
        or progress["generation_errors"] != 0
        or manifest["review_sample_tasks"] != plan["review_sample_tasks"]
        or manifest.get("review_id_scheme") != REVIEW_ID_SCHEME
        or manifest["shared_prefixes"] != sum(row.shared_from is not None for row in entries)
        or manifest["retrieval"] != "frozen_published_papers"
    ):
        raise ValueError("批次标识、任务预算或完成状态不符")
    sampled = stratify(data.tasks, plan["seed"])
    reviews = {p.review_id: p for p in packets}
    labels = data.labels()
    strategies = sorted(plan["strategies"], key=lambda s: s != "F")
    expected = (
        (task, strategy, repeat)
        for task in data.tasks
        for repeat in range(1, plan["repeats"] + 1)
        for strategy in strategies
    )
    diagnostics = read_rows(root / "retrieval.jsonl", Diagnostic)
    full: dict[tuple[str, int], tuple[str, RetrievalTrace]] = {}
    judge_calls: list[Event] = []
    ledger_runs = 0
    for (task, strategy, repeat), row, step, d in zip(
        expected, entries, steps, diagnostics, strict=True
    ):
        label = labels[task.id]
        docs = data.corpora[task.corpus_id].documents
        targets = {key for a in label.aspects for group in a.source_groups for key in group}
        if (
            (row.task_id, row.strategy, row.repeat) != (task.id, strategy, repeat)
            or (d.task_id, d.strategy, d.repeat) != (task.id, strategy, repeat)
            or row.category != task.category
            or row.label_status != label.status
            or row.required != len(label.aspects)
            or row.evidence_required != len(label.aspects)
            or d.required != row.required
            or d.retrieved != row.retrieved
            or d.target_ids
            != {doc.id: passage_evidence_id(doc) for doc in docs if doc.id in targets}
            or step.phase != "scored"
            or step.strategy != row.strategy
            or step.model_calls != row.usage.get("model_calls")
            or step.shared_model_calls != row.usage.get("shared_model_calls")
            or step.judge_calls != row.semantic_calls
            or d.elapsed_seconds != row.elapsed_seconds
            or digest_json(d.usage) != digest_json(row.usage)
            or row.review_sampled != (task.id in sampled)
            or bool(row.review_id) != row.review_sampled
            or "状态错误" in row.failures
            or row.success != (not row.failures)
        ):
            raise ValueError("逐题记录、样本、进度或来源无法对应")
        directory = run_directory(root, row)
        source = full.get((task.id, repeat)) if strategy == "A1" else None
        trace = verify_run(
            directory,
            row,
            d,
            task,
            data,
            plan,
            manifest["model"],
            mode,
            reviews.get(row.review_id or ""),
        )
        ledger_runs += verify_usage(
            directory, row, task, manifest["model"], source[0] if source else None, trace
        )
        # Recompute deterministic fields from the validated archive. Never call a
        # judge or regenerate an answer. File separators can differ across hosts.
        checked, packet_copy = score(
            Attempt(task, row.strategy, repeat, directory, row.elapsed_seconds, None),
            data,
            label,
            root,
            sampled,
            plan["seed"],
            judge=False,
            scoring_version=plan["scoring_version"],
        )
        separate = {
            "report",
            "trace",
            "semantic_supported",
            "semantic_judged",
            "semantic_calls",
            "semantic_error",
        }
        if (
            checked.model_dump(exclude=separate) != row.model_dump(exclude=separate)
            or d.recall is None
            or d != checked.diagnostic
            or packet_copy != reviews.get(row.review_id or "")
        ):
            raise ValueError("逐题评分、检索诊断或盲审包与冻结标注和原始记录不符")
        judge_calls.extend(
            verify_judge(root, row, manifest["model"], plan["judge_enabled"], packet_copy)
        )
        if strategy == "F":
            full[(task.id, repeat)] = (directory.name, trace)
        shared = (
            tuple(s.model_copy(update={"shared": True}) for s in source[1].searches if s.round == 1)
            if source
            else ()
        )
        if tuple(s for s in trace.searches if s.shared) != shared:
            raise ValueError("共享检索与同题首轮不符")
    groups = group_index(plan, [task.id for task in data.tasks])
    if "report_files" in plan:
        # Reproduce the original relative path separators and recorded judgments.
        # The earlier checks independently verified deterministic grading fields.
        joined = [
            row.model_copy(update={"diagnostic": d})
            for row, d in zip(entries, diagnostics, strict=True)
        ]
        reports, summary = render_reports(
            data,
            joined,
            packets,
            suite=plan["suite"],
            mode=plan["mode"],
            seed=plan["seed"],
            repeats=plan["repeats"],
            strategies=plan["strategies"],
            human=(),
            model=manifest["model"],
            task_budgets=task_budgets(data.tasks),
            retrieval=mode,
            plan=plan,
        )
        if (
            set(reports) != set(REPORT_FILES)
            or digest_json(summary) != digest_json({k: manifest[k] for k in summary})
            or any((root / k).read_bytes() != reports[k].encode("utf-8") for k in REPORT_FILES)
        ):
            raise ValueError("派生报告与已核对的逐题结果不一致")
    elif groups is not None:
        deltas = paired(entries, plan["strategies"], plan["seed"], groups=groups)
        if digest_json(manifest.get("paired_success")) != digest_json(
            [delta.model_dump(mode="json") for delta in deltas]
        ):
            raise ValueError("配对统计与逐题结果或论文分组不一致")
    return {
        "archive_checked": True,
        "report_hash_status": progress["report_hash_status"],
        "report_replay_status": "matched" if "report_files" in plan else "legacy_unbound",
        "score_binding_status": "matched"
        if progress["recorded_score_digests"]
        else "legacy_unbound",
        "runs_with_checked_ledger": ledger_runs,
        "runs_without_ledger": len(entries) - ledger_runs,
        "failed_attempts": sum(not row.success for row in entries),
        "new_model_requests": progress["new_model_requests"],
        "shared_prefix_requests": progress["shared_prefix_requests"],
        "judge_requests": progress["judge_requests"],
        **usage_totals(list(entries), judge_calls),
    }


def inspect_batch(
    dataset: Path,
    reviewer: str,
    plan: Path,
    *,
    review: Path | None = None,
    archive: Path | None = None,
) -> dict[str, object]:
    work = prepare(dataset, reviewer)
    data = FrozenDataset.load(dataset)
    data.validate_grading()
    if not work["published_holdout"] or work["dataset_sha256"] != digest_json(
        [
            file_hash(dataset / "manifest.json"),
            data.manifest.model_dump(mode="json"),
            file_hash(dataset / "alignment.json"),
        ]
    ):
        raise ValueError("数据与已发布的留出集不一致")
    saved = read_plan(plan)
    mode = validate_plan(data, saved, archived=archive is not None)
    decisions: dict[str, object] = (
        check(work, review.read_bytes())
        if review is not None
        else {
            "confirmed": 0,
            "pending": len(data.tasks),
            "issues": 0,
            "eligible_for_formal_evaluation": False,
        }
    )
    verified: dict[str, object] = (
        verify_archive(archive, data, saved, mode)
        if archive is not None
        else {"archive_checked": False}
    )
    ready = decisions["eligible_for_formal_evaluation"] is True
    if archive:
        verified.update(inspect_receipt(archive, data, saved, decisions, work["batch_sha256"]))
    return {
        "scope": "structure_only",
        "status": "ready" if ready else "issues" if decisions["issues"] else "pending",
        "ready": ready,
        "identity_verified": False,
        "authorization_verified": False,
        "chronology_verified": False,
        "published_holdout": True,
        "questions": len(data.tasks),
        "attempts": saved["attempts"],
        "scoring_version": saved["scoring_version"],
        "paper_group_count": len(set(saved["paper_groups"])) if "paper_groups" in saved else None,
        "retrieval": mode,
        "inference_status": inference_status(mode, saved.get("inference")),
        "inference": saved.get("inference"),
        "max_model_requests": saved["max_model_requests"],
        "max_judge_requests": saved["max_judge_requests"],
        "max_total_model_requests": saved["max_total_model_requests"],
        "max_candidate_estimated_tokens": saved["max_estimated_tokens"],
        "max_judge_estimated_tokens": saved["max_judge_estimated_tokens"],
        "max_total_estimated_tokens": saved["max_total_estimated_tokens"],
        "dataset_sha256": saved["dataset_sha256"],
        "batch_sha256": saved["batch_sha256"],
        "label_dataset_sha256": work["dataset_sha256"],
        "label_batch_sha256": work["batch_sha256"],
        "inspection_model_requests": 0,
        **decisions,
        **verified,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--review", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--archive", type=Path)
    mode.add_argument("--write-receipt", type=Path, help="为已完整确认的计划新建脱敏凭据")
    args = parser.parse_args(argv)
    try:
        result = inspect_batch(
            args.dataset, args.reviewer, args.plan, review=args.review, archive=args.archive
        )
        if args.write_receipt and result["ready"]:
            doc = receipt(result)
            save_plan(args.write_receipt, doc)
            result["label_receipt_sha256"] = doc["receipt_sha256"]
    except FileExistsError:
        parser.error("复核凭据已存在，拒绝覆盖")
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        parser.error("冻结数据、计划、标注或归档未通过核对。请检查批次、完整性、来源与用量")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
