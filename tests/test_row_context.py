"""Test evidence-bound row hints separately from geometric detection."""

from hashlib import sha256

import pytest
from test_evidence_focus import A
from test_procedure_focus import piece

from researchos.evidence import row_context
from researchos.evidence.ledger import pdf_page_identity
from researchos.evidence.row_context import RowContext
from researchos.persistence.library import page_documents
from researchos.tools.row_alignment import IndentedRow

DATA = b"unit fixture"
PAGE = "Table 1: Methods\nVariant 97\nw/o mark 70\nNext 84"
LINE = "w/o mark 70"
PREV = "Variant 97"
START = PAGE.index(LINE)
ROW = IndentedRow(START, START + len(LINE), PAGE.index(PREV), START - 1)
HASH = sha256(DATA).hexdigest()
DOCS = tuple(page_documents(A, "Title", HASH, ["clean", "clean again", PAGE]))
SNAPSHOT = pdf_page_identity(DOCS[-1])[2]


def excerpt(text):
    evidence = piece("x", PAGE.index(text), text, snapshot_id=SNAPSHOT)
    return evidence, {"evidence_id": "x", "text": text}


def test_bind_to_original_page_and_never_add_text_from_outside_excerpt(monkeypatch):
    checks = []

    def inspect(data, pages, **kwargs):
        checks.append((data, pages))
        return {3: (ROW,)}

    monkeypatch.setattr(row_context, "detect_indents", inspect)
    context = RowContext(DOCS, lambda key, version: DATA if (key, version) == (A, HASH) else None)
    evidence, row = excerpt(LINE)
    context.annotate([evidence], [row])
    assert row["indented_rows"] == [{"line": LINE, "above": None}]
    assert PREV not in str(row)
    evidence, row = excerpt(PAGE)
    context.annotate([evidence], [row])
    assert row["indented_rows"] == [{"line": LINE, "above": PREV}]
    assert row["text"] == evidence.exact_span == PAGE
    assert checks == [(DATA, {3: PAGE})]
    for text in ("w/o mark", "Next 84", PREV):
        item, partial = excerpt(text)
        context.annotate([item], [partial])
        assert "indented_rows" not in partial
    for changed in ({"text": "not the original"}, {"evidence_id": "wrong"}):
        item, payload = excerpt(PAGE)
        payload.update(changed)
        context.annotate([item], [payload])
        assert "indented_rows" not in payload


@pytest.mark.parametrize("mismatch", ["version", "missing", "page", "text", "table", "snapshot"])
def test_missing_or_foreign_evidence_is_ineligible(monkeypatch, mismatch):
    def unexpected(*args, **kwargs):
        pytest.fail("an unbound PDF reached the parser")

    monkeypatch.setattr(row_context, "detect_indents", unexpected)
    data = {"version": b"replacement", "missing": None}.get(mismatch, DATA)
    context = RowContext(DOCS, lambda *args: data)
    item, payload = excerpt(PAGE)
    if mismatch in {"page", "table"}:
        loc = item.locator.model_copy(
            update={"page": 2} if mismatch == "page" else {"table_index": 1}
        )
        item = item.model_copy(update={"locator": loc})
    if mismatch == "text":
        item = item.model_copy(update={"exact_span": "another text"})
    if mismatch == "snapshot":
        item = item.model_copy(update={"snapshot_id": "old"})
    context.annotate([item], [payload])
    assert "indented_rows" not in payload


def test_does_not_open_the_file_for_ordinary_content_and_checks_cancellation():
    def cancelled():
        raise TimeoutError

    context = RowContext(DOCS, lambda *args: pytest.fail("unexpected read"), check=cancelled)
    plain = piece("k", 0, "clean", snapshot_id=pdf_page_identity(DOCS[0])[2])
    context.annotate([plain], [{"evidence_id": "k", "text": "clean"}])
    item, payload = excerpt(PAGE)
    with pytest.raises(TimeoutError):
        context.annotate([item], [payload])
