import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import closing, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path, PurePosixPath
from random import Random
from statistics import fmean
from time import monotonic
from typing import Any, ClassVar, Literal
from uuid import UUID

import httpx
from pydantic import Field

from researchos.config import Settings
from researchos.contracts import (
    Contract,
    Event,
    Report,
    Request,
    Retriever,
    Strategy,
)
from researchos.evaluation.acceptance import (
    acceptance_csv,
    frozen_counts,
    public_counts,
    write_acceptance,
)
from researchos.evaluation.artifacts import (
    VERSION,
    Metric,
    fraction,
    metrics_csv,
    output_directory,
)
from researchos.evaluation.batch import (
    batch_fields,
    group_index,
    preview,
    read_record,
    save_plan,
    task_budgets,
    verify_binding,
)
from researchos.evaluation.dataset import Corpus, FrozenDataset, Label, PublicTask, read_rows
from researchos.evaluation.diagnostics import STAGES, Diagnostic, diagnose
from researchos.evaluation.formal import PlannedLaunch
from researchos.evaluation.judge import HumanReview, judge_packet, stratify
from researchos.evaluation.pairing import (
    DRAWS,
    MIN_GROUPS,
    PairedSuccess,
    paired_success,
    paper_groups,
    percentile,
)
from researchos.evaluation.progress import Journal
from researchos.evaluation.recall import recall_metrics, recall_summary
from researchos.evaluation.score_parts import save_part, verify_scores
from researchos.evaluation.scoring import (
    SCORING_VERSION,
    SUPPORTED_SCORING,
    V3,
    CitationAudit,
    Judgment,
    ReviewPacket,
    grade,
    load_usage,
    no_answer_reasons,
    packet,
)
from researchos.evidence.ledger import digest
from researchos.persistence.run import RunStore
from researchos.persistence.sqlite_paths import windows_path
from researchos.persistence.usage import recorded_usage
from researchos.service import execute, redactor_for, reserve_run_directory
from researchos.storage import write_json, write_jsonl, write_text
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import profile

PRIMARY: tuple[Strategy, ...] = ("B0", "B1", "F", "A1")
REVIEW_ID_SCHEME = "packet-sha256-20-v1"


class Result(Contract):
    # Supplied by the archive reader, never by an individual score row.
    _scoring_version: ClassVar[str] = SCORING_VERSION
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
    evidence_required: int | None = Field(default=None, ge=0)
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
    review_sampled: bool | None = Field(None, exclude_if=lambda value: value is None)
    diagnostic: Diagnostic | None = Field(None, exclude=True)

    @property
    def writer_failed(self) -> bool:
        return self.stop_reason == "writer_failed" or "模型写作失败" in self.failures

    @property
    def answer_available(self) -> bool:
        return (
            self.stop_reason not in no_answer_reasons(self._scoring_version)
            and "状态错误" not in self.failures
            and not self.writer_failed
        )


class _V3Result(Result):
    _scoring_version: ClassVar[str] = V3


def result_model(version: object) -> type[Result]:
    return Result if version == SCORING_VERSION else _V3Result


def checked_run_ids(entries: Iterable[Result]) -> set[UUID]:
    """Count each identifiable run once, ignoring references to a shared F prefix."""
    seen: set[UUID] = set()
    for row in entries:
        run: UUID | None = None
        for reference in (row.report, row.trace):
            if not reference:
                continue
            name = PurePosixPath(reference.replace("\\", "/")).parent.name
            try:
                identity = UUID(name)
            except ValueError:
                continue  # Opaque legacy paths provide no evidence of run identity.
            if run is not None and run != identity:
                raise ValueError("同一尝试的报告与轨迹运行 UUID 不一致")
            run = identity
        if run is not None:
            if run in seen:
                raise ValueError("不同尝试的运行 UUID 重复，无法确认独立执行")
            seen.add(run)
    return seen


@dataclass(frozen=True)
class Attempt:
    task: PublicTask
    strategy: Strategy
    repeat: int
    directory: Path | None
    elapsed: float
    error: str | None


def public_request(
    task: PublicTask, strategy: Strategy, mode: Literal["live"], retrieval: Retriever = "baseline"
) -> Request:
    if mode != "live":
        raise ValueError("论文质量评测仅允许真实模型模式")
    return Request(
        question=task.question,
        retrieval=retrieval,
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
    counts = {
        "model": usage["model_calls"],
        "local": usage["local_tool_calls"],
        "tokens": usage["token_budget_accounted"],
    }
    missing = usage.get("model_calls_without_usage")
    if missing is not None:
        if type(missing) is not int or not 0 <= missing <= counts["model"]:
            raise ValueError("首轮请求的缺失用量计数无效")
        counts["model_calls_without_usage"] = missing
    with closing(RunStore(target / "run.sqlite3")) as branch:
        branch.put("shared_counts", counts)
        branch.put("active_seconds", elapsed)
        branch.put("ledger", prefix.pop("ledger"))
        branch.put("shared_round", prefix)
    return elapsed


def execute_public(
    output: Path,
    corpora: Mapping[str, Corpus],
    tasks: Sequence[PublicTask],
    strategies: Sequence[Strategy],
    *,
    repeats: int,
    mode: Literal["live"],
    settings: Settings,
    client: httpx.Client,
    retrieval: Retriever = "baseline",
    journal: Journal | None = None,
    expected_inference: dict[str, object] | None = None,
) -> list[Attempt]:
    if mode != "live":
        raise ValueError("论文质量评测仅允许真实模型模式")
    settings.check_mode("live")
    attempts = []
    reserved: set[str] = set()
    order = sorted(strategies, key=lambda s: s != "F")
    for task in tasks:
        for index in range(1, repeats + 1):
            full: Path | None = None
            for strategy in order:
                started = monotonic()
                parent = output / "tasks" / task.id / strategy / str(index)
                directory = reserve_run_directory(parent)
                if directory.name in reserved:
                    raise ValueError("运行 UUID 重复，已停止启动下一次尝试")
                reserved.add(directory.name)
                if journal:
                    journal.start(strategy)
                error = None
                shared_time = 0.0
                if strategy == "F":
                    full = directory
                try:
                    if strategy == "A1" and full is not None:
                        shared_time = share_first_round(full, directory)
                    run = execute(
                        public_request(task, strategy, mode, retrieval),
                        parent,
                        corpus=corpora[task.corpus_id].local(),
                        settings=settings,
                        client=client,
                        reserved_directory=directory,
                        expected_inference=expected_inference,
                    )
                    if run.report is None:
                        error = "意外暂停"
                except Exception as exc:
                    error = type(exc).__name__
                    write_json(directory / "error.json", {"type": error})
                if journal:
                    journal.finish(error is not None, recover_usage(None, directory / "usage.json"))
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
    if directory is None:
        if usage_path is None:
            return {}
        directory = usage_path.parent
    try:
        if usage := load_usage(usage_path or directory / "usage.json"):
            return usage
    except (OSError, ValueError, RecursionError):
        pass

    return recorded_usage(directory)


def _review_id(
    version: str, seed: int, task: str, strategy: Strategy, repeat: int, blinded: ReviewPacket
) -> str:
    # Preserve the original Phase 7 serialization, including the empty review_id field.
    payload = blinded.model_copy(update={"review_id": ""}).model_dump_json()
    return digest(f"{version}:{seed}:{task}:{strategy}:{repeat}:{digest(payload)}")[:20]


def _has_digest_ids(packets: Sequence[ReviewPacket]) -> bool:
    return any(re.fullmatch(r"[0-9a-f]{20}", item.review_id) for item in packets)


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
    scoring_version: str = SCORING_VERSION,
) -> tuple[Result, ReviewPacket | None]:
    reasons = no_answer_reasons(scoring_version)
    if judge and scoring_version != SCORING_VERSION:
        raise ValueError("旧评分版本仅支持只读核对")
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
    audit = None
    extra: set[str] = set()
    if not attempt.error and attempt.directory and report_path and report_path.is_file():
        try:
            report = Report.model_validate_json(report_path.read_bytes())
            audit = CitationAudit.load(attempt.directory, dataset.corpora[task.corpus_id].documents)
            result = grade(task, label, report, audit, usage, scoring_version=scoring_version)
            if event_path is not None:
                events = read_rows(event_path, Event)
                for event in events:
                    if event.event_type == "shared_first_round":
                        shared_from = str(event.details["source_run"])
                    if (
                        event.event_type == "plan_created"
                        and event.details.get("gap_id") is not None
                    ):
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
                    if a.source_groups and all(initial.intersection(g) for g in a.source_groups)
                )
        except (ValueError, OSError):
            audit = None
            result = Judgment(required=len(label.aspects), failures=("状态错误",))
        else:
            if task.id in sampled:
                blind_payload = packet("", report, audit, scoring_version=scoring_version)
                identifier = _review_id(
                    dataset.manifest.version,
                    seed,
                    task.id,
                    attempt.strategy,
                    attempt.repeat,
                    blind_payload,
                )
                blinded = blind_payload.model_copy(update={"review_id": identifier})
                if (
                    judge
                    and report.stop_reason not in reasons
                    and "模型写作失败" not in result.failures
                ):
                    assert settings and client
                    directory = output / "judge-traces"
                    directory.mkdir(exist_ok=True)
                    review = judge_packet(
                        blinded, settings, client, directory / f"{blinded.review_id}.jsonl"
                    )
                    semantic_supported, semantic_judged = review.supported, review.judged
                    semantic_calls, semantic_error = review.model_calls, review.error
    return result_model(scoring_version)(
        diagnostic=diagnose(
            attempt.directory,
            label,
            attempt.strategy,
            attempt.repeat,
            attempt.elapsed,
            usage,
            report,
            audit,
            result,
            extra,
        ),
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
        evidence_required=sum(bool(a.source_groups) for a in label.aspects),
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
        review_sampled=task.id in sampled,
        semantic_supported=semantic_supported,
        semantic_judged=semantic_judged,
        semantic_calls=semantic_calls,
        semantic_error=semantic_error,
    ), blinded


def field_sum(items: Sequence[Result], name: str) -> int:
    return sum(int(getattr(item, name)) for item in items)


def aggregate(strategy: Strategy, entries: Sequence[Result]) -> list[Metric]:
    if not entries:
        return []
    count = len(entries)
    answers = [row for row in entries if row.answer_available]
    supplemented = [row for row in entries if row.executed > 0]
    supported_per_case: dict[str, list[float]] = defaultdict(list)
    evidence_complete: list[bool] = []
    unknown_evidence = 0
    for row in entries:
        supported_per_case[row.task_id].append(len(row.matched) / row.required)
        required = row.evidence_required if row.evidence_required is not None else row.required
        if required > 0:
            if "状态错误" in row.failures:
                unknown_evidence += 1
            else:
                evidence_complete.append(len(row.retrieved) == required)
    metrics = [
        Metric(
            strategy,
            "Supported Aspect Coverage",
            fmean(fmean(group) for group in supported_per_case.values()),
            samples=len(supported_per_case),
        ),
        Metric(
            strategy,
            "All Required Evidence Retrieved Unknown Runs",
            unknown_evidence,
            layer="retrieval",
        ),
        Metric(strategy, "Model Answer Unavailable Runs", count - len(answers), layer="integrity"),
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
            sum(evidence_complete),
            len(evidence_complete),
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
            sum(len(row.retrieved) > len(row.initial_retrieved) for row in supplemented),
            len(supplemented),
            "retrieval",
        ),
        (
            "Citation Validity",
            field_sum(answers, "citation_valid"),
            field_sum(answers, "citation_total"),
            "integrity",
        ),
        (
            "Citation Support Precision",
            field_sum(answers, "rule_supported"),
            field_sum(answers, "rule_judged"),
            "rule",
        ),
        (
            "Citation Support Precision",
            field_sum(answers, "semantic_supported"),
            field_sum(answers, "semantic_judged"),
            "semantic",
        ),
        (
            "Rule Pair Review Fraction",
            field_sum(answers, "rule_judged"),
            field_sum(answers, "citation_total"),
            "rule",
        ),
        (
            "Semantic Pair Review Fraction",
            field_sum(answers, "semantic_judged"),
            field_sum(answers, "citation_total"),
            "semantic",
        ),
        (
            "Fact Coverage",
            field_sum(answers, "supported_facts"),
            field_sum(answers, "facts"),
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
        if name == "Semantic Pair Review Fraction" and not any(e.semantic_calls for e in answers):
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
            Metric(
                strategy, "Facts", field_sum(answers, "facts"), samples=len(answers), layer="rule"
            ),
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
    usage_rows = [frozen_counts(row.usage) for row in entries]
    costs = [
        value
        for row in entries
        if isinstance(value := row.usage.get("cost"), (int, float))
        and not isinstance(value, bool)
        and value >= 0
        and (isinstance(value, int) or isfinite(value))
    ]
    for label, key in (
        ("Local Retrievals", "local_tool_calls"),
        ("External Attempts", "external_tool_calls"),
        ("Model Requests", "model_calls"),
        ("Shared Model Requests", "shared_model_calls"),
        ("Model Requests Without Usage", "model_calls_without_usage"),
        ("Shared Model Requests Without Usage", "shared_model_calls_without_usage"),
        ("Shared Retrievals", "shared_local_tool_calls"),
        ("Input Tokens", "input_tokens"),
        ("Output Tokens", "output_tokens"),
        ("Known Cost", "cost"),
    ):
        available = (
            costs if key == "cost" else [v for usage in usage_rows if (v := usage[key]) is not None]
        )
        metrics.append(
            Metric(
                strategy,
                label,
                sum(available) if len(available) == count else None,
                samples=len(available),
                layer="operations",
            )
        )
        if 0 < len(available) < count:
            metrics.append(
                Metric(
                    strategy,
                    f"{label.removeprefix('Known ')} Known Subtotal",
                    sum(available),
                    samples=len(available),
                    layer="operations",
                )
            )
        metrics.append(
            Metric(strategy, f"{label} Unknown Runs", count - len(available), layer="operations")
        )
    successes = sum(row.success for row in entries)
    cost = sum(costs) if len(costs) == count else None
    metrics.append(
        Metric(
            strategy,
            "Cost per Success",
            cost / successes if successes and cost is not None else None,
            samples=successes,
            layer="operations",
        )
    )
    metrics.extend(recall_metrics(strategy, [row.diagnostic for row in entries]))
    return metrics


class PairDelta(PairedSuccess):
    baseline: Strategy


def paired(
    entries: Sequence[Result],
    strategies: Sequence[Strategy],
    seed: int,
    *,
    groups: Mapping[str, int] | None = None,
) -> list[PairDelta]:
    if "F" not in strategies or len(strategies) == 1:
        return []
    samples: dict[Strategy, dict[tuple[str, int], bool]] = defaultdict(dict)
    for entry in entries:
        key = (entry.task_id, entry.repeat)
        if key in samples[entry.strategy]:
            raise ValueError("同题配对包含重复尝试")
        samples[entry.strategy][key] = entry.success
    pairs = []
    for strategy in strategies:
        if strategy == "F":
            continue
        stats = paired_success(samples[strategy], samples["F"], seed, groups)
        pairs.append(PairDelta(baseline=strategy, **stats.model_dump()))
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
        "规划请求未确认": "核对规划请求的服务端用量和运行记录，再决定是否重新研究。",
        "检索工具选择请求未确认": "核对检索工具选择请求的服务端用量，检查未执行的检索任务。",
        "证据审查请求未确认": "核对审查请求的服务端用量，保留的原文摘录不计作模型答案。",
        "主张核验请求未确认": "核对核验请求的服务端用量，未核验的草稿不计作模型答案。",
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
    checked_run_ids(entries)
    decisions = {item.review_id: item.success for item in human}
    ids = {item.review_id for item in packets}
    attempts = [row.review_id for row in entries if row.review_id is not None]
    if (
        "" in ids
        or len(ids) != len(packets)
        or len(ids) != len(attempts)
        or ids != set(attempts)
        or len({(row.task_id, row.strategy, row.repeat) for row in entries}) != len(entries)
        or any(row.review_sampled is False and row.review_id for row in entries)
    ):
        raise ValueError("盲审包与评测尝试无法一一对应")
    if len(decisions) != len(human) or not decisions.keys() <= ids:
        raise ValueError("人工复核 ID 重复或不在本次盲审样本中")
    checked = [row for row in entries if row.review_id in decisions]
    return len(checked), sum(row.success != decisions[row.review_id or ""] for row in checked)


def load_review_archive(
    previous: Path,
) -> tuple[dict[str, Any], tuple[Result, ...], tuple[ReviewPacket, ...]]:
    """Validate the live archive before presenting packets or applying human decisions."""
    try:
        manifest = read_record(previous / "manifest.json")
    except ValueError:
        raise ValueError("评测清单格式错误") from None
    if (
        not isinstance(manifest, dict)
        or manifest.get("mode") != "live"
        or not isinstance(manifest.get("dataset"), dict)
        or manifest["dataset"].get("provenance") != "published_papers"
    ):
        raise ValueError("复核仅支持真实论文的模型评测归档")
    plan = verify_binding(previous, manifest)
    version = manifest.get("scoring_version")
    try:
        entries = read_rows(previous / "per_task.jsonl", result_model(version))
        packets = read_rows(previous / "review_packets.jsonl", ReviewPacket)
    except ValueError:
        raise ValueError("评测记录或盲审包格式错误") from None
    compare_human(entries, packets, ())
    by_id = {item.review_id: item for item in packets}
    # Older exports included preserved excerpts in their citation counters and packets.
    # Keep v3 strict for the failure modes it already excluded.
    if version in SUPPORTED_SCORING:
        reasons = no_answer_reasons(version)
        for row in entries:
            if not row.writer_failed and row.stop_reason not in reasons:
                continue
            blinded = by_id.get(row.review_id or "")
            reason = reasons.get(row.stop_reason or "", "模型写作失败")
            if (
                {reason, "状态错误"}.isdisjoint(row.failures)
                or row.success
                or row.normalized_success
                or row.matched
                or row.normalized_matched
                or row.abstained
                or row.citation_total
                or row.citation_valid
                or row.facts
                or row.supported_facts
                or row.rule_judged
                or row.rule_supported
                or row.semantic_judged
                or row.semantic_supported
                or row.semantic_calls
                or row.semantic_error
                or (row.review_sampled and "状态错误" not in row.failures and not blinded)
                or (blinded and manifest.get("review_id_scheme") != REVIEW_ID_SCHEME)
                or (blinded and (blinded.claims or blinded.evidence))
            ):
                raise ValueError(f"{reason}的尝试含有冲突的评分或评审记录")
    for name, count in (("attempts", len(entries)), ("review_packets", len(packets))):
        if name in manifest and (type(manifest[name]) is not int or manifest[name] != count):
            raise ValueError("盲审包或评测尝试数量与清单不一致")
    # Opaque legacy IDs allow a one-to-one join only. Never downgrade a mixed archive.
    if "review_id_scheme" in manifest and manifest["review_id_scheme"] != REVIEW_ID_SCHEME:
        raise ValueError("无法核对未知版本的盲审摘要")
    if "review_id_scheme" in manifest or _has_digest_ids(packets):
        version = manifest["dataset"].get("version")
        seed = manifest.get("seed")
        if not isinstance(version, str) or not version.strip() or type(seed) is not int:
            raise ValueError("缺少核对盲审摘要所需的数据版本或种子")
        for row in entries:
            key = row.review_id
            if key and key != _review_id(
                version, seed, row.task_id, row.strategy, row.repeat, by_id[key]
            ):
                raise ValueError("盲审包内容或评测尝试与复核 ID 不一致")
    if plan is not None:
        verify_scores(previous, plan, manifest, entries, by_id)
    return manifest, entries, packets


def _read_human(path: Path) -> tuple[HumanReview, ...]:
    try:
        rows = read_rows(path, HumanReview)
    except ValueError:
        raise ValueError("人工复核记录格式错误，success 必须是 JSON 布尔值 true 或 false") from None
    if len({row.review_id for row in rows}) != len(rows):
        raise ValueError("人工复核 ID 重复")
    return rows


def review_existing(
    previous: Path, human_file: Path, *, out_dir: Path | None = None
) -> dict[str, object]:
    manifest, entries, packets = load_review_archive(previous)
    human = _read_human(human_file)
    checked, disagreements = compare_human(entries, packets, human)
    summary: dict[str, object] = {
        "reviewed": checked,
        "packets": len(packets),
        "rule_disagreements": disagreements if checked else None,
        "real_model_calls": 0,
    }
    if out_dir is None:
        return summary
    output = output_directory(out_dir, "human-review")
    retriever = manifest.get("retriever")
    write_acceptance(
        output / "acceptance.csv",
        entries,
        human,
        version=manifest.get("version"),
        dataset=manifest["dataset"].get("version"),
        model=manifest.get("model"),
        retrieval=retriever.get("mode") if isinstance(retriever, dict) else None,
        archive=previous,
    )
    summary["acceptance"] = "acceptance.csv"
    write_json(output / "manifest.json", summary)
    return {**summary, "output": str(output)}


def render_reports(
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
    retrieval: Retriever = "baseline",
    plan: Mapping[str, Any] | None = None,
) -> tuple[dict[str, str], dict[str, object]]:
    """Render the deterministic exports for both the writer and read-only archive audit."""
    metrics = [
        item
        for strategy in strategies
        for item in aggregate(
            strategy, tuple(entry for entry in entries if entry.strategy == strategy)
        )
    ]
    ordered = list(task_budgets)
    groups = group_index(plan, ordered) if plan else None
    if groups is not None:
        public = {task.id: task for task in dataset.tasks}
        if not public.keys() >= groups.keys() or paper_groups(
            dataset, [public[key] for key in ordered]
        ) != list(groups.values()):
            raise ValueError("论文分组与冻结数据不一致")
        expected = {
            (task, strategy, repeat)
            for task in ordered
            for strategy in strategies
            for repeat in range(1, repeats + 1)
        }
        if (
            len(entries) != len(expected)
            or {(row.task_id, row.strategy, row.repeat) for row in entries} != expected
        ):
            raise ValueError("配对题目、方案或重复序号与预算不一致")
    deltas = paired(entries, strategies, seed, groups=groups)
    diagnostics = [row.diagnostic for row in entries if row.diagnostic is not None]
    checked, disagreements = compare_human(entries, packets, human)
    acceptance = acceptance_csv(
        entries,
        human,
        version=VERSION,
        dataset=dataset.manifest.version,
        model=model,
        retrieval=retrieval,
    )
    cases = len({row.task_id for row in entries})
    lines = [
        "# 冻结语料评测",
        "",
        f"模式 {mode} · 数据 {dataset.manifest.version} · {cases} 道题 · {len(entries)} 次尝试",
        f"检索方式 {retrieval} · 每次最多返回 5 段",
        "",
        "使用真实模型和已发布论文的固定段落。严格通过与归一化匹配分别记录，均为规则自动估计。",
        "模型写作失败计为未通过，仍统计检索结果与实际用量。保留的原文摘录不计入模型引用或事实，也不送交裁判。",
        *(
            [
                f"评分版本 {SCORING_VERSION}。规划、检索工具选择、审查或核验请求未确认时，"
                "该次尝试仍计入失败分母，保留召回和用量记录。系统提示不作为答案，引用计数不可用。"
            ]
            if plan and plan.get("scoring_version") == SCORING_VERSION
            else []
        ),
        f"人工复核 {checked}/{len(packets)} 份报告，与规则判断分歧 "
        f"{disagreements if checked else 'N/A'}。",
        "",
        "配对时 A1 复用 F 的真实首轮计划、原文与审查。共享部分占用逻辑预算，仅首次计入用量。"
        "耗时包含共享前缀。补检增益按尝试计，同题重复分别统计。"
        "分母为执行过补检的尝试数，分子为其中至少多找齐一个必答点证据的尝试数。",
        "",
        "| 方案 | 严格通过 | 归一化通过 | 找齐证据 | 必答点宏覆盖 | 引用可定位 | "
        "补检执行/计划 | 补检增益 | 新增模型请求 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for strategy in strategies:
        by_name = {metric.name: metric for metric in metrics if metric.strategy == strategy}
        success = by_name["Task Success Rate"]
        supplemental = by_name["Supplement Execution"]
        gain = by_name["Supplement Evidence Gain"]
        gained = f"{gain.numerator}/{gain.denominator}" if gain.denominator else "N/A"
        evidence = by_name["All Required Evidence Retrieved"]
        unknown = by_name["All Required Evidence Retrieved Unknown Runs"].value
        found = f"{evidence.numerator}/{evidence.denominator}" if evidence.denominator else "N/A"
        if unknown:
            found += f"（未知 {unknown}）"
        lines.append(
            f"| {strategy} | {success.numerator}/{success.denominator} | "
            f"{by_name['Normalized Success Rate'].numerator}/{success.denominator} | "
            f"{found} | "
            f"{display(by_name['Supported Aspect Coverage'].value, True)} | "
            f"{display(by_name['Citation Validity'].value, True)} | "
            f"{supplemental.numerator}/{supplemental.denominator} | "
            f"{gained} | "
            f"{display(by_name['Model Requests'].value)} |"
        )
    lines.extend(recall_summary(strategies, metrics))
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
    lines += [
        "",
        "## 标注段落去向",
        "",
        "每次尝试按标注段落去重，多次检索取并集，写作按最后一稿归因。"
        "同一必答点可能有多个可替代段落，段落数与答对题数分开统计。",
        "详见[逐题候选排名、补检增益与用量](retrieval.jsonl)。",
        "",
        "| 方案 | 段落去向 | 次数 |",
        "| --- | --- | ---: |",
    ]
    for strategy in strategies:
        totals = Counter(
            stage
            for item in diagnostics
            if item.strategy == strategy
            for stage in item.outcomes.values()
        )
        for stage, title in STAGES.items():
            if totals[stage]:
                lines.append(f"| {strategy} | {title} | {totals[stage]} |")
    if deltas:
        lines += [
            "",
            "## 同题配对成功率",
            "",
            "同题多次尝试先取平均，各题等权。关联论文整组重采样，"
            f"{DRAWS} 次，不固定题型比例。少于 {MIN_GROUPS} 组或分组未知时不计算区间。",
            "至少两组时逐组剔除，列出剩余题目差值的最小值和最大值。该范围仅描述敏感性。",
            "",
            "| 对照 | F − 对照（百分点） | 同题数 | 论文组数 | "
            "逐组剔除范围（百分点） | 95% 配对 bootstrap 区间 |",
            "| --- | ---: | ---: | ---: | --- | --- |",
        ]
        for delta in deltas:
            interval = delta.bootstrap_95_pp
            shown = ", ".join(f"{v:.2f}" for v in interval) if interval else "N/A"
            span = delta.leave_one_group_out_pp
            sensitivity = ", ".join(f"{v:.2f}" for v in span) if span else "N/A"
            lines.append(
                f"| {delta.baseline} | {delta.success_delta_pp:.2f} | "
                f"{delta.paired_tasks} | {display(delta.paired_groups)} | {sensitivity} | {shown} |"
            )
    lines.extend(
        (
            "",
            "用量、分母和未知值见 [指标明细](metrics.csv)。"
            "逐题证据及日志见 [运行记录](per_task.jsonl)。"
            "脱敏逐次记录见 [验收表](acceptance.csv)。",
        )
    )
    failures = [entry for entry in entries if not entry.success]
    counts = Counter(reason for row in failures for reason in row.failures)
    failure_lines = ["# 实际失败", "", f"失败 {len(failures)} 次，尝试 {len(entries)} 次。", ""]
    failure_lines.extend(f"- {key} · {count}" for key, count in sorted(counts.items()))
    if failures:
        failure_lines.extend(("", "预算预览命令中的 FROZEN_DATASET 请替换为原冻结题集目录。"))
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
            f" --strategy {row.strategy} --seed {seed} --retrieval {retrieval}"
        )
        if row.strategy == "A1" and "F" in strategies:
            command += " --strategy F"
        # Keep partial exports reproducible after moving a frozen dataset.
        # Publishing a diagnostic must not disclose the user's local path.
        command += " --dataset FROZEN_DATASET --dry-run"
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
    return {
        "metrics.csv": metrics_csv(metrics),
        "acceptance.csv": acceptance,
        "summary.md": "\n".join(lines) + "\n",
        "failures.md": "\n".join(failure_lines) + "\n",
    }, {
        "tasks": cases,
        "retrieval_diagnostics": "retrieval.jsonl",
        "acceptance": "acceptance.csv",
        "paired_success": [value.model_dump(mode="json") for value in deltas],
        "human_reviews": checked,
        "human_rule_disagreements": disagreements if checked else None,
        "report": "summary.md",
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
    retrieval: Retriever = "baseline",
    plan: Mapping[str, Any] | None = None,
) -> None:
    reports, summary = render_reports(
        dataset,
        entries,
        packets,
        suite=suite,
        mode=mode,
        seed=seed,
        repeats=repeats,
        strategies=strategies,
        human=human,
        model=model,
        task_budgets=task_budgets,
        retrieval=retrieval,
        plan=plan,
    )
    write_jsonl(output / "per_task.jsonl", entries)
    write_jsonl(output / "retrieval.jsonl", (row.diagnostic for row in entries if row.diagnostic))
    write_jsonl(output / "review_packets.jsonl", packets)
    for name, text in reports.items():
        write_text(output / name, text)
    write_json(
        output / "manifest.json",
        {
            "version": VERSION,
            "dataset": dataset.manifest.model_dump(mode="json"),
            **(batch_fields(output, plan) if plan else {"scoring_version": SCORING_VERSION}),
            "suite": suite,
            "mode": mode,
            "seed": seed,
            "repeats": repeats,
            "strategies": strategies,
            "retrieval": f"frozen_{dataset.manifest.provenance}",
            "retriever": profile(retrieval),
            **summary,
            "attempts": len(entries),
            "shared_prefixes": sum(row.shared_from is not None for row in entries),
            "candidate_requests": (
                sum(int(str(row.usage["model_calls"])) for row in entries)
                if all(public_counts(row.usage)["model_calls"] is not None for row in entries)
                else None
            ),
            "judge_requests": sum(row.semantic_calls for row in entries),
            "passage_limit": 5,
            "model": model,
            "task_budgets": task_budgets,
            "label_statuses": sorted({row.label_status for row in entries}),
            "system_errors": sum("状态错误" in row.failures for row in entries),
            "review_packets": len(packets),
            **({"review_id_scheme": REVIEW_ID_SCHEME} if _has_digest_ids(packets) else {}),
            "review_sample_tasks": len(
                {row.task_id for row in entries if row.review_sampled or row.review_id}
            ),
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
    client: httpx.Client | None = None,
    retrieval: Retriever = "baseline",
    expected_batch_sha256: str | None = None,
    launch: PlannedLaunch | None = None,
) -> tuple[int, int]:
    if mode != "live":
        raise ValueError("论文质量评测仅允许真实模型模式")
    # A batch adds task IDs, strategy, repeat and UUID beneath one output
    # directory. Keep both operands of relative_to() in the same namespace.
    output = windows_path(output)
    settings = settings.model_copy(update={"enable_long_term_memory": False})
    dataset.validate_grading()
    plan = preview(
        dataset,
        tasks,
        strategies,
        suite=suite,
        seed=seed,
        repeats=repeats,
        retrieval=retrieval,
        settings=settings,
        judge=judge,
    )
    if expected_batch_sha256 is not None and plan["batch_sha256"] != expected_batch_sha256:
        raise ValueError("执行配置与预算预览不一致，请重新预览并确认")
    if retrieval in ("embedding", "rrf", "rerank"):
        embedding.local_encoder(settings.embedding_model_dir)
        if retrieval == "rerank":
            reranker.local_reranker(settings.reranker_model_dir)
    if launch:
        launch.record(dataset, plan, output)
    save_plan(output / "batch.json", plan)
    journal = Journal(output, plan)
    (output / "score-parts").mkdir(mode=0o700)
    model = redactor_for(settings).text(settings.llm_model)
    transport = (
        nullcontext(client)
        if client is not None
        else httpx.Client(follow_redirects=False, trust_env=False)
    )
    with transport as http:
        attempts = execute_public(
            output,
            dataset.corpora,
            tasks,
            strategies,
            repeats=repeats,
            mode=mode,
            settings=settings,
            client=http,
            retrieval=retrieval,
            journal=journal,
            expected_inference=plan.get("inference"),
        )
        sampled = stratify(tasks, seed)
        labels = dataset.labels()
        entries: list[Result] = []
        packets: list[ReviewPacket] = []
        for position, attempt in enumerate(attempts):
            journal.score(position)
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
            checksum = save_part(
                output, plan["batch_sha256"], position, model, attempt.task, entry, blinded
            )
            journal.score(position, entry.semantic_calls, entry.usage, score_sha256=checksum)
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
        human=(),
        model=model,
        retrieval=retrieval,
        task_budgets=task_budgets(tasks),
        plan=plan,
    )
    return len(entries), sum(entry.success for entry in entries)
