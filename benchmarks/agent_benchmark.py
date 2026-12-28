"""Compare complete ResearchOS batches locally. This command cannot launch model calls."""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from importlib.metadata import version
from math import comb
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from agent_archive import INPUTS, Row, load_archive, rescore
from agent_replay import MODES, experiment
from probe_context import CASES, ROOT

from researchos.contracts import Event, TaskResult
from researchos.evaluation.artifacts import output_directory
from researchos.evaluation.batch import digest_json, group_index, read_plan
from researchos.evaluation.dataset import file_hash
from researchos.evaluation.diagnostics import Diagnostic
from researchos.evaluation.pairing import paired_success, paper_groups, percentile
from researchos.evaluation.progress import batch_status
from researchos.evaluation.quality import checked_run_ids, load_review_archive
from researchos.evaluation.scoring import SCORING_VERSION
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
    "shared_model_calls",
    "input_tokens",
    "output_tokens",
    "over_rounds",
    "over_five",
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
        or n < 1
        or len(outcomes) != n * len(questions)
        or any(type(v) is not bool or not 1 <= i <= n for (_, i), v in outcomes.items())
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
    stats.update(
        attempts=len(rows),
        repeats=repeats,
        p50=percentile(times, 0.5),
        p95=percentile(times, 0.95),
        reliability=reliability(outcomes, repeats),
        failures=Counter(f for r in rows for f in r["failures"]),
        complete=sum(r["retrieved"] == r["required"] for r in rows),
    )
    for category in ("fact_check", "synthesis"):
        group = [r for r in rows if r["category"] == category]
        stats[category] = [sum(r["strict"] for r in group), len(group)]
    return stats


def compare(rows: list[Row], groups: dict[str, int] | None, repeats: int, seed: int) -> Row:
    board = {}
    outcomes = {}
    for name in sorted({r["strategy"] for r in rows}):
        part = [r for r in rows if r["strategy"] == name]
        board[name] = aggregate(part, repeats)
        outcomes[name] = {(r["task"], r["repeat"]): r["strict"] for r in part}
    pairs = {}
    if "F" in outcomes:
        for name, scores in outcomes.items():
            if name != "F":
                pairs[name] = paired_success(scores, outcomes["F"], seed, groups).model_dump()
    return {"board": board, "pairs": pairs, "rows": rows}


def live(root: Path) -> Row:
    manifest, entries, _ = load_review_archive(root)
    plan = read_plan(root / "batch.json")
    status = batch_status(root)
    if (
        plan["scoring_version"] != SCORING_VERSION
        or status["scored"] != plan["attempts"]
        or len(entries) != plan["attempts"]
        or len(checked_run_ids(entries)) != len(entries)
    ):
        raise ValueError("需要完整、具有唯一运行编号的现行批次")
    groups = group_index(plan, list(dict.fromkeys(e.task_id for e in entries)))
    diagnostics = read_rows(root / "retrieval.jsonl", Diagnostic)
    rows = []
    for e, d in zip(entries, diagnostics, strict=True):
        if (e.task_id, e.strategy, e.repeat) != (
            d.task_id,
            d.strategy,
            d.repeat,
        ) or e.usage != d.usage:
            raise ValueError("检索记录与评分不匹配")
        u = e.usage
        events: tuple[Event, ...] = ()
        tasks = None
        if e.trace:
            path = (root / e.trace).resolve()
            if not path.is_relative_to((root / "tasks").resolve()) or path.name != "events.jsonl":
                raise ValueError("运行轨迹路径无效")
            events = read_rows(path, Event)
            if any(x.run_id != path.parent.name for x in events):
                raise ValueError("运行轨迹编号无效")
            task_file = path.with_name("task_results.json")
            if task_file.is_file():
                tasks = [
                    TaskResult.model_validate(x)
                    for x in json.loads(task_file.read_bytes()).values()
                ]
        searches = d.trace.searches if d.trace and d.trace.complete_ranking else None
        limits = manifest["task_budgets"][e.task_id]
        missing = bool(
            u.get("model_calls_without_usage")
            or u.get("unknown_operations")
            or u.get("model_calls") is None
            or u.get("input_tokens") is None
            or u.get("output_tokens") is None
        )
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
                "retrieved": len(e.retrieved),
                "valid": e.citation_valid,
                "citations": e.citation_total,
                "supported": e.rule_supported,
                "judged": e.rule_judged,
                "executed": e.executed,
                "new_evidence": e.added_evidence,
                "gained": len(set(e.retrieved) - set(e.initial_retrieved)) if e.executed else 0,
                "errors": "状态错误" in e.failures,
                "planned": len(tasks) if tasks is not None else None,
                "completed": sum(t.status == "completed" for t in tasks)
                if tasks is not None
                else None,
                "searches": len(searches) if searches is not None else None,
                "nonempty": sum(bool(s.returned_ids) for s in searches)
                if searches is not None
                else None,
                "over_five": sum(len(s.returned_ids) > 5 for s in searches)
                if searches is not None
                else None,
                "over_rounds": u["rounds"] > limits["max_rounds"] if "rounds" in u else None,
                "model_calls": u.get("model_calls"),
                "shared_model_calls": u.get("shared_model_calls", 0),
                "input_tokens": None if missing else u.get("input_tokens"),
                "output_tokens": None if missing else u.get("output_tokens"),
                "unknown_usage": missing,
                "seconds": e.elapsed_seconds,
                "trajectory": [
                    [x.event_id, x.node, x.event_type, round(x.duration_ms, 2)] for x in events
                ],
            }
        )
    if set(plan["strategies"]) != {r["strategy"] for r in rows}:
        raise ValueError("策略范围不匹配")
    return {
        **compare(rows, groups, plan["repeats"], plan["seed"]),
        "batch": plan,
        "status": status,
        "model": manifest["model"],
        "labels": manifest["label_statuses"],
        "review_packets": manifest["review_packets"],
        "manifest_sha256": file_hash(root / "manifest.json"),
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
    data: Row = {
        "schema": "researchos-agent-v1",
        "scoring": SCORING_VERSION,
        "seed": SEED,
        "python": sys.version.split()[0],
        "uv_lock": file_hash(ROOT / "uv.lock"),
    }
    if args.live_run:
        data["live"] = live(args.live_run)
    if args.legacy_root:
        data["history"] = historical(args.legacy_root, args.models)
    data["offline"] = scenarios(args.scenario_repeats)
    files = [
        *sorted((ROOT / "src/researchos").rglob("*.py")),
        *(ROOT / "tests" / f"test_{s}.py" for s in SCENARIOS),
        *sorted((ROOT / "benchmarks").glob("agent_*.*")),
        ROOT / "fixtures/synthetic/corpus.json",
    ]
    data["code_sha256"] = digest_json({p.relative_to(ROOT).as_posix(): file_hash(p) for p in files})
    folder = output_directory(args.out_dir, "benchmark")
    write_json(folder / "results.json", data)
    template = Path(__file__).with_name("agent_report.html").read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
    write_text(folder / "index.html", template.replace("__RESULTS__", payload))
    print(folder)
    return int(any(not r["passed"] for r in data["offline"]["trials"]))


if __name__ == "__main__":
    raise SystemExit(main())
