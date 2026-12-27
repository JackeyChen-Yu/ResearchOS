"""Disposable PDF fixtures exercise cache recovery without sending research requests."""

import json
import sqlite3
from contextlib import closing

import pytest
from test_library import ROOT, app_client
from test_pdf_research import pdf

from researchos.persistence import library
from researchos.persistence.library import Library, LibraryConflict, PaperEdit
from researchos.tools.pdf_index import MAX_PAGES, extract_pages


@pytest.fixture
def cached(tmp_path, monkeypatch):
    store = Library(tmp_path / "data")
    raw = pdf("", "Original marker", "Last page")
    record = store.put_pdf(raw, title="Alpha")
    paper = store.edit(record.id, PaperEdit(notes="Local notes", page=2))
    store.corpus((paper.id,))
    calls = []

    def counted(blob, *, check=None):
        assert blob == raw
        calls.append(True)
        return extract_pages(blob, check=check)

    monkeypatch.setattr(library, "extract_pages", counted)
    return store, paper, calls


@pytest.mark.parametrize("remove_paper", [False, True])
def test_old_four_column_cache_is_rebuilt_once_then_cascades(cached, remove_paper):
    store, paper, calls = cached
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("DROP TABLE pdf_text_checks")
        db.execute("UPDATE pdf_text SET pages=?", ('["unverified legacy text"]',))
    reopened = Library(store.path.parent)
    docs = reopened.corpus((paper.id,)).documents
    assert [(d.pdf.page, d.pdf.total, d.text) for d in docs] == [
        (2, 3, "Original marker"),
        (3, 3, "Last page"),
    ]
    assert reopened.get(paper.id) == paper
    reopened.edit(paper.id, PaperEdit(title="New title"))
    assert store.corpus((paper.id,)).documents[0].title == "New title"
    assert len(calls) == 1
    if remove_paper:
        reopened.delete(paper.id)
    else:
        assert reopened.remove_pdf(paper.id).notes == "Local notes"
    with closing(sqlite3.connect(store.path)) as db:
        assert not db.execute("SELECT 1 FROM pdf_text").fetchone()
        assert not db.execute("SELECT 1 FROM pdf_text_checks").fetchone()


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff",
        b'["truncated"',
        b'{"wrong": "type"}',
        b'["text", 0]',
        b'["", ""]',
        b'["   "]',
        json.dumps(["x"] * (MAX_PAGES + 1)).encode(),
        json.dumps(["x" * 50_001]).encode(),
    ],
    ids=["encoding", "syntax", "object", "not-string", "empty", "spaces", "pages", "length"],
)
def test_unusable_pages_are_repaired_even_with_matching_checksum(cached, raw):
    store, paper, calls = cached
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("UPDATE pdf_text SET pages=CAST(? AS TEXT)", (raw,))
        checksum = library._page_checksum(paper.id, paper.pdf_sha256, raw)
        db.execute("UPDATE pdf_text_checks SET checksum=?", (checksum,))
    for _ in range(2):
        assert store.corpus((paper.id,)).documents[0].text == "Original marker"
    assert len(calls) == 1


@pytest.mark.parametrize(
    "damage",
    [
        "UPDATE pdf_text SET version=version-1",
        "UPDATE pdf_text SET pages=CAST(pages AS BLOB)",
        "UPDATE pdf_text_checks SET checksum=zeroblob(32)",
        "UPDATE pdf_text_checks SET checksum=CAST(x'ff' AS TEXT)",
    ],
)
def test_invalid_cache_columns_trigger_only_one_new_extraction(cached, damage):
    store, paper, calls = cached
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute(damage)
    assert store.corpus((paper.id,)).documents == store.corpus((paper.id,)).documents
    assert len(calls) == 1


@pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
@pytest.mark.parametrize("copy_checksum", [False, True])
def test_search_rejects_swapped_pages_even_with_other_papers_checksum(
    tmp_path, cached, copy_checksum, monkeypatch
):
    store, paper, calls = cached
    other = store.put_pdf(pdf("", "Other marker", "Last page"), title="Beta")
    with monkeypatch.context() as patch:
        patch.setattr(library, "extract_pages", extract_pages)
        store.corpus((other.id,))
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute(
            "UPDATE pdf_text SET pages=(SELECT pages FROM pdf_text WHERE id=?) WHERE id=?",
            (other.id, paper.id),
        )
        if copy_checksum:
            db.execute(
                "UPDATE pdf_text_checks SET checksum="
                "(SELECT checksum FROM pdf_text_checks WHERE id=?) WHERE id=?",
                (other.id, paper.id),
            )
    with app_client(tmp_path) as client:
        result = (
            client.post(
                ROOT + "/search",
                json={
                    "paper_ids": [paper.id],
                    "pdf_versions": {paper.id: paper.pdf_sha256},
                    "query": "marker",
                },
            )
            .raise_for_status()
            .json()
        )
    assert [(h["page"], h["excerpt"]) for h in result["hits"]] == [(2, "Original marker")]
    assert store.corpus((other.id,)).documents[0].text == "Other marker"
    assert len(calls) == 1


def test_repair_checks_the_original_pdf_before_parsing(cached):
    store, paper, calls = cached
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("UPDATE pdf_text SET pages='[]'")
        db.execute("UPDATE pdfs SET data=?", (pdf("Different"),))
    with pytest.raises(LibraryConflict, match="PDF 已更换"):
        store.corpus((paper.id,))
    assert not calls and store.get(paper.id) == paper
