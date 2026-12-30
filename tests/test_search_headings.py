"""Display the same PDF section as the validated hit without rewriting original spans."""

import pytest
from fastapi import HTTPException

from researchos.api.search_ranks import explain_search
from researchos.contracts import SearchArgs
from researchos.persistence.library import page_documents
from researchos.tools.local import LocalCorpus


def search(space):
    title = "4. Specializations (Example)"
    text = f"Prior paragraph.\n{title}{space}\nSearchable content has an original offset."
    corpus = LocalCorpus(
        [
            *page_documents("a" * 32, "First", "a" * 64, [text]),
            *page_documents("b" * 32, "Second", "b" * 64, ["Different example."]),
        ]
    )
    result = corpus.search_ranked(SearchArgs(terms=("searchable",)))
    return title, text, corpus, result


@pytest.mark.parametrize("space", ["", " ", "\t", "\N{NO-BREAK SPACE}", "\u2002\u00a0"])
def test_heading_whitespace_does_not_change_offsets_or_fingerprints(space):
    title, text, corpus, result = search(space)
    fingerprint = corpus.pdf_index_fingerprint()
    indexed = next(
        p for p in corpus.pdf_index.passages if p.evidence_id == result.ranking.returned_ids[0]
    )
    assert indexed.section == title + space
    (row,) = explain_search(result, corpus.pdf_index)["hits"]
    assert row["section"] == title
    assert row["excerpt"] == text[row["start"] : row["end"]]
    assert row["ranks"]["relevance"] == 1
    assert corpus.pdf_index_fingerprint() == fingerprint


@pytest.mark.parametrize(
    "change", [{"section": "4. Other"}, {"section": None}, {"start": 0}, {"end": 7}]
)
def test_title_content_and_exact_coordinates_must_still_match(change):
    _, _, corpus, result = search("\u00a0")
    altered = result.model_copy(update={"hits": (result.hits[0].model_copy(update=change),)})
    with pytest.raises(HTTPException) as error:
        explain_search(altered, corpus.pdf_index)
    assert error.value.status_code == 500
