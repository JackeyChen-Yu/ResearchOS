"""Opt-in, local-only string lookup over selected PDF page snapshots."""

import re
from collections.abc import Callable, Iterator
from typing import Literal

from fastapi import HTTPException

from researchos.tools.local import LocalCorpus
from researchos.tools.papers import arxiv_parts, normalize_doi
from researchos.tools.pdf_index import WINDOW

type Kind = Literal["phrase", "identifier", "number", "acronym"]
_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’", "「": "」", "『": "』"}
# Limit normalization to known print variants. NFKC would also change units and powers.
_WIDTH = {n: n - 0xFEE0 for n in range(0xFF01, 0xFF5F)} | {ord("−"): ord("-")}
_LIGATURES = dict(enumerate(("ff", "fi", "fl", "ffi", "ffl", "st", "st"), 0xFB00))
_PRINT = _WIDTH | _LIGATURES
_LIGATURE = re.compile(r"[\uFB00-\uFB06]")


def _pattern(query: str) -> tuple[Kind, re.Pattern[str]] | None:
    text = query.translate(_PRINT).strip()
    if len(text) > 1 and _QUOTES.get(text[0]) == text[-1]:
        phrase = text[1:-1].strip()
        if not phrase:
            raise HTTPException(422, "请在引号内填写需要查找的原文")
        # PDF line breaks are whitespace. Never interpret user text as regex.
        return "phrase", re.compile(r"\s++".join(map(re.escape, phrase.split())), re.I)

    if "://" in text and any(char.isspace() for char in text):
        # URL parsing alone would discard natural-language text in the query string.
        return None
    identity, version = arxiv_parts(text)
    doi = normalize_doi(text)
    if identity:
        suffix = re.escape(version) if version else r"(?:v\d+)?"
        body = re.escape(identity) + suffix + r"(?:\.pdf)?"
    elif doi:
        body = re.escape(doi)
    elif re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)\s*%?", text):
        number = re.escape(text.removesuffix("%").strip())
        percent = r"\s*+%" if text.endswith("%") else ""
        return "number", re.compile(
            r"(?<![A-Za-z0-9_+.-])(?<!\d,)" + number + percent + r"(?![A-Za-z0-9_]|[.,]\d)"
        )
    elif re.fullmatch(r"[A-Z][A-Z0-9]{1,5}", text):
        return "acronym", re.compile(r"(?<![A-Za-z0-9_])" + text + r"(?![A-Za-z0-9_])", re.I)
    else:
        return None
    return "identifier", re.compile(
        r"(?<![A-Za-z0-9_])" + body + r"(?![A-Za-z0-9_+/-]|[.:;][A-Za-z0-9])", re.I
    )


def _matches(
    text: str, pattern: re.Pattern[str], check: Callable[[], None]
) -> Iterator[tuple[int, int]]:
    """Non-overlapping hits in original page code points, never part of one glyph."""
    # Width folding preserves lengths. Only pages with ligatures need a map.
    bounds: list[int] = []
    cursor = 0
    for glyph in _LIGATURE.finditer(text):
        bounds.extend(range(cursor, glyph.end()))
        bounds.extend([-1] * (len(_LIGATURES[ord(glyph[0])]) - 1))
        cursor = glyph.end()
    if bounds:
        bounds.extend(range(cursor, len(text) + 1))
    page = text.translate(_PRINT)
    pos = 0
    scanned = 0
    while match := pattern.search(page, pos):
        scanned += 1
        if scanned % 512 == 0:
            check()
        left, right = match.span()
        start, end = (bounds[left], bounds[right]) if bounds else (left, right)
        if start < 0 or end < 0:
            # A rejected partial match may overlap the next valid whole glyph.
            pos = left + 1
            continue
        if end - start <= WINDOW:
            yield start, end
        pos = right


def literal_preview(
    corpus: LocalCorpus,
    query: str,
    limit: int,
    check: Callable[[], None],
    *,
    offset: int | None = None,
) -> dict[str, object] | None:
    """Search all pages before truncation, including text across index windows."""
    lookup = _pattern(query)
    if lookup is None:
        return None
    kind, pattern = lookup
    first: dict[str, dict[str, object]] = {}
    others: list[dict[str, object]] = []
    skip = offset or 0
    matched_pages = occurrences = 0
    indexed = corpus.pdf_index.indexed_pages if corpus.pdf_index else frozenset()
    for doc in corpus.documents:
        check()
        pdf = doc.pdf
        assert pdf is not None
        if pdf.table_index is not None or (pdf.paper_id, pdf.page) not in indexed:
            continue
        # One excerpt per physical page, never duplicate overlapping windows.
        matches = _matches(doc.text, pattern, check)
        match = next(matches, None)
        if not match:
            continue
        matched_pages += 1
        count = 1 + sum(1 for _ in matches) if offset is not None else 1
        occurrences += count
        if pdf.paper_id in first and len(others) >= skip + limit:
            continue
        left, right = match
        padding = min(90, (WINDOW - (right - left)) // 2)
        start = max(0, left - padding)
        end = min(len(doc.text), right + padding)
        row: dict[str, object] = {
            "paper_id": pdf.paper_id,
            "sha256": pdf.sha256,
            "title": doc.title,
            "page": pdf.page,
            "start": start,
            "end": end,
            "excerpt": doc.text[start:end],
            "matched_terms": [doc.text[left:right]],
        }
        if offset is not None:
            row["literal_match"] = {"start": left, "end": right, "occurrences": count}
        if pdf.paper_id not in first:
            first[pdf.paper_id] = row
        else:
            others.append(row)
    # Slice only after prioritizing the first matching page of every paper.
    # Otherwise the first page would be duplicated at each pagination boundary.
    result: dict[str, object] = {
        "literal": kind,
        "hits": [*first.values(), *others][skip : skip + limit],
    }
    if offset is not None:
        result["literal_page"] = {
            "offset": offset,
            "limit": limit,
            "pages": matched_pages,
            "occurrences": occurrences,
        }
    return result
