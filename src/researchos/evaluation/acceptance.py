"""A shareable, allowlisted view of recorded live attempts. No re-scoring."""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Mapping, Sequence
from io import StringIO
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING, cast, get_args

from researchos.contracts import Retriever, StopReason
from researchos.evaluation.artifacts import fraction
from researchos.evaluation.dataset import Category
from researchos.evaluation.diagnostics import Diagnostic
from researchos.evaluation.judge import HumanReview
from researchos.evaluation.recall import Recall
from researchos.evaluation.scoring import NO_ANSWER_REASONS
from researchos.persistence.redact import Redactor
from researchos.retrieval import RetrievalTrace
from researchos.storage import write_text
from researchos.tools.hybrid import profile
from researchos.tools.local import PAPER_LIMIT

if TYPE_CHECKING:
    from researchos.evaluation.quality import Result

FAILURES = {
    "超预算或缺少用量",
    "引用无法定位",
    *NO_ANSWER_REASONS.values(),
    "模型写作失败",
    "检索缺失",
    "综合不足",
    "必答点缺失或引用不支撑",
    "结论越界",
    "状态错误",
}
COUNTS = (
    "rounds",
    "local_tool_calls",
    "shared_local_tool_calls",
    "external_tool_calls",
    "model_calls",
    "shared_model_calls",
    "model_calls_without_usage",
    "unknown_operations",
    "input_tokens",
    "output_tokens",
)


def public_counts(usage: Mapping[str, object]) -> dict[str, int | None]:
    counts = {
        key: value if type(value := usage.get(key)) is int and value >= 0 else None
        for key in COUNTS
    }
    if counts["model_calls_without_usage"] or (
        "model_calls_without_usage" in usage and counts["model_calls_without_usage"] is None
    ):
        counts["input_tokens"] = counts["output_tokens"] = None
    return counts


def frozen_counts(
    usage: Mapping[str, object], source: Mapping[str, object] | None = None
) -> dict[str, int | None]:
    """Keep prefix accounting separate from new requests and their measured tokens."""
    counts = public_counts(usage)
    key = "shared_model_calls_without_usage"
    missing = usage.get(key)
    shared = counts["shared_model_calls"]
    counts[key] = None
    if type(missing) is int and shared is not None and 0 <= missing <= shared:
        counts[key] = missing
    elif key not in usage and shared is not None:
        # Older prefixes lack a separate counter. Only a fully accounted F
        # attempt proves that all of its prefix calls had known usage.
        parent = public_counts(source or {})
        if shared == 0 or (
            parent["model_calls_without_usage"] == parent["unknown_operations"] == 0
            and parent["input_tokens"] is not None
            and parent["output_tokens"] is not None
            and parent["model_calls"] is not None
            and shared <= parent["model_calls"]
        ):
            counts[key] = 0
    return counts


def identifier(value: object, redactor: Redactor) -> str | None:
    # No paths, spreadsheet formulas, credentials or free-form metadata.
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", value):
        return None
    if value.lower().startswith(("sk-", "hf_", "ghp_")) or redactor.text(value) != value:
        return None
    return value


def archived_diagnostics(path: Path) -> dict[tuple[str, str, int], Diagnostic | None]:
    """The optional sidecar can omit attempts. Never join it by line number."""
    result: dict[tuple[str, str, int], Diagnostic | None] = {}
    if path.is_file():
        with path.open("rb") as stream:
            for line in stream:
                try:
                    item = Diagnostic.model_validate_json(line)
                except ValueError:
                    continue
                key = (item.task_id, item.strategy, item.repeat)
                result[key] = item if key not in result else None
    return result


def matched_trace(
    row: Result, d: Diagnostic | None, mode: Retriever | None
) -> RetrievalTrace | None:
    """A trace belongs to a particular attempt. A conflicting method invalidates a comparison."""
    if not d or not d.trace:
        return None
    if mode is not None:
        method = "lexical" if mode == "baseline" else mode
        expected = profile(mode)
        for step in d.trace.searches:
            if step.method != method:
                raise ValueError("检索轨迹与批次检索方式不一致")
            # Earlier traces have only a method name.
            channels = step.channels
            if channels and (
                channels.depth != expected["channel_depth"]
                or channels.rrf_k != expected["rrf_k"]
                or max(len(channels.bm25), len(channels.embedding)) > channels.depth
                or (mode == "bm25" and channels.embedding)
                or (mode == "embedding" and channels.bm25)
                or set(step.candidate_ids) != set(channels.bm25) | set(channels.embedding)
            ):
                raise ValueError("候选通道与批次检索方式不一致")
    if (
        (d.task_id, d.strategy, d.repeat) != (row.task_id, row.strategy, row.repeat)
        or not d.corpus_matches
        or not d.trace.complete_ranking
        or d.elapsed_seconds != row.elapsed_seconds
        or json.dumps(d.usage, sort_keys=True) != json.dumps(row.usage, sort_keys=True)
        or d.stop_reason != row.stop_reason
        or d.required != row.required
        or d.retrieved != row.retrieved
    ):
        return None
    usage = public_counts(row.usage)
    for key, shared in (("local_tool_calls", False), ("shared_local_tool_calls", True)):
        recorded = usage[key]
        if recorded is not None and recorded != sum(s.shared == shared for s in d.trace.searches):
            return None
    return d.trace


def checked_recall(row: Result, d: Diagnostic, trace: RetrievalTrace) -> Recall | None:
    """Check persisted retrieval arithmetic without opening labels or inferring group membership."""
    r = d.recall
    if not r or "状态错误" in row.failures:
        return None
    targets = set(d.target_ids.values())
    pool: set[str] = set()
    hits: set[str] = set()
    for step in trace.searches:
        if (
            step.limit > PAPER_LIMIT
            or len(step.candidate_ids) != len(set(step.candidate_ids))
            or step.returned_ids != step.candidate_ids[: step.limit]
            or not set(step.merged_ids).issubset(step.returned_ids)
        ):
            return None
        pool.update(step.candidate_ids)
        hits.update(step.returned_ids)
    if d.ranks:
        positions = [
            {key: i for i, key in enumerate(step.candidate_ids, 1)} for step in trace.searches
        ]
        if d.ranks != {
            doc: tuple(order.get(key) for order in positions) for doc, key in d.target_ids.items()
        }:
            return None
    if (
        any(not re.fullmatch(r"ev-[a-f0-9]{16}", target) for target in targets)
        or d.target_ids.keys() != d.outcomes.keys()
        or r.targets != len(targets)
        or r.candidate_hits != len(targets & pool)
        or r.returned_hits != len(targets & hits)
        or r.candidate_recall != fraction(r.candidate_hits, r.targets)
        or r.recall_at_k != fraction(r.returned_hits, r.targets)
        or not len(row.retrieved) <= r.covered <= r.required <= row.required
        or (row.evidence_required is not None and r.required != row.evidence_required)
        or bool(r.required) != bool(targets)
        or (not r.returned_hits and r.covered)
        or (r.returned_hits == r.targets and r.covered != r.required)
        or r.aspect_coverage != fraction(r.covered, r.required)
    ):
        return None
    return r


def cell(value: object) -> object:
    if value is None or (isinstance(value, float) and not isfinite(value)):
        return "N/A"
    return str(value).lower() if isinstance(value, bool) else value


def acceptance_csv(
    entries: Sequence[Result],
    human: Sequence[HumanReview],
    *,
    version: object,
    dataset: object,
    model: object,
    retrieval: object,
    archive: Path | None = None,
) -> str:
    archived = archived_diagnostics(archive / "retrieval.jsonl") if archive else {}
    decisions = {item.review_id: item.success for item in human}
    sources = {(row.task_id, row.repeat): row.usage for row in entries if row.strategy == "F"}
    redactor = Redactor(row.review_id for row in entries if row.review_id)
    metadata = {
        "version": identifier(version, redactor),
        "dataset": identifier(dataset, redactor),
        "model": identifier(model, redactor),
        "retrieval": retrieval if retrieval in get_args(Retriever.__value__) else None,
    }
    stream = StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    for index, row in enumerate(entries):
        key = (row.task_id, row.strategy, row.repeat)
        diagnostic = archived.get(key) if archive else row.diagnostic
        recall = None
        try:
            trace = matched_trace(row, diagnostic, cast(Retriever | None, metadata["retrieval"]))
        except ValueError:
            trace = None  # Retain the attempt and independently recorded fields.
        if diagnostic and trace:
            recall = checked_recall(row, diagnostic, trace)
        source = sources.get((row.task_id, row.repeat)) if row.strategy == "A1" else None
        usage = frozen_counts(row.usage, source)
        sampled = row.review_sampled
        if sampled is None and row.review_id:
            sampled = True
        decision = decisions.get(row.review_id) if row.review_id else None
        graded = "状态错误" not in row.failures
        known = row.model_fields_set
        fields = {
            **metadata,
            "task_id": identifier(row.task_id, redactor),
            "category": row.category if row.category in get_args(Category.__value__) else None,
            "label_status": (
                row.label_status if row.label_status in ("draft", "human_reviewed") else None
            ),
            "strategy": row.strategy,
            "repeat": row.repeat,
            "success": row.success,
            "normalized_success": row.normalized_success if "normalized_success" in known else None,
            "failure": "|".join(f if f in FAILURES else "other" for f in row.failures) or None,
            "stop_reason": row.stop_reason if row.stop_reason in get_args(StopReason) else None,
            "matched": len(row.matched) if graded and "matched" in known else None,
            "required": row.required,
            "targets": recall.targets if recall else None,
            "candidate_hits": recall.candidate_hits if recall else None,
            "candidate_recall": recall.candidate_recall if recall else None,
            "returned_hits": recall.returned_hits if recall else None,
            "recall_at_k": recall.recall_at_k if recall else None,
            "covered": recall.covered if recall else None,
            "required_aspects": recall.required if recall else None,
            "aspect_coverage": recall.aspect_coverage if recall else None,
            "citation_valid": row.citation_valid
            if row.answer_available and "citation_valid" in known
            else None,
            "citation_total": row.citation_total
            if row.answer_available and "citation_total" in known
            else None,
            "elapsed_seconds": row.elapsed_seconds,
            **usage,
            "judge_calls": row.semantic_calls if "semantic_calls" in known else None,
            "human_sampled": sampled,
            "packet_available": bool(row.review_id),
            "human_reviewed": decision is not None,
            "human_success": decision,
        }
        if index == 0:
            writer.writerow(fields)
        writer.writerow(map(cell, fields.values()))
    return stream.getvalue()


def write_acceptance(
    path: Path,
    entries: Sequence[Result],
    human: Sequence[HumanReview],
    *,
    version: object,
    dataset: object,
    model: object,
    retrieval: object,
    archive: Path | None = None,
) -> None:
    write_text(
        path,
        acceptance_csv(
            entries,
            human,
            version=version,
            dataset=dataset,
            model=model,
            retrieval=retrieval,
            archive=archive,
        ),
    )
