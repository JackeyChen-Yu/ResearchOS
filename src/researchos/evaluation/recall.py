"""Retrieval metrics from observed search results, computed after research ends."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from statistics import median
from typing import TYPE_CHECKING

from researchos.contracts import Contract, Strategy
from researchos.evaluation.artifacts import Metric, fraction
from researchos.evaluation.dataset import Label
from researchos.retrieval import RetrievalTrace

if TYPE_CHECKING:
    from researchos.evaluation.diagnostics import Diagnostic


class Recall(Contract):
    targets: int
    candidate_hits: int
    returned_hits: int
    required: int
    covered: int
    candidate_recall: float | None
    recall_at_k: float | None
    aspect_coverage: float | None


class RerankComparison(Contract):
    before: Recall
    after: Recall
    outside_pool: int
    pairs: int
    duration_ms: float


def measure(
    label: Label,
    target_ids: Mapping[str, str],
    candidates: Iterable[str],
    returned: Iterable[str],
) -> Recall:
    """Count unique passages and aspects with all required groups represented."""
    aspects = [a.source_groups for a in label.aspects if a.source_groups]
    documents = {doc for groups in aspects for group in groups for doc in group}
    if not documents.issubset(target_ids) or any(not g for groups in aspects for g in groups):
        raise ValueError("标签缺少证据组成员或对应的证据 ID")
    targets = {target_ids[doc] for doc in documents}
    pool, hits = set(candidates), set(returned)
    if not hits.issubset(pool):
        raise ValueError("实际返回的证据不在候选集中")
    candidate_hits = len(targets & pool)
    returned_hits = len(targets & hits)
    covered = sum(
        all(any(target_ids[doc] in hits for doc in group) for group in groups) for groups in aspects
    )
    return Recall(
        targets=len(targets),
        candidate_hits=candidate_hits,
        returned_hits=returned_hits,
        required=len(aspects),
        covered=covered,
        candidate_recall=fraction(candidate_hits, len(targets)),
        recall_at_k=fraction(returned_hits, len(targets)),
        aspect_coverage=fraction(covered, len(aspects)),
    )


def trace_recall(
    label: Label, target_ids: Mapping[str, str], trace: RetrievalTrace | None
) -> Recall | None:
    if not trace or not trace.complete_ranking:
        return None
    for step in trace.searches:
        if len(step.returned_ids) > step.limit or not set(step.returned_ids).issubset(
            step.candidate_ids
        ):
            return None
    try:
        return measure(
            label,
            target_ids,
            (key for step in trace.searches for key in step.candidate_ids),
            (key for step in trace.searches for key in step.returned_ids),
        )
    except ValueError:
        # Incomplete annotations must not shrink the denominator or imply a miss.
        return None


def paired_recall(
    label: Label,
    target_ids: Mapping[str, str],
    trace: RetrievalTrace | None,
    after: Recall | None,
) -> RerankComparison | None:
    """Compare orders on the same observed queries, without rerunning the graph."""
    if (
        not after
        or not after.targets
        or not trace
        or not trace.complete_ranking
        or not trace.searches
    ):
        return None
    pool: set[str] = set()
    before: set[str] = set()
    pairs = 0
    duration = 0.0
    for step in trace.searches:
        # Ranking validates both permutations against the same channel union.
        if step.rerank is None:
            return None
        pool.update(step.candidate_ids)
        before.update(step.rerank.before_ids[: step.limit])
        if not step.shared:
            pairs += step.rerank.pairs
            duration += step.rerank.duration_ms
    return RerankComparison(
        before=measure(label, target_ids, pool, before),
        after=after,
        outside_pool=after.targets - after.candidate_hits,
        pairs=pairs,
        duration_ms=round(duration, 3),
    )


def recall_metrics(strategy: Strategy, rows: Sequence[Diagnostic | None]) -> list[Metric]:
    """Micro-average within a strategy. Missing traces do not erase incurred usage."""
    known = [row.recall for row in rows if row and row.recall and row.recall.targets]
    traces = [row.trace for row in rows if row and row.trace and row.trace.complete_ranking]
    targets = sum(item.targets for item in known)
    required = sum(item.required for item in known)
    metrics = []
    for name, hits, total in (
        ("Measurable Retrieval Attempts", len(known), len(rows)),
        ("No Search Attempts", sum(not trace.searches for trace in traces), len(traces)),
        ("Candidate Recall", sum(item.candidate_hits for item in known), targets),
        ("Recall@K", sum(item.returned_hits for item in known), targets),
        ("Returned Aspect Coverage", sum(item.covered for item in known), required),
    ):
        metrics.append(
            Metric(strategy, name, fraction(hits, total), hits, total, layer="retrieval")
        )
    # Shared A1 steps are real evidence but do not consume a second search.
    for name, field in (
        ("Encoded Queries", "encoded_queries"),
        ("Encoded Passages", "encoded_passages"),
    ):
        count = sum(
            getattr(step.channels, field)
            for trace in traces
            for step in trace.searches
            if step.channels and not step.shared
        )
        metrics.append(
            Metric(
                strategy,
                name,
                count if len(traces) == len(rows) else None,
                samples=len(traces),
                layer="operations",
            )
        )
    durations = [
        step.duration_ms
        for row in rows
        if row and row.trace
        for step in row.trace.searches
        if not step.shared and step.duration_ms is not None
    ]
    metrics.append(
        Metric(
            strategy,
            "Search P50 ms",
            median(durations) if durations else None,
            samples=len(durations),
            layer="operations",
        )
    )
    paired = [row.rerank for row in rows if row and row.rerank]
    if paired:
        paired_targets = sum(item.after.targets for item in paired)
        for name, hits, total in (
            ("Paired Rerank Attempts", len(paired), len(rows)),
            ("Before Rerank Recall@K", sum(r.before.returned_hits for r in paired), paired_targets),
            ("After Rerank Recall@K", sum(r.after.returned_hits for r in paired), paired_targets),
        ):
            metrics.append(
                Metric(strategy, name, fraction(hits, total), hits, total, layer="retrieval")
            )
        metrics.append(
            Metric(
                strategy,
                "Outside Pool Targets",
                sum(r.outside_pool for r in paired),
                samples=len(paired),
                layer="retrieval",
            )
        )
        for name, amount in (
            ("Rerank Pairs", sum(r.pairs for r in paired)),
            ("Rerank ms", round(sum(r.duration_ms for r in paired), 3)),
        ):
            metrics.append(Metric(strategy, name, amount, samples=len(paired), layer="operations"))
    return metrics


def ratio(metric: Metric) -> str:
    return f"{metric.numerator}/{metric.denominator}" if metric.denominator else "N/A"


def recall_summary(strategies: Sequence[Strategy], metrics: Sequence[Metric]) -> list[str]:
    lines = [
        "",
        "## 检索召回与用量",
        "",
        "每次尝试合并各次查询的候选和实际返回，按证据 ID 去重，再按方案汇总分子与分母。"
        "K 取每次检索的实际返回上限，见[逐题记录](retrieval.jsonl)中的 limit。"
        "仅统计有来源标注的必答点，需命中所有证据组，每组任选一段。覆盖仅指材料已返回。",
        "",
        "缺失排名、语料不符或缺少标注映射时不计入召回分母。已确认未检索的尝试计零命中。"
        "检索 P50 仅统计有计时的新增检索，括号内为次数。端到端 P50 包含共享首轮。"
        "调用列为新增 / 共享，覆盖所有尝试，有未知用量时合计显示 N/A。",
        "",
        "缺用量请求指未取得模型 Token 用量的请求，新增与共享分列，共享不重复计费。"
        "本机编码量按新增查询数和段落数统计。",
        "",
        "| 方案 | 可计 / 尝试 | 候选召回 | Recall@K | 必答点覆盖 | 检索 P50 毫秒 | "
        "端到端 P50 秒 | 本机检索 | 模型请求 | 缺用量请求 | 本机编码查询 / 段落 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for strategy in strategies:
        data = {item.name: item for item in metrics if item.strategy == strategy}
        cells: list[str] = [strategy]
        for name in (
            "Measurable Retrieval Attempts",
            "Candidate Recall",
            "Recall@K",
            "Returned Aspect Coverage",
        ):
            cells.append(ratio(data[name]))
        search = data["Search P50 ms"]
        cells.append(
            f"{search.value:.3f} ({search.samples})" if search.value is not None else "N/A"
        )
        cells.append(f"{data['P50 Seconds'].value:.3f}")
        for active, shared in (
            ("Local Retrievals", "Shared Retrievals"),
            ("Model Requests", "Shared Model Requests"),
            ("Model Requests Without Usage", "Shared Model Requests Without Usage"),
        ):
            cells.append(
                " / ".join(
                    "N/A" if data[f"{name} Unknown Runs"].value else str(data[name].value)
                    for name in (active, shared)
                )
            )
        cells.append(
            " / ".join(
                str(data[key].value) if data[key].value is not None else "N/A"
                for key in ("Encoded Queries", "Encoded Passages")
            )
        )
        lines.append("| " + " | ".join(cells) + " |")
    if any(m.name == "Paired Rerank Attempts" for m in metrics):
        lines += [
            "",
            "## 同一候选池重排对照",
            "",
            "固定实际查询和各次 K，比较 RRF 原序与重排结果。池外目标指从未进入候选的标注段落。"
            "仅统计完整配对。新增计算排除共享首轮，耗时按次累加，已计入检索时间。",
            "",
            "| 方案 | 配对 / 尝试 | 重排前 Recall@K | 重排后 Recall@K | 池外 / 目标 | "
            "新增评分对数 | 新增重排毫秒 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for strategy in strategies:
            data = {m.name: m for m in metrics if m.strategy == strategy}
            if "Paired Rerank Attempts" not in data:
                total = data["Measurable Retrieval Attempts"].denominator
                lines.append(f"| {strategy} | 0/{total} | N/A | N/A | N/A | N/A | N/A |")
                continue
            targets = data["After Rerank Recall@K"].denominator
            lines.append(
                f"| {strategy} | {ratio(data['Paired Rerank Attempts'])} | "
                f"{ratio(data['Before Rerank Recall@K'])} | "
                f"{ratio(data['After Rerank Recall@K'])} | "
                f"{data['Outside Pool Targets'].value}/{targets} | {data['Rerank Pairs'].value} | "
                f"{data['Rerank ms'].value:.3f} |"
            )
    return lines
