"""Exercise full-text confirmation with disposable PDFs. Never execute a research worker."""

import json

import pytest
from test_library import app_client
from test_pdf_research import pdf

from researchos.api.jobs import Jobs
from researchos.persistence.library import Library, PaperEdit

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    store = Library(tmp_path / "data")
    first = store.put_pdf(pdf("First evidence", "More evidence"), title="  第一篇  ")
    other = store.put_pdf(pdf("Second evidence"), title="B" * 499 + "𠮷")
    papers = [first, other]
    body = {
        "question": "Compare methods",
        "mode": "live",
        "allow_external": True,
        "library_ids": [p.id for p in papers],
        "pdf_versions": {p.id: p.pdf_sha256 for p in papers},
        "library_titles": {p.id: p.title for p in reversed(papers)},
    }
    # Keep real request serialization and corpus selection. Stop at the queue boundary.
    queued = []
    start = Jobs.start

    def capture(self, request, settings, *, corpus=None):
        directory = start(self, request, settings, corpus=corpus)
        queued.append((directory, corpus))
        return directory

    monkeypatch.setattr(Jobs, "_submit", lambda *args: None)
    monkeypatch.setattr(Jobs, "start", capture)
    with app_client(tmp_path) as client:
        yield client, store, body, queued


@pytest.mark.parametrize("cached", [False, True])
def test_renamed_title_rejected_before_queue_even_if_pdf_is_unchanged(desk, cached):
    client, store, body, queued = desk
    keys = body["library_ids"]
    if cached:
        store.corpus(tuple(keys))
    reviewed = body["library_titles"][keys[1]]
    # A difference at the very end of a valid 500-character title matters too.
    changed = store.edit(keys[1], PaperEdit(title=reviewed[:-1] + "改"))
    assert changed.pdf_sha256 == body["pdf_versions"][keys[1]]
    response = client.post("/api/runs", json=body)
    assert response.status_code == 409 and "标题" in response.json()["detail"]
    assert changed.title not in response.text and reviewed not in response.text
    assert not queued and client.get("/api/runs").json() == []
    body["library_titles"][keys[1]] = changed.title
    assert client.post("/api/runs", json=body).status_code == 202
    assert len(queued) == 1


def test_title_mapping_must_match_the_exact_selection_and_preserve_pdf_pins(desk):
    client, _, body, queued = desk
    first, second = body["library_ids"]
    titles = body["library_titles"]
    for wrong in (
        {first: titles[first]},
        {**titles, "f" * 32: "third"},
        {first: titles[second], second: titles[first]},
    ):
        response = client.post("/api/runs", json={**body, "library_titles": wrong})
        assert response.status_code == 409
    versions = {**body["pdf_versions"], first: "0" * 64}
    stale = client.post("/api/runs", json={**body, "pdf_versions": versions})
    assert stale.status_code == 409 and "PDF" in stale.json()["detail"]
    assert not queued


def test_no_title_check_without_a_pdf_selection_or_with_invalid_values(desk):
    client, _, body, queued = desk
    first = body["library_ids"][0]
    for titles in ({}, {first: " "}, {first: 123}, {first: "x" * 501}, {"unknown": "x"}):
        response = client.post("/api/runs", json={**body, "library_titles": titles})
        assert response.status_code == 422
    del body["library_ids"], body["pdf_versions"]
    assert client.post("/api/runs", json=body).status_code == 422
    assert not queued


def test_frozen_corpus_is_the_checked_source_and_no_title_map_is_persisted(desk, monkeypatch):
    client, store, body, queued = desk
    first = body["library_ids"][0]
    assert body["library_titles"][first] == "第一篇"
    store.edit(first, PaperEdit(notes="PRIVATE note", page=2))
    freeze = Library.corpus

    def rename_after_snapshot(self, keys, **options):
        corpus = freeze(self, keys, **options)
        self.edit(first, PaperEdit(title="PRIVATE later title"))
        return corpus

    monkeypatch.setattr(Library, "corpus", rename_after_snapshot)
    assert client.post("/api/runs", json=body).status_code == 202
    ((directory, corpus),) = queued
    assert store.get(first).title == "PRIVATE later title"
    assert corpus.pdf_index.titles == body["library_titles"]
    assert all(doc.title == body["library_titles"][doc.pdf.paper_id] for doc in corpus.documents)
    for name in ("request.json", "manifest.json"):
        raw = (directory / name).read_text(encoding="utf-8")
        assert "library_titles" not in json.loads(raw)
        assert "PRIVATE" not in raw and "第一篇" not in raw


def test_older_clients_without_a_title_map_keep_their_existing_behavior(desk):
    client, _, body, queued = desk
    del body["library_titles"]
    assert client.post("/api/runs", json=body).status_code == 202
    assert len(queued) == 1
