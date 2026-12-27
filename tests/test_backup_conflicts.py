"""Restore conflicts must be safe even if SQLite metadata outlives the original PDF."""

import sqlite3
from contextlib import closing
from io import BytesIO
from zipfile import ZipFile

import pytest
from test_library import ROOT, app_client
from test_library_backup import RESTORE, ZIP, snapshot
from test_pdf_research import pdf

from researchos.persistence import library_backup as backup
from researchos.persistence.library import Library, LibraryConflict, LibraryPaper, PaperEdit

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def replace(store, ident, content):
    with store._db(write=True) as db:
        db.execute("UPDATE pdfs SET data=? WHERE id=?", (content, ident))


def damage(data):
    # Keep the length, PDF envelope and database digest unchanged.
    return data[:12] + bytes([data[12] ^ 1]) + data[13:]


@pytest.fixture
def overlap(tmp_path):
    source = Library(tmp_path / "source")
    first = source.put_pdf(pdf("First"), title="First")
    second = source.put_pdf(pdf("Second"), title="Second")
    both = snapshot(source)
    target = Library(tmp_path / "data")
    initial = backup.restore_backup(target, BytesIO(both))
    backup.restore_backup(target, BytesIO(both), str(initial["approval"]))
    new = source.add(LibraryPaper(title="Only incoming"))
    return target, first, second, new, snapshot(source)


@pytest.mark.parametrize("kind", ["same-size", "short", "text"])
def test_corrupt_duplicate_is_counted_once_and_never_replaced(tmp_path, overlap, kind):
    target, first, second, new, raw = overlap
    data = target.pdf(first.id)[1]
    bad = {"same-size": damage(data), "short": data[:-1], "text": "X" * len(data)}[kind]
    replace(target, first.id, bad)
    with app_client(tmp_path) as client:
        plan = client.post(RESTORE + "/preview", headers=ZIP, content=raw).raise_for_status().json()
        assert plan["new"] == plan["identical"] == plan["damaged"] == plan["conflicts"] == 1
        assert plan["papers"] == plan["new"] + plan["identical"] + plan["conflicts"]
        assert first.id not in str(plan) and second.id not in str(plan)
        headers = {**ZIP, "X-ResearchOS-Backup": plan["approval"]}
        assert client.post(RESTORE, headers=headers, content=raw).raise_for_status().json() == plan
        # A wrong SQL type or invalid length must not produce a 500 or a corrupt export.
        summary = client.get(ROOT + "/backup")
        if kind == "same-size":
            revision = summary.raise_for_status().json()["revision"]
            summary = client.get(ROOT + "/export?format=backup&revision=" + revision)
        assert summary.status_code == 422
    assert target.get(new.id) == new
    with target._db() as db:
        assert db.execute("SELECT data FROM pdfs WHERE id=?", (first.id,)).fetchone()[0] == bad
    target.put_pdf(data, paper_id=first.id)
    again = backup.restore_backup(target, BytesIO(raw))
    assert again["new"] == again["damaged"] == again["conflicts"] == 0
    assert again["identical"] == 3


def test_approval_binds_the_damaged_set_even_when_counts_do_not_change(overlap):
    target, first, second, _, raw = overlap
    good = target.pdf(first.id)[1]
    replace(target, first.id, damage(good))
    before = backup.restore_backup(target, BytesIO(raw))
    replace(target, first.id, good)
    replace(target, second.id, damage(target.pdf(second.id)[1]))
    after = backup.restore_backup(target, BytesIO(raw))
    assert before["damaged"] == after["damaged"] == 1
    assert before["approval"] != after["approval"]
    assert before == {**after, "approval": before["approval"]}
    with pytest.raises(LibraryConflict):
        backup.restore_backup(target, BytesIO(raw), str(before["approval"]))
    assert len(target.papers()) == 2


def test_missing_attachment_is_a_conflict_only_for_the_affected_paper(overlap):
    target, first, _, new, raw = overlap
    target.edit(first.id, PaperEdit(notes="Keep these notes", page=4))
    revision = backup.backup_summary(target)["revision"]
    previous = backup.restore_backup(target, BytesIO(raw))
    with target._db(write=True) as db:
        db.execute("DELETE FROM pdfs WHERE id=?", (first.id,))
    missing = target.get(first.id)
    assert missing.has_pdf and missing.pdf_sha256 is None
    with pytest.raises(backup.BackupError):
        backup._catalog([missing])  # never relax the validation of an incoming catalog
    with pytest.raises(backup.BackupError, match="本机论文库"):
        backup.write_backup(target, BytesIO(), str(revision))
    with pytest.raises(LibraryConflict):
        backup.restore_backup(target, BytesIO(raw), str(previous["approval"]))
    plan = backup.restore_backup(target, BytesIO(raw))
    assert plan["damaged"] == plan["conflicts"] == plan["identical"] == plan["new"] == 1
    assert backup.restore_backup(target, BytesIO(raw), str(plan["approval"])) == plan
    assert target.get(new.id) == new and target.get(first.id) == missing
    with target._db() as db:
        assert not db.execute("SELECT 1 FROM pdfs WHERE id=?", (first.id,)).fetchone()
    with pytest.raises(backup.BackupError, match="本机论文库"):
        backup.backup_summary(target)


def test_missing_local_row_does_not_claim_the_incoming_file_digest(tmp_path, overlap):
    target, first, *_ = overlap
    data = target.pdf(first.id)[1]
    with target._db(write=True) as db:
        db.execute("DELETE FROM pdfs WHERE id=?", (first.id,))
        # Even a stray copy of the old digest in metadata is not an attachment.
        db.execute(
            "UPDATE papers SET metadata=? WHERE id=?",
            (first.model_dump_json(exclude_computed_fields=True), first.id),
        )
    source = Library(tmp_path / "independent")
    incoming = source.put_pdf(data, title="Independent copy")
    raw = snapshot(source)
    plan = backup.restore_backup(target, BytesIO(raw))
    assert plan["new"] == 1 and plan["damaged"] == plan["conflicts"] == 0
    backup.restore_backup(target, BytesIO(raw), str(plan["approval"]))
    assert target.get(first.id).pdf_sha256 is None
    assert target.pdf(incoming.id)[1] == data


def test_oversize_local_metadata_does_not_reach_the_catalog_reader(overlap, monkeypatch):
    target, *_ = overlap
    monkeypatch.setattr(backup, "MAX_CATALOG", 1)
    selected = []
    with target._db() as db:
        db.row_factory = lambda _, row: selected.append(row) or row
        with pytest.raises(backup.BackupError):
            backup._current(db, restoring=True)
    assert selected and selected[0][1] is None


def test_only_read_blobs_colliding_by_an_identifier_or_digest(tmp_path, monkeypatch):
    source, target = Library(tmp_path / "source"), Library(tmp_path / "target")
    shared = pdf("Same attachment")
    source.put_pdf(shared, title="Source")
    source.add(LibraryPaper(title="Source identifier", arxiv_id="2412.01001v2"))
    source.add(LibraryPaper(title="Independent", doi="10.1000/independent"))
    raw = snapshot(source)
    alias = target.put_pdf(shared, title="Another identifier")
    replace(target, alias.id, damage(shared))
    record = target.add(LibraryPaper(title="Older identifier", arxiv_id="2412.01001v1"))
    target.put_pdf(pdf("Another attachment"), paper_id=record.id)
    target.put_pdf(pdf("Unrelated"), title="Unrelated")
    checked = []
    read = backup._stored_pdf

    def capture(db, paper):
        checked.append(paper.id)
        return read(db, paper)

    monkeypatch.setattr(backup, "_stored_pdf", capture)
    plan = backup.restore_backup(target, BytesIO(raw))
    assert sorted(checked) == sorted([alias.id, record.id])
    assert plan["damaged"] == 1 and plan["conflicts"] == 2 and plan["new"] == 1
    details = backup.restore_backup(target, BytesIO(raw), conflict_titles=True)
    assert sorted(details.pop("conflict_titles"), key=lambda x: x["title"]) == [
        {"title": "Source", "reason": "damaged"},
        {"title": "Source identifier", "reason": "arxiv"},
    ]
    assert details == plan


def test_optional_conflict_titles_never_describe_local_state_or_change_approval(
    tmp_path, monkeypatch
):
    source, target = Library(tmp_path / "source"), Library(tmp_path / "data")
    monkeypatch.setattr(backup, "MAX_CONFLICT_PREVIEW", 2)
    for i in range(3):
        doi = f"10.1000/record{i}"
        source.add(
            LibraryPaper(title="Incoming " + str(i) + "A" * 198, doi=doi, notes="source-private")
        )
        target.add(LibraryPaper(title="Local " + str(i), doi=doi, notes="target-private"))
    raw = snapshot(source)
    with app_client(tmp_path) as client:
        base = RESTORE + "/preview"
        response = client.post(base, headers=ZIP, content=raw).raise_for_status().json()
        assert "conflict_titles" not in response and response["conflicts"] == 3
        detail = client.post(base + "?conflict_titles=true", headers=ZIP, content=raw)
        assert "private" not in detail.text and "Local" not in detail.text
        plan = detail.raise_for_status().json()
        rows = plan.pop("conflict_titles")
        assert plan == response and len(rows) == 2
        assert all(r["reason"] == "doi" and len(r["title"]) == 180 for r in rows)
        assert all(r["title"].startswith("Incoming ") for r in rows)


@pytest.mark.parametrize("field", ["MAX_RECORDS", "MAX_CATALOG", "MAX_ARCHIVE"])
def test_can_export_each_side_but_not_combined_library(tmp_path, monkeypatch, field):
    source, target = Library(tmp_path / "source"), Library(tmp_path / "data")
    source.put_pdf(pdf("From archive"), title="Incoming")
    current = target.put_pdf(pdf("Current"), title="Saved")
    raw, local = snapshot(source), snapshot(target)
    approved = backup.restore_backup(target, BytesIO(raw))
    catalogs = []
    for body in (raw, local):
        with ZipFile(BytesIO(body)) as archive:
            catalogs.append(archive.getinfo("library.json").file_size)
    sizes = {
        "MAX_RECORDS": 1,
        "MAX_CATALOG": max(catalogs),
        "MAX_ARCHIVE": max(len(raw), len(local)),
    }
    monkeypatch.setattr(backup, field, sizes[field])
    for library in (source, target):
        assert backup.backup_summary(library)["papers"] == 1
    with app_client(tmp_path) as client:
        error = client.post(RESTORE + "/preview", headers=ZIP, content=raw)
        assert error.status_code == 422 and "恢复后" in error.text and "备份上限" in error.text
        headers = {**ZIP, "X-ResearchOS-Backup": approved["approval"]}
        assert client.post(RESTORE, headers=headers, content=raw).status_code == 422
    assert target.papers() == [current]


@pytest.mark.parametrize(
    "query",
    [
        "UPDATE papers SET metadata=CAST(metadata AS BLOB)",
        "UPDATE papers SET metadata=CAST(X'80' AS TEXT)",
        "UPDATE papers SET metadata='{}'",
        """UPDATE papers SET metadata='{"notes":["private notes"]}'""",
        "UPDATE pdfs SET digest=CAST(digest AS BLOB)",
        "UPDATE pdfs SET digest=CAST(X'80' AS TEXT) WHERE id=(SELECT MIN(id) FROM pdfs)",
    ],
)
def test_malformed_local_metadata_is_a_safe_validation_error(tmp_path, overlap, query):
    target, *_, raw = overlap
    with target._db(write=True) as db:
        db.execute(query)
    with app_client(tmp_path) as client:
        for result in (
            client.get(ROOT + "/backup"),
            client.post(RESTORE + "/preview", headers=ZIP, content=raw),
        ):
            assert result.status_code == 422 and "本机论文库" in result.json()["detail"]
            assert "private notes" not in result.text and str(tmp_path) not in result.text


def test_failed_preview_releases_its_cursor_before_immediate_repair(overlap):
    target, *_ = overlap
    with target._db(write=True) as db:
        db.execute("UPDATE papers SET metadata='{}' WHERE id=(SELECT MIN(id) FROM papers)")
    # Keep the traceback live, with an unconsumed row after the invalid first row.
    with pytest.raises(backup.BackupError) as failure:
        backup.backup_summary(target)
    with closing(sqlite3.connect(target.path, timeout=0)) as db:
        db.execute("BEGIN EXCLUSIVE")
        db.rollback()
    assert failure.value.__traceback__ is not None
