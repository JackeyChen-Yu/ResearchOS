"""Compare B0, paired scheduling with saved plans, and two-turn experience reuse."""

import argparse
import json
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path
from random import Random
from time import monotonic
from typing import Literal

import httpx
from pydantic import TypeAdapter

from researchos.config import Settings, load_settings
from researchos.contracts import Plan, Strategy
from researchos.evaluation.batch import check_frozen_inputs
from researchos.evaluation.dataset import FrozenDataset, PublicTask
from researchos.evaluation.formal import requires_review
from researchos.evaluation.judge import stratify
from researchos.evaluation.quality import Attempt, export_quality, public_request, score
from researchos.evaluation.scoring import load_usage
from researchos.persistence.run import RunStore
from researchos.providers.strategies import fixed_query
from researchos.service import Run, execute, redactor_for
from researchos.storage import write_json, write_text

SEED = 2026
APPROVED_LIMIT = 662
PREFIX = "Answer in English with citations to the supplied passages. "
type Suite = Literal["b0", "schedule", "memory"]


def run_candidate(
    dataset: FrozenDataset,
    task: PublicTask,
    strategy: Strategy,
    parent: Path,
    settings: Settings,
    *,
    initial_plan: Plan | None = None,
    remember: bool = False,
) -> Attempt:
    started = monotonic()
    run: Run | None = None
    error = None
    request = public_request(task, strategy, "live").model_copy(update={"remember": remember})
    try:
        with httpx.Client(follow_redirects=False, trust_env=False) as http:
            run = execute(
                request,
                parent,
                corpus=dataset.corpus_for(task),
                settings=settings,
                client=http,
                initial_plan=initial_plan,
            )
        if run.report is None:
            error = "意外暂停"
    except Exception as exc:
        error = type(exc).__name__
    directory = (
        run.directory if run else next(iter(parent.iterdir()), None) if parent.is_dir() else None
    )
    return Attempt(task, strategy, 1, directory, monotonic() - started, error)


def model_calls(attempt: Attempt) -> int | None:
    if attempt.directory is None:
        return 0
    usage = attempt.directory / "usage.json"
    if usage.is_file():
        value = load_usage(usage).get("model_calls")
        return value if isinstance(value, int) else None
    with closing(RunStore(attempt.directory / "run.sqlite3")) as store:
        value = store.usage().get("model_calls")
        return value if isinstance(value, int) else None


def export(
    output: Path,
    dataset: FrozenDataset,
    rows: Sequence[Attempt],
    strategies: Sequence[Strategy],
    model: str,
) -> None:
    tasks = tuple({row.task.id: row.task for row in rows}.values())
    sample = stratify(tasks, SEED)
    labels = dataset.labels()
    entries, packets = [], []
    for row in sorted(rows, key=lambda item: (item.task.id, item.strategy)):
        entry, packet = score(row, dataset, labels[row.task.id], output, sample, SEED, judge=False)
        entries.append(entry)
        if packet:
            packets.append(packet)
    Random(SEED).shuffle(packets)
    export_quality(
        output,
        dataset,
        entries,
        packets,
        suite="frozen",
        mode="live",
        seed=SEED,
        repeats=1,
        strategies=strategies,
        human=(),
        model=model,
        task_budgets={
            task.id: task.model_dump(
                include={"max_tools", "max_models", "max_rounds", "max_tokens", "max_seconds"}
            )
            for task in tasks
        },
    )
    # The generic per-case CLI does not replay plans or prepare memory.
    failures = output / "failures.md"
    lines = [
        line
        for line in failures.read_text(encoding="utf-8").splitlines()
        if not line.startswith("- 复现预算预览 ")
    ]
    lines.insert(2, "复验使用 `benchmarks/run_qasper_extensions.py` 和归档的三套实验输入。")
    write_text(failures, "\n".join(lines) + "\n")


def frozen_hint_count(attempt: Attempt) -> int | None:
    if attempt.directory is None:
        return None
    with closing(RunStore(attempt.directory / "run.sqlite3")) as store:
        raw = store.get("memory_hints")
    return len(json.loads(raw)) if raw else None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--qasper", type=Path, required=True)
    parser.add_argument("--schedule", type=Path, required=True)
    parser.add_argument("--memory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--allow-paid", action="store_true")
    args = parser.parse_args(argv)
    main_set = FrozenDataset.load(args.qasper)
    schedule = FrozenDataset.load(args.schedule)
    memory = FrozenDataset.load(args.memory)
    if args.allow_paid and any(requires_review(d) for d in (main_set, schedule, memory)):
        parser.error("独立留出集不用于旧版扩展实验，请通过带复核凭据的 eval 入口运行")
    plans = TypeAdapter(dict[str, Plan]).validate_json(
        (args.schedule / "initial_plans.json").read_bytes()
    )
    if (
        set(plans) != {task.id for task in schedule.tasks}
        or {task.id: (task.question, task.corpus_id) for task in main_set.tasks}
        != {task.id: (task.question, task.corpus_id) for task in schedule.tasks}
        or schedule.corpora != main_set.corpora
        or schedule.labels() != main_set.labels()
        or any(not task.question.startswith(PREFIX) for task in main_set.tasks)
    ):
        parser.error("调度计划、原题或冻结语料与主实验不一致")
    first_tasks = tuple(task for task in memory.tasks if task.id.endswith("-t1"))
    second_tasks = {task.topic_group: task for task in memory.tasks if task.id.endswith("-t2")}
    if (
        len(memory.tasks) != 12
        or len(first_tasks) != 6
        or len(second_tasks) != 6
        or {task.topic_group for task in first_tasks} != set(second_tasks)
    ):
        parser.error("记忆实验需要六组一一对应的双轮问题")
    bounds = {
        "b0": sum(task.max_models for task in main_set.tasks),
        "schedule": 2 * sum(task.max_models for task in schedule.tasks),
        "memory": sum(
            task.max_models + 2 * second_tasks[task.topic_group].max_models for task in first_tasks
        ),
    }
    budget = sum(bounds.values())
    if budget > APPROVED_LIMIT:
        parser.error(f"模型请求预算超过 {APPROVED_LIMIT} 次上限")
    settings = (
        None
        if args.dry_run
        else load_settings().model_copy(update={"enable_long_term_memory": False})
    )
    try:
        # The schedule and main suite have identical questions and corpora by construction.
        for data in (main_set, memory):
            check_frozen_inputs(data, data.tasks, settings)
        safe = redactor_for(settings)
        for plan in plans.values():
            content = plan.model_dump(mode="json")
            if safe.value(content) != content:
                raise ValueError("脱敏会改变冻结调度计划，请核对后重新预览")
    except ValueError as exc:
        parser.error(str(exc))
    if args.dry_run:
        print(
            json.dumps(
                {"max_model_requests": budget, "by_suite": bounds, "external_paper_requests": 0}
            )
        )
        return
    if settings is None:
        parser.error("缺少模型配置")
    settings.check_mode("live")
    output = args.output.resolve()
    output.mkdir(parents=True)
    for suite in bounds:
        (output / suite).mkdir()

    def b0(task: PublicTask) -> tuple[Suite, tuple[Attempt, ...]]:
        raw = task.question.removeprefix(PREFIX)
        plan = Plan(version=1, tasks=(fixed_query(raw),))
        attempt = run_candidate(
            main_set,
            task,
            "B0",
            output / "b0/tasks" / task.id,
            settings,
            initial_plan=plan,
        )
        return "b0", (attempt,)

    def scheduling(task: PublicTask, index: int) -> tuple[Suite, tuple[Attempt, ...]]:
        order: tuple[Strategy, ...] = ("F", "A2") if index % 2 == 0 else ("A2", "F")
        return "schedule", tuple(
            run_candidate(
                schedule,
                task,
                strategy,
                output / "schedule/tasks" / task.id / strategy,
                settings,
                initial_plan=plans[task.id],
            )
            for strategy in order
        )

    def memory_pair(first: PublicTask, index: int) -> tuple[Suite, tuple[Attempt, ...]]:
        second = second_tasks[first.topic_group]
        root = output / "memory/tasks" / first.corpus_id
        profile = settings.model_copy(
            update={"enable_long_term_memory": True, "researchos_data_dir": root / "profile"}
        )
        initial = run_candidate(memory, first, "F", root / "first", profile, remember=True)
        order: tuple[Strategy, ...] = ("F", "A3") if index % 2 == 0 else ("A3", "F")
        arms = tuple(
            run_candidate(memory, second, strategy, root / strategy, profile) for strategy in order
        )
        return "memory", (initial, *arms)

    rows: dict[Suite, list[Attempt]] = {"b0": [], "schedule": [], "memory": []}
    with ThreadPoolExecutor(max_workers=6) as pool:
        candidates = [
            *(pool.submit(b0, t) for t in main_set.tasks),
            *(pool.submit(scheduling, t, i) for i, t in enumerate(schedule.tasks)),
            *(pool.submit(memory_pair, t, i) for i, t in enumerate(first_tasks)),
        ]
        for future in as_completed(candidates):
            suite, attempts = future.result()
            rows[suite].extend(attempts)
            print(
                f"{sum(map(len, rows.values()))}/78 {suite} {attempts[0].task.id} "
                f"{[attempt.error or 'report' for attempt in attempts]}",
                flush=True,
            )

    export(output / "b0", main_set, rows["b0"], ("B0",), settings.llm_model)
    export(output / "schedule", schedule, rows["schedule"], ("F", "A2"), settings.llm_model)
    export(
        output / "memory",
        memory,
        [row for row in rows["memory"] if row.task.id.endswith("-t2")],
        ("F", "A3"),
        settings.llm_model,
    )
    write_json(
        output / "memory" / "memory_hints.json",
        [
            {
                "task": a.task.id,
                "strategy": a.strategy,
                "hints_passed": frozen_hint_count(a),
                "run": str(a.directory.relative_to(output)) if a.directory else None,
            }
            for a in rows["memory"]
        ],
    )
    counters = [model_calls(a) for suite_rows in rows.values() for a in suite_rows]
    write_json(
        output / "usage.json",
        {
            "budget": budget,
            "requests": sum(value for value in counters if value is not None),
            "unknown_run_counts": counters.count(None),
            "attempts": len(counters),
            "warmup_requests": sum(
                model_calls(a) or 0 for a in rows["memory"] if a.task.id.endswith("-t1")
            ),
        },
    )
    print(output, flush=True)


if __name__ == "__main__":
    main()
