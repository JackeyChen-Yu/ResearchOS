"""Local editorial checks. A review relates passages, never proves a claim."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from researchos.contracts import Claim, Contract, Evidence, Report, Review
from researchos.evidence.ledger import Ledger
from researchos.evidence.numeric_consistency import numeric_conflicts
from researchos.evidence.report import escape_markdown
from researchos.storage import read_rows

if TYPE_CHECKING:
    from researchos.review_draft import Chapter


class Reading(Contract):
    section_id: str
    title: str
    question: str
    target_words: int
    depends_on: tuple[str, ...]
    claim_ids: tuple[str, ...]
    cited_ids: tuple[str, ...]
    candidate_ids: tuple[str, ...]
    counter_ids: tuple[str, ...]
    review_numbers: tuple[int, ...]
    missing_candidate_ids: tuple[str, ...]
    pending: tuple[str, ...]


class Excerpt(Evidence):
    title: str
    source_type: str
    version: str | None
    snapshot_sha256: str
    source_hash: str
    original_reference: int | None


class ReviewNote(Contract):
    number: int
    task_id: str
    verdict: str
    support_ids: tuple[str, ...]
    counter_ids: tuple[str, ...]
    gap: str | None
    acceptance: str | None = None


class Finding(Contract):
    kind: str
    section_ids: tuple[str, ...]
    claim_ids: tuple[str, ...]
    message: str


class CitationCheck(Contract):
    file: str
    matches_draft: bool
    markers: int
    anchors: int
    problems: tuple[str, ...]


class CheckList(Contract):
    version: str = "review-checks-v1"
    question: str
    status: str
    stop_reason: str
    sections: tuple[Reading, ...]
    excerpts: dict[str, Excerpt]
    reviews: tuple[ReviewNote, ...]
    unlinked_counter_ids: tuple[str, ...]
    unassigned: tuple[str, ...]
    findings: tuple[Finding, ...]
    citations: tuple[CitationCheck, ...]
    blocked_compilation: bool

    @property
    def review_flags(self) -> tuple[ReviewNote, ...]:
        """Use only each task's last verdict. Shared evidence is not a section diagnosis."""
        latest = {note.task_id: note for note in self.reviews}
        return tuple(
            note
            for note in self.reviews
            if latest[note.task_id] is note and (note.verdict != "supported" or note.gap)
        )


def review_notes(run: Path, ledger: Ledger) -> tuple[ReviewNote, ...]:
    """Reports exported before review tracking remain readable."""
    path = run / "reviews.jsonl"
    if path.is_symlink() or path.is_junction() or (path.exists() and not path.is_file()):
        raise ValueError("归档审查记录必须为本机普通文件")
    if not path.exists():
        return ()
    notes = []
    for number, review in enumerate(read_rows(path, Review), 1):
        if not set(review.counter_ids + review.support_ids) <= ledger.evidence.keys():
            raise ValueError("审查记录含未登记的证据，无法核对反例")
        notes.append(
            ReviewNote(
                number=number,
                task_id=review.task_id,
                verdict=review.verdict,
                support_ids=review.support_ids,
                counter_ids=review.counter_ids,
                gap=review.gap.description if review.gap else None,
                acceptance=review.gap.acceptance if review.gap else None,
            )
        )
    return tuple(notes)


def _reading(
    chapter: Chapter,
    claims: Mapping[str, Claim],
    ledger: Ledger,
    reviews: Sequence[ReviewNote],
) -> Reading:
    present = [claims[k] for k in chapter.claim_ids if k in claims]
    cited = tuple(dict.fromkeys(e for c in present for e in c.evidence_ids))
    chosen = tuple(e for e in chapter.candidate_ids if e in ledger.evidence)
    missing = tuple(e for e in chapter.candidate_ids if e not in ledger.evidence)
    # Match by passage identity only. Do not keep expanding through the resulting
    # counter-examples, or a shared topic would pull unrelated papers into a section.
    selected = set(cited + chosen)
    related = [r for r in reviews if selected.intersection(r.support_ids + r.counter_ids)]
    counters = tuple(dict.fromkeys(e for r in related for e in r.counter_ids))
    pending = list(chapter.pending)
    pending.extend(f"主张 {k} 在本次报告中缺失。" for k in chapter.claim_ids if k not in claims)
    pending.extend(f"候选 {key} 在本次归档中缺失，请核对版本。" for key in missing)
    if not present:
        pending.append("未选中本次报告的有效主张。")
    if not cited:
        pending.append("没有已引用原文，候选材料不能自动补作论据。")
    elif all(ledger.evidence[e].scope == "abstract" for e in cited):
        pending.append("本节引用只有摘要，关键方法、数值与适用条件仍需查阅全文。")
    return Reading(
        section_id=chapter.id,
        title=chapter.title,
        question=chapter.question,
        target_words=chapter.target_words,
        depends_on=chapter.depends_on,
        claim_ids=chapter.claim_ids,
        cited_ids=cited,
        candidate_ids=chosen,
        counter_ids=counters,
        review_numbers=tuple(r.number for r in related),
        missing_candidate_ids=missing,
        pending=tuple(pending),
    )


# Treat a difference as a lead only when wording and units are unchanged.
# Keep labels such as R50, Top-1 and F1 intact. Do not rank claims by value.
_MEASUREMENT = re.compile(
    r"(?<![a-zA-Z0-9_.+-])[+−-]?\d+(?:\.\d+)?(?=\s*(?:%|％|‰|轮|次|秒|小时|倍|"
    r"个百分点|个\s*AP\s*点|epochs?\b|hours?\b|ms\b|GB\b|分(?:[。；，]|$)))"
)
_TERM = re.compile(r"(?<![a-zA-Z0-9_-])[a-zA-Z][a-zA-Z0-9-]{2,48}(?![a-zA-Z0-9_-])")


def _term_variants(entries: Mapping[str, list[tuple[str, str, str]]]) -> list[Finding]:
    findings = []
    for occurrences in entries.values():
        forms = tuple(dict.fromkeys(term for term, _, _ in occurrences))
        # Ignore ordinary capitalization of e.g. "The" at sentence boundaries.
        if len(forms) < 2 or not any(sum(ch.isupper() for ch in form) >= 2 for form in forms):
            continue
        sections = tuple(dict.fromkeys(section for _, section, _ in occurrences))
        if len(sections) > 1:
            findings.append(
                Finding(
                    kind="term_spelling",
                    section_ids=sections,
                    claim_ids=tuple(dict.fromkeys(k for _, _, k in occurrences)),
                    message="术语大小写有差异（" + "、".join(forms) + "），请确认是否指同一对象。",
                )
            )
    return findings


def cross_section_findings(
    readings: Sequence[Reading], claims: Mapping[str, Claim], report: Report
) -> tuple[Finding, ...]:
    """Use only registered claims, with no guessed parsing of the author's prose."""
    exact: dict[str, list[tuple[str, str]]] = defaultdict(list)
    numeric: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    terms: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for chapter in readings:
        for key in chapter.claim_ids:
            if key not in claims:
                continue
            c = claims[key]
            text = " ".join(c.text.split()).rstrip("。.")
            exact[text].append((chapter.section_id, key))
            for term in dict.fromkeys(_TERM.findall(text)):
                terms[term.lower()].append((term, chapter.section_id, key))
            if c.kind in ("fact", "inference"):
                frame, count = _MEASUREMENT.subn("〈数值〉", text)
                if count:
                    for evidence in c.evidence_ids:
                        numeric[frame, evidence].append((chapter.section_id, key))

    findings = _term_variants(terms)
    for left, right in numeric_conflicts(report):
        locations = {k: [r.section_id for r in readings if k in r.claim_ids] for k in (left, right)}
        places = tuple(dict.fromkeys(locations[left] + locations[right]))
        if locations[left] and locations[right] and len(places) > 1:
            findings.append(
                Finding(
                    kind="swapped_conditions",
                    section_ids=places,
                    claim_ids=(left, right),
                    message="同一证据的两组结果在不同测试条件下对调，请核对表头与数据行。",
                )
            )
    seen: set[tuple[tuple[str, str], ...]] = set()
    for kind, groups in (("duplicate", exact.values()), ("numeric_difference", numeric.values())):
        for entries in groups:
            sections = tuple(dict.fromkeys(s for s, _ in entries))
            keys = tuple(dict.fromkeys(k for _, k in entries))
            if len(sections) < 2 or tuple(entries) in seen:
                continue
            if kind == "numeric_difference":
                if len({" ".join(claims[k].text.split()).rstrip("。.") for k in keys}) < 2:
                    continue
                variants = " 与 ".join(
                    dict.fromkeys(" / ".join(_MEASUREMENT.findall(claims[k].text)) for k in keys)
                )
                message = f"同一证据下的数值写法不同（{variants}），请核对单位、条件和原始表格。"
            else:
                message = "多节出现相同论点，请核对是否有意在摘要和正文重述。"
            seen.add(tuple(entries))
            findings.append(
                Finding(kind=kind, section_ids=sections, claim_ids=keys, message=message)
            )
    return tuple(findings)


_LINK = re.compile(r"\[\[([0-9]+)\]\]\(#ref-([0-9]+)\)")
_ANCHOR = re.compile(r'<a id="ref-([0-9]+)"></a>')


def _references(text: str) -> str:
    return text.partition("\n## 参考文献与证据\n")[2].partition("\n<!-- dependency-sha256 ")[0]


def inspect_citations(name: str, expected: str, actual: str | None) -> CitationCheck:
    """Inspect the file left on disk, including retained manual edits and stale totals."""
    contents = actual or ""
    links = _LINK.findall(contents)
    anchors = Counter(_ANCHOR.findall(contents))
    issues = []
    if actual is None:
        issues.append("合稿尚未生成，请先解决章节冲突。")
    else:
        if links != _LINK.findall(expected):
            issues.append("引文标记缺失、增加或次序改变。")
        if any(a != b or anchors[b] != 1 for a, b in links):
            issues.append("引文编号与目标不符，或目标不存在、重复。")
        if anchors != Counter(_ANCHOR.findall(expected)):
            issues.append("参考文献锚点与本次编号不一致。")
        if _references(expected) != _references(contents):
            issues.append("文后来源、版本或原文内容与候选稿不同。")
        if not issues and contents != expected:
            issues.append("内容与候选稿不同，请复核改写后的主张和引文对应关系。")
    return CitationCheck(
        file=name,
        matches_draft=expected == actual,
        markers=len(links),
        anchors=sum(anchors.values()),
        problems=tuple(issues),
    )


def checklist(
    report: Report,
    ledger: Ledger,
    reviews: tuple[ReviewNote, ...],
    chapters: Sequence[Chapter],
    citations: Sequence[CitationCheck],
    unassigned: Sequence[str],
    blocked_compilation: bool,
) -> CheckList:
    claims = {c.claim_id: c for c in report.iter_claims()}
    readings = tuple(_reading(chapter, claims, ledger, reviews) for chapter in chapters)
    numbers = {r.evidence.evidence_id: r.number for r in report.references}
    selected = dict.fromkeys(
        key for row in readings for key in row.cited_ids + row.candidate_ids + row.counter_ids
    )
    excerpts = {}
    for key in selected:
        e = ledger.evidence[key]
        s = ledger.sources[e.source_id]
        snapshot = ledger.snapshots[e.snapshot_id]
        excerpts[key] = Excerpt(
            **e.model_dump(),
            title=s.title,
            source_type=s.source_type,
            source_hash=s.content_hash,
            snapshot_sha256=snapshot.content_hash,
            version=snapshot.version,
            original_reference=numbers.get(key),
        )
    unused = dict.fromkeys(k for r in reviews for k in r.counter_ids if k not in selected)
    return CheckList(
        question=report.question,
        status=report.status,
        stop_reason=report.stop_reason,
        sections=readings,
        excerpts=excerpts,
        reviews=reviews,
        unlinked_counter_ids=tuple(unused),
        unassigned=tuple(unassigned),
        findings=cross_section_findings(readings, claims, report),
        citations=tuple(citations),
        blocked_compilation=blocked_compilation,
    )


def _links(keys: tuple[str, ...]) -> str:
    # Keys come solely from the verified ledger, never a user-provided link.
    return "、".join(f"[{key}](#{key})" for key in keys) or "无"


def checks_markdown(data: CheckList) -> str:
    esc = escape_markdown
    lines = [
        "# 分节阅读与编辑复核",
        "",
        esc(data.question),
        "",
        f"原报告 {data.status} · {data.stop_reason}。以下核对原报告主张和大纲。"
        "手改文字只检查文件差异及引文结构，语义须由作者复核。",
        "",
        "反例来自与本节原文有交集的审查记录。正反标记可以并存，候选与反例都不会因此自动加入正文。",
        "",
    ]
    if data.status != "completed" or data.review_flags:
        lines.extend(["## 交稿前补查", ""])
        if data.status != "completed":
            lines.append("- [ ] 原报告未完整交付。请对照原问题核实仍未回答的部分。")
        for review in data.review_flags:
            linked = [s.section_id for s in data.sections if review.number in s.review_numbers]
            scope = "共享片段的章节 " + "、".join(linked) if linked else "未关联章节"
            lines.append(
                f"- [ ] 审查 {review.number} · {esc(review.task_id)} · {review.verdict} · {scope}"
            )
            if review.gap:
                lines.append("  - 待核对　" + esc(review.gap))
            if review.acceptance:
                lines.append("  - 补证要求　" + esc(review.acceptance))
        lines.extend(
            ["", "按每项任务最后一次审查列出。请结合终稿核实，章节共享片段不表示整节都有问题。", ""]
        )
    lines.extend(["## 正文与引文", ""])
    if not data.citations:
        lines.extend(["本轮只准备大纲，尚未检查稿件。", ""])
    if data.blocked_compilation:
        lines.extend(["- [ ] 章节或索引存在手改冲突，合稿未同步。请先核对差异。", ""])
    for c in data.citations:
        lines.append(
            f"- {c.file} · {c.markers} 个引文标记 · {c.anchors} 个锚点"
            + (" · 与候选稿一致" if c.matches_draft else " · 待复核")
        )
        lines.extend("  - [ ] " + problem for problem in c.problems)
    lines.extend(["", "## 跨节复核", ""])
    if not data.findings:
        lines.append("重复、术语拼写及数值规则未命中。其他矛盾仍需人工核对。")
    for f in data.findings:
        lines.append(
            f"- [ ] {'、'.join(f.section_ids)} · {esc('、'.join(f.claim_ids))} · {f.message}"
        )
    if data.unassigned:
        lines.append("- [ ] 未编入主张　" + esc("、".join(data.unassigned)))
    if data.unlinked_counter_ids:
        lines.append("- [ ] 尚未关联章节的反例候选　" + "、".join(data.unlinked_counter_ids))
    if not data.reviews:
        lines.append("- [ ] 归档中没有审查记录，无法判断反例覆盖。")
    lines.extend(["", "## 章节阅读单", ""])
    for s in data.sections:
        lines.extend(
            [
                f"### {esc(s.title)} · {s.section_id}",
                "",
                esc(s.question),
                "",
                f"- 目标 {s.target_words} 字 · 依赖 {'、'.join(s.depends_on) or '无'}",
                "- 主张　" + (esc("、".join(s.claim_ids)) or "无"),
                "- 已引用　" + _links(s.cited_ids),
                "- 手选候选　" + _links(s.candidate_ids),
                "- 反例候选　"
                + (_links(s.counter_ids) if s.counter_ids else "归档未关联，不代表没有反例"),
                "- 审查序号　" + ("、".join(map(str, s.review_numbers)) or "无"),
            ]
        )
        lines.extend("- [ ] " + esc(p) for p in s.pending)
        lines.append("")
    if data.reviews:
        lines.extend(
            ["## 历史审查", "", "下列缺口仅反映当轮记录，后续是否补齐须结合正文判断。", ""]
        )
        for r in data.reviews:
            lines.extend(
                [
                    f"- 第 {r.number} 条 · {esc(r.task_id)} · {r.verdict}",
                    "  - 支持候选　" + ("、".join(r.support_ids) or "无"),
                    "  - 反例候选　" + ("、".join(r.counter_ids) or "无"),
                ]
            )
            if r.gap:
                lines.append("  - [ ] " + esc(r.gap))
        lines.append("")
    lines.extend(["## 原文片段", "", "精确文本和完整版本指纹见同目录 review-checks.json。", ""])
    for key, e in data.excerpts.items():
        info = [e.scope, esc(e.version or "版本未记录")]
        if e.source_type == "fictitious":
            info.append("合成材料")
        if e.locator.page:
            info.append(f"第 {e.locator.page} 页")
        if e.locator.section:
            info.append(esc(e.locator.section))
        if e.locator.table_index:
            info.append(f"表格序号 {e.locator.table_index}")
        info.append(f"字符 [{e.locator.start}, {e.locator.end})")
        lines.extend(
            [
                f'<a id="{key}"></a>',
                f"### {esc(e.title)}",
                "",
                f"{key} · {esc(e.snapshot_id)} · " + " · ".join(info),
                "",
                "> " + esc(e.exact_span),
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"
