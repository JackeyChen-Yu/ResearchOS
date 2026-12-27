"""An aborted local preview frees its worker and never publishes partial vectors."""

import asyncio
import json
from contextlib import contextmanager
from threading import Event

import pytest
from pypdf import PageObject
from test_pdf_research import pdf
from test_phase2_live import settings

from researchos.api import library
from researchos.api.app import create_app
from researchos.contracts import SearchArgs
from researchos.persistence.library import Library
from researchos.tools import embedding
from researchos.tools.hybrid import PassageVectors
from researchos.tools.pdf_index import extract_pages
from researchos.tools.ranking import BM25

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def test_waiting_worker_can_stop_without_releasing_the_builder_lock():
    vectors = PassageVectors()

    def stop():
        raise TimeoutError

    with vectors.lock:
        with pytest.raises(TimeoutError), vectors.acquire(stop):
            pytest.fail("Waiting worker acquired a held lock")
        assert vectors.lock.locked()
    with pytest.raises(TimeoutError), vectors.acquire(stop):
        pytest.fail("Cancelled worker entered the critical section")
    assert not vectors.lock.locked()


@pytest.mark.parametrize("pages", [2, 18])
def test_http_disconnect_during_encoding_stops_after_one_batch(tmp_path, monkeypatch, pages):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    store = Library(config.researchos_data_dir)
    paper = store.put_pdf(pdf(*(f"Feedback {i}" for i in range(pages))), title="Test")
    body = json.dumps({"paper_ids": [paper.id], "query": "feedback", "retrieval": "rrf"}).encode()
    app = create_app(config, tmp_path / "runs")
    started, stopped = Event(), Event()
    calls, matrices = [], []
    original = library.PreviewVectors.attach

    def attach(self, index, generation):
        original(self, index, generation)
        assert self.matrices[tuple(index.ids)] is index.vectors
        matrices.append(index.vectors)

    class Encoder:
        def encode(self, texts, *, query):
            calls.append((len(texts), query))
            started.set()
            assert stopped.wait(5)
            return [(1.0, 0.0)] * len(texts)

    monkeypatch.setattr(library.PreviewVectors, "attach", attach)
    monkeypatch.setattr(library, "Event", lambda: stopped)
    monkeypatch.setattr(embedding, "local_encoder", lambda _: Encoder())

    disconnect(app, body, started)
    assert calls == [(min(pages, 8), False)]
    assert len(matrices) == 1 and matrices[0].rows is None and not matrices[0].lock.locked()
    assert not list((tmp_path / "runs").glob("*/request.json"))


def disconnect(app, body, started):
    async def exercise():
        delivered = False
        responses = []

        async def receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            assert await asyncio.to_thread(started.wait, 5)
            return {"type": "http.disconnect"}

        async def send(message):
            responses.append(message)

        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.4"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/api/library/search",
                "query_string": b"",
                "headers": [(b"host", b"127.0.0.1"), (b"content-type", b"application/json")],
            },
            receive,
            send,
        )
        assert all(msg.get("status", 499) == 499 for msg in responses)
        assert b"Feedback" not in b"".join(msg.get("body", b"") for msg in responses)

    asyncio.run(exercise())


@pytest.mark.parametrize("stage", ["extract", "index"])
def test_http_disconnect_stops_between_pdf_pages_and_windows(tmp_path, monkeypatch, stage):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    store = Library(config.researchos_data_dir)
    papers = [
        store.put_pdf(pdf("Feedback. " * 250, f"Second page {i}"), title=f"Paper {i}")
        for i in range(2)
    ]
    ids = tuple(p.id for p in papers)
    if stage == "index":
        store.corpus(ids)
    app = create_app(config, tmp_path / "runs")
    body = json.dumps({"paper_ids": ids, "query": "feedback"}).encode()
    started, stopped = Event(), Event()
    monkeypatch.setattr(library, "Event", lambda: stopped)
    cls, method = (PageObject, "extract_text") if stage == "extract" else (BM25, "add")
    original = getattr(cls, method)
    calls = []

    def blocked(*args, **kwargs):
        calls.append(1)
        started.set()
        assert stopped.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(cls, method, blocked)
    disconnect(app, body, started)
    assert calls == [1]
    with store._db() as db:
        expected = 0 if stage == "extract" else len(ids)
        for table in ("pdf_text", "pdf_text_checks"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (expected,)
    assert len(store.corpus(ids).documents) == 4
    assert not list((tmp_path / "runs").glob("*/request.json"))


def test_cancellation_is_not_a_parser_error_and_rolls_back_cache_writes(tmp_path, monkeypatch):
    store = Library(tmp_path)
    raw = pdf("Feedback", "Another page")
    paper = store.put_pdf(raw, title="Example")
    stopped = Event()

    def check():
        if stopped.is_set():
            raise TimeoutError

    stopped.set()
    with pytest.raises(TimeoutError):
        extract_pages(raw, check=check)
    stopped.clear()
    open_db = store._db

    @contextmanager
    def intercept(*, write=False):
        with open_db(write=write) as db:
            if write:
                db.set_trace_callback(
                    lambda sql: stopped.set() if "INSERT OR REPLACE INTO pdf_text" in sql else None
                )
            yield db

    monkeypatch.setattr(store, "_db", intercept)
    with pytest.raises(TimeoutError):
        store.corpus((paper.id,), preview=True, check=check)
    with open_db() as db:
        assert not db.execute("SELECT 1 FROM pdf_text").fetchone()
        assert not db.execute("SELECT 1 FROM pdf_text_checks").fetchone()
    assert len(store.corpus((paper.id,)).documents) == 2


def test_bm25_preview_can_stop_between_query_terms(tmp_path):
    store = Library(tmp_path)
    paper = store.put_pdf(pdf("Feedback protocol"), title="Paper")
    corpus = store.corpus((paper.id,), preview=True)
    query = SearchArgs(terms=("Feedback", "protocol"), match="any")
    calls = []

    def check():
        calls.append(1)
        if len(calls) == 2:
            raise TimeoutError

    with pytest.raises(TimeoutError):
        corpus.search_ranked(query, check=check)
    assert corpus.search_ranked(query).hits[0].matched_terms == ("feedback", "protocol")
