"""Append attributable method evidence without replacing the ordinary PDF selection."""

from collections.abc import Sequence

from researchos.contracts import Evidence, Plan, Review, Task, TaskResult
from researchos.tools.component_evidence import component_choices
from researchos.tools.experimental_setup import setup_candidates, setup_choices
from researchos.tools.inference_cost import (
    comparison_cost_rows,
    cost_choices,
    design_question,
    row_leads,
)
from researchos.tools.pdf_index import contains_contact, procedure_context
from researchos.tools.procedure import (
    METHOD_HITS,
    STANDARD_HITS,
    explains_formula,
    formula_terms,
    matched_phrases,
)
from researchos.tools.result_rows import direct_result_context, named_result, ranked_rows
from researchos.tools.training_evidence import corpus_lead, training_choices

MAX_METHOD_SPANS = 16
# Two native rows, up to two adjacent captions and one attribution statement.
# The full serialized request is still checked against the approved token cap.
MAX_RESULT_SPANS = 5


def method_context(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    preferred: Sequence[str],
    limit: int,
    *,
    paper_count: int,
    plans: Sequence[Plan],
    reviews: Sequence[Review],
) -> tuple[tuple[str, ...], int]:
    """Allocate spare slots only after document coverage and caller limits."""
    capacity = min(MAX_METHOD_SPANS, len(entries))
    if limit >= capacity:
        return tuple(preferred), limit
    selected, count = procedure_context(
        entries, tasks, preferred, limit, extra=min(2 * paper_count, capacity - limit)
    )
    if count >= capacity:
        return selected, count
    latest = {task.id for task in plans[-1].tasks} if len(plans) > 1 else set()
    # During writing the final review is already present. Use only the review
    # which caused this search, just as we did during the critic's pass.
    previous = len(plans) - 2
    if 0 <= previous < len(reviews):
        trigger = reviews[previous]
        if trigger.gap and trigger.gap.gap_id == plans[-1].gap_id:
            selected = retain_gap_evidence(
                entries, tasks, selected, latest, trigger, extra=min(4, capacity - count)
            )
    selected = retain_formulas(entries, tasks, selected, extra=capacity - len(selected))
    selected = retain_training_steps(entries, tasks, selected, extra=capacity - len(selected))
    selected = retain_results(
        entries, tasks, selected, min(len(entries), len(selected) + MAX_RESULT_SPANS)
    )
    capacity = max(capacity, len(selected))
    selected = retain_method_coverage(
        entries, tasks, selected, latest, extra=capacity - len(selected)
    )
    # Revisit a split comparison only after the existing ordered selection.
    # This spends residual room inside the same five-slot result allowance.
    capacity = min(len(entries), MAX_METHOD_SPANS + MAX_RESULT_SPANS)
    if len(selected) < capacity:
        selected = retain_direct_comparison(entries, tasks, selected, capacity)
        selected = retain_implementation_pair(entries, tasks, selected, capacity)
        selected = retain_cost_rows(entries, tasks, selected, capacity)
    return selected, len(selected)


def retain_cost_rows(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    selected: Sequence[str],
    capacity: int,
) -> tuple[str, ...]:
    """Look up rows in this pair's own returned evidence, never outside the original scope."""
    kept = dict.fromkeys(selected)
    by_id = {entry.evidence_id: entry for entry in entries}
    for task, _ in tasks:
        if len(kept) >= capacity:
            break
        if task.query.limit != METHOD_HITS or len(task.library_ids or ()) != 2:
            continue
        matched = [pair for pair in tasks if pair[0].library_ids == task.library_ids]
        pool = list(
            dict.fromkeys(
                span for _, hit in matched for span in _comparison_spans(hit, by_id, per_page=False)
            )
        )
        design = any(design_question(t.objective, t.query.terms) for t, _ in matched)
        for key in comparison_cost_rows(task.query.terms, pool, design=design):
            if len(kept) < capacity:
                kept[key] = None
    return tuple(kept)


def _comparison_spans(
    result: TaskResult, by_id: dict[str, Evidence], *, per_page: bool
) -> list[tuple[str, str, str]]:
    # Original page snapshots are the unit for a caption join, while a
    # method may be introduced and defined on different pages of one paper.
    return [
        (key, item.snapshot_id if per_page else item.source_id, item.exact_span)
        for key in result.evidence_ids
        if (item := by_id.get(key))
        and item.locator.table_index is None
        and item.locator.page is not None
        and not contains_contact(item.exact_span)
    ]


def retain_implementation_pair(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    selected: Sequence[str],
    capacity: int,
) -> tuple[str, ...]:
    """Keep a matched pair together, then at most one lead per paper from the same task."""
    by_id = {entry.evidence_id: entry for entry in entries}
    kept = dict.fromkeys(selected)
    for task, result in tasks:
        if task.query.limit != METHOD_HITS or len(task.library_ids or ()) != 2:
            continue
        spans = _comparison_spans(result, by_id, per_page=False)
        _, pair = setup_candidates(task.objective, task.query.terms, spans, {}, STANDARD_HITS)
        if len(pair) != 2 or len({by_id[key].source_id for key in pair}) != 2:
            continue
        if len(kept.keys() | set(pair)) > capacity:
            continue
        kept.update(dict.fromkeys(pair))
        heads = set(result.evidence_ids[:2])
        seen: set[str] = set()
        for key, paper, _ in spans:
            if key in heads and paper not in seen and len(kept) < capacity:
                kept[key] = None
                seen.add(paper)
    return tuple(kept)


def retain_direct_comparison(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    selected: Sequence[str],
    capacity: int,
) -> tuple[str, ...]:
    """Supplement a confirmed result with the other paper's explicit header and row."""
    by_id = {entry.evidence_id: entry for entry in entries}
    retained = dict.fromkeys(selected)
    for task, result in tasks:
        if len(retained) >= capacity:
            break
        if task.query.limit != METHOD_HITS or len(task.library_ids or ()) != 2:
            continue
        spans = _comparison_spans(result, by_id, per_page=True)
        candidates = direct_result_context(task.objective, task.query.terms, spans)
        if not candidates:
            continue
        offsets = {
            key: (loc.page, loc.start)
            for key, _, _ in spans
            if (loc := by_id[key].locator).page is not None
        }
        rows, _ = ranked_rows(task.objective, task.query.terms, spans, offsets)
        if len(rows) == 1 and rows[0] in retained:
            anchor = by_id[rows[0]]
            others = [
                k
                for k in candidates
                if by_id[k].source_id != anchor.source_id
                and by_id[k].snapshot_id != anchor.snapshot_id
            ]
            if len(others) == 1:
                retained[others[0]] = None
    return tuple(retained)


def retain_results(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    selected: Sequence[str],
    capacity: int,
) -> tuple[str, ...]:
    """Reunite a native table and caption already returned in the same study."""
    spans = [
        (item.evidence_id, item.snapshot_id, item.exact_span)
        for item in entries
        if item.locator.table_index is None
    ]
    offsets = {
        item.evidence_id: (item.locator.page, item.locator.start)
        for item in entries
        if item.locator.page is not None
    }
    snapshots = {item.evidence_id: item.snapshot_id for item in entries}
    retained = dict.fromkeys(selected)
    for task, result in tasks:
        if not task.library_ids or not (
            task.query.limit == METHOD_HITS
            or (
                task.query.limit == STANDARD_HITS and named_result(task.objective, task.query.terms)
            )
        ):
            continue
        rows, support = ranked_rows(task.objective, task.query.terms, spans, offsets)
        bound = {snapshots[k] for k in rows if k in result.evidence_ids}
        for key in (*rows, *support):
            if len(retained) >= capacity:
                return tuple(retained)
            if key in result.evidence_ids or (key in support and snapshots[key] in bound):
                retained[key] = None
    return tuple(retained)


def retain_gap_evidence(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    selected: Sequence[str],
    latest: set[str],
    review: Review,
    *,
    extra: int,
) -> tuple[str, ...]:
    """Append reviewed evidence and one repeated gap hit without evicting a selection."""
    if extra <= 0 or not any(
        task.id not in latest and task.library_ids and task.query.limit == METHOD_HITS
        for task, _ in tasks
    ):
        return tuple(selected)
    earlier = {
        key for task, result in tasks if task.id not in latest for key in result.evidence_ids
    }
    available = {
        item.evidence_id: item
        for item in entries
        if item.evidence_id in earlier and item.evidence_id not in selected
    }
    # A renewed match to the same exact excerpt can answer the critic's gap.
    # Ranks only have meaning within the new search, never across raw scores.
    repeated = [
        key
        for task, result in tasks
        if task.id in latest
        for key in result.evidence_ids[:3]
        if (item := available.get(key))
        and item.locator.table_index is None
        and not contains_contact(item.exact_span)
    ]
    priority = (*review.counter_ids, *repeated[:1], *review.support_ids)
    additions = dict.fromkeys(key for key in priority if key in available)
    return (*selected, *tuple(additions)[:extra])


def retain_formulas(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    selected: Sequence[str],
    *,
    extra: int,
) -> tuple[str, ...]:
    """Use spare slots for at most one unselected equation per source."""
    if extra <= 0:
        return tuple(selected)
    available = {item.evidence_id: item for item in entries if item.evidence_id not in selected}
    equations: dict[str, str] = {}
    for task, result in tasks:
        if not task.library_ids:
            continue
        names = formula_terms(task.objective, task.query.terms)
        if not names:
            continue
        for key in result.evidence_ids:
            item = available.get(key)
            if (
                item
                and item.source_id not in equations
                and item.locator.table_index is None
                and explains_formula(item.exact_span, names)
            ):
                equations[item.source_id] = key
                if len(equations) == extra:
                    return (*selected, *equations.values())
    return (*selected, *equations.values())


def retain_training_steps(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    selected: Sequence[str],
    *,
    extra: int,
) -> tuple[str, ...]:
    """Keep returned training steps and component settings from an expanded PDF task."""
    if extra <= 0:
        return tuple(selected)
    by_id = {item.evidence_id: item for item in entries}
    retained = dict.fromkeys(selected)
    for task, result in tasks:
        if not task.library_ids or task.query.limit != METHOD_HITS:
            continue
        spans = tuple(
            (key, item.source_id, item.exact_span)
            for key in result.evidence_ids
            if (item := by_id.get(key)) and item.locator.table_index is None
        )
        offsets = {
            key: (loc.page, loc.start)
            for key, _, _ in spans
            if (loc := by_id[key].locator).page is not None
        }
        for key in (
            *training_choices(task.objective, task.query.terms, spans),
            *component_choices(task.objective, task.query.terms, spans),
            *row_leads(task.query.terms, spans, offsets, STANDARD_HITS),
            *cost_choices(task.objective, task.query.terms, spans),
            *setup_choices(task.objective, task.query.terms, spans, offsets, STANDARD_HITS),
        ):
            retained[key] = None
            if len(retained) == len(selected) + extra:
                return tuple(retained)
    return tuple(retained)


def retain_method_coverage(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    selected: Sequence[str],
    latest: set[str],
    *,
    extra: int,
) -> tuple[str, ...]:
    """Protect per-paper leaders and a term-rich follow-up within the remaining budget."""
    if extra <= 0:
        return tuple(selected)
    by_id = {item.evidence_id: item for item in entries}
    heads: dict[str, None] = {}
    leads: dict[str, None] = {}
    followups: dict[str, int] = {}
    for task, result in tasks:
        if not task.library_ids or task.query.limit != METHOD_HITS:
            continue
        seen: set[str] = set()
        for rank, key in enumerate(result.evidence_ids, 1):
            item = by_id.get(key)
            if not item or item.locator.table_index is not None:
                continue
            if rank <= 2 and key in selected and item.exact_span.startswith(("(", "（")):
                for earlier in result.evidence_ids:
                    prev = by_id.get(earlier)
                    if (
                        prev
                        and earlier not in selected
                        and prev.locator.table_index is None
                        and prev.source_id == item.source_id
                        and prev.snapshot_id == item.snapshot_id
                        and prev.locator.page == item.locator.page
                        and prev.locator.start < item.locator.start < prev.locator.end
                        and corpus_lead(
                            task.objective,
                            item.exact_span,
                            prev.exact_span[: item.locator.start - prev.locator.start],
                        )
                    ):
                        leads[earlier] = None
                        break
            if key not in selected and not contains_contact(item.exact_span):
                if task.id in latest:
                    matches = matched_phrases(item.exact_span, task.query.terms)
                    if matches >= 2:
                        followups[key] = matches
                elif rank <= len(task.library_ids) and item.source_id not in seen:
                    heads[key] = None
            seen.add(item.source_id)
    best = (max(followups, key=followups.__getitem__),) if followups else ()
    additions = dict.fromkeys((*leads, *best, *heads))
    return (*selected, *tuple(additions)[:extra])
