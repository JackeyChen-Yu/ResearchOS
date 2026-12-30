"""Compare two existing, compatible studies without running or modifying either one."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field

from researchos.contracts import Contract, Request, StopReason
from researchos.evidence.ledger import abstract_url, digest
from researchos.persistence.redact import Redactor
from researchos.tools.papers import normalize_doi, study_identifier
from researchos.topic_registry import Passage, TopicRegistry, read_registry


class WorkChange(Contract):
    work_id: str
    titles: tuple[str, ...]
    before_ids: tuple[str, ...]
    after_ids: tuple[str, ...]
    before_versions: tuple[str, ...]
    after_versions: tuple[str, ...]
    added_evidence_ids: tuple[str, ...]
    prior_claim_ids: tuple[str, ...]


class Challenge(Contract):
    review_number: int
    review_summary: str
    support_evidence_id: str
    counter_evidence_id: str
    counter_work_id: str
    prior_evidence_id: str
    prior_claim_ids: tuple[str, ...]


type RetrievalOutcome = Literal[
    "with_evidence", "metadata_only", "no_hits", "failed", "unconfirmed", "not_run"
]


class RetrievalHealth(Contract):
    """One result per planned task, irrespective of retries or provider fallback."""

    status: Literal["completed", "partial", "insufficient_evidence"]
    stop_reason: StopReason
    outcome: RetrievalOutcome
    work_count: int
    evidence_count: int
    abstract_count: int
    completed_tasks: int
    empty_tasks: int
    failed_tasks: int
    skipped_tasks: int
    failure_reasons: dict[str, int]
    # Older summaries omit citation usage. A missing count is distinct from a measured zero.
    cited_work_count: int | None = Field(None, ge=0, exclude_if=lambda v: v is None)
    fact_or_inference_work_count: int | None = Field(None, ge=0, exclude_if=lambda v: v is None)
    limitation_only_work_count: int | None = Field(None, ge=0, exclude_if=lambda v: v is None)


class ResearchUpdate(Contract):
    version: Literal["research-update-v1"] = "research-update-v1"
    question: str
    before_run_id: str
    after_run_id: str
    # Historical v1 exports have no task summary. Missing data must not imply zero hits.
    before_health: RetrievalHealth | None = Field(None, exclude_if=lambda v: v is None)
    after_health: RetrievalHealth | None = Field(None, exclude_if=lambda v: v is None)
    warnings: tuple[str, ...] = Field((), exclude_if=lambda v: not v)
    added: tuple[WorkChange, ...]
    repeated: tuple[WorkChange, ...]
    revised: tuple[WorkChange, ...]
    not_rediscovered: tuple[WorkChange, ...]
    challenges: tuple[Challenge, ...]
    unlinked_counter_ids: tuple[str, ...]
    bibtex_entries: int


@dataclass(frozen=True)
class _Study:
    run_id: str
    finished_at: datetime
    scope: tuple[object, ...]
    registry: TopicRegistry
    health: RetrievalHealth


def _failure_code(reason: str | None) -> str:
    # TaskResult.reason can also be free text in imported archives.
    if reason and re.fullmatch(
        r"http_[1-5][0-9]{2}|timeout|connection_error|invalid_query|invalid_response|"
        r"provider_disabled|unknown_operation|researcher_unconfirmed|cancelled|"
        r"tool_budget|time_budget|token_budget|model_budget|tool_not_allowed",
        reason,
    ):
        return reason
    return "other"


def _health(
    registry: TopicRegistry,
    status: Literal["completed", "partial", "insufficient_evidence"],
    stop_reason: StopReason,
) -> RetrievalHealth:
    counts = Counter(step.result.status for step in registry.tasks.values())
    failures = Counter(
        _failure_code(step.result.reason)
        for step in registry.tasks.values()
        if step.result.status == "failed"
    )
    outcome: RetrievalOutcome
    if registry.evidence:
        outcome = "with_evidence"
    elif registry.works:
        outcome = "metadata_only"
    elif counts["empty"]:
        outcome = "no_hits"
    elif failures.keys() & {"unknown_operation", "researcher_unconfirmed"}:
        outcome = "unconfirmed"
    else:
        outcome = "failed" if failures else "not_run"
    cited_kinds = [
        {registry.claims[claim_id].kind for claim_id in work.claim_ids}
        for work in registry.works.values()
        if work.claim_ids
    ]
    return RetrievalHealth(
        status=status,
        stop_reason=stop_reason,
        outcome=outcome,
        work_count=len(registry.works),
        evidence_count=len(registry.evidence),
        abstract_count=sum(row.scope == "abstract" for row in registry.evidence.values()),
        cited_work_count=len(cited_kinds),
        fact_or_inference_work_count=sum(
            "fact" in kinds or "inference" in kinds for kinds in cited_kinds
        ),
        limitation_only_work_count=sum(kinds == {"limitation"} for kinds in cited_kinds),
        completed_tasks=counts["completed"],
        empty_tasks=counts["empty"],
        failed_tasks=counts["failed"],
        skipped_tasks=counts["skipped"],
        failure_reasons=dict(sorted(failures.items())),
    )


def _warnings(before: RetrievalHealth, after: RetrievalHealth) -> tuple[str, ...]:
    problems = {
        "metadata_only": "仅有题录，没有摘要或正文证据",
        "no_hits": "成功返回的检索没有命中",
        "failed": "检索任务均未成功，无法判断是否存在相关论文",
        "unconfirmed": "有检索请求结果未确认，无法判断是否命中",
        "not_run": "没有已执行的检索任务记录",
    }
    warnings = []
    for side, health, caution in (
        ("前次", before, "新增仅表示两次记录中首次检出，不能据此认定论文新发表或检索效果提升。"),
        ("本次", after, "未再次发现的论文可能仍然存在，不能据此推断撤稿或原结论失效。"),
    ):
        problem = problems.get(health.outcome, "")
        if health.failed_tasks and health.outcome not in ("failed", "unconfirmed"):
            problem = "部分检索失败" + (f"，{problem}" if problem else "")
        if side == "本次" and health.outcome == "metadata_only":
            problem += "。首次检出题录不能证明论文新发表"
        if problem:
            warnings.append(f"{side}{problem}。{caution}")
    return tuple(warnings)


def _read(directory: Path) -> _Study:
    def load(name: str) -> bytes:
        path = directory / name
        if (
            directory.is_symlink()
            or directory.is_junction()
            or path.is_symlink()
            or not path.is_file()
        ):
            raise ValueError("需要已完成导出的本机研究目录")
        return path.read_bytes()

    raw = load("manifest.json")
    meta = json.loads(raw)
    if not isinstance(meta, dict) or not isinstance(meta.get("finished_at"), str):
        raise ValueError("缺少已完成的研究清单")
    finished = datetime.fromisoformat(meta["finished_at"])
    request = Request.model_validate_json(load("request.json"))
    report = json.loads(load("report.json"))
    if (
        not isinstance(report, dict)
        or not {"user_id", "project_id", "mode"} <= request.model_fields_set
        or meta.get("run_id") != directory.name
        or finished.tzinfo is None
        or meta.get("status") != report.get("status")
        or meta.get("mode") != request.mode
        or report.get("mode") != request.mode
        or report.get("question") != request.question
        or not meta.get("retrieval")
        or report.get("publication_dates") != request.model_dump(mode="json")["publication_dates"]
    ):
        raise ValueError("研究目录、请求或报告与运行清单不一致")
    study = request.paper_study
    scope = (
        request.question,
        request.user_id,
        request.project_id,
        request.mode,
        request.topic_study,
        request.output,
        request.report_language,
        request.parent_run_id,
        sorted(request.paper_sources or ()),
        request.publication_dates,
        request.publication_years,
        request.paper_sort,
        sorted(request.library_ids or ()),
        sorted(study_identifier(k)[0] for k in study.identifiers) if study else None,
        sorted(study.sources) if study else None,
        study.allow_download if study else None,
        meta["retrieval"],
    )
    registry = read_registry(directory)
    if registry.question != request.question or raw != load("manifest.json"):
        raise ValueError("读取期间研究归档发生变化")
    health = _health(registry, report["status"], report["stop_reason"])
    return _Study(directory.name, finished, scope, registry, health)


def _groups(old: TopicRegistry, new: TopicRegistry) -> dict[str, str]:
    """Align without relying on the first identifier returned by either provider."""
    roots: dict[str, str] = {}

    def root(key: str) -> str:
        roots.setdefault(key, key)
        while roots[key] != key:
            roots[key] = roots[roots[key]]
            key = roots[key]
        return key

    for archive in (old, new):
        for work in archive.works.values():
            for alias in work.identifiers:
                a, b = root(alias), root(work.work_id)
                roots[max(a, b)] = min(a, b)
    return {key: root(key) for key in old.works.keys() | new.works.keys()}


def _edition(registry: TopicRegistry, item: Passage) -> str | None:
    source = registry.sources[item.source_id]
    if source.library_id:
        return "pdf:" + source.content_hash
    if item.version and re.fullmatch(r"v[1-9][0-9]*", item.version):
        return "arxiv:" + item.version
    return None


def _versions(registry: TopicRegistry, keys: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                edition
                for k in keys
                for e in registry.works[k].evidence_ids
                if (edition := _edition(registry, registry.evidence[e]))
            }
        )
    )


def _changes(
    old: TopicRegistry, new: TopicRegistry, group: dict[str, str]
) -> tuple[dict[str, list[WorkChange]], dict[str, tuple[str, ...]]]:
    def identity(registry: TopicRegistry, item: Passage) -> tuple[object, ...]:
        return (
            group[item.work_id],
            _edition(registry, item),
            item.scope,
            item.snapshot_sha256,
            item.locator,
            item.exact_span,
        )

    earlier: dict[tuple[object, ...], list[str]] = defaultdict(list)
    for key, item in old.evidence.items():
        earlier[identity(old, item)].append(key)
    aligned = {k: tuple(earlier.get(identity(new, item), ())) for k, item in new.evidence.items()}
    changes: dict[str, list[WorkChange]] = defaultdict(list)
    for name in sorted(set(group.values())):
        prior = tuple(k for k in old.works if group[k] == name)
        current = tuple(k for k in new.works if group[k] == name)
        left, right = _versions(old, prior), _versions(new, current)
        category = "repeated"
        if not prior:
            category = "added"
        elif not current:
            category = "not_rediscovered"
        elif left and right and set(right).difference(left):
            category = "revised"
        titles = dict.fromkeys(
            registry.sources[source].title
            for registry, keys in ((new, current), (old, prior))
            for k in keys
            for source in registry.works[k].source_ids
        )
        changes[category].append(
            WorkChange(
                work_id=name,
                titles=tuple(titles),
                before_ids=prior,
                after_ids=current,
                before_versions=left,
                after_versions=right,
                added_evidence_ids=tuple(
                    e for k in current for e in new.works[k].evidence_ids if not aligned[e]
                ),
                prior_claim_ids=tuple(
                    c for c, claim in old.claims.items() if set(prior).intersection(claim.work_ids)
                ),
            )
        )
    return changes, aligned


def _conflicts(
    old: TopicRegistry,
    new: TopicRegistry,
    group: dict[str, str],
    aligned: dict[str, tuple[str, ...]],
) -> tuple[tuple[Challenge, ...], tuple[str, ...]]:
    challenges = []
    pending: set[str] = set()
    for number, review in enumerate(new.reviews, 1):
        for counter in dict.fromkeys(review.counter_ids):
            if aligned[counter]:
                continue
            pending.add(counter)
            if review.verdict != "conflict" or counter in review.support_ids:
                continue
            item = new.evidence[counter]
            for support in dict.fromkeys(review.support_ids):
                passage = new.evidence[support]
                if support in review.counter_ids or group[passage.work_id] == group[item.work_id]:
                    continue
                for prior_id in aligned[support]:
                    affected = tuple(
                        k
                        for k in old.evidence[prior_id].claim_ids
                        if old.claims[k].kind in ("fact", "inference")
                    )
                    if not affected:
                        continue
                    challenges.append(
                        Challenge(
                            review_number=number,
                            review_summary=review.summary,
                            support_evidence_id=support,
                            counter_evidence_id=counter,
                            counter_work_id=item.work_id,
                            prior_evidence_id=prior_id,
                            prior_claim_ids=affected,
                        )
                    )
    return tuple(challenges), tuple(sorted(pending - {c.counter_evidence_id for c in challenges}))


_LATEX = {
    "\\": r"\textbackslash{}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    "{": r"\textbraceleft{}",
    "}": r"\textbraceright{}",
    **{ch: "\\" + ch for ch in "$&#%_"},
}


def _escape(text: str) -> str:
    clean = " ".join(Redactor().text(text).split())
    return "".join(_LATEX.get(c, c) for c in clean if c.isprintable())


def export_bibtex(registry: TopicRegistry) -> str:
    """Use the cited edition, not the latest provider record or a guessed publication date."""
    entries: dict[tuple[str, str | None], str] = {}
    for item in registry.evidence.values():
        source = registry.sources[item.source_id]
        identity = item.work_id, _edition(registry, item)
        if (
            identity in entries
            or item.reference_number is None
            or not item.claim_ids
            or source.source_type != "paper"
            or not source.title
        ):
            continue
        fields = {"title": "{" + _escape(source.title) + "}"}
        if authors := [_escape(x) for x in source.authors if x.strip()]:
            fields["author"] = " and ".join("{" + a + "}" for a in authors)
        if source.published_at and len(_versions(registry, (item.work_id,))) <= 1:
            fields["year"] = str(source.published_at.year)
        if doi := normalize_doi(source.doi):
            fields["doi"] = _escape(doi)
        fallback = source.canonical_url
        if fallback is not None and item.scope == "abstract":
            # The merged source may have moved to a different edition or gained
            # a version after this unversioned abstract was retrieved.
            fallback = abstract_url(fallback, None, None)
        url = item.version_url or str(fallback or "")
        if url:
            parts = urlsplit(url)
            if not (parts.username or parts.password or parts.query or parts.fragment):
                fields["url"] = _escape(url)
        key = "ros" + digest(json.dumps(identity))[:16]
        body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields.items())
        entries[identity] = f"@misc{{{key},\n{body}\n}}\n"
    return "\n".join(entries.values())


def compare_archives(
    before: Path, after: Path
) -> tuple[ResearchUpdate, TopicRegistry, TopicRegistry, str]:
    """Keep both validated registries with their comparison for read-only follow-ups."""
    old, new = _read(before), _read(after)
    if old.scope != new.scope:
        raise ValueError("题目、用户、项目、研究模式或筛选范围不一致")
    if old.run_id == new.run_id or old.finished_at > new.finished_at:
        raise ValueError("请选择不同的研究任务，并将较早的任务放在前面")
    groups = _groups(old.registry, new.registry)
    changes, aligned = _changes(old.registry, new.registry, groups)
    conflicts, pending = _conflicts(old.registry, new.registry, groups, aligned)
    body = export_bibtex(new.registry)
    update = ResearchUpdate(
        question=old.registry.question,
        before_run_id=old.run_id,
        after_run_id=new.run_id,
        before_health=old.health,
        after_health=new.health,
        warnings=_warnings(old.health, new.health),
        added=tuple(changes["added"]),
        repeated=tuple(changes["repeated"]),
        revised=tuple(changes["revised"]),
        not_rediscovered=tuple(changes["not_rediscovered"]),
        challenges=conflicts,
        unlinked_counter_ids=pending,
        bibtex_entries=body.count("@misc{"),
    )
    return update, old.registry, new.registry, body


def compare_runs(before: Path, after: Path, *, bibtex: Path | None = None) -> ResearchUpdate:
    """Read the two exported studies. Optionally create one new, external bibliography."""
    update, _, _, body = compare_archives(before, after)
    if bibtex is not None:
        if bibtex.suffix.lower() != ".bib" or any(
            bibtex.resolve().is_relative_to(p.resolve()) for p in (before, after)
        ):
            raise ValueError("请选择两个运行目录之外的新 .bib 文件")
        with bibtex.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(body)
    return update
