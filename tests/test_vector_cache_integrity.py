"""Synthetic local PDFs and deterministic encoder contracts. No research worker or model."""

import sqlite3
from contextlib import closing, contextmanager

import pytest
from test_hybrid_search import Axes
from test_library import HEADERS, ROOT, app_client
from test_pdf_research import pdf

from researchos.api.jobs import Jobs
from researchos.persistence import library
from researchos.persistence.library import Library, LibraryConflict, PaperEdit
from researchos.tools import embedding

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def search(paper, method="rrf"):
    return {
        "paper_ids": [paper.id],
        "pdf_versions": {paper.id: paper.pdf_sha256},
        "retrieval": method,
        "query": "marker",
    }


@pytest.fixture
def local(tmp_path, monkeypatch):
    store = Library(tmp_path / "data")
    axes = Axes()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: axes)
    monkeypatch.setattr(Jobs, "start", lambda *a, **kw: pytest.fail("unexpected research job"))
    monkeypatch.setattr(
        "researchos.api.library.explain_selection", lambda *a: pytest.fail("unexpected explanation")
    )
    monkeypatch.setattr(
        "researchos.api.library.download_pdf", lambda *a, **kw: pytest.fail("unexpected download")
    )
    with app_client(tmp_path) as client:
        yield store, client, axes


@pytest.mark.parametrize("fault", ["width", "late-batch", "query", "nan"])
def test_failed_first_encoding_does_not_poison_the_next_preview(local, monkeypatch, fault):
    store, client, axes = local
    paper = store.put_pdf(pdf(*(f"marker {i}" for i in range(9))), title="Paper")
    encode = axes.encode

    def faulty(texts, *, query):
        rows = encode(texts, query=query)
        if not query and (fault == "width" or (fault == "late-batch" and len(texts) == 1)):
            return [(1.0,)] * len(texts)
        if query and fault in ("query", "nan"):
            return [(1.0,)] if fault == "query" else [(float("nan"), 0.0)]
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(axes, "encode", faulty)
        assert client.post(ROOT + "/search", json=search(paper)).status_code == 422
    recovered = client.post(ROOT + "/search", json=search(paper)).raise_for_status().json()
    assert recovered["encoding"]["passages"] == 9
    again = client.post(ROOT + "/search", json=search(paper)).raise_for_status().json()
    assert again["encoding"]["passages"] == 0 and again["hits"] == recovered["hits"]


def test_warm_preview_ignores_title_but_rebuilds_for_changed_page_input(local, monkeypatch):
    store, client, axes = local
    paper = store.put_pdf(pdf("single marker", "strong marker"), title="First")
    client.post(ROOT + "/search", json=search(paper)).raise_for_status()
    store.edit(paper.id, PaperEdit(title="Renamed", notes="PRIVATE"))
    with monkeypatch.context() as patch:
        patch.setattr(Library, "pdf", lambda *a: pytest.fail("warm preview read the PDF"))
        warm = client.post(ROOT + "/search", json=search(paper, "embedding")).json()
    assert warm["encoding"]["passages"] == 0 and warm["hits"][0]["page"] == 2
    assert all(hit["title"] == "Renamed" for hit in warm["hits"])
    # Same file, encoder, page offsets and passage lengths. Changed text must change the key.
    monkeypatch.setattr(library, "EXTRACTION_VERSION", library.EXTRACTION_VERSION + 1)
    monkeypatch.setattr(
        library, "extract_pages", lambda _, **kw: ["strong marker", "single marker"]
    )
    fresh = client.post(ROOT + "/search", json=search(paper, "embedding")).json()
    assert fresh["encoding"]["passages"] == 2 and fresh["hits"][0]["page"] == 1
    assert sorted(axes.seen) == ["single marker"] * 2 + ["strong marker"] * 2


@pytest.mark.parametrize("write", ["update", "replace", "text", "incremental"])
def test_damaged_pdf_is_isolated_and_blocked_before_export_or_research(local, write):
    store, client, _ = local
    raw = pdf("strong marker")
    paper = store.put_pdf(raw, title="One")
    other = store.put_pdf(pdf("other marker"), title="Two")
    store.corpus((paper.id, other.id))
    with closing(sqlite3.connect(store.path)) as db, db:
        bad = b"!" + raw[1:]
        if write == "incremental":
            # SQLite's incremental blob API bypasses UPDATE triggers.
            row = db.execute("SELECT rowid FROM pdfs WHERE id=?", (paper.id,)).fetchone()[0]
            with db.blobopen("pdfs", "data", row) as blob:
                blob.write(b"!")
        elif write == "replace":
            db.execute(
                "INSERT OR REPLACE INTO pdfs VALUES (?,?,?)", (paper.id, paper.pdf_sha256, bad)
            )
        else:
            db.execute(
                "UPDATE pdfs SET data=? WHERE id=?",
                ("wrong type" if write == "text" else bad, paper.id),
            )
    assert len(client.get(ROOT).raise_for_status().json()) == 2
    assert client.post(ROOT + "/search", json=search(other)).raise_for_status().json()["hits"]
    if write != "incremental":
        assert client.post(ROOT + "/search", json=search(paper)).status_code == 409
    for suffix in ("?download=true", f"?sha256={paper.pdf_sha256}"):
        assert client.get(f"{ROOT}/{paper.id}/pdf{suffix}").status_code == 409
    path = f"{ROOT}/{paper.id}"
    selection = {"question": "Why?", "page": 1, "text": "strong marker", "allow_external": True}
    assert client.post(path + "/explain", json=selection).status_code == 409
    assert client.post(path + "/download", json={"allow_external": True}).status_code == 409
    with pytest.raises(LibraryConflict):
        store.corpus((paper.id,))
    request = {
        "library_ids": [paper.id],
        "pdf_versions": {paper.id: paper.pdf_sha256},
        "question": "marker",
        "mode": "live",
        "retrieval": "rrf",
        "allow_external": True,
    }
    assert client.post("/api/runs", json=request).status_code == 409


def test_blob_changed_during_local_encoding_suppresses_old_hits(local, monkeypatch):
    store, client, axes = local
    paper = store.put_pdf(pdf("strong marker"), title="First")
    encode = axes.encode

    def damage(texts, *, query):
        if query:
            with closing(sqlite3.connect(store.path)) as db, db:
                db.execute("UPDATE pdfs SET data=zeroblob(length(data))")
        return encode(texts, query=query)

    monkeypatch.setattr(axes, "encode", damage)
    reply = client.post(ROOT + "/search", json=search(paper))
    assert reply.status_code == 409 and "strong marker" not in reply.text


def test_cold_parse_cannot_republish_cache_after_blob_invalidation(local, monkeypatch):
    store, client, axes = local
    paper = store.put_pdf(pdf("strong marker"), title="First")
    extract = library.extract_pages

    def change_during_parse(blob, *, check=None):
        pages = extract(blob, check=check)
        with closing(sqlite3.connect(store.path)) as db, db:
            db.execute("UPDATE pdfs SET data=zeroblob(length(data))")
        return pages

    monkeypatch.setattr(library, "extract_pages", change_during_parse)
    assert client.post(ROOT + "/search", json=search(paper)).status_code == 409
    assert not axes.seen
    with closing(sqlite3.connect(store.path)) as db:
        assert not db.execute("SELECT 1 FROM pdf_text").fetchone()
        assert not db.execute("SELECT 1 FROM pdf_text_checks").fetchone()


def test_only_matching_original_repairs_a_damaged_pdf_without_resetting_user_edits(local):
    store, client, axes = local
    raw = pdf("single marker", "strong marker")
    first = store.put_pdf(raw, title="My title")
    paper = store.edit(first.id, PaperEdit(notes="My notes", page=2, tags=("tag",), status="read"))
    upload = ROOT + "/import?title=Other"
    path = f"{ROOT}/{paper.id}/pdf"

    def encodings():
        reply = client.post(ROOT + "/search", json=search(paper)).raise_for_status().json()
        return reply["encoding"]["passages"]

    def reimport():
        reply = client.post(upload, headers=HEADERS, content=raw).raise_for_status().json()
        assert reply == paper.model_dump(mode="json") and store.get(paper.id) == paper

    assert encodings() == 2
    reimport()
    assert encodings() == 0
    different = pdf("different")
    assert client.post(path, headers=HEADERS, content=different).status_code == 409
    assert client.get(path).content == raw
    with closing(sqlite3.connect(store.path)) as db, db:
        row = db.execute("SELECT rowid FROM pdfs").fetchone()[0]
        with db.blobopen("pdfs", "data", row) as blob:
            blob.write(b"!")
    assert client.get(path).status_code == 409
    assert client.post(path, headers=HEADERS, content=different).status_code == 409
    reimport()
    assert client.get(path).content == raw
    with closing(sqlite3.connect(store.path)) as db:
        assert not db.execute("SELECT 1 FROM pdf_text").fetchone()
        assert not db.execute("SELECT 1 FROM pdf_text_checks").fetchone()
    assert encodings() == 2 and encodings() == 0 and len(axes.seen) == 4


def observe_rows(store, monkeypatch):
    selected = []
    connect = store._db

    @contextmanager
    def tracking(*, write=False):
        with connect(write=write) as db:
            db.row_factory = lambda _, row: selected.append(row) or row
            yield db

    monkeypatch.setattr(store, "_db", tracking)
    return selected


def test_oversize_attachment_stays_in_sqlite_even_with_a_matching_digest(tmp_path, monkeypatch):
    store = Library(tmp_path)
    raw = pdf("large")
    paper = store.put_pdf(raw, title="Title")
    store.corpus((paper.id,))
    selected = observe_rows(store, monkeypatch)
    monkeypatch.setattr(library, "MAX_PDF_BYTES", len(raw))
    assert store.pdf(paper.id)[1] == raw
    selected.clear()
    monkeypatch.setattr(library, "MAX_PDF_BYTES", len(raw) - 1)
    with pytest.raises(LibraryConflict):
        store.pdf(paper.id, paper.pdf_sha256)
    with pytest.raises(LibraryConflict):
        store.corpus((paper.id,))
    assert selected and all(raw not in row for row in selected)


def test_metadata_limit_counts_bytes_before_sqlite_returns_the_record(tmp_path, monkeypatch):
    store = Library(tmp_path)
    paper = store.put_pdf(pdf("small"), title="论文📚" * 20)
    with store._db() as db:
        (metadata,) = db.execute("SELECT metadata FROM papers").fetchone()
    assert len(metadata) < len(metadata.encode())
    selected = observe_rows(store, monkeypatch)
    monkeypatch.setattr(library, "MAX_METADATA_BYTES", len(metadata))
    for method, args in (
        (store.get, (paper.id,)),
        (store.papers, ()),
        (store.pdf, (paper.id,)),
        (store.corpus, ((paper.id,),)),
    ):
        with pytest.raises(LibraryConflict, match="单条论文信息"):
            method(*args)
    assert len(selected) == 4 and all(row[0] is None for row in selected)
    with pytest.raises(LibraryConflict, match="单条论文信息"):
        store.put_pdf(pdf("different"), title=paper.title)
    monkeypatch.setattr(library, "MAX_METADATA_BYTES", len(metadata.encode()))
    assert store.papers() == [paper]
