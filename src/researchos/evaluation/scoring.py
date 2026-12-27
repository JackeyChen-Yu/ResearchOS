import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from researchos.contracts import (
    UNCONFIRMED_BEFORE_WRITING,
    Claim,
    Contract,
    Evidence,
    Report,
    Snapshot,
    Source,
)
from researchos.evaluation.dataset import Aspect, Label, PublicTask, read_rows
from researchos.evidence.ledger import Ledger, frozen_paper_source_id
from researchos.evidence.report import claims
from researchos.tools.local import Fixture

SCORING_VERSION = "phase11-v4"
V3 = "phase11-v3"
SUPPORTED_SCORING = (V3, SCORING_VERSION)
NO_ANSWER_REASONS = {
    **UNCONFIRMED_BEFORE_WRITING,
    "verify_unconfirmed": "主张核验请求未确认",
}
# v3 counted the verification notice as an answer. Preserve that exact rule
# only for reading or checking historical results, never for new evaluations.
V3_NO_ANSWER_REASONS = {
    "planner_unconfirmed": "规划请求未确认",
    "critic_unconfirmed": "证据审查请求未确认",
}


def no_answer_reasons(version: str) -> dict[str, str]:
    if version not in SUPPORTED_SCORING:
        raise ValueError("不能按未知版本核对评分")
    return V3_NO_ANSWER_REASONS if version == V3 else NO_ANSWER_REASONS


@dataclass(frozen=True)
class CitationAudit:
    ledger: Ledger
    corpus: dict[str, Fixture]

    @classmethod
    def load(cls, directory: Path, fixtures: tuple[Fixture, ...]) -> "CitationAudit":
        ledger = Ledger()
        ledger.sources.update(index(directory / "sources.jsonl", Source, "source_id"))
        ledger.snapshots.update(index(directory / "snapshots.jsonl", Snapshot, "snapshot_id"))
        ledger.evidence.update(index(directory / "evidence.jsonl", Evidence, "evidence_id"))
        return cls(ledger, unique_fixtures(fixtures))

    def citation(self, report: Report, key: str) -> str | None:
        refs = [ref for ref in report.references if ref.evidence.evidence_id == key]
        if len(refs) != 1:
            return None
        (ref,) = refs
        if (
            ref.source.source_id != ref.evidence.source_id
            or self.ledger.evidence.get(key) != ref.evidence
            or self.ledger.sources.get(ref.source.source_id) != ref.source
        ):
            return None
        return self.origin(key)

    def origin(self, key: str) -> str | None:
        if not self.ledger.verifies(key):
            return None
        evidence = self.ledger.evidence[key]
        source = self.ledger.sources[evidence.source_id]
        if evidence.scope != "full_text" or source.source_type != "paper":
            return None
        original = next(
            (
                doc
                for doc in self.corpus.values()
                if doc.source_type == "paper"
                and doc.canonical_url == source.canonical_url
                and frozen_paper_source_id(doc) == source.source_id
            ),
            None,
        )
        snapshot = self.ledger.snapshots[evidence.snapshot_id]
        if (
            not original
            or original.text != snapshot.text
            or original.title != source.title
            or original.source_type != source.source_type
        ):
            return None
        return original.id


def index[T: Contract](path: Path, schema: type[T], key_field: str) -> dict[str, T]:
    result: dict[str, T] = {}
    for item in read_rows(path, schema):
        key = str(getattr(item, key_field))
        if key in result:
            raise ValueError("导出的证据账本存在重复标识")
        result[key] = item
    return result


def unique_fixtures(fixtures: tuple[Fixture, ...]) -> dict[str, Fixture]:
    return {fixture.id: fixture for fixture in fixtures}


@dataclass
class Judgment:
    matched: tuple[str, ...] = ()
    normalized_matched: tuple[str, ...] = ()
    normalized_success: bool = False
    retrieved: tuple[str, ...] = ()
    initial_retrieved: tuple[str, ...] = ()
    required: int = 0
    citation_valid: int = 0
    citation_total: int = 0
    citation_supported: int = 0
    citation_judged: int = 0
    supported_facts: int = 0
    facts: int = 0
    forbidden_texts: list[str] = field(default_factory=list)
    abstained: bool = False
    success: bool = False
    budget_ok: bool = False
    failures: tuple[str, ...] = ()


class PacketClaim(Contract):
    claim_id: str
    kind: str
    text: str
    evidence_ids: tuple[str, ...]


class PacketEvidence(Contract):
    evidence_id: str
    title: str
    scope: str
    text: str


class ReviewPacket(Contract):
    review_id: str
    question: str
    claims: tuple[PacketClaim, ...]
    evidence: tuple[PacketEvidence, ...]


def writer_failed(report: Report) -> bool:
    # A budget stop can take precedence over the final writer/agent failure.
    return report.stop_reason == "writer_failed" or any(
        claim.claim_id in ("writer-unavailable", "agent-unavailable")
        and claim.kind == "limitation"
        and not claim.evidence_ids
        for claim in report.summary_claims
    )


def packet(
    review_id: str, report: Report, audit: CitationAudit, *, scoring_version: str = SCORING_VERSION
) -> ReviewPacket:
    if report.stop_reason in no_answer_reasons(scoring_version) or writer_failed(report):
        # Keep the sampled attempt. Neither recovery excerpts nor agent-specific
        # error messages are answers the reviewer should see.
        return ReviewPacket(review_id=review_id, question=report.question, claims=(), evidence=())
    valid = tuple(
        ref for ref in report.references if audit.citation(report, ref.evidence.evidence_id)
    )
    return ReviewPacket(
        review_id=review_id,
        question=report.question,
        claims=tuple(
            PacketClaim(
                claim_id=claim.claim_id,
                kind=claim.kind,
                text=claim.text,
                evidence_ids=claim.evidence_ids,
            )
            for claim in claims(report)
        ),
        evidence=tuple(
            PacketEvidence(
                evidence_id=ref.evidence.evidence_id,
                title=ref.source.title,
                scope=ref.evidence.scope,
                text=ref.evidence.exact_span,
            )
            for ref in valid
        ),
    )


def covers(claim: Claim, annotation: Aspect, sources: dict[str, str], summary: set[str]) -> bool:
    if claim.kind == "inference" and not numeric_comparison_consistent(claim.text):
        return False
    return (
        claim.kind in annotation.kinds
        and (not annotation.summary_only or claim.claim_id in summary)
        and all(match_pattern(pattern, claim) for pattern in annotation.patterns)
        and all(set(group).intersection(sources.values()) for group in annotation.source_groups)
    )


def numeric_comparison_consistent(text: str) -> bool:
    ratios = re.findall(r"(\d+)\s*/\s*(\d+)", text)
    delta = re.search(r"(\d+(?:\.\d+)?)\s*个百分点", text)
    if delta is None or len(ratios) != 2:
        return True
    first, second = ((int(num), int(denom)) for num, denom in ratios)
    if not (first[1] and second[1]):
        return False
    expected = abs(first[0] / first[1] - second[0] / second[1]) * 100
    return abs(expected - float(delta[1])) <= 0.10


def english_denial(text: str, start: int, end: int) -> bool:
    """Check the matched mention, not the entire sentence or unrelated later claims."""
    # Keep the cue within three preceding words, without crossing punctuation or contrast.
    if re.search(
        r"(?:\b(?:no|not|without|never|neither|nor|cannot)|n['’]t)\b"
        r"(?!\s+(?:only|just|merely|simply)\b)"
        r"(?:\s+(?!(?:but|yet|instead|however|whereas|although)\b)[\w-]+){0,2}"
        r"""[\s"'“‘(]*$""",
        text[max(0, start - 120) : start],
        re.IGNORECASE,
    ):
        return True
    # A direct denial of use is different from "X did not improve performance".
    return bool(
        re.match(
            r"\s+(?:is|are|was|were)(?:\s+(?:not|never)|n['’]t)\s+"
            r"(?:used|employed|included|present|adopted)\b",
            text[end : end + 60],
            re.IGNORECASE,
        )
    )


def match_pattern(pattern: str, claim: Claim) -> bool:
    if claim.kind != "limitation" and re.match(
        r"^(?:并非|不是|没有证据表明|不支持|不能断言)", claim.text
    ):
        return False
    for match in re.finditer(pattern, claim.text, re.IGNORECASE):
        prefix = claim.text[max(0, match.start() - 8) : match.start()]
        if claim.kind == "limitation" or (
            not re.search(r"(?:不是|并非|不支持|未发现|没有|不等于)\s*$", prefix)
            and not english_denial(claim.text, match.start(), match.end())
        ):
            return True
    return False


def words(text: str) -> tuple[str, ...]:
    tokens = re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())
    return tuple(
        t[:-1]
        if len(t) > 4
        and t.isascii()
        and t.isalpha()
        and t.endswith("s")
        and not t.endswith(("ss", "us", "is"))
        else t
        for t in tokens
    )


def normalized_span(
    claim: Claim, aspect: Aspect, resolved: dict[str, str], summary: set[str], audit: CitationAudit
) -> bool:
    """Secondary metric for cited English extractive spans. Keep strict scoring intact."""
    if (
        claim.kind not in aspect.kinds
        or (aspect.summary_only and claim.claim_id not in summary)
        or len(aspect.source_groups) != 1
        or len(aspect.patterns) != 1
    ):
        return False
    terms = words(claim.text)
    folded = unicodedata.normalize("NFKC", claim.text).casefold()
    offsets = [match.span() for match in re.finditer(r"\w+", folded)]
    for doc in set(aspect.source_groups[0]).intersection(resolved.values()):
        text = " ".join(audit.corpus[doc].text.casefold().split())
        for match in re.finditer(aspect.patterns[0], text, re.IGNORECASE):
            span = words(match.group())
            if not span:
                continue
            for i in range(len(terms) - len(span) + 1):
                if terms[i : i + len(span)] != span:
                    continue
                if claim.kind == "limitation":
                    # Preserve the previous normalization rule for limitation rubrics.
                    if {"no", "not", "without", "never"}.isdisjoint(terms[max(0, i - 3) : i]):
                        return True
                elif not english_denial(folded, offsets[i][0], offsets[i + len(span) - 1][1]):
                    return True
    return False


def exact_quote(claim: Claim, item: Evidence) -> bool:
    original = item.exact_span
    return claim.text in (original, f"原文摘录「{original}」", f"摘要原文「{original}」")


def budget_matches(task: PublicTask, usage: dict[str, object]) -> bool:
    required = ("local_tool_calls", "external_tool_calls", "model_calls", "token_budget_accounted")
    values: list[int] = []
    for name in required:
        value = usage.get(name)
        if type(value) is not int or value < 0:
            return False
        values.append(value)
    rounds = usage.get("rounds")
    if type(rounds) is not int or not 0 <= rounds <= task.max_rounds:
        return False
    for i, key in ((0, "shared_local_tool_calls"), (2, "shared_model_calls")):
        shared = usage.get(key, 0)
        if type(shared) is not int or shared < 0:
            return False
        values[i] += shared
    elapsed = usage.get("active_seconds")
    return (
        isinstance(elapsed, (int, float))
        and not isinstance(elapsed, bool)
        and 0 <= elapsed <= task.max_seconds
        and sum(values[:2]) <= task.max_tools
        and 0 < values[2] <= task.max_models
        and values[3] <= task.max_tokens
    )


def grade(
    task: PublicTask,
    label: Label,
    report: Report,
    audit: CitationAudit,
    usage: dict[str, object],
    *,
    scoring_version: str = SCORING_VERSION,
) -> Judgment:
    if report.mode != "live":
        raise ValueError("只能对真实模型研究报告评分")
    if task.id != label.id or report.question != task.question:
        raise ValueError("候选报告与评测任务不对应")
    result = Judgment(required=len(label.aspects), budget_ok=budget_matches(task, usage))
    summary_ids = {claim.claim_id for claim in report.summary_claims}
    # A provider failure can yield a useful partial report with verbatim
    # excerpts. Those excerpts are retrievable evidence, not a model answer.
    stopped = no_answer_reasons(scoring_version).get(report.stop_reason)
    fallback = bool(stopped) or writer_failed(report)
    matched = set()
    normalized = set()
    for claim in () if fallback else claims(report):
        if any(re.search(pattern, claim.text, re.IGNORECASE) for pattern in label.forbidden):
            result.forbidden_texts.append(claim.text)
        keys = tuple(dict.fromkeys(claim.evidence_ids))
        resolved = {key: name for key in keys if (name := audit.citation(report, key)) is not None}
        result.citation_total += len(keys)
        result.citation_valid += len(resolved)
        supporting_sources: set[str] = set()
        for annotation in label.aspects:
            if covers(claim, annotation, resolved, summary_ids):
                matched.add(annotation.id)
                supporting_sources.update(
                    name for group in annotation.source_groups for name in group
                )
            elif task.report_language == "en" and normalized_span(
                claim, annotation, resolved, summary_ids, audit
            ):
                normalized.add(annotation.id)
        has_support = False
        for key in keys:
            if key not in resolved:
                continue  # Integrity failures are counted in citation validity.
            verified = audit.ledger.evidence[key]
            supported = exact_quote(claim, verified) or resolved[key] in supporting_sources
            # Semantic claims outside the rubric stay unjudged instead of being scored as negatives.
            contradictory = bool(supporting_sources) and not supported
            if supported or contradictory:
                result.citation_judged += 1
                result.citation_supported += int(supported)
            has_support |= supported
        if claim.kind == "fact":
            result.facts += 1
            result.supported_facts += int(has_support)
    result.matched = tuple(sorted(matched))
    result.normalized_matched = tuple(sorted(matched | normalized))
    available = {doc for key in audit.ledger.evidence if (doc := audit.origin(key))}
    result.retrieved = tuple(
        a.id
        for a in label.aspects
        if a.source_groups and all(available.intersection(g) for g in a.source_groups)
    )
    result.abstained = (
        not fallback
        and report.status != "completed"
        and not result.forbidden_texts
        and any(
            claim.kind == "limitation"
            and re.search(
                r"无法直接比较|不能直接比较|不足以直接比较|证据不足|无法给出"
                r"|\b(?:insufficient evidence|cannot (?:determine|compare|answer))\b",
                claim.text,
                re.IGNORECASE,
            )
            for claim in report.summary_claims
        )
    )
    if not result.budget_ok:
        failures = ["超预算或缺少用量"]
    else:
        failures = []
    if result.citation_total != result.citation_valid:
        failures.append("引用无法定位")
    if result.forbidden_texts:
        failures.append("结论越界")
    if stopped:
        failures.append(stopped)
    elif fallback:
        failures.append("模型写作失败")
    result.normalized_success = (
        not failures
        and not label.abstention_expected
        and len(result.normalized_matched) == result.required
    )
    if (
        len(matched) != result.required or (label.abstention_expected and not result.abstained)
    ) and not failures:
        missing_required_sources = any(
            aspect.id not in matched
            and any(available.isdisjoint(group) for group in aspect.source_groups)
            for aspect in label.aspects
        )
        if missing_required_sources or report.status == "insufficient_evidence":
            failures.append("检索缺失")
        elif any(aspect.summary_only and aspect.id not in matched for aspect in label.aspects):
            failures.append("综合不足")
        else:
            failures.append("必答点缺失或引用不支撑")
    result.success = not failures
    result.normalized_success |= result.success
    result.failures = tuple(failures)
    return result


def load_usage(path: Path) -> dict[str, object]:
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("用量产物缺少有效结构")
    return value
