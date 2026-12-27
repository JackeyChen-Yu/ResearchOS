"""Paper coverage in a search list must not take a slot in every writer queue."""

import pytest
from pydantic import ValidationError
from test_cross_encoder import Scorer
from test_hybrid_search import Axes

from researchos.contracts import SearchArgs, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.tools.hybrid import HybridIndex
from researchos.tools.local import RankedSearch, Ranking
from researchos.tools.pdf_index import PDFIndex, select_pdf_evidence


def pages():
    return [
        *page_documents("a" * 32, "A", "1" * 64, [f"strong term {n}" for n in range(1, 6)]),
        *page_documents("b" * 32, "B", "2" * 64, ["weak term 0 filler filler"]),
    ]


@pytest.mark.parametrize("mode", ["baseline", "bm25", "embedding", "rrf", "rerank"])
def test_final_rank_before_coverage_survives_serialization(mode):
    docs = pages()
    pdf = PDFIndex(docs)
    query = SearchArgs(terms=("term",), match="any", limit=5)
    if mode == "baseline":
        result = pdf.search_ranked(query)
    else:
        scorer = Scorer(lambda text: float(text.split()[2]))
        result = HybridIndex(docs, pdf, mode, Axes(), scorer).search(query)
    assert result.hits[1].document == docs[-1]
    assert result.ranking.relevance_ranks == (1, 6, 2, 3, 4)
    assert result.hits[0].document == docs[4 if mode == "rerank" else 0]
    assert RankedSearch.model_validate_json(result.model_dump_json()) == result
    broken = result.model_dump()
    broken["hits"][1]["relevance_rank"] = 2
    with pytest.raises(ValidationError):
        RankedSearch.model_validate(broken)
    swapped = result.model_dump()
    swapped["hits"][1]["document"] = swapped["hits"][0]["document"]
    with pytest.raises(ValidationError, match="快照"):
        RankedSearch.model_validate(swapped)
    for ranks in ((2, 1), (1, 7, 2, 3, 4), (1, 1, 2, 3, 4)):
        with pytest.raises(ValidationError):
            Ranking.model_validate({**result.ranking.model_dump(), "relevance_ranks": ranks})


def test_interleave_reserves_each_paper_once_and_falls_back_for_resumed_runs():
    ledger = Ledger()
    keys = tuple(ledger.register("task", doc) for doc in pages())
    a, b, c, d, e, other = keys
    entries = ledger.independent(keys)
    first = TaskResult(
        task_id="new",
        status="completed",
        evidence_ids=(a, other, b, c),
        relevance_ranks=(1, 6, 2, 3),
    )
    second = TaskResult(
        task_id="old",
        status="completed",
        evidence_ids=(d, other, e, b),
        relevance_ranks=(1, 5, 2, 3),
    )
    empty = TaskResult(task_id="empty", status="empty")

    def selected(*queues, limit):
        return tuple(row.evidence_id for row in select_pdf_evidence(entries, queues, limit))

    assert selected(first, empty, second, limit=2) == (a, other)
    assert selected(first, second, limit=4) == (a, d, b, other)
    assert selected(second, first, limit=4) == (d, a, e, other)
    assert selected(first, second, limit=8) == (a, d, b, e, c, other)
    legacy = TaskResult.model_validate(second.model_dump(exclude={"relevance_ranks"}))
    assert "relevance_ranks" not in legacy.model_dump()
    assert selected(first, legacy, limit=4) == (a, d, other, b)
    assert selected(empty, limit=2) == ()
    assert selected(first, limit=0) == ()
    assert select_pdf_evidence(entries[:-1], (first,), 2) == entries[:2]
    with pytest.raises(ValidationError):
        TaskResult.model_validate({**first.model_dump(), "relevance_ranks": (1, 1, 3, 4)})


def test_single_pdf_omits_optional_metadata():
    result = PDFIndex(pages()[:-1]).search_ranked(SearchArgs(terms=("term",), match="any"))
    assert result.hits and "relevance_rank" not in result.model_dump_json()


def test_equal_logits_preserve_rrf_without_baking_in_coverage():
    docs = pages()
    pdf = PDFIndex(docs)
    query = SearchArgs(terms=("term",), match="any", limit=5)
    rrf = HybridIndex(docs, pdf, "rrf", Axes()).search(query)
    tied = HybridIndex(docs, pdf, "rerank", Axes(), Scorer(lambda text: 0)).search(query)
    assert tied.ranking.candidate_ids == rrf.ranking.candidate_ids
    assert tied.ranking.relevance_ranks == rrf.ranking.relevance_ranks == (1, 6, 2, 3, 4)
