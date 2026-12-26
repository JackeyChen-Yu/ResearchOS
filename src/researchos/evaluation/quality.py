import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from contextlib import closing, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from random import Random
from shlex import quote
from statistics import fmean
from time import monotonic
from typing import Literal

import httpx

from researchos.config import Settings
from researchos.contracts import Contract, Event, Report, Request, Strategy
from researchos.evaluation.artifacts import VERSION, Metric, fraction, write_metrics
from researchos.evaluation.dataset import FrozenDataset, Label, PublicTask, read_rows
from researchos.evaluation.judge import HumanReview, judge_packet, stratify
from researchos.evaluation.scoring import (
    CitationAudit,
    Judgment,
    ReviewPacket,
    grade,
    load_usage,
    packet,
)
from researchos.evidence.ledger import digest
from researchos.persistence.run import RunStore
from researchos.service import execute, reserve_run_directory
from researchos.storage import write_json, write_jsonl, write_text

PRIMARY: tuple[Strategy, ...] = ("B0", "B1", "F", "A1")


class Result(Contract):
    task_id: str
    category: str
    strategy: Strategy
    repeat: int
    label_status: str
    success: bool
    matched: tuple[str, ...] = ()
    normalized_matched: tuple[str, ...] = ()
    normalized_success: bool = False
    retrieved: tuple[str, ...] = ()
    initial_retrieved: tuple[str, ...] = ()
    proposed: int = 0
    executed: int = 0
    added_evidence: int = 0
    shared_from: str | None = None
    stop_reason: str | None = None
    required: int
    citation_valid: int = 0
    citation_total: int = 0
    rule_supported: int = 0
    rule_judged: int = 0
    semantic_supported: int = 0
    semantic_judged: int = 0
    semantic_calls: int = 0
    semantic_error: str | None = None
    supported_facts: int = 0
    facts: int = 0
    abstention_expected: bool
    abstained: bool = False
    recovery_triggered: bool = False  # Older live reports included this column.
    elapsed_seconds: float
    timeout: bool = False
    usage: dict[str, object]
    failures: tuple[str, ...] = ()
    report: str | None = None
    trace: str | None = None
    review_id: str | None = None


@dataclass(frozen=True)
class Attempt:
    task: PublicTask
    strategy: Strategy
    repeat: int
    directory: Path | None
    elapsed: float
    error: str | None


def public_request(task: PublicTask, strategy: Strategy, mode: Literal["live"]) -> Request:
    if mode != "live":
        raise ValueError("论文质量评测仅允许真实模型模式")
    return Request(
        question=task.question,
        mode=mode,
        strategy=strategy,
        max_tools=task.max_tools,
        max_rounds=task.max_rounds,
        max_model_calls=task.max_models,
        max_estimated_tokens=task.max_tokens,
        max_active_seconds=task.max_seconds,
        report_language=task.report_language,
    )


def share_first_round(source: Path, target: Path) -> float:
    """Fork the recorded F prefix before any supplemental retrieval or report generation."""
    with closing(RunStore(source / "run.sqlite3")) as original:
        raw = original.get("first_round")
    if not raw:
        raise ValueError("缺少有效的首次审查，无法进行配对")
    prefix = json.loads(raw)
    usage = prefix.pop("usage")
    elapsed = float(prefix.pop("active_seconds"))
    if usage["external_tool_calls"] or prefix["run_id"] != source.name:
        raise ValueError("首轮来源不匹配")
    with closing(RunStore(target / "run.sqlite3")) as branch:
        branch.put(
            "shared_counts",
            {
                "model": usage["model_calls"],
                "local": usage["local_tool_calls"],
                "tokens": usage["token_budget_accounted"],
            },
        )
        branch.put("active_seconds", elapsed)
        branch.put("ledger", prefix.pop("ledger"))
        branch.put("shared_round", prefix)
    return elapsed


def execute_public(
    output: Path,
    dataset: FrozenDataset,
    tasks: Sequence[PublicTask],
    strategies: Sequence[Strategy],
    *,
    repeats: int,
    mode: Literal["live"],
    settings: Settings,
    client: httpx.Client,
) -> list[Attempt]:
    if mode != "live":
        raise ValueError("论文质量评测仅允许真实模型模式")
    settings.check_mode("live")
    attempts = []
    order = sorted(strategies, key=lambda s: s != "F")
    for task in tasks:
        for index in range(1, repeats + 1):
            full: Path | None = None
            for strategy in order:
                started = monotonic()
                parent = output / "tasks" / task.id / strategy / str(index)
                directory = reserve_run_directory(parent)
                error = None
                shared_time = 0.0
                if strategy == "F":
                    full = directory
                try:
                    if strategy == "A1" and full is not None:
                        shared_time = share_first_round(full, directory)
                    run = execute(
                        public_request(task, strategy, mode),
                        parent,
                        corpus=dataset.corpus_for(task),
                        settings=settings,
                        client=client,
                        reserved_directory=directory,
                    )
                    if run.report is None:
                        error = "意外暂停"
                except Exception as exc:
                    error = type(exc).__name__
                    write_json(directory / "error.json", {"type": error})
                attempts.append(
                    Attempt(
                        task,
                        strategy,
                        index,
                        directory,
                        round(monotonic() - started + shared_time, 6),
                        error,
                    )
                )
    return attempts


def recover_usage(directory: Path | None, usage_path: Path | None) -> dict[str, object]:
    try:
        if usage_path and usage_path.is_file():
            return load_usage(usage_path)
        if directory and (db := directory / "run.sqlite3").is_file():
            with closing(RunStore(db)) as store:
                return {**store.usage(), "active_seconds": store.active_seconds()}
    except (ValueError, OSError):
        pass
    return {}


def score(
    attempt: Attempt,
    dataset: FrozenDataset,
    label: Label,
    output: Path,
    sampled: set[str],
    seed: int,
    *,
    judge: bool,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> tuple[Result, ReviewPacket | None]:
    task = attempt.task
    result = Judgment(required=len(label.aspects), failures=("状态错误",))
    report_path = attempt.directory / "report.json" if attempt.directory else None
    event_path = attempt.directory / "events.jsonl" if attempt.directory else None
    proposed = executed = added = 0
    shared_from = None
    usage_path = attempt.directory / "usage.json" if attempt.directory else None
    usage = recover_usage(attempt.directory, usage_path)
    blinded = None
    semantic_supported = semantic_judged = semantic_calls = 0
    semantic_error = None
    report = None
    if not attempt.error and attempt.directory and report_path and report_path.is_file():
        try:
            report = Report.model_validate_json(report_path.read_bytes())
            audit = CitationAudit.load(attempt.directory, dataset.corpora[task.corpus_id].documents)
            result = grade(task, label, report, audit, usage)
            if event_path is not None:
                events = read_rows(event_path, Event)
                extra: set[str] = set()
                for event in events:
                    if event.event_type == "shared_first_round":
                        shared_from = str(event.details["source_run"])
                    if event.event_type == "plan_created" and event.details.get("gap_id"):
                        proposed += 1
                    if event.event_type == "supplement_result":
                        ids = event.details.get("new_evidence_ids")
                        if isinstance(ids, list):
                            extra.update(str(key) for key in ids)
                        if event.details.get("attempts"):
                            executed += 1
                added = len(extra)
                initial = {
                    doc
                    for key in audit.ledger.evidence
                    if key not in extra and (doc := audit.origin(key))
                }
                result.initial_retrieved = tuple(
                    a.id
                    for a in label.aspects
                    if all(initial.intersection(g) for g in a.source_groups)
                )
        except (ValueError, OSError):
            result = Judgment(required=len(label.aspects), failures=("状态错误",))
        else:
            if task.id in sampled:
                identifier = (
                    f"{dataset.manifest.version}:{seed}:{task.id}:"
                    f"{attempt.strategy}:{attempt.repeat}"
                )
                blind_payload = packet("", report, audit)
                identifier += ":" + digest(blind_payload.model_dump_json())
                blinded = blind_payload.model_copy(update={"review_id": digest(identifier)[:20]})
                if judge:
                    assert settings and client
                    directory = output / "judge-traces"
                    directory.mkdir(exist_ok=True)
                    review = judge_packet(
                        blinded, settings, client, directory / f"{blinded.review_id}.jsonl"
                    )
                    semantic_supported, semantic_judged = review.supported, review.judged
                    semantic_calls, semantic_error = review.model_calls, review.error
    return Result(
        task_id=task.id,
        category=task.category,
        strategy=attempt.strategy,
        repeat=attempt.repeat,
        label_status=label.status,
        success=result.success,
        matched=result.matched,
        normalized_matched=result.normalized_matched,
        normalized_success=result.normalized_success,
        retrieved=result.retrieved,
        initial_retrieved=result.initial_retrieved,
        proposed=proposed,
        executed=executed,
        added_evidence=added,
        shared_from=shared_from,
        stop_reason=report.stop_reason if report else None,
        required=result.required,
        citation_valid=result.citation_valid,
        citation_total=result.citation_total,
        rule_supported=result.citation_supported,
        rule_judged=result.citation_judged,
        supported_facts=result.supported_facts,
        facts=result.facts,
        abstention_expected=label.abstention_expected,
        abstained=result.abstained,
        elapsed_seconds=attempt.elapsed,
        timeout=bool(report and report.stop_reason == "time_budget"),
        usage=usage,
        failures=result.failures,
        report=str(report_path.relative_to(output))
        if report_path and report_path.is_file()
        else None,
        trace=str(event_path.relative_to(output)) if event_path and event_path.is_file() else None,
        review_id=blinded.review_id if blinded else None,
        semantic_supported=semantic_supported,
        semantic_judged=semantic_judged,
        semantic_calls=semantic_calls,
        semantic_error=semantic_error,
    ), blinded


def field_sum(items: Sequence[Result], name: str) -> int:
    return sum(int(getattr(item, name)) for item in items)


def percentile(values: Sequence[float], quantile: float) -> float:
    data = sorted(values)
    position = (len(data) - 1) * quantile
    lower, upper = int(position), ceil(position)
    return data[lower] + (data[upper] - data[lower]) * (position - lower)


def aggregate(strategy: Strategy, entries: Sequence[Result]) -> list[Metric]:
    if not entries:
        return []
    count = len(entries)
    supported_per_case: dict[str, list[float]] = defaultdict(list)
    for row in entries:
        supported_per_case[row.task_id].append(len(row.matched) / row.required)
    metrics = [
        Metric(
            strategy,
            "Supported Aspect Coverage",
            fmean(fmean(group) for group in supported_per_case.values()),
            samples=len(supported_per_case),
        )
    ]
    for name, numerator, denominator, layer in (
        ("Task Success Rate", sum(row.success for row in entries), count, "rule"),
        (
            "Normalized Success Rate",
            sum(row.normalized_success for row in entries),
            count,
            "normalized",
        ),
        (
            "All Required Evidence Retrieved",
            sum(row.required > 0 and len(row.retrieved) == row.required for row in entries),
            count,
            "retrieval",
        ),
        (
            "Supplement Execution",
            field_sum(entries, "executed"),
            field_sum(entries, "proposed"),
            "retrieval",
        ),
        (
            "Supplement Evidence Gain",
            sum(len(row.retrieved) > len(row.initial_retrieved) for row in entries),
            sum(bool(row.executed) for row in entries),
            "retrieval",
        ),
        (
            "Citation Validity",
            field_sum(entries, "citation_valid"),
            field_sum(entries, "citation_total"),
            "integrity",
        ),
        (
            "Citation Support Precision",
            field_sum(entries, "rule_supported"),
            field_sum(entries, "rule_judged"),
            "rule",
        ),
        (
            "Citation Support Precision",
            field_sum(entries, "semantic_supported"),
            field_sum(entries, "semantic_judged"),
            "semantic",
        ),
        (
            "Rule Pair Review Fraction",
            field_sum(entries, "rule_judged"),
            field_sum(entries, "citation_total"),
            "rule",
        ),
        (
            "Semantic Pair Review Fraction",
            field_sum(entries, "semantic_judged"),
            field_sum(entries, "citation_total"),
            "semantic",
        ),
        (
            "Fact Coverage",
            field_sum(entries, "supported_facts"),
            field_sum(entries, "facts"),
            "rule",
        ),
        (
            "Abstention Accuracy",
            sum(row.abstained and row.success and row.abstention_expected for row in entries),
            sum(row.abstention_expected for row in entries),
            "rule",
        ),
        ("Timeout Rate", sum(row.timeout for row in entries), count, "operations"),
        ("Abstention Rate", sum(row.abstained for row in entries), count, "rule"),
    ):
        if name == "Semantic Pair Review Fraction" and not any(e.semantic_calls for e in entries):
            denominator = 0
        metrics.append(
            Metric(
                strategy,
                name,
                fraction(numerator, denominator),
                numerator,
                denominator,
                layer=layer,
            )
        )
    metrics.extend(
        (
            Metric(strategy, "Facts", field_sum(entries, "facts"), layer="rule"),
            Metric(
                strategy,
                "P50 Seconds",
                percentile([row.elapsed_seconds for row in entries], 0.5),
                layer="operations",
            ),
            Metric(
                strategy,
                "P95 Seconds",
                percentile([row.elapsed_seconds for row in entries], 0.95),
                layer="operations",
            ),
            Metric(
                strategy,
                "Semantic Judge Calls",
                field_sum(entries, "semantic_calls"),
                layer="semantic",
            ),
        )
    )
    for label, key in (
        ("Local Retrievals", "local_tool_calls"),
        ("External Attempts", "external_tool_calls"),
        ("Model Requests", "model_calls"),
        ("Shared Model Requests", "shared_model_calls"),
        ("Shared Retrievals", "shared_local_tool_calls"),
        ("Input Tokens", "input_tokens"),
        ("Output Tokens", "output_tokens"),
        ("Known Cost", "cost"),
    ):
        available = [v for row in entries if isinstance(v := row.usage.get(key), (int, float))]
        metrics.append(
            Metric(
                strategy,
                label,
                sum(available) if available else None,
                samples=len(available),
                layer="operations",
            )
        )
        metrics.append(
            Metric(strategy, f"{label} Unknown Runs", count - len(available), layer="operations")
        )
    known = [float(v) for row in entries if isinstance(v := row.usage.get("cost"), (int, float))]
    successes = sum(row.success for row in entries)
    cost = sum(known) if len(known) == count else None
    metrics.append(
        Metric(
            strategy,
            "Cost per Success",
            cost / successes if successes and cost is not None else None,
            samples=successes,
            layer="operations",
        )
    )
    return metrics


class PairDelta(Contract):
    baseline: Strategy
    paired_tasks: int
    success_delta_pp: float
    bootstrap_95_pp: tuple[float, float] | None = None


def paired(entries: Sequence[Result], strategies: Sequence[Strategy], seed: int) -> list[PairDelta]:
    samples: dict[Strategy, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for entry in entries:
        samples[entry.strategy][entry.task_id].append(float(entry.success))
    pairs = []
    for strategy in strategies:
        if strategy == "F":
            continue
        keys = sorted(samples["F"].keys() & samples[strategy].keys())
        if not keys:
            continue
        differences = [fmean(samples["F"][key]) - fmean(samples[strategy][key]) for key in keys]
        interval = None
        if len(keys) >= 20:
            random = Random(seed)
            draws = [fmean(random.choices(differences, k=len(differences))) for _ in range(2000)]
            interval = (100 * percentile(draws, 0.025), 100 * percentile(draws, 0.975))
        pairs.append(
            PairDelta(
                baseline=strategy,
                paired_tasks=len(keys),
                success_delta_pp=100 * fmean(differences),
                bootstrap_95_pp=interval,
            )
        )
    return pairs


def display(value: int | float | None, percent: bool = False) -> str:
    if value is None:
        return "N/A"
    if percent:
        return f"{value:.1%}"
    return str(value) if isinstance(value, int) else f"{value:.4f}"


def failure_reason(reason: str) -> str:
    return {
        "超预算或缺少用量": "检查调度前的预算预留和用量导出。",
        "引用无法定位": "复核快照哈希与引用字符区间。",
        "模型写作失败": "检查报告生成时的模型响应、输出长度和剩余额度。",
        "检索缺失": "使用限定任务集、环境或预算的定向查询。",
        "综合不足": "将有充分证据的定量比较明确写入摘要。",
        "必答点缺失或引用不支撑": "核对所问条件，并将相应事实绑定到可定位的原文。",
        "结论越界": "在当前试验边界内表述结果，保留不确定性。",
        "状态错误": "查看该运行的事件和失败状态，在相同预算下复现。",
    }.get(reason, "查看实际报告中的证据和局限。")


def compare_human(
    entries: Sequence[Result], packets: Sequence[ReviewPacket], human: Sequence[HumanReview]
) -> tuple[int, int]:
    decisions = {item.review_id: item.success for item in human}
    if len(decisions) != len(human) or not decisions.keys() <= {item.review_id for item in packets}:
        raise ValueError("人工复核 ID 重复或不在本次盲审样本中")
    checked = [row for row in entries if row.review_id in decisions]
    return len(checked), sum(row.success != decisions[row.review_id or ""] for row in checked)


def review_existing(previous: Path, human_file: Path) -> dict[str, object]:
    manifest = json.loads((previous / "manifest.json").read_bytes())
    if (
        manifest.get("mode") != "live"
        or manifest.get("dataset", {}).get("provenance") != "published_papers"
    ):
        raise ValueError("复核仅支持真实论文的模型评测归档")
    entries = read_rows(previous / "per_task.jsonl", Result)
    packets = read_rows(previous / "review_packets.jsonl", ReviewPacket)
    checked, disagreements = compare_human(entries, packets, read_rows(human_file, HumanReview))
    return {
        "reviewed": checked,
        "packets": len(packets),
        "rule_disagreements": disagreements if checked else None,
        "real_model_calls": 0,
    }


def export_quality(
    output: Path,
    dataset: FrozenDataset,
    entries: Sequence[Result],
    packets: Sequence[ReviewPacket],
    *,
    suite: str,
    mode: str,
    seed: int,
    repeats: int,
    strategies: Sequence[Strategy],
    human: Sequence[HumanReview],
    model: str | None,
    task_budgets: Mapping[str, dict[str, object]],
) -> None:
    metrics = [
        item
        for strategy in strategies
        for item in aggregate(
            strategy, tuple(entry for entry in entries if entry.strategy == strategy)
        )
    ]
    deltas = paired(entries, strategies, seed)
    write_jsonl(output / "per_task.jsonl", entries)
    write_jsonl(output / "review_packets.jsonl", packets)
    write_metrics(output / "metrics.csv", metrics)
    checked, disagreements = compare_human(entries, packets, human)
    cases = len({row.task_id for row in entries})
    lines = [
        "# 冻结语料评测",
        "",
        f"模式 {mode} · 数据 {dataset.manifest.version} · {cases} 道题 · {len(entries)} 次尝试",
        "",
        "使用真实模型和已发布论文的固定段落。严格通过与归一化匹配分别记录，均为规则自动估计。",
        f"人工复核 {checked}/{len(packets)} 份报告，与规则判断分歧 "
        f"{disagreements if checked else 'N/A'}。",
        "",
        "配对时 A1 复用 F 的真实首轮计划、原文与审查。共享部分占用逻辑预算，仅首次计入用量。"
        "耗时包含共享前缀。补检增益指至少新增一个所需证据组的任务数。",
        "",
        "| 方案 | 严格通过 | 归一化通过 | 找齐证据 | 必答点宏覆盖 | 引用可定位 | "
        "补检执行/计划 | 补检增益 | 新增模型请求 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for strategy in strategies:
        by_name = {metric.name: metric for metric in metrics if metric.strategy == strategy}
        success = by_name["Task Success Rate"]
        supplemental = by_name["Supplement Execution"]
        lines.append(
            f"| {strategy} | {success.numerator}/{success.denominator} | "
            f"{by_name['Normalized Success Rate'].numerator}/{success.denominator} | "
            f"{by_name['All Required Evidence Retrieved'].numerator}/{success.denominator} | "
            f"{display(by_name['Supported Aspect Coverage'].value, True)} | "
            f"{display(by_name['Citation Validity'].value, True)} | "
            f"{supplemental.numerator}/{supplemental.denominator} | "
            f"{by_name['Supplement Evidence Gain'].numerator} | "
            f"{display(by_name['Model Requests'].value)} |"
        )
    lines.extend(
        ("", "## 分题型成功次数", "", "| 题型 | 方案 | 成功 / 尝试 |", "| --- | --- | --- |")
    )
    for category in sorted({row.category for row in entries}):
        for strategy in strategies:
            group = [
                row for row in entries if row.category == category and row.strategy == strategy
            ]
            count = sum(row.success for row in group)
            lines.append(f"| {category} | {strategy} | {count}/{len(group)} |")
    if deltas:
        lines += [
            "",
            "## 同题配对成功率",
            "",
            "| 对照 | F − 对照（百分点） | 同题数 | 95% 配对 bootstrap 区间 |",
            "| --- | ---: | ---: | --- |",
        ]
        for delta in deltas:
            interval = delta.bootstrap_95_pp
            shown = ", ".join(f"{v:.2f}" for v in interval) if interval else "N/A"
            lines.append(
                f"| {delta.baseline} | {delta.success_delta_pp:.2f} | "
                f"{delta.paired_tasks} | {shown} |"
            )
    lines.extend(
        (
            "",
            "用量、分母和未知值见 [指标明细](metrics.csv)。"
            "逐题证据及日志见 [运行记录](per_task.jsonl)。",
        )
    )
    write_text(output / "summary.md", "\n".join(lines) + "\n")
    failures = [entry for entry in entries if not entry.success]
    counts = Counter(reason for row in failures for reason in row.failures)
    failure_lines = ["# 实际失败", "", f"失败 {len(failures)} 次，尝试 {len(entries)} 次。", ""]
    failure_lines.extend(f"- {key} · {count}" for key, count in sorted(counts.items()))
    # Prefer examples of different observed failure categories.
    examples = list(
        {
            reason: next(row for row in failures if reason in row.failures)
            for reason in sorted(counts)
        }.values()
    )
    examples = list({(row.task_id, row.strategy, row.repeat): row for row in examples}.values())
    for row in failures:
        if len(examples) >= 3:
            break
        if all(row.task_id != example.task_id for example in examples):
            examples.append(row)
    examples.extend(row for row in failures if row not in examples)
    for row in examples[:3]:
        tick = chr(96)
        command = (
            f"uv run researchos eval --suite {suite} --mode {mode} --case-id {row.task_id}"
            f" --strategy {row.strategy} --seed {seed}"
        )
        if row.strategy == "A1" and "F" in strategies:
            command += " --strategy F"
        command += f" --dataset {quote(str(dataset.root))} --dry-run"
        failure_lines.extend(
            (
                "",
                f"## {row.task_id} · {row.strategy}",
                "",
                f"- 原因 {'、'.join(row.failures)}",
                f"- 复现预算预览 {tick}{command}{tick}",
                f"- 改进 {failure_reason(row.failures[0])}",
            )
        )
        if row.report:
            failure_lines.append(f"- [报告]({row.report})")
        if row.trace:
            failure_lines.append(f"- [事件]({row.trace})")
    write_text(output / "failures.md", "\n".join(failure_lines) + "\n")
    write_json(
        output / "manifest.json",
        {
            "version": VERSION,
            "dataset": dataset.manifest.model_dump(mode="json"),
            "suite": suite,
            "mode": mode,
            "seed": seed,
            "repeats": repeats,
            "strategies": strategies,
            "retrieval": f"frozen_{dataset.manifest.provenance}",
            "tasks": cases,
            "attempts": len(entries),
            "shared_prefixes": sum(row.shared_from is not None for row in entries),
            "candidate_requests": (
                sum(int(str(row.usage["model_calls"])) for row in entries)
                if all(type(row.usage.get("model_calls")) is int for row in entries)
                else None
            ),
            "judge_requests": sum(row.semantic_calls for row in entries),
            "passage_limit": 5,
            "model": model,
            "task_budgets": task_budgets,
            "label_statuses": sorted({row.label_status for row in entries}),
            "system_errors": sum("状态错误" in row.failures for row in entries),
            "paired_success": [value.model_dump(mode="json") for value in deltas],
            "review_packets": len(packets),
            "review_sample_tasks": len({row.task_id for row in entries if row.review_id}),
            "human_reviews": checked,
            "human_rule_disagreements": disagreements if checked else None,
            "report": "summary.md",
            "finished_at": datetime.now(UTC).isoformat(),
        },
    )


def evaluate(
    output: Path,
    dataset: FrozenDataset,
    tasks: Sequence[PublicTask],
    strategies: Sequence[Strategy],
    *,
    suite: str,
    mode: Literal["live"],
    seed: int,
    repeats: int,
    settings: Settings,
    judge: bool = False,
    human_file: Path | None = None,
    client: httpx.Client | None = None,
) -> tuple[int, int]:
    if mode != "live":
        raise ValueError("论文质量评测仅允许真实模型模式")
    settings = settings.model_copy(update={"enable_long_term_memory": False})
    transport = (
        nullcontext(client)
        if client is not None
        else httpx.Client(follow_redirects=False, trust_env=False)
    )
    human = read_rows(human_file, HumanReview) if human_file else ()
    with transport as http:
        attempts = execute_public(
            output,
            dataset,
            tasks,
            strategies,
            repeats=repeats,
            mode=mode,
            settings=settings,
            client=http,
        )
        sampled = stratify(tasks, seed)
        labels = dataset.labels()
        entries: list[Result] = []
        packets: list[ReviewPacket] = []
        for attempt in attempts:
            entry, blinded = score(
                attempt,
                dataset,
                labels[attempt.task.id],
                output,
                sampled,
                seed,
                judge=judge,
                settings=settings,
                client=http,
            )
            entries.append(entry)
            if blinded:
                packets.append(blinded)
    Random(seed).shuffle(packets)
    export_quality(
        output,
        dataset,
        entries,
        packets,
        suite=suite,
        mode=mode,
        seed=seed,
        repeats=repeats,
        strategies=strategies,
        human=human,
        model=settings.llm_model,
        task_budgets={
            task.id: task.model_dump(
                include={"max_tools", "max_models", "max_tokens", "max_rounds", "max_seconds"}
            )
            for task in tasks
        },
    )
    return len(entries), sum(entry.success for entry in entries)
