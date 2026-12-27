"""Deterministic tests of pair scoring and candidate boundaries, without model weights."""

from types import SimpleNamespace

import pytest
from test_hybrid_search import Axes
from test_retrieval_ranking import paragraph

from researchos.contracts import SearchArgs
from researchos.evidence.ledger import Ledger
from researchos.tools import reranker
from researchos.tools.embedding import EmbeddingError
from researchos.tools.hybrid import DEPTH, HybridIndex
from researchos.tools.local import Fixture, PDFPage, Ranking
from researchos.tools.pdf_index import PDFIndex
from researchos.tools.reranker import BATCH, LocalCrossEncoder, pair_scores


class Scorer:
    def __init__(self, value):
        self.value = value
        self.batches = []

    def score(self, query, passages):
        self.batches.append((query, tuple(passages)))
        return [self.value(p) for p in passages]


def test_pair_scores_bucket_by_length_then_restore_original_order():
    passages = ["x" * i for i in range(2 * BATCH + 1, 0, -1)]
    scorer = Scorer(len)
    assert pair_scores(scorer, "question", passages) == list(map(len, passages))
    assert [len(batch) for _, batch in scorer.batches] == [8, 8, 1]
    assert all(query == "question" for query, _ in scorer.batches)
    assert [p for _, batch in scorer.batches for p in batch] == passages[::-1]


@pytest.mark.parametrize("values", [[], [1.0, 2.0], [float("nan")], [float("inf")]])
def test_incomplete_or_non_finite_scores_discard_the_entire_result(values):
    def faulty(_query, batch):
        return [1.0] * BATCH if len(batch) == BATCH else values

    with pytest.raises(EmbeddingError, match="重排序分数无效"):
        pair_scores(SimpleNamespace(score=faulty), "query", ["text"] * (BATCH + 1))


def test_native_adapter_rejects_two_logits_per_pair_without_leaking_input(monkeypatch):
    # Simulate a wrong model head without installing NumPy, ORT or loading a tokenizer.
    model = LocalCrossEncoder.__new__(LocalCrossEncoder)
    model.inputs = {"input_ids", "attention_mask"}
    token = SimpleNamespace(ids=[1], attention_mask=[1])
    model.tokenizer = SimpleNamespace(encode_batch=lambda _: [token])
    model.session = SimpleNamespace(run=lambda *_: [SimpleNamespace(shape=(1, 2))])
    arrays = SimpleNamespace(asarray=lambda data, dtype: data, int64=int)
    monkeypatch.setattr(reranker, "import_module", lambda _: arrays)
    with pytest.raises(EmbeddingError, match="本机重排序失败") as error:
        model.score("PRIVATE question", ["PRIVATE span"])
    assert "PRIVATE" not in str(error.value)


@pytest.mark.parametrize("count", [BATCH, BATCH + 1])
def test_cancellation_after_first_batch_also_blocks_a_complete_but_cancelled_result(count):
    scorer = Scorer(len)

    def check():
        if scorer.batches:
            raise InterruptedError

    with pytest.raises(InterruptedError):
        pair_scores(scorer, "query", ["item"] * count, check)
    assert len(scorer.batches) == 1


def test_ties_preserve_rrf_order_and_only_union_members_are_scored_once():
    # Two channels of depth N, with two shared rows and two outside both pools.
    docs = []
    for i in range(2 * DEPTH):
        sparse = "target" if i < DEPTH else "noise"
        dense = "strong" if DEPTH - 2 <= i < 2 * DEPTH - 2 else "weak"
        docs.append(paragraph(i).model_copy(update={"text": f"{sparse} {dense} row{i}"}))
    query = SearchArgs(terms=("target",), match="any", limit=2)
    baseline = HybridIndex(docs, None, "rrf", Axes()).search(query).ranking
    scorer = Scorer(lambda _: -3.0)
    index = HybridIndex(docs, None, "rerank", Axes(), scorer)
    result = index.search(query)
    ranked = result.ranking
    union = set(baseline.channels.bm25) | set(baseline.channels.embedding)
    assert ranked.channels == baseline.channels
    assert ranked.rerank.pairs == len(union) == 2 * DEPTH - 2
    assert ranked.rerank.before_ids == ranked.candidate_ids == baseline.candidate_ids
    assert ranked.returned_ids == baseline.returned_ids
    assert all(hit.score == -3_000_000 for hit in result.hits)
    seen = [text for _, batch in scorer.batches for text in batch]
    assert len(seen) == len(set(seen)) == len(union)
    assert set(seen) == {f"{doc.title} {doc.text}" for doc in docs[:-2]}
    assert all(term == "target" for term, _ in scorer.batches)
    assert "target" not in ranked.model_dump_json()
    # Empty conjunctions must not send stray pairs to the scorer.
    scorer.batches.clear()
    empty = index.search(SearchArgs(terms=("missing",), match="all"))
    assert empty.ranking.rerank.pairs == 0 and not scorer.batches and not empty.hits


def test_reranking_promotes_a_late_span_but_preserves_pdf_coverage_and_locators():
    def page(paper, number, text):
        return Fixture(
            id=f"page{paper}-{number}",
            title="PRIVATE title",
            text=text,
            tags=(),
            source_type="paper",
            pdf=PDFPage(
                paper_id=str(paper) * 32, sha256=str(paper) * 64, page=number, total=DEPTH + 1
            ),
        )

    pages = [page(1, i, f"strong {i}") for i in range(1, DEPTH + 2)]
    other = page(2, 1, "weak 0")
    docs = [*pages, other]
    pdf = PDFIndex(docs)
    query = SearchArgs(terms=("strong",), match="any", limit=2)
    before = HybridIndex(docs, pdf, "rrf", Axes()).search(query)
    scorer = Scorer(lambda text: float(text.split()[1]))
    result = HybridIndex(docs, pdf, "rerank", Axes(), scorer).search(query)
    assert [hit.document for hit in before.hits] == [pages[0], other]
    assert [hit.document for hit in result.hits] == [pages[DEPTH - 1], other]
    assert result.ranking.rerank.before_ids == before.ranking.candidate_ids
    assert set(result.ranking.candidate_ids) == set(before.ranking.candidate_ids)
    assert result.ranking.rerank.pairs == DEPTH + 1
    assert all("PRIVATE" not in p for _, batch in scorer.batches for p in batch)
    ledger = Ledger()
    assert tuple(ledger.register_pdf("task", h) for h in result.hits) == result.ranking.returned_ids
    assert all(ledger.verifies(key) for key in result.ranking.returned_ids)
    damaged = result.ranking.model_dump()
    damaged["rerank"]["before_ids"] = result.ranking.returned_ids
    with pytest.raises(ValueError, match="候选集合"):
        Ranking.model_validate(damaged)
