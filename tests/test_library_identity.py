"""A library row can only name itself, including when an old file has no revision."""

import json

import pytest
from test_library import ROOT, app_client
from test_pdf_research import pdf

from researchos.persistence.library import Library, LibraryConflict, PaperEdit

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.mark.parametrize("damage", ["other", "missing", "swapped", "invalid"])
def test_mismatched_metadata_cannot_redirect_writes_or_mislabel_a_pdf(tmp_path, damage):
    store = Library(tmp_path / "data")
    raw = pdf("Alpha evidence")
    a = store.put_pdf(raw, title="Alpha")
    b = store.put_pdf(pdf("Beta evidence"), title="Beta")
    store.corpus((a.id,))
    with store._db(write=True) as db:
        metadata = dict(db.execute("SELECT id,metadata FROM papers"))
        value = json.loads(metadata[a.id])
        if damage == "missing":
            del value["id"]
        elif damage == "swapped":
            value = json.loads(metadata[b.id])
        else:
            value["id"] = b.id if damage == "other" else {"id": b.id}
        metadata[a.id] = json.dumps(value)
        db.execute("UPDATE papers SET metadata=? WHERE id=?", (metadata[a.id], a.id))

    for action in (
        lambda: store.edit(a.id, PaperEdit(title="Redirected", notes="New note")),
        lambda: store.get(a.id),
        lambda: store.pdf(a.id),
        lambda: store.remove_pdf(a.id),
        lambda: store.put_pdf(raw),
        lambda: store.corpus((a.id, b.id)),
        lambda: store.corpus((a.id,), preview=True),
    ):
        with pytest.raises(LibraryConflict):
            action()
    # A failed catalog read must not leave an active cursor while handling the error.
    with pytest.raises(LibraryConflict) as problem:
        store.papers()
    assert "Alpha" not in str(problem.value)
    with store._db(write=True) as db:
        assert dict(db.execute("SELECT id,metadata FROM papers")) == metadata
        assert db.execute("SELECT data FROM pdfs WHERE id=?", (a.id,)).fetchone() == (raw,)
    assert store.get(b.id) == b
    assert store.corpus((b.id,)).documents[0].text == "Beta evidence"

    with app_client(tmp_path) as client:
        for response in (
            client.get(ROOT),
            client.get(ROOT + "/export?format=md"),
            client.get(ROOT + "/" + a.id + "/pdf"),
            client.post(ROOT + "/search", json={"paper_ids": [a.id], "query": "Alpha"}),
            client.post(
                "/api/runs",
                json={
                    "mode": "live",
                    "question": "Alpha?",
                    "library_ids": [a.id],
                    "allow_external": True,
                },
            ),
        ):
            assert response.status_code == 409
            assert "Alpha" not in response.text and "Beta" not in response.text
        assert client.get("/api/runs").json() == []
        assert client.get(f"{ROOT}/{b.id}/pdf").is_success


def test_legacy_metadata_uses_the_existing_row_id_and_file_digest(tmp_path):
    store = Library(tmp_path)
    item = store.put_pdf(pdf("Old text"), title="Old")
    with store._db(write=True) as db:
        db.execute(
            "UPDATE papers SET metadata=?",
            (json.dumps({"id": item.id, "title": item.title, "pdf_bytes": item.pdf_bytes}),),
        )
    loaded = store.get(item.id)
    assert loaded.id == item.id and loaded.pdf_sha256 == item.pdf_sha256
    assert store.edit(item.id, PaperEdit(title="New")).title == "New"
    assert store.corpus((item.id,)).documents[0].title == "New"
