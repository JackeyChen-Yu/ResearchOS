"""Compare complete ResearchOS batches locally. This command cannot launch model calls."""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from importlib.metadata import version
from math import comb, isfinite
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory
from uuid import UUID
from xml.etree import ElementTree

from agent_archive import INPUTS, Row, load_archive, rescore
from agent_replay import MODES, experiment
from compare_live_runs import Archive, Attempt, checked_labels
from compare_live_runs import Plan as BatchPlan
from probe_context import CASES, ROOT
from pydantic import TypeAdapter

from researchos.contracts import Event, Plan, TaskResult
from researchos.evaluation.artifacts import output_directory
from researchos.evaluation.batch import BUDGET_KEYS, digest_json, read_plan, read_record
from researchos.evaluation.dataset import file_hash
from researchos.evaluation.diagnostics import Diagnostic
from researchos.evaluation.pairing import paired_success, paper_groups, percentile
from researchos.evaluation.progress import batch_status
from researchos.evaluation.quality import Result, checked_run_ids, load_review_archive
from researchos.evaluation.scoring import SCORING_VERSION
from researchos.persistence.sqlite_paths import windows_path
from researchos.retrieval import search_steps
from researchos.storage import read_rows, write_json, write_text
from researchos.tools.hybrid import profile

SEED = 2026
SCENARIOS = (
    "evidence",
    "phase2_graph",
    "phase2_live",
    "phase2_papers",
    "phase3_faults",
    "phase3_recovery",
    "workflow",
)
COUNTS = (
    "legacy",
    "strict",
    "normalized",
    "retrieved",
    "matched",
    "required",
    "valid",
    "citations",
    "supported",
    "judged",
    "planned",
    "completed",
    "searches",
    "nonempty",
    "model_calls",
    "judge_calls",
    "shared_model_calls",
    "input_tokens",
    "output_tokens",
    "over_rounds",
    "over_five",
    "proposed",
    "executed",
    "new_evidence",
    "gained",
    "unknown_usage",
    "errors",
)


def reliability(outcomes: dict[tuple[str, int], bool], n: int) -> dict[str, float]:
    """Average over questions, then all k-subsets sampled without replacement."""
    questions = {task for task, _ in outcomes}
    if (
        not questions
        or type(n) is not int
        or n < 1
        or any(not isinstance(q, str) or not q.strip() for q in questions)
        or len(outcomes) != n * len(questions)
        or any(
            type(v) is not bool or type(i) is not int or not 1 <= i <= n
            for (_, i), v in outcomes.items()
        )
    ):
        raise ValueError("缺少重复尝试，不能计算可靠性")
    wins = [sum(outcomes[t, i] for i in range(1, n + 1)) for t in questions]
    metrics = {}
    for k in range(1, n + 1):
        metrics[f"pass@{k}"] = fmean(1 - comb(n - c, k) / comb(n, k) for c in wins)
        metrics[f"pass^{k}"] = fmean(comb(c, k) / comb(n, k) for c in wins)
    return metrics


def scenarios(repeats: int) -> Row:
    records: list[Row] = []
    with TemporaryDirectory() as tmp:
        for i in range(1, repeats + 1):
            report = Path(tmp) / f"{i}.xml"
            args = [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-m",
                "not live",
                "--disable-socket",
                "-k",
                " or ".join("test_" + key.lower() + "_" for key in CASES),
                "--junitxml",
                str(report),
            ]
            run = subprocess.run(
                [*args, *(f"tests/test_{s}.py" for s in SCENARIOS)],
                cwd=ROOT,
                capture_output=True,
                timeout=120,
                env={
                    **os.environ,
                    "RESEARCHOS_MODE": "offline",
                    "PYTEST_ADDOPTS": "",
                    "ENABLE_REMOTE_TRACING": "false",
                    "LLM_API_KEY": "",
                    "OPENALEX_API_KEY": "",
                    "LANGSMITH_TRACING": "false",
                    "LANGCHAIN_TRACING_V2": "false",
                },
            )
            if run.returncode not in (0, 1):
                raise RuntimeError(f"场景运行中断，pytest 退出码 {run.returncode}")
            cases = ElementTree.parse(report).findall(".//testcase")
            checks: dict[str, list[bool]] = {case: [] for case in CASES}
            for test in cases:
                match = re.match(r"test_(s\d\d)_", test.attrib["name"])
                if not match:
                    raise ValueError("场景编号缺失")
                checks[match[1].upper()].append(
                    all(test.find(tag) is None for tag in ("skipped", "failure", "error"))
                )
            if not all(checks.values()) or (run.returncode and all(map(all, checks.values()))):
                raise ValueError("场景缺失或退出码不符")
            for key, results in checks.items():
                records.append(
                    {
                        "case": key,
                        "title": CASES[key][0],
                        "repeat": i,
                        "passed": all(results),
                        "checks": len(results),
                    }
                )
    return {
        "trials": records,
        "repeats": repeats,
        "metrics": reliability({(r["case"], r["repeat"]): r["passed"] for r in records}, repeats),
    }


def aggregate(rows: list[Row], repeats: int) -> Row:
    def total(key: str) -> int | None:
        return sum(r[key] for r in rows) if all(r.get(key) is not None for r in rows) else None

    stats: Row = {key: total(key) for key in COUNTS}
    outcomes = {(r["task"], r["repeat"]): r["strict"] for r in rows}
    if len(outcomes) != len(rows):
        raise ValueError("重复任务记录")
    times = [r["seconds"] for r in rows]
    if not times or any(type(t) not in (int, float) or not isfinite(t) or t < 0 for t in times):
        raise ValueError("缺少尝试或耗时无效")
    # Historical re-scores use the original rubric. In live records, explicit
    # null means the attempt is retained but its evidence could not be assessed.
    complete = [
        r["evidence_complete"] if "evidence_complete" in r else r["retrieved"] == r["required"]
        for r in rows
    ]
    if any(c is not None and type(c) is not bool for c in complete):
        raise ValueError("证据齐全标记无效")
    stats.update(
        attempts=len(rows),
        repeats=repeats,
        p50=percentile(times, 0.5),
        p95=percentile(times, 0.95),
        reliability=reliability(outcomes, repeats),
        failures=Counter(f for r in rows for f in r["failures"]),
        complete=sum(c is True for c in complete),
        complete_known=sum(c is not None for c in complete),
    )
    for category in ("fact_check", "synthesis"):
        group = [r for r in rows if r["category"] == category]
        stats[category] = [sum(r["strict"] for r in group), len(group)]
    return stats


def compare(rows: list[Row], groups: dict[str, int] | None, repeats: int, seed: int) -> Row:
    tasks = {r["task"] for r in rows}
    if not tasks or (groups is not None and groups.keys() != tasks):
        raise ValueError("评测题目与论文分组不一致")
    labels: dict[str, tuple[str, int, int | None]] = {}
    for row in rows:
        label = (row["category"], row["required"], row.get("evidence_required"))
        if labels.setdefault(row["task"], label) != label:
            raise ValueError("同一题的题型或评分分母不一致")
    board = {}
    outcomes = {}
    for name in sorted({r["strategy"] for r in rows}):
        part = [r for r in rows if r["strategy"] == name]
        if {r["task"] for r in part} != tasks:
            raise ValueError("各方案必须覆盖同一组题目")
        board[name] = aggregate(part, repeats)
        outcomes[name] = {(r["task"], r["repeat"]): r["strict"] for r in part}
    pairs = {}
    if "F" in outcomes:
        for name, scores in outcomes.items():
            if name != "F":
                pairs[name] = paired_success(scores, outcomes["F"], seed, groups).model_dump()
    return {"board": board, "pairs": pairs, "rows": rows}


type Prefixes = dict[tuple[str, int], tuple[Plan, dict[str, TaskResult]]]
type Trajectory = tuple[tuple[Event, ...], dict[str, TaskResult] | None, str]


def _run_directory(root: Path, row: Result) -> Path | None:
    """Only open the production layout, irrespective of the producer's OS."""
    reference = row.trace or row.report
    if not reference:
        if "状态错误" in row.failures:
            return None
        raise ValueError("缺少运行身份")
    parts = reference.replace("\\", "/").split("/")
    if (
        len(parts) != 6
        or parts[:4] != ["tasks", row.task_id, row.strategy, str(row.repeat)]
        or row.task_id in ("", ".", "..")
        or ":" in row.task_id
        or str(UUID(parts[4])) != parts[4]
    ):
        raise ValueError("运行轨迹路径与尝试不一致")
    for link, name in ((row.trace, "events.jsonl"), (row.report, "report.json")):
        if link is not None and link.replace("\\", "/").split("/") != [*parts[:5], name]:
            raise ValueError("运行报告与轨迹路径不一致")
    directory = root.joinpath(*parts[:5])
    if directory.resolve() != directory:
        raise ValueError("运行轨迹路径含重定向")
    return directory


def _check_workers(
    events: tuple[Event, ...], plans: tuple[Plan, ...], tasks: dict[str, TaskResult]
) -> None:
    # Event details can contain redacted text. Compare the identities and
    # outcomes rather than the free-form planner text.
    declared: set[str] = set()
    version = 0
    seen: set[str] = set()
    ranked: set[str] = set()
    for event in events:
        if event.event_type == "plan_created":
            actual = Plan.model_validate(event.details)
            if (
                version >= len(plans)
                or actual.version != version + 1
                or actual.gap_id != plans[version].gap_id
                or [t.id for t in actual.tasks] != [t.id for t in plans[version].tasks]
            ):
                raise ValueError("计划事件与任务身份不一致")
            declared.update(t.id for t in actual.tasks)
            version += 1
            continue
        key = event.task_id
        if event.event_type not in (
            "worker_started",
            "tool_finished",
            "worker_merged",
            "task_skipped",
        ):
            continue
        if not key or key not in declared or key in seen:
            raise ValueError("工作事件对应未知或已结束的任务")
        if event.event_type == "tool_finished" and event.details.get("ranking") is not None:
            if key in ranked:
                raise ValueError("同一任务重复记录检索排名")
            ranked.add(key)
        if event.event_type in ("worker_merged", "task_skipped"):
            seen.add(key)
            result = tasks[key]
            if event.event_type == "task_skipped":
                if result.status != "skipped" or event.public_summary != result.reason:
                    raise ValueError("跳过事件与任务状态不一致")
            else:
                raw = event.details.get("evidence_ids")
                if (
                    event.public_summary != result.status
                    or not isinstance(raw, list)
                    or not all(isinstance(i, str) for i in raw)
                    or tuple(dict.fromkeys(raw)) != result.evidence_ids
                    or event.details.get("error_code") != result.reason
                ):
                    raise ValueError("合并事件与任务结果不一致")
    if version != len(plans) or seen != tasks.keys():
        raise ValueError("任务结束事件不完整")


def _trajectory(root: Path, attempt: Attempt, prefixes: Prefixes) -> Trajectory:
    row = attempt.row
    directory = _run_directory(root, row)
    if directory is None or not row.trace:
        return (), None, "missing"
    event_file = directory / "events.jsonl"
    plan_file = directory / "plan_versions.json"
    result_file = directory / "task_results.json"
    for path in (event_file, plan_file, result_file):
        if (
            path.is_symlink()
            or path.resolve() != path
            or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))
        ):
            raise ValueError("运行轨迹文件不是独立的普通文件")
    if not event_file.is_file():
        return (), None, "missing"
    events = read_rows(event_file, Event)
    if not events or any(
        x.event_id != i
        or x.run_id != directory.name
        or not isfinite(x.duration_ms)
        or (x.event_type == "artifacts_saved" and i != len(events))
        for i, x in enumerate(events, 1)
    ):
        raise ValueError("运行轨迹为空或事件顺序、编号无效")
    if (
        events[-1].event_type != "artifacts_saved"
        or not plan_file.is_file()
        or not result_file.is_file()
    ):
        return events, None, "incomplete"
    plans = TypeAdapter(tuple[Plan, ...]).validate_json(plan_file.read_bytes())
    tasks = {k: TaskResult.model_validate(v) for k, v in read_record(result_file).items()}
    ids = [t.id for p in plans for t in p.tasks]
    rounds = attempt.usage["rounds"]
    if (
        any(p.version != i for i, p in enumerate(plans, 1))
        or (rounds is not None and rounds != len(plans))
        or len(ids) != len(tasks)
        or set(ids) != tasks.keys()
        or any(
            k != t.task_id or (t.status == "completed") != bool(t.evidence_ids)
            for k, t in tasks.items()
        )
    ):
        raise ValueError("计划、轮次与任务结果不一致")
    shared = [x.details for x in events if x.event_type == "shared_first_round"]
    if [s.get("source_run") for s in shared] != ([row.shared_from] if row.shared_from else []):
        if "状态错误" in row.failures and not row.shared_from:
            return events, None, "incomplete"
        raise ValueError("共享首轮事件与评分来源不一致")
    key = (row.task_id, row.repeat)
    if row.shared_from:
        for name, usage_key in (
            ("model", "shared_model_calls"),
            ("local", "shared_local_tool_calls"),
            ("model_calls_without_usage", "shared_model_calls_without_usage"),
        ):
            count = attempt.usage[usage_key]
            if name == "model_calls_without_usage" and name not in shared[0]:
                continue  # Older shared prefixes did not record this counter.
            if count is not None and (
                type(shared[0].get(name)) is not int or shared[0][name] != count
            ):
                raise ValueError("共享首轮事件与请求用量不一致")
        if key not in prefixes:
            return events, None, "incomplete"
        if len(plans) != 1 or prefixes[key] != (plans[0], tasks):
            raise ValueError("共享任务与同题 F 首轮不一致")
        _check_workers(events, (), {})
    else:
        _check_workers(events, plans, tasks)
        if row.strategy == "F" and plans:
            prefixes[key] = (plans[0], {t.id: tasks[t.id] for t in plans[0].tasks})
    if attempt.trace and search_steps(events, plans, tasks) != tuple(
        s for s in attempt.trace.searches if not s.shared
    ):
        raise ValueError("运行检索事件与评分轨迹不一致")
    return events, tasks, "complete"


def live(root: Path) -> Row:
    root = windows_path(root.resolve())
    fingerprint = file_hash(root / "manifest.json")
    manifest, entries, packets = load_review_archive(root)
    plan = read_plan(root / "batch.json")
    status = batch_status(root)
    config = BatchPlan.model_validate(manifest, strict=True)
    if (
        plan["scoring_version"] != SCORING_VERSION
        or config.batch_sha256 != plan["batch_sha256"]
        or status["state"] != "exported"
        or status["scored"] != plan["attempts"]
        or len(entries) != plan["attempts"]
        or len(checked_run_ids(entries)) != sum(bool(e.trace or e.report) for e in entries)
    ):
        raise ValueError("需要完整、具有唯一运行编号的现行批次")
    diagnostics = read_rows(root / "retrieval.jsonl", Diagnostic)
    records: dict[tuple[str, str, int], Diagnostic] = {}
    for e, d in zip(entries, diagnostics, strict=True):
        key = (e.task_id, e.strategy, e.repeat)
        if (
            key != (d.task_id, d.strategy, d.repeat)
            or digest_json(e.usage) != digest_json(d.usage)
            or (e.elapsed_seconds, e.stop_reason, e.required)
            != (d.elapsed_seconds, d.stop_reason, d.required)
            or (d.retrieved is not None and d.retrieved != e.retrieved)
            or e.success != (not e.failures)
        ):
            raise ValueError("检索记录与评分不匹配")
        records[key] = d
    archive = Archive.from_rows(
        root, manifest, entries, config, config.validate_identity(), records
    )
    labels = checked_labels(archive)
    categories = dict(Counter(v[0] for v in labels.values()))
    statuses = sorted({e.label_status for e in entries})
    if categories != plan["categories"] or statuses != manifest.get("label_statuses"):
        raise ValueError("题型或标注状态与批次声明不一致")
    # F must be checked before its A1 consumer, regardless of JSONL ordering.
    prefixes: Prefixes = {}
    trajectories = {
        k: _trajectory(root, attempt, prefixes)
        for k, attempt in sorted(archive.attempts.items(), key=lambda item: item[0][1] != "F")
    }
    rows = []
    for k, attempt in archive.attempts.items():
        e = attempt.row
        u = attempt.usage
        events, tasks, trajectory_status = trajectories[k]
        searches = attempt.trace.searches if attempt.trace else None
        limits = config.task_budgets[e.task_id]
        missing = (
            u["model_calls_without_usage"] != 0
            or u["unknown_operations"] != 0
            or u["model_calls"] is None
            or u["input_tokens"] is None
            or u["output_tokens"] is None
        )
        rounds = u["rounds"]
        coverage = attempt.rates.get("retrieved_aspects")
        rows.append(
            {
                "task": e.task_id,
                "category": e.category,
                "strategy": e.strategy,
                "repeat": e.repeat,
                "strict": e.success,
                "normalized": e.normalized_success,
                "failures": e.failures,
                "matched": len(e.matched),
                "required": e.required,
                "evidence_required": e.evidence_required,
                "evidence_complete": coverage[0] == coverage[1]
                if coverage and e.evidence_required and attempt.trace
                else None,
                "retrieved": len(e.retrieved),
                "valid": e.citation_valid,
                "citations": e.citation_total,
                "supported": e.rule_supported,
                "judged": e.rule_judged,
                "proposed": e.proposed,
                "executed": e.executed,
                "new_evidence": e.added_evidence,
                "gained": len(set(e.retrieved) - set(e.initial_retrieved)) if e.executed else 0,
                "errors": "状态错误" in e.failures,
                "stop_reason": e.stop_reason,
                "answer_available": e.answer_available,
                "timeout": e.timeout,
                "budget_status": attempt.budget_status,
                "rates": attempt.rates,
                "planned": len(tasks) if tasks is not None else None,
                "completed": sum(t.status == "completed" for t in tasks.values())
                if tasks is not None
                else None,
                "searches": len(searches) if searches is not None else None,
                "nonempty": sum(bool(s.returned_ids) for s in searches)
                if searches is not None
                else None,
                "over_five": sum(len(s.returned_ids) > 5 for s in searches)
                if searches is not None
                else None,
                "over_rounds": rounds > limits["max_rounds"] if rounds is not None else None,
                "model_calls": u.get("model_calls"),
                "judge_calls": e.semantic_calls,
                "shared_model_calls": u["shared_model_calls"],
                "input_tokens": None if missing else u.get("input_tokens"),
                "output_tokens": None if missing else u.get("output_tokens"),
                "unknown_usage": missing
                or u["shared_model_calls"] is None
                or u["shared_model_calls_without_usage"] != 0,
                "seconds": e.elapsed_seconds,
                "trajectory_status": trajectory_status,
                "trajectory": [
                    [x.event_id, x.node, x.event_type, round(x.duration_ms, 2)] for x in events
                ],
            }
        )
    if file_hash(root / "manifest.json") != fingerprint:
        raise ValueError("评测清单在读取期间发生变化")
    return {
        **compare(rows, archive.paper_groups, plan["repeats"], plan["seed"]),
        "batch": plan,
        "task_limits": {
            name: sorted({budget[name] for budget in config.task_budgets.values()})
            for name in sorted(BUDGET_KEYS)
        },
        "status": status,
        "model": manifest["model"],
        "labels": manifest["label_statuses"],
        "review_packets": len(packets),
        "manifest_sha256": fingerprint,
    }


def historical(root: Path, models: Path | None) -> Row:
    data, trials, hashes = load_archive(root)
    result: Row = {"hashes": hashes, "model": "deepseek-flash", "source_version": "phase4-v1"}
    hashes["runs"] = digest_json(
        [[file_hash(t.directory / name) for name in INPUTS] for t in trials]
    )
    if models:
        replay = experiment(data["main"], trials, models)
        results = {}
        for policy in ("F", "B0"):
            by_mode = {}
            complete = {}
            for mode in MODES:
                part = [r for r in replay if r["strategy"] == policy and r["mode"] == mode]
                by_mode[mode] = {
                    k: sum(r[k] for r in part)
                    for k in ("queries", "hits", "targets", "covered", "required", "complete")
                }
                by_mode[mode].update(
                    {k: fmean(r[k] for r in part) for k in ("mrr", "ndcg", "recall")}
                )
                complete[mode] = {(r["task"], 1): r["complete"] for r in part}
            groups = dict(
                zip(
                    (t.id for t in data["main"].tasks),
                    paper_groups(data["main"], data["main"].tasks),
                    strict=True,
                )
            )
            results[policy] = {
                "modes": by_mode,
                "rerank_vs_rrf": paired_success(
                    complete["rrf"], complete["rerank"], SEED, groups
                ).model_dump(),
            }
        result["replay"] = {
            "profile": profile("rerank"),
            "results": results,
            "rows": replay,
            "packages": {p: version(p) for p in ("onnxruntime", "tokenizers", "numpy")},
        }
    for group, ds in data.items():
        subset = [t for t in trials if t.group == group]
        labels = ds.labels()
        rows = [rescore(t, ds, labels[t.task.id]) for t in subset]
        tasks = [t for t in ds.tasks if t.id in {r["task"] for r in rows}]
        groups = dict(zip((t.id for t in tasks), paper_groups(ds, tasks), strict=True))
        result[group] = compare(rows, groups, 1, SEED)
        result[group]["dataset"] = ds.manifest.model_dump()
    return result


def report_context(seed: int) -> Row:
    """Describe the analysis code. Do not imply this was the agent's generating revision."""
    files = [
        *sorted((ROOT / "src/researchos").rglob("*.py")),
        *(ROOT / "tests" / f"test_{s}.py" for s in SCENARIOS),
        *sorted((ROOT / "benchmarks").glob("*.py")),
        ROOT / "benchmarks/agent_protocol.json",
        ROOT / "benchmarks/agent_report.html",
        ROOT / "fixtures/synthetic/corpus.json",
    ]
    return {
        "schema": "researchos-agent-v1",
        "scoring": SCORING_VERSION,
        "seed": seed,
        "python": sys.version.split()[0],
        "uv_lock": file_hash(ROOT / "uv.lock"),
        "code_sha256": digest_json({p.relative_to(ROOT).as_posix(): file_hash(p) for p in files}),
    }


def render_html(data: Row) -> str:
    template = Path(__file__).with_name("agent_report.html").read_text(encoding="utf-8")
    if template.count("__RESULTS__") != 1:
        raise ValueError("报告模板需要唯一的数据插槽")
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
    return template.replace("__RESULTS__", payload)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live-run", type=Path, help="只读核对已完成的真实批次")
    parser.add_argument("--legacy-root", type=Path, help="另列本机四组历史归档的重评")
    parser.add_argument("--models", type=Path, help="使用本机 E5 和 mMARCO 重放历史 F、B0")
    parser.add_argument("--out-dir", type=Path, default=Path("runs/agent-benchmark"))
    parser.add_argument("--scenario-repeats", type=int, choices=range(1, 6), default=3)
    args = parser.parse_args()
    if args.models and not args.legacy_root:
        parser.error("--models 只用于 --legacy-root 的离线重放")
    data = report_context(SEED)
    if args.live_run:
        data["live"] = live(args.live_run)
    if args.legacy_root:
        data["history"] = historical(args.legacy_root, args.models)
    data["offline"] = scenarios(args.scenario_repeats)
    folder = output_directory(args.out_dir, "benchmark")
    write_json(folder / "results.json", data)
    write_text(folder / "index.html", render_html(data))
    print(folder)
    return int(any(not r["passed"] for r in data["offline"]["trials"]))


if __name__ == "__main__":
    raise SystemExit(main())
