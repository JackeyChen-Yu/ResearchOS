"""Prioritize a table's actual rows, retaining the adjacent header when needed.

Only rank passages that BM25 returned as candidates. Headers and rows keep
their separate offsets and IDs; no synthetic document is added to the ledger.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from unicodedata import normalize

from researchos.contracts import Evidence

_NUMBER = r"([a-z]?\.?\d{1,3}(?:\.\d+)?)(?![a-z0-9]|\.\d)"
_TARGET = re.compile(rf"(?:\btable\s+|表\s*){_NUMBER}", re.I)
_CAPTION = re.compile(rf"^(?:table\s+|表\s*){_NUMBER}\s*[.:：。]", re.I)
_CELL = re.compile(r"(?<![\w.])(?:\d+(?:\.\d+)?|\.\d+)%?(?![\w.])")
_BEAM = re.compile(r"\bbeam[\s-]*(?:size|width)\b|束宽|束大小", re.I)
_BEAM_VALUE = re.compile(
    r"(?:beam[ -]*(?:size|width)|束宽|束大小)\s*(?:to|as|of|is|was|=|:|为)?\s*\d+\b", re.I
)
_WORD = re.compile(r"[a-z][a-z0-9-]{2,}", re.I)
_HEADER = re.compile(r"(?:\b[a-z]{1,5}[-_]?(?:\d{1,2}|l)\b[/|\s]*){2,}", re.I)
_SKIP = frozenset(
    "the for and with this that are table numbers results scores set validation test model"
    " models report from both values size beam width decoding compare".split()
)


@dataclass(frozen=True)
class Window[T]:
    key: T
    owner: str
    text: str
    section: str
    structured: bool
    matched: set[str]
    page: int | None
    start: int


def _joined[T](left: Window[T], right: Window[T]) -> str | None:
    """Adjacent in the source, not just consecutive in a ranked result."""
    if left.page is None or left.page != right.page or left.owner != right.owner:
        return None
    a, b = sorted((left, right), key=lambda item: item.start)
    overlap = a.start + len(a.text) - b.start
    if not (a.start < b.start and 0 < overlap < min(len(a.text), len(b.text))):
        return None
    if a.text[-overlap:] != b.text[:overlap]:
        return None
    return a.text + b.text[overlap:]


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.casefold())) - _SKIP


def _score(text: str, tables: dict[str, int], words: set[str]) -> tuple[int, ...]:
    """Find a numbered caption with data directly above or below it."""
    lines = [s.strip() for s in normalize("NFKC", text).splitlines() if s.strip()]
    best: tuple[int, ...] = ()
    captions = [
        (i, match[1].lower()) for i, line in enumerate(lines) if (match := _CAPTION.match(line))
    ]
    for idx, (position, number) in enumerate(captions):
        if number not in tables:
            continue
        start = captions[idx - 1][0] + 1 if idx else 0
        end = captions[idx + 1][0] if idx + 1 < len(captions) else len(lines)
        for side in (
            lines[max(start, position - 24) : position],
            lines[position + 1 : min(end, position + 25)],
        ):
            # Require dense data, not a reference in prose or a table caption alone.
            rows = [line for line in side if len(_CELL.findall(line)) >= 3 and len(line) <= 250]
            if not rows:
                continue
            row_hits = [len(_words(line) & words) for line in rows]
            if not max(row_hits):
                continue
            headers = [line for line in side if line not in rows]
            names = len(_words(" ".join(headers)) & words)
            header = any(_HEADER.search(line) for line in headers)
            if not (names or header or len(rows) >= 2):
                continue
            score = (
                int(header),
                max(row_hits),
                min(4, names),
                min(3, sum(bool(n) for n in row_hits)),
                -tables[number],
            )
            best = max(best, score)
    return best


def table_targets[T](
    goal: str, windows: Sequence[Window[T]], *, include_settings: bool = False
) -> tuple[T, ...]:
    """Choose at most one explicit table plus its context per paper."""
    numbers = dict.fromkeys(n.lower() for n in _TARGET.findall(goal))
    tables = {number: i for i, number in enumerate(numbers)}
    beam = bool(_BEAM.search(goal))
    if not (tables or beam):
        return ()
    words = _words(goal)
    best: tuple[int, ...] = ()
    keys: tuple[T, ...] = ()
    setting: tuple[T, ...] = ()
    setting_score: tuple[int, ...] = ()
    by_page: dict[int, list[Window[T]]] = {}
    if tables:
        for window in windows:
            if window.page is not None and not window.structured:
                by_page.setdefault(window.page, []).append(window)
    for item in windows:
        if item.structured:
            continue
        if beam and _BEAM.search(item.text):
            has_value = bool(_BEAM_VALUE.search(item.text))
            matches = len(_words(item.text) & words)
            if has_value or (matches and _has_data(item.text)):
                score = (1, int(has_value), matches)
                if score > setting_score:
                    setting_score, setting = score, (item.key,)
        if not tables or not any(_CAPTION.match(s.strip()) for s in item.text.splitlines()):
            continue
        single = _score(item.text, tables, words)
        if single and (2, *single, 1) > best:
            best, keys = (2, *single, 1), (item.key,)
        for other in by_page.get(item.page or 0, ()):
            combined = _joined(item, other)
            if combined is None:
                continue
            paired = _score(combined, tables, words)
            if paired and (2, *paired, 0) > best:
                first, second = sorted((item, other), key=lambda span: span.start)
                best, keys = (2, *paired, 0), (first.key, second.key)
    if not keys:
        return setting
    # The same query can ask for the table and a separate decoding setting.
    # Never promote a second table merely mentioning the parameter here.
    if include_settings and setting and setting_score[1] and setting[0] not in keys:
        return (*keys, *setting)
    return keys


def split_table_ids(question: str, visible: Sequence[Evidence]) -> list[tuple[str, str]]:
    """Propose adjacent original excerpts for inspection, never add a citation."""
    if not _TARGET.search(question):
        return []
    pages: dict[tuple[str, str, int], list[Window[str]]] = {}
    for entry in visible:
        loc = entry.locator
        if loc.page is None or loc.table_index is not None:
            continue
        pages.setdefault((entry.source_id, entry.snapshot_id, loc.page), []).append(
            Window(
                entry.evidence_id,
                entry.source_id,
                entry.exact_span,
                "",
                False,
                set(),
                loc.page,
                loc.start,
            )
        )
    pairs = []
    for windows in pages.values():
        if len(windows) >= 2:
            keys = table_targets(question, windows)
            if len(keys) == 2:
                pairs.append((keys[0], keys[1]))
    return pairs


def _has_data(text: str) -> bool:
    return sum(len(_CELL.findall(line)) >= 3 for line in text.splitlines()) >= 2
