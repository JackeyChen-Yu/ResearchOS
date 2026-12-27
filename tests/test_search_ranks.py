"""Rank explanations use real PDF windows and deterministic local encoder doubles."""

import pytest
from test_hybrid_search import axes as axes
from test_hybrid_workflow import client as client
from test_hybrid_workflow import config as config
from test_pdf_research import pdf

from researchos.persistence.library import Library
from researchos.tools import hybrid, reranker
from researchos.tools.local import LocalCorpus

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
SEARCH = "/api/library/search"


def ranks(display, relevance, bm25, embedding=None, before=None):
    return {
        "display": display,
        "relevance": relevance,
        "bm25": bm25,
        "embedding": embedding,
        "before_rerank": before,
    }


def test_pdf_search_exposes_only_displayed_hits_and_counts(config, client):
    store = Library(config.researchos_data_dir)
    item = store.put_pdf(pdf("", "Needle", "Needle PRIVATE hidden span"), title="Test")
    client.patch(f"/api/library/{item.id}", json={"notes": "PRIVATE notes"}).raise_for_status()
    query = {"paper_ids": [item.id], "query": "needle", "limit": 1}
    response = client.post(SEARCH, json=query).raise_for_status()
    assert "PRIVATE" not in response.text and "ev-" not in response.text
    result = response.json()
    assert set(result) == {"pages", "total_pages", "hits", "ranking"}
    assert result["pages"] == 2 and result["total_pages"] == 3
    assert result["ranking"] == {
        "method": "pdf_bm25",
        "pool": 2,
        "limit": 1,
        "bm25_pool": 2,
        "embedding_pool": None,
        "shared_pool": None,
        "rrf_k": None,
        "rerank_ms": None,
        "coverage": False,
    }
    assert result["hits"] == [
        {
            "paper_id": item.id,
            "sha256": item.pdf_sha256,
            "title": item.title,
            "page": 2,
            "section": None,
            "start": 0,
            "end": 6,
            "excerpt": "Needle",
            "matched_terms": ["needle"],
            "ranks": ranks(1, 1, 1),
        }
    ]
    # Explicit BM25 shares PDFIndex and has the same full pool as the default.
    assert client.post(SEARCH, json={**query, "retrieval": "bm25"}).json() == result
    empty = client.post(SEARCH, json={**query, "query": "absent"}).raise_for_status().json()
    assert empty["hits"] == []
    assert empty["ranking"] == {**result["ranking"], "pool": 0, "bm25_pool": 0}


def test_coverage_preserves_original_bm25_rank_even_beyond_limit(config, client):
    store = Library(config.researchos_data_dir)
    a = store.put_pdf(pdf("Needle", "Needle", "Needle"), title="A")
    b = store.put_pdf(pdf("Needle with several extra words"), title="B")
    body = {"paper_ids": [a.id, b.id], "query": "needle"}
    top = client.post(SEARCH, json={**body, "limit": 2}).raise_for_status().json()
    assert top["ranking"]["coverage"] and top["ranking"]["pool"] == 4
    assert [h["paper_id"] for h in top["hits"]] == [a.id, b.id]
    assert [h["ranks"] for h in top["hits"]] == [ranks(1, 1, 1), ranks(2, 4, 4)]
    all_hits = client.post(SEARCH, json=body).raise_for_status().json()["hits"]
    assert all_hits[:2] == top["hits"]
    assert [(h["page"], h["ranks"]) for h in all_hits[2:]] == [
        (2, ranks(3, 2, 2)),
        (3, ranks(4, 3, 3)),
    ]


def test_rrf_and_rerank_distinguish_raw_ranks_from_covered_input(config, client, axes, monkeypatch):
    store = Library(config.researchos_data_dir)
    a = store.put_pdf(pdf("strong needle", "both needle", "plain needle"), title="A")
    b = store.put_pdf(pdf("unrelated phrase"), title="B")
    body = {"paper_ids": [a.id, b.id], "query": "needle", "limit": 2}
    values = {"strong needle": 1, "both needle": 3, "plain needle": 2, "unrelated phrase": 0}
    scored = []

    class Pairs:
        def score(self, query, passages):
            assert query == "needle"
            scored.extend(passages)
            return [values[text] for text in passages]

    monkeypatch.setattr(reranker, "local_reranker", lambda _: Pairs())
    dense = client.post(SEARCH, json={**body, "retrieval": "embedding"}).raise_for_status().json()
    assert dense["ranking"] == {
        "method": "embedding",
        "pool": 4,
        "limit": 2,
        "bm25_pool": None,
        "embedding_pool": 4,
        "shared_pool": None,
        "rrf_k": None,
        "rerank_ms": None,
        "coverage": True,
    }
    assert [h["ranks"] for h in dense["hits"]] == [ranks(1, 1, None, 1), ranks(2, 4, None, 4)]
    fused = client.post(SEARCH, json={**body, "retrieval": "rrf"}).raise_for_status().json()
    assert fused["ranking"] == {
        **dense["ranking"],
        "method": "rrf",
        "bm25_pool": 3,
        "shared_pool": 3,
        "rrf_k": 60,
    }
    assert [h["ranks"] for h in fused["hits"]] == [ranks(1, 1, 1, 1), ranks(2, 4, None, 4)]
    assert not scored
    monkeypatch.setattr(hybrid, "perf_counter", iter([1.0, 1.012]).__next__)
    response = client.post(SEARCH, json={**body, "retrieval": "rerank"}).raise_for_status()
    assert all(term not in response.text for term in ("ev-", "plain needle", "strong needle"))
    final = response.json()
    assert final["ranking"] == {**fused["ranking"], "method": "rerank", "rerank_ms": 12.0}
    assert [h["excerpt"] for h in final["hits"]] == ["both needle", "unrelated phrase"]
    # A's second page entered the reranker third, after B's coverage promotion.
    assert [h["ranks"] for h in final["hits"]] == [ranks(1, 1, 2, 2, 3), ranks(2, 4, None, 4, 2)]
    assert final["encoding"] == {"passages": 0, "queries": 1, "scored_pairs": 4}
    assert sorted(axes.seen) == sorted(scored) == sorted(values)
    assert axes.queries == ["needle"] * 3


def test_fusion_reports_union_size_and_missing_dense_rank(config, client, axes):
    store = Library(config.researchos_data_dir)
    pages = [f"strong unrelated {i}" for i in range(hybrid.DEPTH)]
    paper = store.put_pdf(pdf(*pages, "Needle"), title="A")
    query = {"paper_ids": [paper.id], "query": "needle", "limit": 2, "retrieval": "rrf"}
    result = client.post(SEARCH, json=query).raise_for_status().json()
    summary = result["ranking"]
    assert summary["pool"] == hybrid.DEPTH + 1 and summary["shared_pool"] == 0
    assert summary["embedding_pool"] == hybrid.DEPTH and summary["bm25_pool"] == 1
    assert [h["ranks"] for h in result["hits"]] == [ranks(1, 1, None, 1), ranks(2, 2, 1)]
    assert axes.queries == ["needle"] and len(axes.seen) == hybrid.DEPTH + 1
    empty = client.post(SEARCH, json={**query, "query": "?!"}).raise_for_status().json()
    assert empty["hits"] == [] and "encoding" not in empty
    assert empty["ranking"] == {**summary, "pool": 0, "embedding_pool": 0, "bm25_pool": 0}
    assert axes.queries == ["needle"]


def test_search_refuses_ranks_from_a_different_window(config, client, monkeypatch):
    store = Library(config.researchos_data_dir)
    item = store.put_pdf(pdf("Needle " * 200), title="PRIVATE")
    original = LocalCorpus.search_ranked

    def mismatched(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        assert len(result.hits) == 2
        return result.model_copy(update={"hits": result.hits[::-1]})

    monkeypatch.setattr(LocalCorpus, "search_ranked", mismatched)
    response = client.post(SEARCH, json={"paper_ids": [item.id], "query": "needle"})
    assert response.status_code == 500 and "排名" in response.json()["detail"]
    assert "ev-" not in response.text and "PRIVATE" not in response.text
