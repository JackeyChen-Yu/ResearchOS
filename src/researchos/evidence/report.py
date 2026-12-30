import json
from collections.abc import Iterable, Iterator, Mapping
from hashlib import sha256

from researchos.contracts import (
    DIMENSION_LABELS,
    Claim,
    ComparisonPaper,
    ComparisonTable,
    Dimension,
    Reference,
    Report,
    ReportDraft,
    Section,
)
from researchos.evidence.display_labels import PDFLabels, display_title
from researchos.evidence.ledger import Ledger

TABLE_NOTE = "原文抽取不足以可靠对应表头、单位或行列。请打开引文所指原页核对。"


def claims(draft: ReportDraft) -> Iterator[Claim]:
    return draft.iter_claims()


def cited_claims_digest(draft: ReportDraft, rejected: Mapping[str, str] | None = None) -> str:
    """Bind ordered surviving claims to their evidence without logging draft contents."""
    items = [
        (c.claim_id, c.kind, c.text, c.evidence_ids)
        for c in draft.iter_claims()
        if c.evidence_ids and (not rejected or c.claim_id not in rejected)
    ]
    raw = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def invalid_claims(draft: ReportDraft, ledger: Ledger) -> dict[str, str]:
    failures: dict[str, str] = {}
    seen: set[str] = set()
    for claim in claims(draft):
        if claim.claim_id in seen:
            failures[claim.claim_id] = "主张 ID 重复"
        seen.add(claim.claim_id)
        if claim.kind in ("fact", "inference") and not claim.evidence_ids:
            failures[claim.claim_id] = "事实或推论缺少引用"
        for evidence_id in claim.evidence_ids:
            if not ledger.verifies(evidence_id):
                failures[claim.claim_id] = f"引用无法定位或片段不匹配：{evidence_id}"
    return failures


def notice_id(base: str, existing: Iterable[Claim]) -> str:
    """System notices never replace or rename a model's claim, even on rollback."""
    used = {claim.claim_id for claim in existing}
    while base in used:
        base += "-"
    return base


def append_limitation(
    draft: ReportDraft, base: str, text: str, *, evidence_ids: tuple[str, ...] = ()
) -> ReportDraft:
    key = notice_id(base, draft.iter_claims())
    note = Claim(claim_id=key, kind="limitation", text=text, evidence_ids=evidence_ids)
    return draft.model_copy(
        update={
            "limitations": (*draft.limitations, note),
            # An unbound writer tag must not classify a later system notice.
            "assignments": {k: v for k, v in draft.assignments.items() if k != key},
        }
    )


def revised_section(original: Section, number: int, current: tuple[Claim, ...]) -> Section:
    """A heading is not itself reviewed and may repeat a withdrawn or corrected claim."""
    if current == original.claims:
        return original
    return Section(title=f"研究发现 {number}", claims=current)


def discard_invalid(draft: ReportDraft, invalid: dict[str, str]) -> ReportDraft:
    if not invalid:
        return draft
    omitted = sum(reason.startswith("未送审") for reason in invalid.values())
    missing = sum(reason == "未获得该主张的核验结果" for reason in invalid.values())
    note = "引用核验后移除了无法回溯的主张。"
    if omitted or missing:
        note = "仅展示通过核验的主张。"
        if omitted:
            note += f"{omitted} 项因输入预算或引用片段不完整未送审。"
        if missing:
            note += f"{missing} 项未获得核验结果。"

    kept = ReportDraft(
        assignments={key: tag for key, tag in draft.assignments.items() if key not in invalid},
        summary_claims=tuple(
            claim for claim in draft.summary_claims if claim.claim_id not in invalid
        ),
        sections=tuple(
            revised_section(
                section, i, tuple(c for c in section.claims if c.claim_id not in invalid)
            )
            for i, section in enumerate(draft.sections, 1)
        ),
        limitations=tuple(claim for claim in draft.limitations if claim.claim_id not in invalid),
    )
    if any(
        c.kind == "limitation" and not c.evidence_ids and c.text == note for c in kept.limitations
    ):
        return kept
    return append_limitation(kept, "citation-degradation", note)


def references(
    draft: ReportDraft, ledger: Ledger, *, archived: bool = False
) -> tuple[Reference, ...]:
    ids = dict.fromkeys(
        evidence_id for claim in claims(draft) for evidence_id in claim.evidence_ids
    )
    return tuple(
        Reference(
            number=index,
            evidence=item,
            source=ledger.sources[item.source_id]
            if archived and ledger.snapshots[item.snapshot_id].origin_url is None
            else ledger.citation_source(evidence_id),
        )
        for index, evidence_id in enumerate(ids, start=1)
        for item in (ledger.evidence[evidence_id],)
    )


def comparison_table(
    draft: ReportDraft,
    refs: tuple[Reference, ...],
    titles: Mapping[str, str],
    versions: Mapping[str, str],
) -> ComparisonTable | None:
    """Project surviving claims onto their PDF columns. Never infer a column from a title."""
    if len(titles) < 2:
        return None
    columns: dict[str, dict[Dimension, list[Claim]]] = {key: {} for key in titles}
    owners = ComparisonTable.owners(refs, versions)
    conditions = None
    for claim in claims(draft):
        field = draft.assignments.get(claim.claim_id)
        if (
            field is None
            or not claim.supports_cell(field)
            or not claim.evidence_ids
            or not set(claim.evidence_ids) <= owners.keys()
        ):
            continue
        papers = {owners[key] for key in claim.evidence_ids}
        if field == "conditions":
            if conditions is None and papers == columns.keys():
                conditions = claim
        elif len(papers) == 1:
            columns[next(iter(papers))].setdefault(field, []).append(claim)
    return ComparisonTable(
        papers=tuple(
            ComparisonPaper(
                library_id=key,
                title=title,
                sha256=versions[key],
                cells={tag: group[0] for tag, group in columns[key].items()},
                additional_claims={
                    tag: tuple(group[1:]) for tag, group in columns[key].items() if len(group) > 1
                },
            )
            for key, title in titles.items()
        ),
        conditions=conditions,
    )


def escape_markdown(text: str) -> str:
    for old, new in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("\\", "\\\\")):
        text = text.replace(old, new)
    for char in "`*_{}[]()#|!~":
        text = text.replace(char, "\\" + char)
    return " ".join(text.splitlines())


def markdown(
    report: Report, local_calls: int, external_calls: int = 0, model_calls: int = 0
) -> str:
    numbers = {ref.evidence.evidence_id: ref.number for ref in report.references}
    labels = PDFLabels(report)

    def bullet(claim: Claim) -> str:
        cited = " ".join(f"[[{numbers[key]}]](#ref-{numbers[key]})" for key in claim.evidence_ids)
        return f"- {escape_markdown(claim.text)} {cited}".rstrip()

    def cell(claim: Claim | None) -> str:
        if claim is None:
            return "未单列可比性结论"
        links = " ".join(
            f"[[{numbers[key]}] 第 {pages[key]} 页](#ref-{numbers[key]})"
            for key in claim.evidence_ids
        )
        return f"{escape_markdown(claim.text)} {links}"

    lines = [
        f"# {report.title}",
        "",
        "**研究问题**",
        "",
        escape_markdown(report.question),
        "",
    ]
    if report.publication_dates:
        first, last = report.publication_dates
        lines.extend((f"**检索日期范围** {first:%Y-%m-%d} 至 {last:%Y-%m-%d}", ""))
    if report.research_date:
        lines.extend((f"**研究基准日** {report.research_date:%Y-%m-%d}", ""))
    selected = [
        escape_markdown(labels.selected_title(i)) for i in range(len(report.library_titles))
    ]
    if selected:
        lines.extend(("**所选 PDF** " + ("；" if labels.ambiguous else " · ").join(selected), ""))
    if report.study_papers:
        lines.extend(("## 指定论文与全文范围", ""))
        for paper in report.study_papers:
            statuses = {
                "local": "复用本机 PDF",
                "downloaded": "获取开放 PDF",
                "duplicate": "已合并到同一篇论文",
                "missing": "缺少可用全文",
            }
            fields = [statuses[paper.status], paper.version, paper.reason]
            title = (
                f"《{labels.title(paper.title, paper.library_id, paper.sha256, show_digest=True)}》"
                if paper.title
                else ""
            )
            detail = " · ".join(escape_markdown(field) for field in fields if field)
            lines.append(f"- {escape_markdown(paper.identifier + ' ' + title)} · {detail}")
        if any(paper.status == "missing" for paper in report.study_papers):
            lines.extend(("", "涉及缺失论文的方法、结果和跨篇差异仍需原文核实。"))
        lines.append("")
    if table := report.comparison:
        pages = {r.evidence.evidence_id: r.evidence.locator.page for r in report.references}
        titles = " | ".join(selected)
        lines.extend(
            (
                "## 跨论文对比",
                "",
                f"| 对比项 | {titles} |",
                "| --- |" + " --- |" * len(table.papers),
            )
        )
        for field, label in DIMENSION_LABELS.items():
            values = " | ".join(
                "<br>".join(cell(claim) for claim in p.claims_for(field)) or "未单列"
                for p in table.papers
            )
            lines.append(f"| {label} | {values} |")
        if any(not paper.claims_for(field) for field in DIMENSION_LABELS for paper in table.papers):
            lines.extend(("", "空缺项仅表示本表没有单独归类的陈述，正文或引文中可能还有相关信息。"))
        lines.extend(("", "### 实验条件与可比性", "", cell(table.conditions), ""))
    lines.extend(
        (
            "## 材料摘要" if report.mode == "papers" else "## 结论摘要",
            "",
            *(bullet(claim) for claim in report.summary_claims),
        )
    )
    for section in report.sections:
        if section.claims:
            lines.extend(("", f"## {escape_markdown(section.title)}", ""))
            lines.extend(bullet(claim) for claim in section.claims)
    lines.extend(("", "## 局限与未解决问题", ""))
    lines.extend(bullet(claim) for claim in report.limitations)
    if report.references:
        lines.extend(("", "## 参考来源", ""))
        for ref in report.references:
            item, source = ref.evidence, ref.source
            heading = labels.title(
                source.title, source.library_id, source.content_hash, show_digest=True
            )
            lines.extend(
                (
                    f'<a id="ref-{ref.number}"></a>',
                    f"### [{ref.number}] {escape_markdown(heading)}",
                    "",
                    (
                        f"- PDF 第 {item.locator.page} 页"
                        + (
                            f" · {escape_markdown(item.locator.section)}"
                            if item.locator.section
                            else ""
                        )
                        + f" · 文件 SHA-256 `{source.content_hash}`"
                        if source.library_id
                        else f"- 来源标识 <{source.canonical_url}>"
                        + ("（fictitious，虚构地址）" if source.source_type == "fictitious" else "")
                    ),
                    f"- 证据 `{item.evidence_id}` · 原文 [快照](snapshots.jsonl) "
                    f"`{item.snapshot_id}` · 字符 [{item.locator.start}, {item.locator.end})",
                    f"- 获取时间 {source.retrieved_at.isoformat()} · 范围 {item.scope}",
                    f"- 原文摘录「{escape_markdown(item.exact_span)}」",
                    "",
                )
            )
    if report.leads:
        lines.extend(("", "## 文献线索", ""))
        for source in report.leads:
            lead = escape_markdown(display_title(source.title))
            lines.append(f"- {lead} <{source.canonical_url}> · 缺少摘要")
    lines.extend(
        (
            "",
            "## 运行方式与消耗",
            "",
            f"- 模式 `{report.mode}` · 状态 `{report.status}` · 停止原因 `{report.stop_reason}`",
            f"- 本地检索 {local_calls} 次 · 外部请求 {external_calls} 次"
            f" · 模型请求 {model_calls} 次",
            "",
        )
    )
    return "\n".join(lines)
