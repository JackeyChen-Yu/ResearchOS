"""Portable library snapshots, using only temporary SQLite stores and generated PDFs."""

import json
import sqlite3
from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pytest
from test_library import KEY, ROOT, app_client
from test_pdf_research import pdf

from researchos.persistence import library_backup as backup
from researchos.persistence.library import Library, LibraryConflict, LibraryPaper, PaperEdit

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
ZIP = {"Content-Type": "application/zip"}
RESTORE = ROOT + "/restore"


def populate(root):
    source = Library(root / "data")
    record = source.add(
        LibraryPaper(title="本机实验", arxiv_id="2401.00789v3", authors=("甲", "乙"))
    )
    first = source.put_pdf(pdf("First evidence", "Second page"), paper_id=record.id)
    source.edit(first.id, PaperEdit(tags=("复现",), notes="本机笔记 📚", status="reading", page=2))
    source.put_pdf(pdf("Another local paper"), title="Another")
    source.add(LibraryPaper(title="无附件", doi="10.1000/abc"))
    source.corpus((first.id,))
    return source


def snapshot(store):
    stream = BytesIO()
    backup.write_backup(store, stream, str(backup.backup_summary(store)["revision"]))
    return stream.getvalue()


def rewrite(data, change, compression=ZIP_STORED):
    written = BytesIO()
    with ZipFile(BytesIO(data)) as source:
        members = {name: source.read(name) for name in source.namelist()}
    change(members)
    with ZipFile(written, "w", compression=compression) as target:
        for name, content in members.items():
            target.writestr(name, content)
    return written.getvalue()


def test_native_zip_download_and_preview_restore_preserve_all_saved_fields(tmp_path):
    root = tmp_path / "source"
    source = populate(root)
    (source.path.parent / ".connection.json").write_text("private connection")
    with app_client(root) as client:
        info = client.get(ROOT + "/backup").json()
        assert (info["papers"], info["pdfs"]) == (3, 2)
        assert client.get(ROOT + "/export?format=backup").status_code == 400
        url = ROOT + "/export?format=backup&revision=" + info["revision"]
        response = client.get(url)
        assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
        raw = response.content
        assert int(response.headers["content-length"]) == len(raw)
        assert "no-store" in response.headers["cache-control"]
        assert (
            'attachment; filename="ResearchOS-library-' in response.headers["content-disposition"]
        )
        assert b"private connection" not in raw and KEY.encode() not in raw
        assert b"SQLite format" not in raw
        with ZipFile(BytesIO(raw)) as archive:
            assert set(archive.namelist()) == {"library.json", "library.sha256"} | {
                f"pdf/{p.id}.pdf" for p in source.papers() if p.has_pdf
            }
            assert archive.testzip() is None
        source.edit(source.papers()[0].id, PaperEdit(page=4))
        assert client.get(url).status_code == 409
    target = Library(tmp_path / "target" / "data")
    with app_client(tmp_path / "target") as client:
        assert client.post(RESTORE, content=raw, headers=ZIP).status_code == 422
        assert client.post(RESTORE + "/preview", content=raw).status_code == 415
        preview = client.post(RESTORE + "/preview", content=raw, headers=ZIP)
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["new"] == 3 and data["conflicts"] == data["identical"] == 0
        assert "本机笔记" not in preview.text and not target.path.exists()
        headers = {**ZIP, "X-ResearchOS-Backup": data["approval"]}
        accepted = client.post(RESTORE, content=raw, headers=headers)
        assert accepted.status_code == 200 and accepted.json() == data
        assert client.post(RESTORE, content=raw, headers=headers).status_code == 409
        assert client.post(RESTORE + "/preview", content=raw, headers=ZIP).json()["identical"] == 3
    assert backup.backup_summary(target) == info
    first = next(p for p in target.papers() if p.notes)
    assert first.page == 2 and first.status == "reading" and first.tags == ("复现",)
    assert first.notes == "本机笔记 📚" and first.authors == ("甲", "乙")
    assert target.pdf(first.id) == source.pdf(first.id)
    with target._db() as db:
        assert not db.execute("SELECT 1 FROM pdf_text").fetchall()
    assert len(target.corpus((first.id,)).documents) == 2


def test_restore_is_bound_to_both_inputs_and_never_overwrites_a_colliding_paper(tmp_path):
    source = populate(tmp_path / "source")
    target = Library(tmp_path / "target")
    mine = target.add(LibraryPaper(title="保留", arxiv_id="2401.00789v1", notes="new note"))
    raw = snapshot(source)
    plan = backup.restore_backup(target, BytesIO(raw))
    assert (plan["new"], plan["conflicts"]) == (2, 1)
    source.add(LibraryPaper(title="another"))
    with pytest.raises(LibraryConflict):
        backup.restore_backup(target, BytesIO(snapshot(source)), str(plan["approval"]))
    target.edit(mine.id, PaperEdit(notes="later"))
    with pytest.raises(LibraryConflict):
        backup.restore_backup(target, BytesIO(raw), str(plan["approval"]))
    assert len(target.papers()) == 1
    fresh = backup.restore_backup(target, BytesIO(raw))
    backup.restore_backup(target, BytesIO(raw), str(fresh["approval"]))
    assert len(target.papers()) == 3 and target.get(mine.id).notes == "later"
    repeated = backup.restore_backup(target, BytesIO(raw))
    assert repeated["new"] == 0 and repeated["conflicts"] == 1 and repeated["identical"] == 2


def test_a_failed_insert_cannot_leave_a_partial_restore(tmp_path):
    raw = snapshot(populate(tmp_path / "source"))
    target = Library(tmp_path / "target")
    plan = backup.restore_backup(target, BytesIO(raw))
    with target._db(write=True) as db:
        db.execute(
            """CREATE TRIGGER abort_second BEFORE INSERT ON papers
            WHEN (SELECT COUNT(*) FROM papers)>0
            BEGIN SELECT RAISE(ABORT, 'simulated disk failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError):
        backup.restore_backup(target, BytesIO(raw), str(plan["approval"]))
    with target._db() as db:
        assert not db.execute("SELECT 1 FROM papers").fetchall()
        assert not db.execute("SELECT 1 FROM pdfs").fetchall()


@pytest.mark.parametrize(
    "case",
    [
        "broken",
        "extra",
        "removed",
        "traversal",
        "deflate",
        "manifest",
        "pdf",
        "checksum",
        "duplicate",
        "url",
        "credentials",
        "limit",
    ],
)
def test_restore_rejects_noncanonical_or_damaged_backups(tmp_path, case, monkeypatch):
    raw = snapshot(populate(tmp_path / "source"))

    def damage(files):
        key = next(path for path in files if path.startswith("pdf/"))
        if case == "extra":
            files[".connection.json"] = b"private"
        elif case == "removed":
            del files[key]
        elif case == "traversal":
            files["../file.pdf"] = files.pop(key)
        elif case == "pdf":
            files[key] = files[key].replace(b"%PDF", b"%BAD", 1)
        elif case == "manifest":
            files["library.json"] += b" "
        elif case == "checksum":
            files["library.sha256"] = b"0" * 64
        elif case in ("duplicate", "url", "credentials"):
            doc = json.loads(files["library.json"])
            if case == "duplicate":
                doc["papers"].append(doc["papers"][0])
            elif case == "url":
                doc["papers"][0]["canonical_url"] = "file:///not-a-paper"
            else:
                doc["papers"][0]["canonical_url"] = "https://a:b@example.com/"
            body = json.dumps(
                doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")
            ).encode()
            files["library.json"] = body
            files["library.sha256"] = sha256(body).hexdigest().encode()

    bad = rewrite(raw, damage, ZIP_DEFLATED if case == "deflate" else ZIP_STORED)
    if case == "broken":
        bad = bad[:-12]
    elif case == "limit":
        monkeypatch.setattr(backup, "MAX_ARCHIVE", len(bad) - 1)
    target = Library(tmp_path / "target")
    with pytest.raises(backup.BackupError):
        backup.restore_backup(target, BytesIO(bad))
    assert not target.path.exists()


def test_invalid_upload_and_no_space_responses_hide_local_details(tmp_path, monkeypatch):
    from researchos.api import library_backup as endpoint

    with app_client(tmp_path) as client:
        url = RESTORE + "/preview"
        assert client.post(url, headers=ZIP, content=b"no").status_code == 422
        monkeypatch.setattr(endpoint, "MAX_ARCHIVE", 2)
        assert client.post(url, headers=ZIP, content=b"bad").status_code == 413
        assert client.post(url, headers=ZIP, content=iter([b"a", b"bc"])).status_code == 413

        def unavailable(*args, **kwargs):
            raise OSError("private path")

        monkeypatch.setattr(endpoint, "TemporaryFile", unavailable)
        result = client.post(url, headers=ZIP, content=b"a")
        assert result.status_code == 500 and "private" not in result.text
