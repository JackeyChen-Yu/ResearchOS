"""Edit a local outline and refresh cited chapters from one checked, published report."""

import json
from collections.abc import Iterable
from difflib import unified_diff
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from researchos.contracts import Claim, Contract, Reference, Report
from researchos.evidence.ledger import Ledger, digest
from researchos.evidence.report import escape_markdown
from researchos.persistence.run import exclusive_run
from researchos.review_checks import (
    CitationCheck,
    ReviewNote,
    checklist,
    checks_markdown,
    inspect_citations,
    review_notes,
)
from researchos.storage import write_text
from researchos.topic_registry import read_materials

type Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
type Text = Annotated[str, Field(min_length=1, max_length=4000)]
KINDS = {"fact": "事实", "inference": "推论", "proposal": "建议", "limitation": "局限"}


class Chapter(Contract):
    id: Key
    title: Text
    question: Text
    target_words: int = Field(300, strict=True, ge=1, le=100_000)
    depends_on: tuple[Key, ...] = ()
    claim_ids: tuple[str, ...] = ()
    # Optional reading material, never a way to edit an existing claim's evidence.
    candidate_ids: tuple[Annotated[str, Field(min_length=1, max_length=128)], ...] = Field(
        (), max_length=100
    )
    pending: tuple[Text, ...] = ()


class Outline(Contract):
    version: Literal[1] = 1
    title: Text
    question: Text
    sections: tuple[Chapter, ...] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def check_sections(self) -> Self:
        names = {section.id for section in self.sections}
        if len(names) != len(self.sections):
            raise ValueError("章节编号重复")
        for section in self.sections:
            if (
                not set(section.depends_on) <= names
                or len(section.depends_on) != len(set(section.depends_on))
                or len(section.claim_ids) != len(set(section.claim_ids))
                or len(section.candidate_ids) != len(set(section.candidate_ids))
                or section.id in {"con", "prn", "aux", "nul", "clock"}
                or section.id.rstrip("123456789") in {"com", "lpt"}
            ):
                raise ValueError("章节名、依赖关系、候选或主张编号无效")
        return self

    def order(self) -> tuple[str, ...]:
        try:
            return tuple(
                TopologicalSorter({s.id: s.depends_on for s in self.sections}).static_order()
            )
        except CycleError:
            raise ValueError("章节依赖不能成环") from None


def _initial(report: Report) -> Outline:
    sections = []

    def include(key: str, title: str, claims: tuple[Claim, ...]) -> None:
        if claims:
            sections.append(
                Chapter(
                    id=key,
                    title=title,
                    question=report.question,
                    claim_ids=tuple(c.claim_id for c in claims),
                )
            )

    include("summary", "结论摘要", report.summary_claims)
    for n, part in enumerate(report.sections, 1):
        include(f"part-{n}", part.title or f"第 {n} 节", part.claims)
    include("limits", "局限与未解决问题", report.limitations)
    if not sections:
        sections.append(Chapter(id="summary", title="待补材料", question=report.question))
    return Outline(
        title=report.title or "研究综述", question=report.question, sections=tuple(sections)
    )


def _bibliography(numbers: dict[str, int], refs: dict[str, Reference]) -> list[str]:
    if not numbers:
        return []
    lines = ["## 参考文献与证据", ""]
    for key, number in numbers.items():
        ref = refs[key]
        source, evidence = ref.source, ref.evidence
        loc = evidence.locator
        details = [str(source.canonical_url or "本机 PDF"), evidence.scope]
        if loc.page:
            details.append(f"第 {loc.page} 页")
        if loc.table_index:
            details.append(f"表格序号 {loc.table_index}")
        if source.source_type == "fictitious":
            details.append("合成材料")
        lines.extend(
            [
                f'<a id="ref-{number}"></a>',
                f"**[{number}] {escape_markdown(source.title)}**",
                "",
                " · ".join(escape_markdown(d) for d in details),
                "",
                f"> {escape_markdown(evidence.exact_span)}",
                "",
                f"来源摘要 {escape_markdown(source.content_hash)} · 证据 {escape_markdown(key)} · "
                f"快照 {escape_markdown(evidence.snapshot_id)} · 字符 [{loc.start}, {loc.end})",
                "",
            ]
        )
    return lines


def _render(section: Chapter, claims: dict[str, Claim], numbers: dict[str, int]) -> list[str]:
    lines = [
        f"## {escape_markdown(section.title)}",
        "",
        f"**本节问题** {escape_markdown(section.question)}　**目标篇幅** {section.target_words} 字",
        "",
    ]
    if section.depends_on:
        lines.extend(["**依赖章节** " + "、".join(section.depends_on), ""])
    pending = list(section.pending)
    if not section.claim_ids:
        pending.append("本节尚未选用已核对的主张。")
    for key in section.claim_ids:
        claim = claims.get(key)
        if claim is None:
            pending.append(f"当前报告中缺少主张 {key}，请核对新版本。")
            continue
        citations = [numbers.setdefault(e, len(numbers) + 1) for e in claim.evidence_ids]
        links = " ".join(f"[[{i}]](#ref-{i})" for i in citations)
        lines.extend(
            [f"**{KINDS[claim.kind]}** {escape_markdown(claim.text)} {links}".rstrip(), ""]
        )
    if pending:
        lines.extend(["### 待核对", ""])
        lines.extend(f"- [ ] {escape_markdown(item)}" for item in pending)
        lines.append("")
    return lines


def _body(lines: Iterable[str]) -> str:
    return "\n".join(lines).rstrip() + "\n"


def _path(root: Path, name: str) -> Path:
    path = root / name
    if path.is_symlink() or path.is_junction() or path.resolve() != path:
        raise ValueError("草稿目录及文件不能通过链接重定向")
    return path


class _State(Contract):
    source: str
    files: dict[str, str] = Field(default_factory=dict)


class _Workspace:
    """Keep one atomic checkpoint per completed file. Never adopt unknown edits."""

    def __init__(self, root: Path, report: Report) -> None:
        self.root = root
        self.checkpoint = _path(root, ".review-state.json")
        self.updated: list[str] = []
        self.diffs: dict[str, str] = {}
        identity = digest(report.mode + "\n" + report.question)
        if self.checkpoint.exists():
            self.state = _State.model_validate_json(self.checkpoint.read_bytes())
            if self.state.source != identity:
                raise ValueError("研究问题或运行模式已变化，请另选草稿目录")
        else:
            self.state = _State(source=identity)

    def save(self, name: str, body: str) -> str:
        path = _path(self.root, name)
        desired = digest(body)
        previous = self.state.files.get(name)
        current = path.read_bytes().decode("utf-8") if path.exists() else None
        if current != body:
            if current is not None and digest(current) != previous:
                # Retain each distinct proposal, even across changes of the underlying report.
                stem = f".changes/{name.replace('/', '-')}-{digest(current + chr(0) + body)[:16]}"
                difference = "".join(
                    unified_diff(
                        current.splitlines(keepends=True),
                        body.splitlines(keepends=True),
                        fromfile=name,
                        tofile="candidate/" + name,
                    )
                )
                for suffix, payload in ((".diff", difference), (path.suffix, body)):
                    preview = _path(self.root, stem + suffix)
                    preview.parent.mkdir(mode=0o700, exist_ok=True)
                    if not preview.exists():
                        write_text(preview, payload)
                    elif preview.read_bytes() != payload.encode():
                        raise ValueError("已有差异文件发生变化，请先另存")
                self.diffs[name] = stem + ".diff"
                return current
            path.parent.mkdir(mode=0o700, exist_ok=True)
            write_text(path, body)
            self.updated.append(name)
        if previous != desired:
            self.state.files[name] = desired
            write_text(self.checkpoint, self.state.model_dump_json(indent=2) + "\n")
        return body


def refresh_review(run: Path, output: Path, *, outline_only: bool = False) -> dict[str, object]:
    """Refresh an editable draft. This operation never calls a model or reruns a search."""
    report, ledger = read_materials(run)
    reviews = review_notes(run, ledger)
    if (
        output.is_symlink()
        or output.is_junction()
        or output.resolve().is_relative_to(run.resolve())
        or run.resolve().is_relative_to(output.resolve())
    ):
        raise ValueError("请选择独立的草稿目录")
    output = output.resolve()
    output.mkdir(parents=True, mode=0o700, exist_ok=True)
    with exclusive_run(output):
        return _refresh(report, ledger, reviews, output, outline_only)


def _refresh(
    report: Report, ledger: Ledger, reviews: tuple[ReviewNote, ...], root: Path, outline_only: bool
) -> dict[str, object]:
    work = _Workspace(root, report)
    outline_path = _path(root, "outline.json")
    if not outline_path.exists():
        write_text(outline_path, _initial(report).model_dump_json(indent=2) + "\n")
    outline = Outline.model_validate_json(outline_path.read_bytes())
    if outline.question != report.question:
        raise ValueError("请保留原研究问题，仅调整章节问题")
    order = outline.order()
    sections = {s.id: s for s in outline.sections}
    claims = {c.claim_id: c for c in report.iter_claims()}
    refs = {r.evidence.evidence_id: r for r in report.references}
    selected = {key for s in outline.sections for key in s.claim_ids}
    missing = sorted(selected - claims.keys())
    unassigned = sorted(claims.keys() - selected)
    catalog = {
        "claims": [claim.model_dump(mode="json") for claim in claims.values()],
        "sources": {
            key: {
                "title": ref.source.title,
                "content_hash": ref.source.content_hash,
                "snapshot_id": ref.evidence.snapshot_id,
                "locator": ref.evidence.locator.model_dump(mode="json"),
            }
            for key, ref in refs.items()
        },
        "unassigned": unassigned,
        "missing": missing,
        # A compact selection index. Only excerpts used in the reading lists
        # are copied into the sidecars. The original citations stay immutable.
        "available": {
            key: {
                "title": ledger.sources[e.source_id].title,
                "scope": e.scope,
                "snapshot_id": e.snapshot_id,
                "locator": e.locator.model_dump(mode="json"),
                "version": ledger.snapshots[e.snapshot_id].version,
            }
            for key, e in ledger.evidence.items()
        },
    }
    work.save("claims.json", json.dumps(catalog, ensure_ascii=False, indent=2) + "\n")
    citations: list[CitationCheck] = []
    blocked_compilation = False
    if not outline_only:
        versions: dict[str, str] = {}
        for key in order:
            section = sections[key]
            local: dict[str, int] = {}
            chapter = _render(section, claims, local)
            chapter.extend(_bibliography(local, refs))
            # The local numbering is independent of other chapters. Only explicit
            # prerequisites can invalidate otherwise identical downstream text.
            if section.depends_on:
                inputs = digest("".join(versions[i] for i in section.depends_on))
                chapter.append(f"<!-- dependency-sha256 {inputs} -->")
            body = _body(chapter)
            versions[key] = digest(body)
            filename = f"sections/{key}.md"
            citations.append(inspect_citations(filename, body, work.save(filename, body)))
        numbers: dict[str, int] = {}
        lines = [
            f"# {escape_markdown(outline.title)}",
            "",
            f"**研究问题** {escape_markdown(report.question)}",
            "",
            f"原报告模式 {report.mode} · 状态 {report.status} · 停止原因 {report.stop_reason}",
            "",
        ]
        for section in outline.sections:
            lines.extend(_render(section, claims, numbers))
        if unassigned:
            lines.extend(["## 尚未编入的主张", "", escape_markdown("、".join(unassigned)), ""])
        lines.extend(_bibliography(numbers, refs))
        combined = _body(lines)
        # Never merge a retained manual edit into the published-claim bibliography.
        if work.diffs:
            blocked_compilation = True
            previous = _path(root, "review.md")
            actual = previous.read_bytes().decode("utf-8") if previous.exists() else None
        else:
            actual = work.save("review.md", combined)
        citations.append(inspect_citations("review.md", combined, actual))

    checks = checklist(
        report, ledger, reviews, outline.sections, citations, unassigned, blocked_compilation
    )
    # Preserve the legacy meaning of updated (catalog, sections and compiled draft).
    updated = list(work.updated)
    work.save("review-checks.json", checks.model_dump_json(indent=2) + "\n")
    work.save("review-checks.md", checks_markdown(checks))
    return {
        "status": "needs_review" if work.diffs else "outline" if outline_only else "ready",
        "output": str(root),
        "report_status": report.status,
        "updated": updated,
        "checks_updated": work.updated[len(updated) :],
        "checks": {
            "excerpts": len(checks.excerpts),
            "review_records": len(reviews),
            "latest_review_flags": [note.number for note in checks.review_flags],
            "incomplete_report": checks.status != "completed",
            "pending_sections": [s.section_id for s in checks.sections if s.pending],
            "counter_candidates": len({e for s in checks.sections for e in s.counter_ids}),
            "unlinked_counter_ids": checks.unlinked_counter_ids,
            "missing_candidate_ids": sorted(
                {e for s in checks.sections for e in s.missing_candidate_ids}
            ),
            "cross_section_flags": len(checks.findings),
            "files_to_check": [c.file for c in citations if c.problems],
            "blocked_compilation": checks.blocked_compilation,
        },
        "diffs": work.diffs,
        "missing": missing,
        "unassigned": unassigned,
        "model_requests": 0,
    }
