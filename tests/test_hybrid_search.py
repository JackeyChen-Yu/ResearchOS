"""Local algorithm invariants. These fixtures are not quality measurements."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import pytest
from test_retrieval_ranking import paragraph, worker_job

from researchos.contracts import SearchArgs
from researchos.evidence.ledger import Ledger, passage_evidence_id
from researchos.graph.researcher import Researcher
from researchos.persistence.run import RunStore
from researchos.storage import Trace
from researchos.tools import embedding
from researchos.tools.embedding import EmbeddingError, verify_file
from researchos.tools.hybrid import DEPTH, unit
from researchos.tools.local import Fixture, LocalCorpus, PDFPage


class Axes:
    """Two orthogonal axes for deterministic cosine and tie handling tests."""

    def __init__(self):
        self.seen = []
        self.queries = []

    def encode(self, texts, *, query):
        if query:
            self.queries.extend(texts)
            return [(5.0, 0.0)]
        self.seen.extend(texts)
        return [
            (2.0, 0.0) if "strong" in t else (1.0, 1.0) if "both" in t else (0.0, 20.0)
            for t in texts
        ]


@pytest.fixture
def axes(monkeypatch):
    table = Axes()
    monkeypatch.setattr(embedding, "local_encoder", lambda root: table)
    return table


def test_union_rrf_keeps_each_ledger_id_once_and_respects_explicit_conjunction(axes):
    docs = [
        paragraph(1).model_copy(update={"text": "term term term"}),
        paragraph(2).model_copy(update={"text": "term both"}),
        paragraph(6),
    ]
    a, b, c = map(passage_evidence_id, docs)
    original = LocalCorpus(docs[::-1])
    query = SearchArgs(terms=("term",), match="any", limit=1)
    corpus = original.with_retrieval("rrf")
    result = corpus.search_ranked(query)
    channels = result.ranking.channels
    assert channels.bm25 == (a, b)
    assert channels.embedding == (c, b, a)
    assert result.ranking.candidate_ids == (a, b, c)  # 1/61 + 1/63 > 2/62
    assert result.ranking.returned_ids == (a,)
    assert result.hits[0].score == round(1_000_000 * (1 / 61 + 1 / 63))
    assert corpus.search(query) == result.hits == corpus.search_passages(query)
    assert original.search_ranked(query).ranking.method == "lexical"
    assert original.with_retrieval("bm25").search(query)[0].document == docs[0]
    strict = SearchArgs(terms=("term", "both"), match="all")
    assert corpus.search_ranked(strict).ranking.candidate_ids == (b,)
    assert not corpus.search(SearchArgs(terms=("missing",), match="all"))
    assert not corpus.search(SearchArgs(terms=("?!",), match="any"))
    assert len(axes.seen) == 3
    assert "private" not in result.ranking.model_dump_json()


@pytest.mark.parametrize("mode", ["rrf", "embedding"])
def test_parallel_workers_share_only_their_own_index_and_observe_paper_cap(mode, axes):
    docs = [paragraph(i) for i in range(47)]
    base = LocalCorpus(docs)
    corpus = base.with_retrieval(mode)
    query = SearchArgs(terms=("absent",), match="any", limit=10)
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(corpus.search_ranked, [query] * 6))
    for result in rows:
        assert result.ranking.returned_ids == rows[0].ranking.returned_ids
        assert result.ranking.limit == len(result.hits) == 5
        assert result.hits[0].document == docs[6]
        assert not result.hits[0].matched_terms
        assert len(result.ranking.candidate_ids) == DEPTH
        assert result.ranking.channels.bm25 == ()
    assert sum(r.ranking.channels.encoded_passages for r in rows) == len(axes.seen) == 47
    assert all(r.ranking.channels.encoded_queries == 1 for r in rows)
    # New scope must not consult vectors from an earlier corpus.
    only = LocalCorpus(docs[:2]).with_retrieval(mode).search(query)
    assert len(axes.seen) == 49 and len(only) == 2
    assert all(hit.document in docs[:2] for hit in only)


def test_late_pdf_is_not_omitted_from_channel_pool_or_final_coverage(axes):
    def page(paper, n, body):
        return Fixture(
            id=f"p{paper}-{n}",
            title="private",
            text=body,
            tags=(),
            source_type="paper",
            pdf=PDFPage(paper_id=str(paper) * 32, sha256=str(paper) * 64, page=n, total=60),
        )

    pages = [page(1, i, "strong strong") for i in range(1, 48)]
    last = page(2, 1, "strong " + "many words " * 30)
    corpus = LocalCorpus([*pages, last]).with_retrieval("rrf")
    result = corpus.search_ranked(SearchArgs(terms=("strong",), match="any", limit=2))
    assert [h.document for h in result.hits] == [pages[0], last]
    ledger = Ledger()
    ids = tuple(ledger.register_pdf("lookup", h) for h in result.hits)
    assert ids == result.ranking.returned_ids
    for pool in (result.ranking.channels.bm25, result.ranking.channels.embedding):
        assert len(pool) == DEPTH and ids[1] in pool
    assert all("private" not in t for t in axes.seen)


@pytest.mark.parametrize("row", [(), (0, 0), (float("nan"),), (float("inf"),)])
def test_invalid_embeddings_fail_closed(row):
    with pytest.raises(EmbeddingError):
        unit(row)


def test_invalid_weights_rejected_without_reading_or_echoing_paths(tmp_path):
    sample = tmp_path / "private"
    sample.write_bytes(b"broken")
    verify_file(sample, sha256(b"broken").hexdigest())
    with pytest.raises(EmbeddingError) as exc:
        verify_file(sample, "1" * 64)
    assert "private" not in str(exc.value)
    assert not embedding.available(tmp_path)


def test_cancel_between_batches_records_no_partial_results_and_replay_is_free(tmp_path, axes):
    corpus = LocalCorpus([paragraph(i) for i in range(24)]).with_retrieval("rrf")
    job = worker_job(SearchArgs(terms=("test",), match="any"))
    with closing(RunStore(tmp_path / "run.sqlite3")) as store:
        trace = Trace("test", tmp_path / "events.jsonl", store)
        worker = Researcher(trace, corpus=corpus)
        call = worker.validate({"job": job})["call"]
        previous = axes.encode

        def stop(texts, *, query):
            trace.deadline = 0
            return previous(texts, query=query)

        axes.encode = stop
        for _ in range(2):
            assert worker.execute({"call": call, "job": job}) == {
                "error": "time_budget",
                "hits": (),
            }
        assert store.count("local") == 1 and len(axes.seen) == 8
        assert corpus.index.vectors.rows is None
        events = [json.loads(row) for row in store.events()]
        finished = [event for event in events if event["event_type"] == "tool_finished"]
        assert len(finished) == 1 and "ranking" not in finished[0]["details"]


def test_frozen_dense_queries_obey_the_same_twelve_token_limit(axes):
    words = [f"word{i}" for i in range(18)]
    query = SearchArgs(terms=("Word0, " + " ".join(words),), match="any")
    corpus = LocalCorpus([paragraph(1)]).with_retrieval("rrf")
    corpus.search_ranked(query)
    assert axes.queries == [" ".join(words[:12])]


def test_recorded_qasper_comparison_has_consistent_usage_and_ranks():
    root = Path(__file__).resolve().parents[1] / "examples" / "phase9"
    source = (root / "qasper-06.json").read_bytes().replace(b"\r\n", b"\n")
    saved = json.loads((root / "qasper-06-retrieval.json").read_bytes())
    assert sha256(source).hexdigest() == saved["source_sha256"]
    assert saved["mode"] == "recorded_queries_only" and saved["paid_requests"] == 0
    original = json.loads(source)
    assert set(saved["results"]) == {"baseline", "bm25", "embedding", "rrf"}
    for mode, result in saved["results"].items():
        assert result["profile"]["mode"] == mode
        queries = result["queries"]
        assert len(queries) == len(original["checks"])
        targets = set(original["diagnostic"]["target_ids"])
        hits, candidates = set(), set()
        for limit, query in zip(saved["limits"], queries, strict=True):
            assert len(set(query["returned"])) == len(query["returned"]) <= limit
            assert set(query["target_ranks"]) == targets
            hits.update(query["returned"])
            for key, rank in query["target_ranks"].items():
                if rank is not None:
                    candidates.add(key)
                    assert 1 <= rank <= query["candidates"]
                    if rank <= limit:
                        assert query["returned"][rank - 1] == key
                assert (key in query["returned"]) == (rank is not None and rank <= limit)
        assert result["unique_returned"] == len(hits)
        assert result["recall"]["candidate_hits"] == len(candidates)
        assert result["recall"]["returned_hits"] == len(targets & hits)
        assert result["search_ms"] == pytest.approx(sum(q["ms"] for q in queries))
        dense = mode in ("rrf", "embedding")
        assert sum(q["encoded_passages"] for q in queries) == (
            saved["document_count"] if dense else 0
        )
        assert sum(q["encoded_queries"] for q in queries) == (len(queries) if dense else 0)
