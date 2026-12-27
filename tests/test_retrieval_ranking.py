"""Retrieval traces are derived from the exact search that returned the hits."""

import json
from contextlib import closing

import pytest
from pydantic import TypeAdapter

from researchos.contracts import SearchArgs, Task
from researchos.evidence.ledger import Ledger, passage_evidence_id
from researchos.graph.researcher import Job, Researcher
from researchos.persistence.run import RunStore
from researchos.storage import Trace
from researchos.tools.local import Fixture, Hit, LocalCorpus, PDFPage


def paragraph(i):
    return Fixture(
        id=f"d{i}",
        title="Test",
        text=f"Example {i} private" + (" strong" if i == 6 else ""),
        tags=(),
        source_type="paper",
        canonical_url="https://example.org/test",
    )


def worker_job(query):
    task = Task(id="lookup", objective="test", acceptance="test", query=query)
    return Job(task=task, max_attempts=1, budget_limit=1)


def finished(path):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    (event,) = (row for row in rows if row["event_type"] == "tool_finished")
    return event["details"]


def test_lexical_trace_records_ties_before_cap_and_distinguishes_empty_search(tmp_path):
    docs = [paragraph(i) for i in range(7)]
    corpus = LocalCorpus(docs[::-1])
    query = SearchArgs(terms=("example", "strong"), match="any", limit=10)
    path = tmp_path / "events.jsonl"
    worker = Researcher(Trace("run", path), corpus=corpus).compile()
    outcome = worker.invoke({"job": worker_job(query)})["outcomes"]["lookup"]
    assert outcome.hits == corpus.search_passages(query)
    ledger = Ledger()
    actual = [ledger.register("lookup", hit.document) for hit in outcome.hits]
    expected = [passage_evidence_id(docs[i]) for i in (6, 0, 1, 2, 3, 4, 5)]
    assert actual == expected[:5]
    assert finished(path)["search_ms"] >= 0
    assert finished(path)["ranking"] == {
        "method": "lexical",
        "candidate_ids": expected,
        "returned_ids": actual,
        "limit": 5,
    }
    assert "private" not in path.read_text(encoding="utf-8")
    missing = corpus.search_ranked(SearchArgs(terms=("example", "absent"), limit=1))
    assert missing.hits == missing.ranking.candidate_ids == missing.ranking.returned_ids == ()
    assert missing.ranking.limit == 1


def test_pdf_ranking_retains_cross_paper_order_and_distinct_same_page_spans(tmp_path):
    def page(i, text):
        return Fixture(
            id=f"page{i}",
            title="Private title",
            text=text,
            tags=("Private note",),
            source_type="paper",
            pdf=PDFPage(paper_id=str(i) * 32, sha256=str(i) * 64, page=1, total=1),
        )

    a = page(1, "1 Methods\nsignal signal signal\n2 Results\nsignal signal")
    b = page(2, "signal " + "Private text " * 40)
    corpus = LocalCorpus([a, b])
    query = SearchArgs(terms=("signal",), limit=2)
    all_hits = corpus.search(SearchArgs(terms=("signal",), limit=10))
    assert [hit.document.id for hit in all_hits] == [a.id, b.id, a.id]
    assert all_hits[2].score > all_hits[1].score
    ledger = Ledger()
    ids = [ledger.register_pdf("lookup", hit) for hit in all_hits]
    assert len(set(ids)) == 3
    path = tmp_path / "events.jsonl"
    worker = Researcher(Trace("run", path), corpus=corpus).compile()
    outcome = worker.invoke({"job": worker_job(query)})["outcomes"]["lookup"]
    assert outcome.hits == all_hits[:2]
    assert finished(path)["ranking"] == {
        "method": "pdf_bm25",
        "candidate_ids": ids,
        "returned_ids": ids[:2],
        "relevance_ranks": [1, 3],
        "limit": 2,
    }
    assert "Private" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("legacy", [False, True])
def test_restore_committed_hits_without_requery_or_inventing_legacy_ranks(
    tmp_path, monkeypatch, legacy
):
    docs = [paragraph(i) for i in range(2)]
    corpus = LocalCorpus(docs)
    query = SearchArgs(terms=("example",), limit=1)
    job = worker_job(query)
    database = tmp_path / "run.sqlite3"
    path = tmp_path / "events.jsonl"
    expected = corpus.search(query)
    with closing(RunStore(database)) as store:
        trace = Trace("run", path, store)
        worker = Researcher(trace, corpus=corpus)
        call = worker.validate({"job": job})["call"]
        if legacy:
            key = f"local:v1:{call.call_id}:{call.cache_key}"
            assert store.reserve(key, "local", 1).status == "reserved"
            store.finish(key, TypeAdapter(tuple[Hit, ...]).dump_json(expected).decode())
        else:
            emit = trace.emit

            def interrupt(node, event_type, *args, **kwargs):
                if event_type == "tool_finished":
                    raise RuntimeError("interrupted after commit")
                emit(node, event_type, *args, **kwargs)

            monkeypatch.setattr(trace, "emit", interrupt)
            with pytest.raises(RuntimeError, match="after commit"):
                worker.execute({"job": job, "call": call})

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected search during replay")

    monkeypatch.setattr(corpus, "search", unexpected)
    monkeypatch.setattr(corpus, "search_ranked", unexpected)
    with closing(RunStore(database)) as store:
        worker = Researcher(Trace("run", path, store), corpus=corpus)
        for _ in range(2):
            assert worker.execute({"job": job, "call": call})["hits"] == expected
        assert store.count("local") == 1
    ranking = finished(path).get("ranking")
    if legacy:
        assert ranking is None
    else:
        assert ranking["candidate_ids"] == [passage_evidence_id(doc) for doc in docs]
        assert ranking["returned_ids"] == ranking["candidate_ids"][:1]
