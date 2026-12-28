"""Read the four archived QASPER experiments without accessing a provider or a run DB."""

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from build_qasper_holdout import LEGACY_SHA256

from researchos.contracts import Event, Plan, Report, Request, TaskResult
from researchos.evaluation.dataset import (
    DatasetManifest,
    FrozenDataset,
    Label,
    PublicTask,
    file_hash,
)
from researchos.evaluation.quality import Result, checked_run_ids
from researchos.evaluation.scoring import CitationAudit, grade, load_usage
from researchos.storage import read_rows

type Row = dict[str, Any]
BUDGET = {"max_tools", "max_rounds", "max_models", "max_tokens", "max_seconds"}
EXPERIMENTS = (
    ("main", "qasper-frozen-m9", "formal-deepseek-m9", ("F", "A1", "B1")),
    ("main", "qasper-frozen-m9", "extensions/b0", ("B0",)),
    ("schedule", "qasper-schedule", "extensions/schedule", ("F", "A2")),
    ("memory", "qasper-memory", "extensions/memory", ("F", "A3")),
)
INPUTS = (
    "manifest.json",
    "request.json",
    "plan_versions.json",
    "task_results.json",
    "events.jsonl",
    "usage.json",
    "report.json",
    "sources.jsonl",
    "snapshots.jsonl",
    "evidence.jsonl",
)


@dataclass(frozen=True)
class Trial:
    group: str
    task: PublicTask
    entry: Result
    directory: Path
    events: tuple[Event, ...]
    usage: Row


def check_manifest(group: str, manifest: DatasetManifest) -> None:
    """Pin the group before FrozenDataset.load opens corpus, question or grader files."""
    expected = dict(LEGACY_SHA256)
    if group == "memory":
        path = Path(__file__).resolve().parents[1] / "examples/phase11/holdout.json"
        expected = json.loads(path.read_bytes())["memory_reconstructed"]["files"]
    elif group == "schedule":
        expected["public.jsonl"] = (
            "b27a410addc513d6149b426f1bcb898a1e3b3768e374354e45d6ec3998dcfd55"
        )
    if (
        group not in ("main", "schedule", "memory")
        or (group == "main" and manifest.version != "qasper-v0.3-extractive-20-m9")
        or manifest.sha256 != expected
    ):
        raise ValueError("只允许指定的历史开发集，禁止混入独立题")


def search_events(trial: Trial) -> list[tuple[Event, Event]]:
    """Pair by call ID in dispatch order, even when parallel searches finish in reverse."""
    started: dict[str, Event] = {}
    finished: dict[str, Event] = {}
    for event in trial.events:
        if event.event_type not in ("tool_started", "tool_finished"):
            continue
        key = event.details.get("call_id")
        if not isinstance(key, str) or not key.strip():
            raise ValueError("检索记录缺少调用编号")
        if event.event_type == "tool_started":
            if key in started:
                raise ValueError("检索调用编号重复")
            started[key] = event
        elif key not in started or key in finished or event.task_id != started[key].task_id:
            raise ValueError("检索记录未逐一对应")
        else:
            finished[key] = event
    calls = trial.usage.get("local_tool_calls")
    if type(calls) is not int or len(started) != calls or started.keys() != finished.keys():
        raise ValueError("检索记录未逐一对应")
    return [(event, finished[key]) for key, event in started.items()]


def load_trial(
    group: str,
    dataset: FrozenDataset,
    task: PublicTask,
    entry: Result,
    folder: Path,
    initial: Row | None,
) -> Trial:
    if not entry.report or not entry.trace:
        raise ValueError("缺少原始报告或轨迹，不能丢弃该尝试")
    directory = (folder / entry.report).resolve().parent
    if (
        not directory.is_relative_to((folder / "tasks").resolve())
        or (folder / entry.report).resolve() != directory / "report.json"
        or (folder / entry.trace).resolve() != directory / "events.jsonl"
        or any((directory / name).is_symlink() for name in INPUTS)
    ):
        raise ValueError("归档路径与运行目录不符")
    meta = json.loads((directory / "manifest.json").read_bytes())
    req = Request.model_validate_json((directory / "request.json").read_bytes())
    if not (
        meta["run_id"] == directory.name
        and meta["model"] == "deepseek-flash"
        and meta["prompt_version"] == "phase2-roles-v1"
        and meta["retrieval"] == "frozen_fixture"
        and req.retrieval == "baseline"
        and req.library_ids is None
        and meta["mode"] == req.mode == "live"
        and meta["dataset_hash"] == dataset.corpus_for(task).fingerprint()
        and meta["strategy"] == req.strategy == entry.strategy
        and task.question == req.question
        and entry.category == task.category
        and task.max_rounds == req.max_rounds
        and task.max_tools == req.max_tools
        and task.max_tokens == req.max_estimated_tokens
        and task.max_models == req.max_model_calls
        and task.max_seconds == req.max_active_seconds
    ):
        raise ValueError("原始任务、模型、语料或预算与清单不符")
    events = read_rows(directory / "events.jsonl", Event)
    usage = load_usage(directory / "usage.json")
    if (
        not events
        or any(e.run_id != directory.name or e.event_id != i for i, e in enumerate(events, 1))
        or usage != entry.usage
        or usage["external_tool_calls"] != 0
        or usage["model_calls_without_usage"]
        or usage["unknown_operations"]
        or any(
            sum(e.usage.get(k, 0) for e in events) != usage[k]
            for k in ("model_calls", "input_tokens", "output_tokens")
        )
        or any(
            e.details.get("model") != meta["model"]
            for e in events
            if e.event_type == "model_finished"
        )
    ):
        raise ValueError("原始事件或用量不完整")
    trial = Trial(group, task, entry, directory, events, usage)
    search_events(trial)
    if (
        initial is not None
        and json.loads((directory / "plan_versions.json").read_bytes())[0] != initial
    ):
        raise ValueError("串并行实验未共享固定首轮计划")
    return trial


def load_archive(root: Path) -> tuple[dict[str, FrozenDataset], list[Trial], Row]:
    pinned: dict[str, DatasetManifest] = {}
    for group, dataset_name, _, _ in EXPERIMENTS:
        if group not in pinned:
            path = root / dataset_name / "manifest.json"
            pinned[group] = DatasetManifest.model_validate_json(path.read_bytes())
            check_manifest(group, pinned[group])
    datasets: dict[str, FrozenDataset] = {}
    trials: list[Trial] = []
    hashes: Row = {}
    for group, dataset_name, archive, strategies in EXPERIMENTS:
        folder = root / archive
        if group not in datasets:
            data = FrozenDataset.load(root / dataset_name)
            if data.manifest != pinned[group]:
                raise ValueError("读取期间历史冻结清单已发生变化")
            datasets[group] = data
        data = datasets[group]
        tasks = {t.id: t for t in data.tasks if group != "memory" or t.id.endswith("-t2")}
        manifest = json.loads((folder / "manifest.json").read_bytes())
        if (
            manifest["version"] != "phase4-v1"
            or manifest["mode"] != "live"
            or manifest["model"] != "deepseek-flash"
            or manifest["seed"] != 2026
            or manifest["dataset"] != data.manifest.model_dump()
            or manifest["repeats"] != 1
            or manifest["strategies"] != list(strategies)
            or manifest["tasks"] != len(tasks)
            or manifest["attempts"] != len(tasks) * len(strategies)
            or manifest["task_budgets"]
            != {k: t.model_dump(include=BUDGET) for k, t in tasks.items()}
        ):
            raise ValueError("批次不完整，或题目、策略、重复号和预算不匹配")
        entries = read_rows(folder / "per_task.jsonl", Result)
        if Counter((r.task_id, r.strategy, r.repeat) for r in entries) != Counter(
            (key, s, 1) for key in tasks for s in strategies
        ):
            raise ValueError("批次尝试与题目、策略或重复号不匹配")
        plans = None
        if group == "schedule":
            plans = json.loads((data.root / "initial_plans.json").read_bytes())
            hashes["initial_plans"] = file_hash(data.root / "initial_plans.json")
        for name in ("manifest.json", "per_task.jsonl"):
            hashes[f"{archive}/{name}"] = file_hash(folder / name)
        for entry in sorted(entries, key=lambda r: (r.task_id, r.strategy)):
            trial = load_trial(
                group,
                data,
                tasks[entry.task_id],
                entry,
                folder,
                plans[entry.task_id] if plans is not None else None,
            )
            trials.append(trial)
    if len(checked_run_ids(t.entry for t in trials)) != len(trials):
        raise ValueError("运行编号不完整")
    return datasets, trials, hashes


def rescore(trial: Trial, dataset: FrozenDataset, label: "Label") -> Row:
    folder, task, entry = trial.directory, trial.task, trial.entry
    plans = [
        Plan.model_validate(p) for p in json.loads((folder / "plan_versions.json").read_bytes())
    ]
    tasks = {
        k: TaskResult.model_validate(v)
        for k, v in json.loads((folder / "task_results.json").read_bytes()).items()
    }
    usage = trial.usage
    if (
        len(plans) != usage["rounds"]
        or set(tasks) != {t.id for p in plans for t in p.tasks}
        or any(k != result.task_id for k, result in tasks.items())
    ):
        raise ValueError("计划、任务结果或轮次不匹配")
    report = Report.model_validate_json((folder / "report.json").read_bytes())
    audit = CitationAudit.load(folder, dataset.corpora[task.corpus_id].documents)
    score = grade(task, label, report, audit, usage)
    tools = [e.details["hits"] for e in trial.events if e.event_type == "tool_finished"]
    if any(not isinstance(h, list) for h in tools):
        raise ValueError("检索结果缺少命中列表")
    counts = [len(h) for h in tools if isinstance(h, list)]
    return {
        "group": trial.group,
        "task": task.id,
        "strategy": entry.strategy,
        "category": task.category,
        "repeat": entry.repeat,
        "legacy": entry.success,
        "strict": score.success,
        "normalized": score.normalized_success,
        "failures": score.failures,
        "budget_ok": score.budget_ok,
        "over_rounds": usage["rounds"] > task.max_rounds,
        "over_five": sum(n > 5 for n in counts),
        "retrieved": len(score.retrieved),
        "matched": len(score.matched),
        "required": score.required,
        "valid": score.citation_valid,
        "citations": score.citation_total,
        "supported": score.citation_supported,
        "judged": score.citation_judged,
        "dropped": report.dropped_claims,
        "completed": sum(t.status == "completed" for t in tasks.values()),
        "planned": len(tasks),
        "nonempty": sum(n > 0 for n in counts),
        "searches": len(counts),
        "rounds": len(plans),
        "model_calls": usage["model_calls"],
        "input_tokens": usage["input_tokens"],
        "output_tokens": usage["output_tokens"],
        "seconds": entry.elapsed_seconds,
        "trajectory": [
            [e.event_id, e.node, e.event_type, round(e.duration_ms, 2)] for e in trial.events
        ],
    }
