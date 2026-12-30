"""Choose up to three papers to read after an update. No network or library access."""

from dataclasses import dataclass
from pathlib import Path

from researchos.contracts import PaperStudy
from researchos.research_update import ResearchUpdate, WorkChange, compare_archives
from researchos.topic_registry import ReadingSuggestion, TopicRegistry, reading_suggestions


@dataclass(frozen=True)
class _Candidate:
    change: WorkChange
    key: str
    origin: str
    role: str
    order: tuple[int, int, str]
    counter: bool
    original_query: bool


def _candidates(update: ResearchUpdate, old: TopicRegistry, new: TopicRegistry) -> list[_Candidate]:
    challenged = {c.counter_work_id for c in update.challenges}
    supports = {new.evidence[c.support_evidence_id].work_id for c in update.challenges}
    result = []
    for origin, changes, registry in (
        ("added", update.added, new),
        ("revised", update.revised, new),
        ("not_rediscovered", update.not_rediscovered, old),
        ("repeated", update.repeated, new),
    ):
        counters = {k for review in registry.reviews for k in review.counter_work_ids}
        for change in changes:
            keys = change.after_ids or change.before_ids
            # A cross-archive alias may link several previously separate records.
            # Never silently select a single version from such a group.
            if max(len(change.before_ids), len(change.after_ids)) != 1:
                continue
            (key,) = keys
            work = registry.works[key]
            if not work.evidence_ids or any(
                registry.sources[s].source_type != "paper" for s in work.source_ids
            ):
                continue
            cited = any(registry.claims[c].kind in ("fact", "inference") for c in work.claim_ids)
            tasks = [registry.tasks[t] for t in work.task_ids]
            original = any(t.task.search_intent == "original" for t in tasks)
            counter = key in counters
            rank = min((t.work_ids.index(key) + 1 for t in tasks), default=10**6)
            if registry is new and key in challenged:
                priority, role = 0, "challenge"
            elif registry is new and key in supports:
                priority, role = 1, "support"
            elif origin == "revised":
                priority, role = 2, "version"
            elif origin == "repeated":
                continue
            elif registry is new and original and cited and not counter:
                priority, role = 3, "original_query"
            elif registry is old and counter:
                priority, role = 4, "prior_counter"
            elif registry is new and counter:
                priority, role = 5, "new_counter"
            elif cited:
                priority, role = 6, "prior_citation" if registry is old else "new_citation"
            else:
                continue
            result.append(
                _Candidate(change, key, origin, role, (priority, rank, key), counter, original)
            )
    return result


def _bound_version(registry: TopicRegistry, key: str, paper: ReadingSuggestion) -> bool:
    # A DOI, later metadata or a local PDF hash cannot pin the version of prior evidence.
    work = registry.works[key]
    expected = "https://arxiv.org/abs/" + (paper.identifier or "").removeprefix("arxiv:")
    return (
        paper.version_status == "pinned"
        and bool(work.evidence_ids)
        and all(registry.evidence[e].version_url == expected for e in work.evidence_ids)
        and not any(registry.sources[s].library_id for s in work.source_ids)
    )


def missed_citations(
    update: ResearchUpdate, old: TopicRegistry, new: TopicRegistry
) -> tuple[tuple[ReadingSuggestion, ...], int]:
    """Only recover previously cited, independently identifiable versions absent now."""
    rows: list[ReadingSuggestion] = []
    unbound = 0
    for item in sorted(_candidates(update, old, new), key=lambda item: item.order):
        if item.origin != "not_rediscovered":
            continue
        count = sum(
            old.claims[c].kind in ("fact", "inference") for c in item.change.prior_claim_ids
        )
        if not count:
            continue
        (paper,) = reading_suggestions(old, 1, pinned=(item.key,))
        if not _bound_version(old, item.key, paper):
            unbound += 1
            continue
        rows.append(
            paper.model_copy(
                update={
                    "pinned": False,
                    "reason": f"上次报告中有 {count} 条事实或推论引用了这篇论文。",
                }
            )
        )
    return tuple(rows), unbound


def plan_reading(before: Path, after: Path, limit: int = 3) -> dict[str, object]:
    """Cover different review needs first. Never treat rank or intent as proof."""
    if type(limit) is not int or not 1 <= limit <= 3:
        raise ValueError("精读名额须为 1 至 3")
    update, old, new, _ = compare_archives(before, after)
    candidates = _candidates(update, old, new)
    chosen: list[dict[str, object]] = []
    seen: set[str] = set()
    identifiers: list[str] = []
    paired: set[str] = set()
    while candidates and len(chosen) < limit:
        # If several conflicts exist, pair the selected counterexample with
        # its own support, not a more highly ranked, unrelated support.
        item = min(
            candidates,
            key=lambda c: (c.role != "support" or c.key not in paired, c.role in seen, c.order),
        )
        candidates.remove(item)
        registry = new if item.change.after_ids else old
        if item.role == "challenge":
            paired.update(
                new.evidence[c.support_evidence_id].work_id
                for c in update.challenges
                if c.counter_work_id == item.key
            )
        (paper,) = reading_suggestions(registry, 1, pinned=(item.key,))
        seen.add(item.role)
        auto = _bound_version(registry, item.key, paper)
        warning = paper.warning
        if not auto and paper.version_status == "pinned":
            warning = (warning or "") + "请手动核对证据快照版本和原件，题录版本不能代替证据版本。"
        if auto and paper.identifier:
            identifiers.append(paper.identifier)
        chosen.append(
            {
                "archive": "after" if registry is new else "before",
                "change": item.origin,
                "role": item.role,
                "work_id": paper.work_id,
                "title": paper.title,
                "material": paper.material,
                "counter_candidate": item.counter,
                "original_search": item.original_query,
                "identifier": paper.identifier,
                "version_status": paper.version_status,
                "manual_check": not auto,
                "warning": warning,
            }
        )
    papers = None
    manual_groups = sum(
        max(len(c.before_ids), len(c.after_ids)) > 1
        for group in (update.added, update.revised, update.not_rediscovered, update.repeated)
        for c in group
    )
    if chosen and len(identifiers) == len(chosen) and not manual_groups:
        study = PaperStudy(identifiers=tuple(identifiers))
        if len(study.identifiers) == len(chosen):
            papers = study.identifiers
    return {
        "version": "update-reading-v1",
        "before_run_id": update.before_run_id,
        "after_run_id": update.after_run_id,
        "warnings": update.warnings,
        "selected": chosen,
        "paper_identifiers": papers,
        "manual_groups": manual_groups,
        "allow_download": False,
        "external_requests": 0,
        "model_requests": 0,
    }
