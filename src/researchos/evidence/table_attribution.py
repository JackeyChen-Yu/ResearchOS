"""Flag narrow PDF row-to-caption conflicts for review. Never infer a corrected citation."""

import re
from collections.abc import Iterable, Mapping

from researchos.contracts import Claim, Evidence, Snapshot
from researchos.evidence.ledger import digest, paper_snapshot_id, pdf_version, span_evidence_id

_TABLE = re.compile(r"(?:表|(?<![a-z])tab(?:le)?\.?)\s*([1-9][0-9]{0,2})(?![a-z0-9]|\.\d)", re.I)
_NAME = r"[A-Za-z][A-Za-z0-9_.+-]{1,39}"
_BINDING = re.compile(
    rf"\s*(?:[的中内]\s*)?({_NAME})\s*(?:一|这|所在|该)?行"
    rf"|(?:\s*[:,])?\s+({_NAME})\s+row\b",
    re.I,
)
_UNCERTAIN = re.compile(
    r"并非|不是|误[写引标]|可能|怀疑|是否|应为|另见|或为|归属|更正|表号|续表"
    r"|\b(?:not|except|rather|mis\w*|uncertain|possibly|appears|continued)\b",
    re.I,
)
_CAPTION_START = re.compile(r"\s*(?:table|表)\s*(?:[a-z]?\d+|[ivxlcdm]+\b)", re.I)
_CAPTION = re.compile(r"\s*(?i:table|表)\s*([1-9][0-9]{0,2})[.:：]\s+[A-Z][^\n]{4,175}")
_SECTION = re.compile(r"\s*(?:\d{1,2}\.){1,4}\d{1,2}\s+[A-Z][^.!?:]{3,99}")
_CONTINUED = re.compile(r"\bcont(?:inued|inuation|['’]?d)?\b|续表", re.I)
_CELL = re.compile(r"(?<!\S)\d{1,6}\.\d{1,5}([A-Za-z%]{0,3})(?!\S)")
_ROW_NAME = re.compile(rf"\s*({_NAME})(?:\s+\([^()\n]{{1,24}}\))?\s+")


def _pinned_page(item: Evidence, snapshots: Mapping[str, Snapshot]) -> str | None:
    """Require the exact native page behind an already verified ledger citation."""
    loc = item.locator
    page = snapshots.get(item.snapshot_id)
    if (
        item.scope != "full_text"
        or loc.page is None
        or loc.table_index is not None
        or not page
        or page.provider
        or page.origin_url
        or page.version != pdf_version(loc.page, None)
        or page.source_id != item.source_id
        or page.snapshot_id != item.snapshot_id
        or not 0 <= loc.start < loc.end <= len(page.text) <= 50_000
        or page.text[loc.start : loc.end] != item.exact_span
        or page.content_hash != digest(page.text)
        or page.snapshot_id
        != paper_snapshot_id(item.source_id, page.content_hash, None, page.version)
        or item.evidence_id != span_evidence_id(item.snapshot_id, loc.start, loc.end)
    ):
        return None
    return page.text


def _row(line: str) -> tuple[str, list[re.Match[str]]] | None:
    if len(line) > 200:
        return None
    cells = list(_CELL.finditer(line))
    if not 3 <= len(cells) <= 10:
        return None
    prefix = _ROW_NAME.fullmatch(line[: cells[0].start()])
    if not prefix or _CELL.sub("", line[cells[0].start() :]).strip():
        return None
    return prefix[1], cells


def _anchored(text: str, header: str, name: str, visible: set[str]) -> bool:
    """The same clause must name the row, a metric and two distinct quoted cells."""
    metrics = [v for v in header.split() if len(v) >= 3 and re.search(r"[A-Z]{2}|\d", v)]
    clauses = re.split(r"[;；。!?！？]|\.(?=\s+[A-Z])", text)
    for i, clause in enumerate(clauses):
        # A separate assertion about the same model may refer to a different setting.
        if i and not re.match(
            r"\s*(?:该表|此表|该行|同表|(?:this|the same) (?:row|table)\b)", clause, re.I
        ):
            continue
        if not re.search(r"(?<![A-Za-z0-9_-])" + re.escape(name) + r"(?![A-Za-z0-9_-])", clause):
            continue
        if not any(
            re.search(r"(?<![a-z0-9])" + re.escape(v) + r"(?![a-z0-9])", clause, re.I)
            for v in metrics
        ):
            continue
        values = re.findall(
            r"(?<![0-9A-Za-z.+−-])\d{1,6}\.\d{1,5}[A-Za-z%]{0,3}(?![0-9A-Za-z%])", clause
        )
        if len(visible.intersection(values)) >= 2:
            return True
    return False


def _trailing_caption(page: str, item: Evidence, name: str, text: str) -> int | None:
    # A prose mention nearby is not a caption. Only accept an isolated data
    # block, its immediate footer and a section break, never a following table.
    lines = page.split("\n")
    cues = [i for i, line in enumerate(lines) if _CAPTION_START.match(line)]
    if len(cues) != 1 or _CONTINUED.search(page):
        return None
    i = cues[0]
    caption = _CAPTION.fullmatch(lines[i])
    if not caption or i + 1 >= len(lines) or not _SECTION.fullmatch(lines[i + 1]):
        return None

    rows: dict[str, tuple[int, list[re.Match[str]]]] = {}
    units: set[tuple[str, ...]] = set()
    j = i - 1
    while j >= 0 and (parsed := _row(lines[j])):
        label, cells = parsed
        if label in rows or len(rows) >= 32:
            return None
        rows[label] = j, cells
        units.add(tuple(cell[1] for cell in cells))
        j -= 1
    if j < 0 or len(rows) < 3 or len(units) != 1 or name not in rows:
        return None
    header = lines[j]
    number, cells = rows[name]
    # Another row with the same name can be part of an uncaptioned continuation.
    for index, line in enumerate(lines):
        if index != number and line.lstrip().startswith(name) and (other := _row(line)):
            if other[0] == name:
                return None
    if (
        not len(cells) + 1 <= len(header.split()) <= len(cells) + 4
        or len(header) > 135
        or not re.match("[a-zA-Z]", header)
        or re.search(r"[.!?。]$|[,;:]|(?i:\btable\b)", header)
    ):
        return None
    loc = item.locator
    start = sum(len(s) + 1 for s in lines[:j])
    if start < loc.start:
        return None
    offset = start + sum(len(s) + 1 for s in lines[j:number])
    # No uncited cell may contribute a value, even if the snapshot completes a decimal.
    visible = {cell[0] for cell in cells if offset + cell.end() <= loc.end}
    if len(visible) >= 2 and _anchored(text, header, name, visible):
        return int(caption[1])
    return None


def table_warnings(
    claims: Iterable[Claim],
    evidence: Mapping[str, Evidence],
    snapshots: Mapping[str, Snapshot],
) -> dict[str, str]:
    """Advisory only. Missing captions, multiple sources and ambiguous layouts abstain."""
    warnings: dict[str, str] = {}
    for claim in claims:
        if claim.kind != "fact" or len(claim.evidence_ids) != 1 or len(claim.text) > 4000:
            continue
        tables = list(_TABLE.finditer(claim.text))
        if len(tables) != 1 or _UNCERTAIN.search(claim.text):
            continue
        table = tables[0]
        binding = _BINDING.match(claim.text, table.end())
        key = claim.evidence_ids[0]
        item = evidence.get(key)
        if not binding or not item or item.evidence_id != key:
            continue
        page = _pinned_page(item, snapshots)
        if page is None:
            continue
        caption = _trailing_caption(
            page, item, binding[1] or binding[2], claim.text[table.start() :]
        )
        if caption is not None and caption != int(table[1]):
            warnings[claim.claim_id] = (
                f"引文归属待核对。主张提到表 {table[1]}，"
                f"第 {item.locator.page} 页所引数据行下方的表注标为表 {caption}，请查看原页。"
            )
    return warnings
