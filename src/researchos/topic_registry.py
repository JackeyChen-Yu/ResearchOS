"""Project one delivered study onto works, discoveries, reviewed evidence and citations.

A task result describes discovery, a review describes a critic's assessment and a published
claim describes citation. None of these relations implies either of the other two.
"""

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Literal
from urllib.parse import unquote

from pydantic import TypeAdapter

from researchos.contracts import (
    Claim,
    Contract,
    Evidence,
    PaperTool,
    Plan,
    Report,
    Review,
    SearchIntent,
    Snapshot,
    Source,
    StudyPaper,
    Task,
    TaskResult,
)
from researchos.evidence.ledger import Ledger, canonical_url, digest, span_evidence_id
from researchos.evidence.report import invalid_claims, references
from researchos.persistence.redact import Redactor
from researchos.storage import read_rows
from researchos.tools.papers import study_identifier


class Work(Contract):
    work_id: str
    identifiers: tuple[str, ...]
    source_ids: tuple[str, ...]
    task_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    claim_ids: tuple[str, ...]


class Discovery(Contract):
    plan_version: int
    gap_id: str | None
    task: Task
    result: TaskResult
    work_ids: tuple[str, ...]


class Passage(Evidence):
    work_id: str
    task_ids: tuple[str, ...]
    claim_ids: tuple[str, ...]
    reference_number: int | None
    version: str | None
    version_url: str | None
    provider: PaperTool | None
    snapshot_sha256: str


class CitedClaim(Claim):
    location: Literal["summary", "section", "limitations"]
    section: str | None
    work_ids: tuple[str, ...]
    task_ids: tuple[str, ...]


class Assessment(Review):
    support_work_ids: tuple[str, ...]
    counter_work_ids: tuple[str, ...]


class TopicRegistry(Contract):
    version: Literal["topic-registry-v1"] = "topic-registry-v1"
    question: str
    works: dict[str, Work]
    sources: dict[str, Source]
    tasks: dict[str, Discovery]
    evidence: dict[str, Passage]
    claims: dict[str, CitedClaim]
    reviews: tuple[Assessment, ...]
    study_papers: tuple[StudyPaper, ...]


type VersionStatus = Literal["pinned", "doi", "unknown", "multiple", "unavailable"]
type ReadingMaterial = Literal["metadata", "abstract", "full_text", "snippet"]


class ReadingSuggestion(Contract):
    """A draft handoff only. No passage text, source URL or download permission."""

    work_id: str
    title: str
    identifier: str | None
    identifiers: tuple[str, ...]
    reason: str
    conflict: bool
    can_prefill: bool
    material: ReadingMaterial
    version_status: VersionStatus
    pinned: bool
    warning: str | None
    search_intents: tuple[SearchIntent, ...] = ()
    cited: bool = False


def _unique(keys: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(keys))


def _identifiers(source: Source) -> set[str]:
    keys: set[str] = set()
    if source.library_id:
        keys.add(f"library:{source.library_id}")
    for value in (source.arxiv_id, source.doi, str(source.canonical_url)):
        if not value:
            continue
        try:
            # The version belongs to each snapshot, not to the merged work.
            keys.add(study_identifier(value)[0])
        except ValueError:
            continue
    if source.canonical_url and not any(k.startswith(("arxiv:", "doi:")) for k in keys):
        keys.add("url:" + canonical_url(str(source.canonical_url)))
    return keys


def _group_sources(
    sources: Mapping[str, Source], papers: Sequence[StudyPaper]
) -> tuple[dict[str, str], dict[str, set[str]]]:
    """Join explicit ledger aliases and normalized identifiers, including late bridges."""
    parents = {key: key for key in sources}
    aliases: dict[str, str] = {}
    identifiers: dict[str, set[str]] = {}

    def root(key: str) -> str:
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    for key, source in sources.items():
        if source.source_id != key or (source.work_id and source.work_id not in sources):
            raise ValueError("来源编号或合并记录不属于本次任务")
        identifiers[key] = _identifiers(source)
        for paper in papers:
            if (
                source.library_id
                and paper.library_id == source.library_id
                and paper.status in ("local", "downloaded", "duplicate")
            ):
                if paper.sha256 != source.content_hash:
                    raise ValueError("指定论文与已登记的 PDF 文件版本不匹配")
                identifiers[key].add(study_identifier(paper.identifier)[0])
        for identity in (*sorted(identifiers[key]), "source:" + (source.work_id or key)):
            left, right = root(key), root(aliases.setdefault(identity, key))
            parents[max(left, right)] = min(left, right)

    groups: dict[str, set[str]] = defaultdict(set)
    for key, identities in identifiers.items():
        groups[root(key)].update(identities)
    names = {group: min(keys, default=group) for group, keys in groups.items()}
    return (
        {key: names[root(key)] for key in sources},
        {names[group]: keys for group, keys in groups.items()},
    )


def _verify_materials(report: Report, ledger: Ledger) -> None:
    # Verify the exact original storage format before projecting links for display.
    if (
        invalid_claims(report, ledger)
        or references(report, ledger, archived=True) != report.references
    ):
        raise ValueError("报告中的主张、引用顺序或来源与原证据不一致")
    if any(ledger.sources.get(s.source_id) != s for s in report.leads):
        raise ValueError("文献线索不属于本次任务")
    for key, row in ledger.evidence.items():
        if (
            row.evidence_id != key
            or key != span_evidence_id(row.snapshot_id, row.locator.start, row.locator.end)
            or not ledger.verifies(key)
            or ledger.snapshots[row.snapshot_id].snapshot_id != row.snapshot_id
        ):
            raise ValueError("证据与快照、片段或版本不匹配")


def _version_url(identities: set[str], snapshot: Snapshot) -> str | None:
    # A merged Source may have been updated to a later version or a journal DOI.
    # Only link the preprint when this particular snapshot supplies its version.
    version = snapshot.version
    if not version or not re.fullmatch(r"v[1-9][0-9]{0,5}", version):
        return None
    ids = [key.removeprefix("arxiv:") for key in identities if key.startswith("arxiv:")]
    return f"https://arxiv.org/abs/{ids[0]}{version}" if len(ids) == 1 else None


def build_registry(
    report: Report,
    ledger: Ledger,
    plans: Sequence[Plan],
    results: Mapping[str, TaskResult],
    reviews: Sequence[Review] = (),
) -> TopicRegistry:
    """Index a single study in plan order without re-running or modifying its graph."""
    _verify_materials(report, ledger)
    source_work, aliases = _group_sources(ledger.sources, report.study_papers)
    owner = {key: source_work[row.source_id] for key, row in ledger.evidence.items()}

    def works(keys: Iterable[str]) -> tuple[str, ...]:
        return _unique(owner[k] for k in keys)

    tasks: dict[str, Discovery] = {}
    found: dict[str, list[str]] = defaultdict(list)
    for version, plan in enumerate(plans, 1):
        if version != plan.version:
            raise ValueError("研究计划版本不连续")
        for task in plan.tasks:
            result = results.get(task.id)
            if not result or task.id in tasks or task.id != result.task_id:
                raise ValueError("研究任务与检索结果未一一对应")
            if (
                not set(result.evidence_ids) <= owner.keys()
                or not set(result.source_ids) <= source_work.keys()
            ):
                raise ValueError("检索结果含未登记的证据或来源")
            if (
                (result.status == "completed") != bool(result.evidence_ids)
                or len(set(result.evidence_ids)) != len(result.evidence_ids)
                or (
                    result.source_ids
                    and not {ledger.evidence[k].source_id for k in result.evidence_ids}
                    <= set(result.source_ids)
                )
            ):
                raise ValueError("发现路径中的任务状态、证据或来源不符")
            for key in result.evidence_ids:
                found[key].append(task.id)
            # A ledger entry remembers the first task. All subsequent discoveries
            # of the identical passage live in the per-task results.
            tasks[task.id] = Discovery(
                plan_version=version,
                gap_id=plan.gap_id,
                task=task,
                result=result,
                work_ids=_unique(
                    [*(source_work[s] for s in result.source_ids), *works(result.evidence_ids)]
                ),
            )
    if results.keys() != tasks.keys() or any(
        row.task_id not in found[key] for key, row in ledger.evidence.items()
    ):
        raise ValueError("记录的发现路径与任务计划不匹配")

    claims: dict[str, CitedClaim] = {}
    cited_by: dict[str, list[str]] = defaultdict(list)

    def link(
        items: Sequence[Claim],
        location: Literal["summary", "section", "limitations"],
        section: str | None = None,
    ) -> None:
        for item in items:
            claims[item.claim_id] = CitedClaim(
                **item.model_dump(),
                location=location,
                section=section,
                work_ids=works(item.evidence_ids),
                task_ids=_unique(t for k in item.evidence_ids for t in found[k]),
            )
            for key in item.evidence_ids:
                cited_by[key].append(item.claim_id)

    link(report.summary_claims, "summary")
    for section in report.sections:
        link(section.claims, "section", section.title)
    link(report.limitations, "limitations")
    numbers = {ref.evidence.evidence_id: ref.number for ref in report.references}
    passages = {}
    for key, row in ledger.evidence.items():
        snapshot = ledger.snapshots[row.snapshot_id]
        passages[key] = Passage(
            **row.model_dump(),
            work_id=owner[key],
            task_ids=_unique(found[key]),
            claim_ids=tuple(cited_by[key]),
            reference_number=numbers.get(key),
            version=snapshot.version,
            version_url=_version_url(aliases[owner[key]], snapshot),
            provider=snapshot.provider,
            snapshot_sha256=snapshot.content_hash,
        )

    assessments = []
    for review in reviews:
        if not set(review.support_ids + review.counter_ids) <= owner.keys():
            raise ValueError("审查记录引用了未知证据")
        assessments.append(
            Assessment(
                **review.model_dump(),
                support_work_ids=works(review.support_ids),
                counter_work_ids=works(review.counter_ids),
            )
        )
    return TopicRegistry(
        question=report.question,
        sources=dict(ledger.sources),
        works={
            key: Work(
                work_id=key,
                identifiers=tuple(sorted(identities)),
                source_ids=tuple(s for s, work in source_work.items() if key == work),
                task_ids=tuple(t for t, step in tasks.items() if key in step.work_ids),
                evidence_ids=tuple(e for e, work in owner.items() if key == work),
                claim_ids=tuple(c for c, claim in claims.items() if key in claim.work_ids),
            )
            for key, identities in sorted(aliases.items())
        },
        tasks=tasks,
        evidence=passages,
        claims=claims,
        reviews=tuple(assessments),
        study_papers=report.study_papers,
    )


def select_works(
    registry: TopicRegistry,
    limit: int = 3,
    *,
    pinned: Sequence[str] = (),
    excluded: Sequence[str] = (),
    strategy: Literal["discovery", "evidence"] = "discovery",
) -> tuple[str, ...]:
    """Suggest a reading shortlist, prioritizing new questions, then rank. No fetching."""
    if strategy not in ("discovery", "evidence"):
        raise ValueError("精读策略无效")
    return _shortlist(registry, limit, pinned, excluded, use_evidence=strategy == "evidence")


def _shortlist(
    registry: TopicRegistry,
    limit: int,
    pinned: Sequence[str],
    excluded: Sequence[str],
    priority: Mapping[str, int] | None = None,
    *,
    use_evidence: bool = False,
) -> tuple[str, ...]:
    selected = list(_unique(pinned))
    avoid = set(excluded)
    if (
        type(limit) is not int
        or not 1 <= limit <= 3
        or len(selected) > limit
        or avoid.intersection(selected)
        or not avoid.union(selected) <= (registry.works if priority is None else priority).keys()
    ):
        raise ValueError("精读名额、固定或排除的文献无效")
    ranks: dict[str, list[int]] = defaultdict(list)
    for task in registry.tasks.values():
        for rank, work_key in enumerate(task.work_ids, 1):
            ranks[work_key].append(rank)
    covered = {t for key in selected for t in registry.works[key].task_ids}
    candidates = set(ranks if priority is None else priority)
    # A supplemental search for the same intent is not another independent
    # reason to read a paper. Cover each intent and citation role once.
    roles: dict[str, set[str]] = defaultdict(set)
    if use_evidence:
        counters = {k for review in registry.reviews for k in review.counter_work_ids}
        for key in candidates:
            work = registry.works[key]
            if not work.evidence_ids:
                continue
            if key in counters:
                roles[key].add("counter")
            for claim in work.claim_ids:
                if (kind := registry.claims[claim].kind) in ("fact", "inference"):
                    roles[key].add(kind)
    seen_roles = {role for k in selected for role in roles[k]}
    seen_intents = {registry.tasks[t].task.search_intent for t in covered}

    def evidence_order(key: str) -> tuple[int, ...]:
        if not use_evidence:
            return ()
        work = registry.works[key]
        intents = {registry.tasks[t].task.search_intent for t in work.task_ids}
        return (
            -int(bool(work.evidence_ids)),
            -len(roles[key] - seen_roles),
            -int(bool(roles[key])),
            -int(bool(intents - seen_intents)),
            # Repeated discovery is a weak tie-breaker, not corroboration.
            # Preserve the strongest per-search rank before counting repeats.
            min(ranks[key], default=0),
        )

    while len(selected) < limit:
        remaining = candidates.difference(selected, avoid)
        if not remaining:
            break

        best = min(
            remaining,
            key=lambda key: (
                priority[key] if priority is not None else 0,
                *evidence_order(key),
                -len(set(registry.works[key].task_ids) - covered),
                -len(ranks[key]),
                min(ranks[key], default=0),
                key,
            ),
        )
        selected.append(best)
        covered.update(registry.works[best].task_ids)
        seen_roles.update(roles[best])
        seen_intents.update(
            registry.tasks[t].task.search_intent for t in registry.works[best].task_ids
        )
    return tuple(selected)


def _public_doi(value: str) -> bool:
    # Restrict the suffix for automatic handoff. Never copy credentials, query
    # strings, encoded delimiters or filesystem paths from a malformed record.
    return (
        re.fullmatch(r"doi:10\.\d{4,9}/[a-z0-9().:;_+/-]+", value) is not None
        and not re.search(r"//|\.\./|:/|/(?:users|home|private|tmp|volumes)/", value)
        and Redactor().text(value) == value
    )


def _public_work_id(key: str) -> str:
    if _public_doi(key) or key.startswith(("library:", "arxiv:")):
        return key
    return "source:" + digest(key)


def _reading_title(sources: Sequence[Source]) -> str:
    for source in sources:
        title = " ".join(source.title.split())
        decoded = unquote(title)
        if (
            title
            and Redactor().text(decoded) == decoded
            and not re.search(r"://|\\|(?:^|[\s(\"'])\.{0,2}~?/", decoded)
        ):
            return title[:1000]
    return "题名待核实"


def _reading_target(
    registry: TopicRegistry, work: Work
) -> tuple[VersionStatus, str | None, tuple[str, ...]]:
    """Recover explicit versions before falling back to a single observed DOI."""
    bases = {k for k in work.identifiers if k.startswith("arxiv:")}
    dois = sorted(k for k in work.identifiers if _public_doi(k))
    versions: dict[str, set[str]] = defaultdict(set)
    pdf_hashes: set[str] = set()

    def observe(value: str | None, version: str | None = None) -> None:
        if not value:
            return
        try:
            base, suffix = study_identifier(value)
        except ValueError:
            return
        if base in bases:
            for label in (suffix, version):
                if label and re.fullmatch(r"v[1-9][0-9]{0,5}", label):
                    versions[base].add(label)

    for key in work.evidence_ids:
        observe(registry.evidence[key].version_url)
    for key in work.source_ids:
        source = registry.sources[key]
        observe(source.arxiv_id)
        observe(source.doi)
        observe(str(source.canonical_url) if source.canonical_url else None)
        if source.library_id:
            pdf_hashes.add(source.content_hash)
            for paper in registry.study_papers:
                if (
                    paper.status != "missing"
                    and paper.library_id == source.library_id
                    and paper.sha256 == source.content_hash
                ):
                    observe(paper.identifier, paper.version)

    preprints = [
        base + version
        for base in sorted(bases)
        for version in sorted(versions[base], key=lambda v: int(v[1:])) or [""]
    ]
    choices = tuple(preprints + dois)
    if max(len(preprints), len(dois), len(pdf_hashes)) > 1:
        return "multiple", None, choices
    if preprints and preprints[0] not in bases:
        return "pinned", preprints[0], choices
    if dois:
        return "doi", dois[0], choices
    return ("unknown" if bases else "unavailable"), None, choices


def reading_suggestions(
    registry: TopicRegistry,
    limit: int = 3,
    *,
    pinned: Sequence[str] = (),
    excluded: Sequence[str] = (),
    include_remaining: bool = False,
) -> tuple[ReadingSuggestion, ...]:
    """Rank at most three suggestions. Optionally append other works for local browsing."""
    targets = {
        key: _reading_target(registry, work)
        for key, work in registry.works.items()
        if all(registry.sources[s].source_type == "paper" for s in work.source_ids)
    }
    priority = {
        key: 0 if identifier else 1 if choices else 2
        for key, (_, identifier, choices) in targets.items()
    }
    lookup = {_public_work_id(key): key for key in targets}
    fixed = tuple(lookup.get(k, k) for k in pinned)
    avoid = tuple(lookup.get(k, k) for k in excluded)
    selected = _shortlist(registry, limit, fixed, avoid, priority)
    if include_remaining:
        remaining = set(targets).difference(avoid, selected)
        # The rest form an inventory, not additional slots in the reading plan.
        selected += tuple(
            sorted(
                remaining,
                key=lambda k: (
                    not registry.works[k].evidence_ids,
                    priority[k],
                    -len(registry.works[k].task_ids),
                    k,
                ),
            )
        )
    conflicts: set[str] = set()
    for review in registry.reviews:
        if (
            review.verdict == "conflict"
            and review.support_ids
            and review.counter_ids
            and set(review.support_ids).isdisjoint(review.counter_ids)
        ):
            conflicts.update(review.support_work_ids + review.counter_work_ids)

    suggestions = []
    for key in selected:
        work = registry.works[key]
        status, identifier, choices = targets[key]
        scopes = {registry.evidence[item].scope for item in work.evidence_ids}
        material: ReadingMaterial = "metadata"
        if "full_text" in scopes:
            material = "full_text"
        elif "abstract" in scopes:
            material = "abstract"
        elif "snippet" in scopes:
            material = "snippet"
        reasons = ["已手动固定"] if key in fixed else []
        if work.task_ids:
            reasons.append(f"在 {len(work.task_ids)} 个检索任务中发现")
        else:
            reasons.append("归档题录线索，未记录发现路径")
        if work.claim_ids:
            reasons.append(f"关联报告中 {len(work.claim_ids)} 条主张")
        if key in conflicts:
            reasons.append("涉及审查标记的证据冲突，建议核对原文")
        warning = {
            "metadata": "仅有题录，暂无可引用证据，需确认全文可用性。",
            "abstract": "仅有摘要证据，需核对全文。",
            "snippet": "仅有片段证据，需核对全文。",
            "full_text": "",
        }[material] + {
            "pinned": "",
            "doi": "DOI 未指定具体文件版本。",
            "multiple": "存在多个版本或标识，请核对后手动选择。",
            "unknown": "归档缺少 arXiv 版本号，请手动确认。",
            "unavailable": "缺少可用的 DOI 或 arXiv 标识，请手动核实。",
        }[status]
        suggestions.append(
            ReadingSuggestion(
                work_id=_public_work_id(key),
                title=_reading_title([registry.sources[s] for s in work.source_ids]),
                identifier=identifier,
                identifiers=choices,
                reason="，".join(reasons) + "。",
                conflict=key in conflicts,
                can_prefill=identifier is not None,
                material=material,
                version_status=status,
                pinned=key in fixed,
                warning=warning or None,
                search_intents=tuple(
                    dict.fromkeys(
                        intent
                        for task in work.task_ids
                        if (intent := registry.tasks[task].task.search_intent) is not None
                    )
                ),
                cited=bool(work.claim_ids),
            )
        )
    return tuple(suggestions)


def _index[T: Contract](path: Path, model: type[T], field: str) -> dict[str, T]:
    rows = read_rows(path, model)
    index = {str(getattr(item, field)): item for item in rows}
    if len(rows) != len(index):
        raise ValueError("同一任务的账本存在重复编号")
    return index


def _file(directory: Path, name: str) -> Path:
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("运行目录不允许重定向")
    path = directory / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("需要同一运行目录中完整的研究文件")
    return path


def _load_materials(directory: Path) -> tuple[Report, Ledger]:
    ledger = Ledger()
    ledger.sources = _index(_file(directory, "sources.jsonl"), Source, "source_id")
    ledger.work_by_source = {k: s.work_id or k for k, s in ledger.sources.items()}
    ledger.snapshots = _index(_file(directory, "snapshots.jsonl"), Snapshot, "snapshot_id")
    ledger.evidence = _index(_file(directory, "evidence.jsonl"), Evidence, "evidence_id")
    report = Report.model_validate_json(_file(directory, "report.json").read_bytes())
    return report, ledger


def read_materials(directory: Path) -> tuple[Report, Ledger]:
    """Read a report and its checked passages for use by local follow-on workflows."""
    report, ledger = _load_materials(directory)
    _verify_materials(report, ledger)
    return report.model_copy(update={"references": references(report, ledger)}), ledger


def read_registry(directory: Path) -> TopicRegistry:
    """Read only the exported files, never a current library, live provider or run database."""
    report, ledger = _load_materials(directory)
    return build_registry(
        report,
        ledger,
        TypeAdapter(tuple[Plan, ...]).validate_json(
            _file(directory, "plan_versions.json").read_bytes()
        ),
        TypeAdapter(dict[str, TaskResult]).validate_json(
            _file(directory, "task_results.json").read_bytes()
        ),
        read_rows(_file(directory, "reviews.jsonl"), Review),
    )
