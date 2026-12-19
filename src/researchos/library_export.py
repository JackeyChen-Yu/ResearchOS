"""Portable UTF-8 exports of the saved catalog, without attachment bytes."""

from researchos.evidence.report import escape_markdown
from researchos.persistence.library import LibraryPaper

_STATUS = {"unread": "未读", "reading": "在读", "read": "已读"}


def library_ris(papers: list[LibraryPaper]) -> str:
    lines = []

    def field(tag: str, value: str | None) -> None:
        if value:
            # Untrusted titles and multiline notes must never start another RIS record.
            lines.append(f"{tag}  - " + " ".join(value.splitlines()))

    for paper in papers:
        field("TY", "GEN")
        field("TI", paper.title)
        for name in paper.authors:
            field("AU", name)
        if paper.published_at:
            field("PY", str(paper.published_at.year))
        field("DO", paper.doi)
        field("UR", paper.canonical_url)
        for tag in paper.tags:
            field("KW", tag)
        if paper.abstract:
            field("N1", "摘要摘录 · " + paper.abstract)
        field("N1", paper.notes)
        lines.append("ER  - ")
        lines.append("")
    return "\r\n".join(lines)


def library_markdown(papers: list[LibraryPaper]) -> str:
    lines = ["# ResearchOS 阅读笔记", ""]
    for paper in papers:
        lines.extend([f"## {escape_markdown(paper.title)}", ""])
        if paper.authors:
            lines.append("- 作者　" + escape_markdown("、".join(paper.authors)))
        if paper.canonical_url:
            lines.append("- 来源　" + escape_markdown(paper.canonical_url))
        if paper.tags:
            lines.append("- 标签　" + escape_markdown(" · ".join(paper.tags)))
        page = f" · 第 {paper.page} 页" if paper.has_pdf else ""
        lines.extend([f"- {_STATUS[paper.status]}{page}", ""])
        if paper.notes:
            lines.extend("> " + escape_markdown(line) for line in paper.notes.splitlines())
            lines.append("")
    return "\n".join(lines)
