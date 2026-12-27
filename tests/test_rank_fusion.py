import math

import pytest

from researchos.contracts import SearchArgs
from researchos.tools.local import Fixture, PDFPage
from researchos.tools.pdf_index import PDFIndex, cover_papers
from researchos.tools.ranking import BM25, rrf


def test_bm25_frequency_length_and_rare_terms_use_unrounded_scores():
    index = BM25()
    assert index.add(iter(["a", "a", "b"])) == 0
    assert index.add(["b", "c"]) == 1
    assert index.add(["c"]) == 2
    # Average length 2. IDFs depend on the number of rows containing a word.
    expected = math.log(8 / 3) * 4.4 / 3.65 + math.log(8 / 5) * 2.2 / 2.65
    assert index.search(["a", "b", "b"]) == pytest.approx({0: expected, 1: math.log(8 / 5)})
    scores, matches = index.search_with_matches(["b", "b", "a"], require_all=True)
    assert scores == pytest.approx({0: expected})
    assert matches == {0: ["b", "a"]}
    assert index.search(["a", "missing"], require_all=True) == {}
    assert index.search(["a", "c"], require_all=True) == {}


def test_bm25_empty_rows_preserve_alignment_without_zero_division():
    index = BM25()
    assert index.search(["x"]) == {}
    assert index.add([]) == 0
    assert index.search(["x"]) == {}
    assert index.add(["x"]) == 1
    assert index.search([]) == {}
    assert index.search(["x", "unknown"]) == pytest.approx({1: math.log(2) * 2.2 / 3.1})


def test_pdf_rows_exclude_tokenless_windows_and_promote_one_hit_per_paper():
    def page(paper, number, text):
        return Fixture(
            id=f"paper{paper}-page{number}",
            pdf=PDFPage(paper_id=str(paper) * 32, sha256=str(paper) * 64, page=number, total=3),
            title=f"Title {paper}",
            text=text,
            tags=(),
            source_type="paper",
        )

    docs = [page(1, 1, "---"), page(1, 2, "x x y"), page(1, 3, "x x y"), page(2, 1, "x y z")]
    index = PDFIndex(docs)
    assert list(index.titles.values()) == ["Title 1", "Title 2"]
    assert not index.search(SearchArgs(terms=("title",)))
    assert [p.doc for p in index.passages] == docs[1:]
    assert set(index.bm25.search(["z"])) == {2}
    assert cover_papers([0, 1, 2], index.passages) == [0, 2, 1]
    assert cover_papers([2, 1, 0], index.passages) == [2, 1, 0]
    query = SearchArgs(terms=("X", "x", "Y"), match="all")
    hits = index.search(query)
    assert [h.document for h in hits] == [docs[1], docs[3], docs[2]]
    assert all(h.matched_terms == ("x", "y") for h in hits)
    idf = math.log(8 / 7)
    strong = round(1000 * idf * (4.4 / 3.2 + 1))
    assert [h.score for h in hits] == [strong, round(2000 * idf), strong]


def test_rrf_counts_each_source_once_per_channel_from_rank_one():
    scores = rrf([["A", "A", "B"], [], ["C", "B"]])
    assert scores == pytest.approx({"A": 1 / 61, "B": 2 / 62, "C": 1 / 61})
    assert max(scores, key=scores.get) == "B"
    assert rrf([["A", "B"], ["B", "A"]], k=0) == {"A": 1.5, "B": 1.5}
    assert rrf([]) == {}
    with pytest.raises(ValueError):
        rrf([["A"]], k=-1)
