"""Flag isolated table-row indents for review. Never infer semantics or change page text."""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from io import BytesIO
from itertools import pairwise
from typing import Any

from pypdf import PageObject, PdfReader

from researchos.tools.fulltext import validate_pdf
from researchos.tools.pdf_index import MAX_PAGES

_CUE = re.compile(r"^(?:w/o?|without|with|removed?|excluded?|no|[+-])\s+\S", re.I)
_CAPTION = re.compile(r"^Table\s+[A-Z]?\d+[.:]", re.I)
_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?%?")
_MAX_FRAGMENTS = 4096
_MAX_PROBES = 12
type _Point = tuple[float, float]
type _Matrix = list[float]
type _Run = tuple[str, _Matrix, _Matrix, dict[str, Any], float]
type _Rule = tuple[float, float, float]


@dataclass(frozen=True)
class IndentedRow:
    start: int
    end: int
    previous_start: int
    previous_end: int


@dataclass(frozen=True)
class _Row:
    start: int
    end: int
    x: float
    y: float
    em: float
    label_end: float
    columns: tuple[_Point, ...]


def eligible_lines(text: str) -> list[int]:
    """Cheap filter. Return zero-based line numbers, never evidence spans."""
    if len(text) > 50_000:
        return []
    lines = text.split("\n")
    captions = {i for i, s in enumerate(lines) if _CAPTION.match(s.strip())}
    return [
        i
        for i, s in enumerate(lines)
        if 0 < i < len(lines) - 1
        and len(s) <= 180
        and _CUE.match(s.strip())
        and _NUMBER.fullmatch(s.split()[-1])
        and any(j in captions for j in range(i - 24, i + 25))
    ]


def _origin(c: _Matrix, t: _Matrix) -> _Point | None:
    if any((c[1], c[2], t[1], t[2])) or min(c[0], c[3], t[0], t[3]) <= 0:
        return None
    return t[4] * c[0] + c[4], t[5] * c[3] + c[5]


def _row(start: int, text: str, runs: list[_Run], ops: dict[_Point, list[Any]]) -> _Row | None:
    # Accept only simple horizontal runs whose raw bytes agree with the visible Latin text.
    glyphs: list[_Point] = []
    y = em = 0.0
    for s, c, t, font, size in runs:
        point = _origin(c, t)
        if not point or point not in ops or not font or font.get("/Subtype") != "/Type1":
            return None
        x, baseline = point
        height = size * c[3] * t[3]
        if not glyphs:
            y, em = baseline, height
        if not 4 <= em <= 32 or abs(baseline - y) > 0.08 * em or abs(height - em) > 0.07 * em:
            return None
        unit = size * c[0] * t[0] / 1000
        if abs(unit * 1000 - em) > 0.1 * em:
            return None
        widths, first = font["/Widths"], int(font["/FirstChar"])
        letters = bytearray()
        for item in ops[point]:
            if isinstance(item, (float, int)):
                x -= float(item) * unit
                continue
            if not isinstance(item, bytes) or len(item) > 180:
                return None
            for code in item:
                if not 32 <= code <= 126 or not 0 <= code - first < len(widths):
                    return None
                right = x + float(widths[code - first]) * unit
                if right <= x or len(glyphs) > 180:
                    return None
                if code != 32:
                    glyphs.append((x, right))
                    letters.append(code)
                x = right
        if letters.decode("ascii") != "".join(s.split()):
            return None
    if "".join("".join(r[0].split()) for r in runs) != "".join(text.split()) or not glyphs:
        return None
    if any(q[0] < p[1] - 0.12 * em for p, q in pairwise(glyphs)):
        return None
    columns = []
    end = len(glyphs)
    for word in reversed(text.split()):
        i = end - len(word)
        if not _NUMBER.fullmatch(word) or i <= 0 or glyphs[i][0] - glyphs[i - 1][1] < 0.65 * em:
            break
        columns.append((glyphs[i][0], glyphs[end - 1][1]))
        end = i
    if not 1 <= len(columns) <= 10 or not any(ch.isalpha() for ch in text):
        return None
    return _Row(start, start + len(text), glyphs[0][0], y, em, glyphs[end - 1][1], tuple(columns))


def _isolated(a: _Row, b: _Row, c: _Row, rules: list[_Rule]) -> bool:
    em = a.em
    if not (0.35 * em <= b.x - a.x <= 1.75 * em and abs(a.x - c.x) <= 0.12 * em):
        return False
    if not (0.85 * em <= a.y - b.y <= 1.6 * em and abs(a.y - 2 * b.y + c.y) <= 0.12 * em):
        return False
    if max(abs(b.em - em), abs(c.em - em)) > 0.05 * em:
        return False
    # Centered and right-aligned labels can look indented when a label is shorter.
    ends = [r.label_end for r in (a, b, c)]
    centers = [(r.label_end + r.x) / 2 for r in (a, b, c)]
    if max(ends) - min(ends) < 0.2 * em or max(centers) - min(centers) < 0.12 * em:
        return False
    if not len(a.columns) == len(b.columns) == len(c.columns):
        return False
    for col in zip(a.columns, b.columns, c.columns, strict=True):
        if all(max(side) - min(side) > 0.2 * em for side in zip(*col, strict=True)):
            return False
    return not any(c.y < y < a.y and x < a.columns[0][1] and z > a.x for x, y, z in rules)


def _scan(page: PageObject, text: str, ids: list[int]) -> tuple[IndentedRow, ...]:
    if (
        page.rotation
        or page.user_unit != 1
        or tuple(page.cropbox) != tuple(page.mediabox)
        or tuple(page.mediabox[:2]) != (0, 0)
    ):
        return ()
    ops: dict[_Point, list[Any]] = {}
    parts: list[_Run] = []
    rules: list[_Rule] = []
    pen: _Point | None = None
    count = chars = 0

    def operand(k: bytes, args: list[Any], c: _Matrix, t: _Matrix) -> None:
        nonlocal count, pen
        count += 1
        if count > 20_000 or k in (b"Do", b"'", b'"'):
            raise ValueError
        if k in (b"Tz", b"Tc", b"Tw", b"Ts", b"Tr") and float(args[0]) != (
            100 if k == b"Tz" else 0
        ):
            raise ValueError
        if k in (b"Tj", b"TJ") and (point := _origin(c, t)):
            chunks = args[0] if k == b"TJ" else args
            if len(chunks) > 512:
                raise ValueError
            ops[point] = chunks if point not in ops else []
        elif k in (b"m", b"l", b"re") and c[1] == c[2] == 0:
            x, y = c[4] + c[0] * args[0], c[5] + c[3] * args[1]
            if k == b"l" and pen and abs(pen[1] - y) < 0.2:
                rules.append((min(pen[0], x), y, max(pen[0], x)))
            if k == b"re":
                z = x + c[0] * args[2]
                for v in (y, y + c[3] * args[3]):
                    rules.append((min(x, z), v, max(x, z)))
            pen = (x, y)

    def fragment(s: str, c: _Matrix, t: _Matrix, font: dict[str, Any], size: float) -> None:
        nonlocal chars
        chars += len(s)
        if len(parts) >= _MAX_FRAGMENTS or chars > 50_000:
            raise ValueError
        if s:
            parts.append((s, list(c), list(t), font, size))

    raw = page.extract_text(visitor_text=fragment, visitor_operand_before=operand)
    if "\x00" in raw or raw.strip() != text or "".join(r[0] for r in parts) != raw:
        return ()
    at: dict[int, _Run] = {}
    offset = len(raw.lstrip()) - len(raw)
    for r in parts:
        s = r[0]
        if s.strip():
            at[offset + len(s) - len(s.lstrip())] = r
        offset += len(s)
    wanted = {i + d for i in ids for d in (-1, 0, 1)}
    rows: dict[int, _Row] = {}
    for n, m in enumerate(re.finditer(r"^.*$", text, re.M)):
        if n not in wanted or not 0 < len(m[0]) <= 180:
            continue
        start = m.start() + len(m[0]) - len(m[0].lstrip())
        row = _row(start, m[0].strip(), [at[i] for i in range(start, m.end()) if i in at], ops)
        if (
            row
            and 0 <= row.x < row.columns[0][1] <= page.mediabox.width
            and 0 <= row.y <= page.mediabox.height
        ):
            rows[n] = row
    hints = []
    for n in ids:
        a, b, c = rows.get(n - 1), rows.get(n), rows.get(n + 1)
        if a and b and c and _isolated(a, b, c, rules):
            hints.append(IndentedRow(b.start, b.end, a.start, a.end))
    return tuple(hints)


def detect_indents(
    pdf: bytes, pages: Mapping[int, str], *, check: Callable[[], None] | None = None
) -> dict[int, tuple[IndentedRow, ...]]:
    """Optional, one-based page hints. Parser failures abstain. Caller checks always propagate."""
    if check:
        check()
    if len(pages) > MAX_PAGES:
        return {}
    candidates = {
        p: ids for p, s in pages.items() if 1 <= p <= MAX_PAGES and (ids := eligible_lines(s))
    }
    if not 0 < len(candidates) <= _MAX_PROBES:
        return {}
    try:
        validate_pdf(pdf)
        reader = PdfReader(BytesIO(pdf))
        if reader.is_encrypted or len(reader.pages) > MAX_PAGES:
            return {}
    except Exception:
        return {}
    result = {}
    for page, ids in candidates.items():
        if check:
            check()
        try:
            if len(ids) <= 32 and (hints := _scan(reader.pages[page - 1], pages[page], ids)):
                result[page] = hints
        except Exception:
            continue
    if check:
        check()
    return result
