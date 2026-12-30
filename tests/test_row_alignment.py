"""Synthetic layout fixtures with real PDF operators. No study text or model calls."""

from collections.abc import Callable
from functools import partial
from io import BytesIO

import pytest
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

from researchos.tools import row_alignment as alignment
from researchos.tools.pdf_index import extract_pages
from researchos.tools.row_alignment import IndentedRow, detect_indents, eligible_lines


def _pdf(
    *,
    x: int = 45,
    column: int = 190,
    next_x: int = 40,
    step: int = 11,
    separator: str = "",
    label: str = "without pooling",
    rotate: bool = False,
    hidden: bool = False,
    encrypted: bool = False,
    repeat: bool = False,
    run_widths: bool = True,
) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(612, 792)
    page = writer.add_blank_page(612, 792)
    if rotate:
        page.rotate(90)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Courier"),
        }
    )
    if run_widths:
        font[NameObject("/FirstChar")] = NumberObject(32)
        font[NameObject("/LastChar")] = NumberObject(126)
        font[NameObject("/Widths")] = ArrayObject(NumberObject(600) for _ in range(95))
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )

    def row(text: str, left: int, y: int, score: str, cell: int = 190) -> str:
        spacing = (left + 6 * len(text) - cell) * 100
        return f"BT /F1 10 Tf {left} {y} Td [({text}) {spacing} ({score})] TJ ET"

    lines = [
        "BT /F1 10 Tf 40 740 Td (Table 7: Comparison) Tj ET",
        row("Pool model", 40, 720, "0.9"),
        separator,
        "BT 3 Tr ET" if hidden else "",
        row(label, x, 720 - step, "0.8", column),
        row("Encoder baseline", next_x, 698, "0.7"),
    ]
    if repeat:
        lines += [
            row("Pool model", 40, 680, "0.9"),
            row(label, 45, 669, "0.8"),
            row("Encoder baseline", 40, 658, "0.7"),
        ]
    stream = DecodedStreamObject()
    stream.set_data("\n".join(lines).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("test")
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def _hint(text: str) -> IndentedRow:
    previous = "Pool model 0.9"
    child = "without pooling 0.8"
    before = text.rindex(previous)
    at = text.rindex(child)
    return IndentedRow(at, at + len(child), before, before + len(previous))


def test_exact_offsets_with_blank_page_and_repeated_conditions() -> None:
    data = _pdf(x=40, repeat=True)
    empty, text = extract_pages(data)
    assert not empty
    assert text.count("without pooling 0.8") == 2
    assert detect_indents(data, {1: empty, 2: text}) == {2: (_hint(text),)}
    assert detect_indents(data, {1: text, 3: text}) == {}
    assert detect_indents(data, {2: text.replace("0.7", "0.5")}) == {}


@pytest.mark.parametrize(
    "fixture",
    [
        partial(_pdf, x=40),
        partial(_pdf, x=42),
        partial(_pdf, x=65),
        partial(_pdf, next_x=45),
        partial(_pdf, column=210),
        partial(_pdf, step=14),
        partial(_pdf, separator="30 715 m 200 715 l S"),
        partial(_pdf, separator="30 715 180 1 re f"),
        partial(_pdf, rotate=True),
        partial(_pdf, hidden=True),
        partial(_pdf, label="Another variant"),
        partial(_pdf, run_widths=False),
    ],
)
def test_ambiguous_or_unsupported_layout_abstains(fixture: Callable[[], bytes]) -> None:
    data = fixture()
    assert detect_indents(data, {2: extract_pages(data)[1]}) == {}


def test_unrelated_rule_and_malformed_or_encrypted_pdf() -> None:
    data = _pdf(separator="260 715 m 385 715 l S")
    text = extract_pages(data)[1]
    assert detect_indents(data, {2: text}) == {2: (_hint(text),)}
    for invalid in (b"oops", b"%PDF-1.3\n%%EOF", _pdf(encrypted=True)):
        assert detect_indents(invalid, {2: text}) == {}


def test_repeated_table_rows_return_distinct_nonoverlapping_spans() -> None:
    data = _pdf(repeat=True)
    text = extract_pages(data)[1]
    first, second = detect_indents(data, {2: text})[2]
    assert first.end < second.previous_start
    assert text[first.start : first.end] == text[second.start : second.end] == "without pooling 0.8"
    assert second == _hint(text)


def test_capped_work_and_no_caption_avoid_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _pdf()
    text = extract_pages(data)[1]
    assert eligible_lines(text) == [2]
    assert eligible_lines(text.partition("\n")[2]) == []
    assert eligible_lines(text + "a" * 50001) == []
    monkeypatch.setattr(alignment, "_MAX_FRAGMENTS", 1)
    assert detect_indents(data, {2: text}) == {}

    def forbidden(_: BytesIO) -> None:
        pytest.fail("ineligible inputs must not open the PDF")

    monkeypatch.setattr(alignment, "PdfReader", forbidden)
    assert detect_indents(data, {2: "plain text"}) == {}
    assert detect_indents(data, dict.fromkeys(range(1, 14), text)) == {}


@pytest.mark.parametrize("stop", [1, 2, 3])
def test_check_exceptions_are_not_parser_errors(stop: int) -> None:
    data = _pdf()
    text = extract_pages(data)[1]
    calls = 0

    def check() -> None:
        nonlocal calls
        calls += 1
        if calls == stop:
            raise TimeoutError("cancel")

    with pytest.raises(TimeoutError, match="cancel"):
        detect_indents(data, {2: text}, check=check)
