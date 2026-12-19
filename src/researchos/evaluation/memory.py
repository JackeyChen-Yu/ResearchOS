import json
import sqlite3
from contextlib import closing
from pathlib import Path
from time import time
from typing import Literal

from researchos.config import Settings
from researchos.contracts import Contract, Request, Strategy
from researchos.evaluation.artifacts import VERSION, Metric, write_metrics
from researchos.evaluation.mechanisms import smoke
from researchos.persistence.memory import Scope
from researchos.service import memory_for, run_offline
from researchos.storage import write_json, write_jsonl, write_text
from researchos.tools.local import LocalCorpus, default_corpus

CASES = (
    "inherit",
    "override",
    "expired",
    "isolated-user",
    "isolated-project",
    "deleted",
    "opt-out",
)
QUESTION = "甲和乙哪个更好？请检查实验条件是否一致。"


class MemoryResult(Contract):
    case: str
    strategy: Strategy
    first_budget: int
    second_budget: int
    first_calls: int
    second_calls: int
    second_status: str
    expected_budget: int
    passed: bool
    first_report: str
    second_report: str
    first_trace: str
    second_trace: str


def memory_comparison(
    output: Path,
    strategies: tuple[Literal["F", "A3"], ...] = ("F", "A3"),
) -> list[MemoryResult]:
    owner = Scope("alice", "study")
    corpus = LocalCorpus.load(default_corpus())
    rows = []
    for case in CASES:
        for strategy in strategies:
            root = output / "tasks" / case / strategy
            initial_settings = Settings(
                _env_file=None,
                enable_long_term_memory=True,
                researchos_data_dir=root / "profile",
            )
            memory = memory_for(initial_settings)
            assert memory
            first = run_offline(
                Request(
                    question=QUESTION,
                    max_tools=6,
                    user_id=owner.user_id,
                    project_id=owner.project_id,
                    strategy=strategy,
                ),
                corpus,
                root / "turn-1",
                settings=initial_settings,
            )
            memory.set_preference(owner, "max_tools", 1)
            if case == "expired":
                with closing(sqlite3.connect(memory.path)) as db, db:
                    db.execute("UPDATE preferences SET expires=?", (time() - 1,))
            elif case == "deleted":
                memory.delete(owner, "max_tools")
            scope = {
                "isolated-user": Scope("bob", owner.project_id),
                "isolated-project": Scope(owner.user_id, "second-study"),
            }.get(case, owner)
            current = initial_settings.model_copy(
                update={"enable_long_term_memory": case != "opt-out"}
            )
            previous = (
                memory.preferences(scope)
                if current.enable_long_term_memory and strategy == "F"
                else {}
            )
            budget = 2 if case == "override" else previous.get("max_tools", 6)
            expected = (
                2 if case == "override" else 1 if case == "inherit" and strategy == "F" else 6
            )
            second = run_offline(
                Request(
                    question=QUESTION,
                    max_tools=budget,
                    user_id=scope.user_id,
                    project_id=scope.project_id,
                    strategy=strategy,
                ),
                corpus,
                root / "turn-2",
                settings=current,
            )
            assert first.report and second.report
            initial_usage = json.loads((first.directory / "usage.json").read_bytes())
            second_usage = json.loads((second.directory / "usage.json").read_bytes())
            rows.append(
                MemoryResult(
                    case=case,
                    strategy=strategy,
                    first_budget=6,
                    second_budget=budget,
                    first_calls=initial_usage["local_tool_calls"],
                    second_calls=second_usage["local_tool_calls"],
                    second_status=second.report.status,
                    expected_budget=expected,
                    passed=budget == expected and second_usage["local_tool_calls"] <= budget,
                    first_report=str((first.directory / "report.md").relative_to(output)),
                    second_report=str((second.directory / "report.md").relative_to(output)),
                    first_trace=str((first.directory / "events.jsonl").relative_to(output)),
                    second_trace=str((second.directory / "events.jsonl").relative_to(output)),
                )
            )
    return rows


def run_memory(output: Path, checkout: Path) -> tuple[int, int]:
    mechanism = output / "mechanisms"
    mechanism.mkdir()
    passed, total, code = smoke(mechanism, checkout, memory_only=True)
    rows = memory_comparison(output)
    write_jsonl(output / "per_task.jsonl", rows)
    write_metrics(
        output / "metrics.csv",
        [
            Metric(
                strategy,
                "Memory Policy Compliance",
                sum(row.passed for row in group) / len(group),
                sum(row.passed for row in group),
                len(group),
                layer="mechanism",
            )
            for strategy in ("F", "A3")
            for group in ([item for item in rows if item.strategy == strategy],)
        ],
    )
    write_text(
        output / "summary.md",
        "# 跨任务记忆专项\n\n"
        f"两轮案例 {len(CASES)} 组，每组用完整方案和 A3 各执行一次。"
        f" 实际验收 {sum(row.passed for row in rows)}/{len(rows)}。\n\n"
        "| 用例 | 策略 | 第二轮预算 | 第二轮检索次数 | 通过 |\n| --- | --- | ---: | ---: | --- |\n"
        + "\n".join(
            f"| {r.case} | {r.strategy} | {r.second_budget} | {r.second_calls} | {r.passed} |"
            for r in rows
        )
        + "\n\n[记忆机制测试](mechanisms/summary.md)\n",
    )
    failures = [row for row in rows if not row.passed]
    write_text(
        output / "failures.md",
        "# 失败\n\n"
        + (
            "\n".join(
                f"- {r.case} · {r.strategy} · 预算 {r.second_budget}，预期 {r.expected_budget}"
                for r in failures
            )
            if failures
            else "两轮对照没有观察到失败。"
        )
        + "\n",
    )
    write_json(
        output / "manifest.json",
        {
            "version": VERSION,
            "mode": "offline",
            "suite": "memory",
            "strategies": ["F", "A3"],
            "paired_scenarios": len(CASES),
            "mechanism_tests": {"passed": passed, "total": total, "exit": code},
            "attempts": len(rows),
            "successful": sum(row.passed for row in rows),
            "real_model_calls": 0,
            "report": "summary.md",
        },
    )
    return len(rows), len(rows) - len(failures) if code == 0 else 0
