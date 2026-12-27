"""Guard the catalog seen in one window against concurrent edits in another."""

from hashlib import sha256

import pytest
from test_library import PDF, ROOT, app_client

from researchos.persistence.library import Library, LibraryPaper, PaperEdit

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
EXPORT = ROOT + "/export"
PREVIEW = EXPORT + "/preview"


def revision(papers):
    # Derive this solely from the fields already in GET /api/library.
    rows = sorted(f"{paper['revision']}:{paper['page']}" for paper in papers)
    return sha256("\n".join(rows).encode("ascii")).hexdigest()


@pytest.mark.parametrize("change", ["add", "delete", "notes", "page", "replace"])
def test_preview_and_download_both_reject_changed_whole_library(tmp_path, change):
    second = Library(tmp_path / "data")
    item = second.put_pdf(PDF, title="论文甲")
    with app_client(tmp_path) as first:
        visible = first.get(ROOT).raise_for_status().json()
        bound = {"revision": revision(visible)}
        preview = first.get(PREVIEW, params=bound).raise_for_status()
        assert preview.json() == {"papers": 1} and "no-store" in preview.headers["cache-control"]
        if change == "add":
            second.add(LibraryPaper(title="论文乙", notes="PRIVATE new note"))
        elif change == "delete":
            second.delete(item.id)
        elif change == "notes":
            second.edit(item.id, PaperEdit(notes="PRIVATE new note"))
        elif change == "page":
            updated = second.edit(item.id, PaperEdit(page=37))
            assert updated.revision == item.revision
        else:
            second.remove_pdf(item.id)
            second.put_pdf(PDF.replace(b"1.7", b"1.6"), paper_id=item.id)
        for path in (PREVIEW, EXPORT, EXPORT + "?format=ris", EXPORT + "?format=md"):
            response = first.get(
                path + ("&" if "?" in path else "?") + "revision=" + bound["revision"]
            )
            assert response.status_code == 409 and "刷新论文库" in response.json()["detail"]
            assert "content-disposition" not in response.headers
            assert not any(value in response.text for value in ("PRIVATE", "论文甲", "论文乙"))
        current = first.get(ROOT).raise_for_status().json()
        fresh = revision(current)
        assert fresh != bound["revision"]
        assert first.get(PREVIEW, params={"revision": fresh}).json() == {"papers": len(current)}
        for fmt in ("ris", "md"):
            updated = first.get(EXPORT, params={"format": fmt, "revision": fresh})
            legacy = first.get(EXPORT, params={"format": fmt})
            assert updated.is_success and updated.content == legacy.content
            if change in ("add", "notes"):
                assert "PRIVATE new note" in updated.text
            if change == "page" and fmt == "md":
                assert "第 37 页" in updated.text


@pytest.mark.parametrize("fmt", ["ris", "md"])
def test_export_uses_one_checked_snapshot_even_if_writer_finishes_before_render(
    tmp_path, monkeypatch, fmt
):
    store = Library(tmp_path / "data")
    first = store.put_pdf(PDF, title="Alpha")
    store.add(LibraryPaper(title="Beta"))
    with app_client(tmp_path) as client:
        visible = client.get(ROOT).json()
        version = revision(visible)
        # Updating only timestamps can change sort order, never exported content.
        store.edit(first.id, PaperEdit(title=first.title))
        assert client.get(PREVIEW, params={"revision": version}).json() == {"papers": 2}
        calls = []
        papers = Library.papers

        def read_then_edit(self):
            snapshot = papers(self)
            calls.append(1)
            store.edit(first.id, PaperEdit(notes="PRIVATE late edit"))
            return snapshot

        monkeypatch.setattr(Library, "papers", read_then_edit)
        monkeypatch.setattr(Library, "pdf", lambda *a: pytest.fail("Read attachment"))
        result = client.get(EXPORT, params={"format": fmt, "revision": version}).raise_for_status()
        assert calls == [1]
        assert "PRIVATE" not in result.text and "Alpha" in result.text and "Beta" in result.text
        assert "attachment" in result.headers["content-disposition"]


def test_preview_needs_valid_revision_and_zip_uses_a_separate_snapshot(tmp_path):
    with app_client(tmp_path) as client:
        assert client.get(PREVIEW).status_code == 422
        for path in (PREVIEW, EXPORT):
            for invalid in ("", "F" * 64, "0" * 63):
                assert client.get(path, params={"revision": invalid}).status_code == 422
        assert client.get(PREVIEW, params={"revision": revision([])}).json() == {"papers": 0}
        Library(tmp_path / "data").put_pdf(PDF, title="Alpha")
        backup = client.get(ROOT + "/backup").raise_for_status().json()["revision"]
        catalog = revision(client.get(ROOT).json())
        assert client.get(EXPORT, params={"format": "md", "revision": backup}).status_code == 409
        assert (
            client.get(EXPORT, params={"format": "backup", "revision": catalog}).status_code == 409
        )
        assert client.get(EXPORT, params={"format": "backup", "revision": backup}).is_success
