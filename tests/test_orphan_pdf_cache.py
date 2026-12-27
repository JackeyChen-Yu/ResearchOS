"""Orphaned page text in disposable libraries with a missing PDF attachment."""

import sqlite3
from contextlib import closing
from io import BytesIO

import pytest
from test_library_backup import snapshot
from test_pdf_research import pdf

from researchos.persistence.library import Library, LibraryConflict, LibraryPaper, PaperMissing
from researchos.persistence.library_backup import restore_backup


def cached_rows(store):
    with closing(sqlite3.connect(store.path)) as db:
        return (
            {row[0]: row[1:] for row in db.execute("SELECT * FROM pdf_text")},
            dict(db.execute("SELECT * FROM pdf_text_checks")),
        )


@pytest.fixture
def indexed(tmp_path):
    store = Library(tmp_path / "data")
    first = store.add(LibraryPaper(title="First", notes="Keep my edits"))
    first = store.put_pdf(pdf("Private marker"), paper_id=first.id)
    other = store.put_pdf(pdf("Unaffected marker"), title="Other")
    store.corpus((first.id, other.id))
    rows = cached_rows(store)
    assert "Private marker" in rows[0][first.id][-1]
    assert first.id in rows[1]
    return store, first, tuple({other.id: table[other.id]} for table in rows)


def lose_attachment(store, key, *, legacy=True, lose_paper=False):
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("PRAGMA foreign_keys=OFF")
        if legacy:
            db.execute("DROP TRIGGER IF EXISTS invalidate_pdf_delete")
        db.execute("DELETE FROM pdfs WHERE id=?", (key,))
        if lose_paper:
            db.execute("DELETE FROM papers WHERE id=?", (key,))


def test_attachment_deleted_without_foreign_keys_also_invalidates_text(indexed):
    store, paper, unaffected = indexed
    lose_attachment(store, paper.id, legacy=False)
    assert cached_rows(store) == unaffected


@pytest.mark.parametrize("delete_paper", [False, True])
def test_delete_clears_preexisting_orphans_only_after_revision_check(indexed, delete_paper):
    store, paper, unaffected = indexed
    before = cached_rows(store)
    lose_attachment(store, paper.id)
    remove = store.delete if delete_paper else store.remove_pdf
    with pytest.raises(LibraryConflict):
        remove(paper.id, revision=paper.revision)
    assert cached_rows(store) == before
    current = store.get(paper.id)
    assert current.has_pdf and current.pdf_sha256 is None
    remove(paper.id, revision=current.revision)
    assert cached_rows(store) == unaffected
    if delete_paper:
        with pytest.raises(PaperMissing):
            store.get(paper.id)
    else:
        assert store.get(paper.id).notes == paper.notes
        store.put_pdf(pdf("Replacement"), paper_id=paper.id)
        assert store.corpus((paper.id,), preview=True).documents[0].text == "Replacement"


@pytest.mark.parametrize("restore_pdf", [False, True])
def test_restoring_a_vacant_id_cannot_inherit_legacy_text(tmp_path, indexed, restore_pdf):
    store, paper, unaffected = indexed
    lose_attachment(store, paper.id, lose_paper=True)
    assert paper.id in cached_rows(store)[0]
    source = Library(tmp_path / "source")
    source.add(LibraryPaper(id=paper.id, title="Reclaimed"))
    if restore_pdf:
        source.put_pdf(pdf("Replacement"), paper_id=paper.id)
    raw = snapshot(source)
    plan = restore_backup(store, BytesIO(raw))
    assert plan["new"] == 1 and paper.id in cached_rows(store)[0]
    restore_backup(store, BytesIO(raw), str(plan["approval"]))
    assert cached_rows(store) == unaffected
    if not restore_pdf:
        with pytest.raises(PaperMissing):
            store.corpus((paper.id,), preview=True)
        store.put_pdf(pdf("Replacement"), paper_id=paper.id)
    assert store.corpus((paper.id,), preview=True).documents[0].text == "Replacement"


def test_restore_skips_damaged_conflict_without_reusing_or_purging_its_cache(tmp_path, indexed):
    store, paper, _ = indexed
    lose_attachment(store, paper.id)
    before = cached_rows(store)
    source = Library(tmp_path / "source")
    source.add(LibraryPaper(id=paper.id, title="Conflict"))
    source.put_pdf(pdf("Replacement"), paper_id=paper.id)
    fresh = source.put_pdf(pdf("New marker"), title="New")
    raw = snapshot(source)
    plan = restore_backup(store, BytesIO(raw))
    assert plan["damaged"] == plan["conflicts"] == plan["new"] == 1
    restore_backup(store, BytesIO(raw), str(plan["approval"]))
    assert cached_rows(store) == before
    assert store.get(paper.id).notes == paper.notes
    with pytest.raises(PaperMissing):
        store.corpus((paper.id,), preview=True)
    assert store.corpus((fresh.id,), preview=True).documents[0].text == "New marker"
