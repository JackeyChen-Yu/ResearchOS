"""Post-run attribution. Grader annotations never enter the research graph."""

import json
from collections import Counter
from pathlib import Path

from researchos.contracts import Contract, Report, Strategy
from researchos.evaluation.dataset import Label
from researchos.evaluation.recall import Recall, RerankComparison, paired_recall, trace_recall
from researchos.evaluation.scoring import CitationAudit, Judgment
from researchos.evidence.ledger import digest, passage_evidence_id
from researchos.retrieval import RetrievalTrace

STAGES = {
    "not_searched": "未执行检索",
    "not_retrieved": "未进入候选",
    "below_limit": "排在返回上限外",
    "not_merged": "已返回未合并",
    "researcher_unconfirmed": "检索工具选择请求未确认，未执行模型写作",
    "critic_unconfirmed": "审查请求未确认，未执行模型写作",
    "not_selected": "合并后未送入写作",
    "not_cited": "写作未引用",
    "rejected": "核验未通过",
    "published": "已发布引用",
    "writer_failed": "写作失败",
    "verification_unavailable": "核验不可用",
    "unknown": "记录不足，待复现",
}


class Diagnostic(Contract):
    task_id: str
    strategy: Strategy
    repeat: int
    elapsed_seconds: float
    usage: dict[str, object]
    stop_reason: str | None
    trace: RetrievalTrace | None
    corpus_matches: bool | None
    target_ids: dict[str, str]
    ranks: dict[str, tuple[int | None, ...]]
    outcomes: dict[str, str]
    counts: dict[str, int]
    required: int
    initial_retrieved: tuple[str, ...] | None
    retrieved: tuple[str, ...] | None
    added_evidence: int | None
    added_target_ids: tuple[str, ...] | None
    gained_aspects: tuple[str, ...] | None
    recall: Recall | None = None
    rerank: RerankComparison | None = None


def outcome(key: str, trace: RetrievalTrace, stop_reason: str | None = None) -> str:
    """Attribute each unique target once across searches, using the final draft."""
    if not trace.complete_ranking:
        return "unknown"
    if not trace.searches:
        return "not_searched"
    if not any(key in step.candidate_ids for step in trace.searches):
        return "not_retrieved"
    if not any(key in step.returned_ids for step in trace.searches):
        return "below_limit"
    if not any(key in step.merged_ids for step in trace.searches):
        return "not_merged"
    if not trace.drafts:
        if stop_reason in ("researcher_unconfirmed", "critic_unconfirmed"):
            return stop_reason
        return "unknown"
    last = trace.drafts[-1]
    if last.writer_error:
        return "writer_failed"
    if key not in last.selected_ids:
        return "not_selected"
    if key not in last.cited_ids:
        return "not_cited"
    if key in trace.published_ids:
        return "published"
    if key in last.unverified_ids:
        return "verification_unavailable"
    return "rejected" if key in last.rejected_ids else "unknown"


def diagnose(
    directory: Path | None,
    label: Label,
    strategy: Strategy,
    repeat: int,
    elapsed: float,
    usage: dict[str, object],
    report: Report | None,
    audit: CitationAudit | None,
    grade: Judgment,
    extra: set[str],
) -> Diagnostic:
    trace = None
    corpus_matches = None
    if directory and report and audit:
        try:
            manifest = json.loads((directory / "manifest.json").read_bytes())
            # Redaction can change a frozen paragraph's snapshot and therefore its ID.
            expected = digest(
                "\n".join(audit.corpus[k].model_dump_json() for k in sorted(audit.corpus))
            )
            corpus_matches = manifest["dataset_hash"] == expected
            trace = RetrievalTrace.model_validate_json((directory / "retrieval.json").read_bytes())
        except (OSError, ValueError, KeyError, TypeError):
            # A legacy run without candidate lists cannot prove a ranking failure.
            pass
    targets = sorted(
        {doc for aspect in label.aspects for group in aspect.source_groups for doc in group}
    )
    target_ids: dict[str, str] = {}
    ranks: dict[str, tuple[int | None, ...]] = {}
    outcomes = dict.fromkeys(targets, "unknown")
    added: set[str] = set()
    if audit and report:
        for doc in targets:
            if doc not in audit.corpus:
                continue
            key = passage_evidence_id(audit.corpus[doc])
            target_ids[doc] = key
            if key in extra and audit.origin(key) == doc:
                added.add(key)
            if trace is None or not corpus_matches:
                continue
            ranks[doc] = tuple(
                step.candidate_ids.index(key) + 1 if key in step.candidate_ids else None
                for step in trace.searches
            )
            stage = outcome(key, trace, report.stop_reason)
            if any(key in step.merged_ids for step in trace.searches) and audit.origin(key) != doc:
                continue
            if stage == "published" and audit.citation(report, key) != doc:
                continue
            outcomes[doc] = stage
    known = bool(corpus_matches and trace and trace.complete_ranking)
    recall = trace_recall(label, target_ids, trace) if corpus_matches else None
    return Diagnostic(
        task_id=label.id,
        strategy=strategy,
        repeat=repeat,
        elapsed_seconds=elapsed,
        usage=usage,
        stop_reason=report.stop_reason if report else None,
        trace=trace,
        recall=recall,
        rerank=paired_recall(label, target_ids, trace, recall),
        corpus_matches=corpus_matches,
        target_ids=target_ids,
        ranks=ranks,
        outcomes=outcomes,
        counts=dict(Counter(outcomes.values())),
        required=grade.required,
        initial_retrieved=grade.initial_retrieved if known else None,
        retrieved=grade.retrieved if known else None,
        added_evidence=len(extra) if known else None,
        added_target_ids=tuple(sorted(added)) if known else None,
        gained_aspects=tuple(sorted(set(grade.retrieved) - set(grade.initial_retrieved)))
        if known
        else None,
    )
