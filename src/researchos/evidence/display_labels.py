"""Presentation-only paper labels. Never change a stored title or resolve identity by name."""

import re
from collections.abc import Sequence
from unicodedata import normalize

from researchos.contracts import Report

_BIDI = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u206f]")


def strip_bidi(text: str) -> str:
    return _BIDI.sub("", text)


def display_title(text: str) -> str:
    # Do not let a title add an apparent second reference to a plain-text reply.
    clean = " ".join(strip_bidi(text).splitlines())
    return clean if clean.strip() else "未命名论文"


def _title_key(text: str) -> str:
    # Match the desktop confirmation dialog, including full-width spellings.
    clean = normalize("NFKC", display_title(text))
    return " ".join(clean.split()).lower().replace("ß", "ss").replace("ς", "σ")


def duplicated_titles(titles: Sequence[str]) -> bool:
    return len({_title_key(title) for title in titles}) != len(titles)


class PDFLabels:
    """Number papers by the saved selection, never by citation order or title."""

    def __init__(self, report: Report, *, clip: int | None = None) -> None:
        self.selected = report.library_titles
        self.order = (
            tuple((p.library_id, p.sha256) for p in report.comparison.papers)
            if report.comparison
            else ()
        )
        if not self.order and report.study_papers:
            resolved = [p for p in report.study_papers if p.status in ("local", "downloaded")]
            bound = tuple((p.library_id, p.sha256) for p in resolved if p.library_id and p.sha256)
            complete = len({key for key, _ in bound}) == len(resolved)
            if complete and tuple(p.title for p in resolved) == self.selected:
                self.order = bound
        owners = {
            (s.library_id, s.content_hash): s.title
            for ref in report.references
            if (s := ref.source).library_id
        }
        self.ambiguous = any(
            duplicated_titles(titles)
            or (clip is not None and duplicated_titles([display_title(t)[:clip] for t in titles]))
            for titles in (self.selected, tuple(owners.values()))
        )
        self.labels = {key: f"论文 {i}" for i, key in enumerate(self.order, 1)}
        # Partial and legacy reports may lack a selection-to-source map.
        # Separate their cited originals without guessing a paper number.
        for i, key in enumerate(sorted(owners.keys() - self.labels.keys())):
            self.labels[key] = f"来源 {chr(65 + i)}"
        self.width = next(
            (
                n
                for n in range(8, 65, 4)
                if len({sha[:n] for _, sha in self.labels}) == len(self.labels)
            ),
            0,
        )

    def selected_title(self, index: int) -> str:
        title = self.selected[index]
        if self.order:
            return self.title(title, *self.order[index], show_digest=True)
        clean = display_title(title)
        return f"论文 {index + 1} · {clean}" if self.ambiguous else clean

    def title(
        self, title: str, library_id: str | None, digest: str | None, *, show_digest: bool = False
    ) -> str:
        clean = display_title(title)
        if not self.ambiguous or not library_id or not digest:
            return clean
        label = self.labels.get((library_id, digest))
        if label is None:
            return clean
        # A short, collision-free file marker belongs only in the local export.
        suffix = ""
        if show_digest and self.width and re.fullmatch("[0-9a-f]{64}", digest):
            suffix = f" · 原件 {digest[: self.width]}"
        return f"{label} · {clean}{suffix}"
