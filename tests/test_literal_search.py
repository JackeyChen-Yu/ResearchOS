"""Opt-in literal preview over real extracted PDF text. No outbound requests."""

import pytest
from test_library import app_client
from test_pdf_research import pdf

from researchos.api.literal_search import literal_preview
from researchos.persistence.library import Library, page_documents
from researchos.tools import embedding
from researchos.tools.local import LocalCorpus
from researchos.tools.pdf_index import WINDOW

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
URL = "/api/library/search"


def corpus(*pages):
    return LocalCorpus(list(page_documents("a" * 32, "title only", "a" * 64, list(pages))))


def test_endpoint_scans_all_pages_without_models_and_preserves_real_page_offsets(
    tmp_path, monkeypatch
):
    def forbidden(*args):
        pytest.fail("literal preview must not load models or use neural retrieval")

    monkeypatch.setattr(embedding, "local_encoder", forbidden)
    library = Library(tmp_path / "data")
    a = library.put_pdf(
        pdf(*(["red elsewhere blue"] * 12), "", "Before RED\nBlue appears"), title="First"
    )
    b = library.put_pdf(pdf("red blue\nand red blue"), title="Second")
    library.put_pdf(pdf("red blue PRIVATE"), title="Not selected")
    body = {
        "paper_ids": [a.id, b.id],
        "pdf_versions": {a.id: a.pdf_sha256, b.id: b.pdf_sha256},
        "query": "“red blue”",
        "automatic": True,
        "retrieval": "rerank",
        "limit": 2,
    }
    with app_client(tmp_path) as api:
        found = api.post(URL, json=body)
        assert found.status_code == 200, found.text
        data = found.json()
        assert "PRIVATE" not in found.text
        assert (
            set(data) == {"pages", "total_pages", "literal", "hits"} and data["literal"] == "phrase"
        )
        assert (data["pages"], data["total_pages"]) == (14, 15)
        assert [(h["paper_id"], h["page"]) for h in data["hits"]] == [(a.id, 14), (b.id, 1)]
        docs = {(d.pdf.paper_id, d.pdf.page): d for d in library.corpus((a.id, b.id)).documents}
        for hit in data["hits"]:
            doc = docs[hit["paper_id"], hit["page"]]
            assert hit["sha256"] == doc.pdf.sha256
            assert hit["excerpt"] == doc.text[hit["start"] : hit["end"]]
            assert " ".join(hit["matched_terms"][0].lower().split()) == "red blue"
        empty = api.post(URL, json={**body, "query": '"blue red"'})
        assert empty.json()["hits"] == []
        first = api.post(URL, json={**body, "query": '"red elsewhere blue"', "limit": 1}).json()
        assert len(first["hits"]) == 1 and first["hits"][0]["page"] == 1
        default = api.post(URL, json={"paper_ids": [a.id], "query": '"blue red"'}).json()
        assert (
            "literal" not in default
            and default["ranking"]["method"] == "pdf_bm25"
            and default["hits"]
        )


def test_returns_a_page_from_each_matched_paper_before_repeating_and_rechecks_version(
    tmp_path, monkeypatch
):
    store = Library(tmp_path / "data")
    a = store.put_pdf(pdf("95.3%", "95.3% again", "again 95.3%"), title="First")
    b = store.put_pdf(pdf("also 95.3%"), title="Second")
    body = {"paper_ids": [a.id, b.id], "query": "95.3%", "automatic": True, "limit": 2}
    with app_client(tmp_path) as api:
        assert [h["paper_id"] for h in api.post(URL, json=body).json()["hits"]] == [a.id, b.id]
        stale = {a.id: "0" * 64, b.id: b.pdf_sha256}
        assert api.post(URL, json={**body, "pdf_versions": stale}).status_code == 409
        original = Library.check_pdf_versions

        def replace(self, versions):
            store.put_pdf(pdf("replacement"), paper_id=a.id)
            return original(self, versions)

        monkeypatch.setattr(Library, "check_pdf_versions", replace)
        assert api.post(URL, json=body).status_code == 409


@pytest.mark.parametrize(
    "query,kind,yes,no",
    [
        ('"a.*b"', "phrase", "case A.*B", "aZZb"),
        ("「覆盖错误」", "phrase", "覆盖错误", "覆盖率错误"),
        ("“paper title”", "phrase", "Paper\ntitle", "title paper"),
        ("95.3%", "number", "值９５．３ ％", "195.3% 95.30% 95.3 -95.3%"),
        ("+0.0%", "number", "+0.0%", "0.0% 1.0%"),
        ("-2.3", "number", "−2.3", "2.3 12.3 -2.35"),
        ("12", "number", "12 apples", "3.12 12.6 312 12,000 S12"),
        ("NPOV", "acronym", "(NPOV)", "NPOVs NO_NPOV"),
        ("F1", "acronym", "F1-score", "F10 F1a"),
        (
            "https://doi.org/10.5555/abc-2",
            "identifier",
            "10.5555/ABC-2.",
            "10.5555/abc-22 10.5555/abc-2.e",
        ),
        ("doi:10.5555/a+b", "identifier", "doi: 10.5555/a+b", "10.5555/ab 10.5555/a+b-x"),
        ("arXiv:2403.08904v1", "identifier", "2403.08904v1", "2403.08904v11 2403.08904v2"),
        ("2403.08904", "identifier", "arXiv:2403.08904v11", "2403.089041 12403.08904"),
        ("https://arxiv.org/pdf/2403.08904v2.pdf", "identifier", "2403.08904v2", "2403.08904v3"),
        (
            "2403.08904v1",
            "identifier",
            "https://arxiv.org/pdf/2403.08904v1.pdf",
            "2403.08904v1.pdfx",
        ),
        ("10.5555/abc", "identifier", "doi:10.5555/abc.", "10.5555/abc+v2"),
    ],
)
def test_literal_forms_reject_near_misses(query, kind, yes, no):
    result = literal_preview(corpus(no, yes), query, 8, lambda: None)
    assert result["literal"] == kind
    assert [h["page"] for h in result["hits"]] == [2]


def test_exact_phrase_may_cross_window_but_never_page_or_title():
    phrase = "alpha " + "delta " * 38 + "omega"
    text = "prefix " * 108 + phrase + " suffix" * 120
    local = corpus(text, "alpha delta", "delta omega")
    assert all(phrase not in p.doc.text[p.start : p.end] for p in local.pdf_index.passages)
    result = literal_preview(local, '"' + phrase + '"', 8, lambda: None)
    (hit,) = result["hits"]
    assert hit["page"] == 1 and hit["start"] > 0 and len(hit["excerpt"]) <= WINDOW
    assert hit["excerpt"] == text[hit["start"] : hit["end"]] and phrase in hit["excerpt"]
    assert literal_preview(local, '"title only"', 8, lambda: None)["hits"] == []
    assert literal_preview(corpus("alpha", "omega"), '"alpha omega"', 8, lambda: None)["hits"] == []


@pytest.mark.parametrize(
    "glyph,expanded",
    [("ﬀ", "ff"), ("ﬁ", "fi"), ("ﬂ", "fl"), ("ﬃ", "ffi"), ("ﬄ", "ffl"), ("ﬅ", "st"), ("ﬆ", "st")],
)
def test_print_ligatures_retain_original_page_boundaries(glyph, expanded):
    text = "🧪ﬁ" + "引" * 113 + "de" + glyph + "ne\nnext · de" + expanded + "ne next"
    query = '"de' + expanded + 'ne next"'
    found = literal_preview(corpus(text), query, 8, lambda: None, offset=0)
    (hit,) = found["hits"]
    marker = hit["literal_match"]
    assert marker["occurrences"] == 2
    assert marker["start"] == text.index("de")
    assert text[marker["start"] : marker["end"]] == "de" + glyph + "ne\nnext"
    assert hit["excerpt"] == text[hit["start"] : hit["end"]]
    reverse = literal_preview(corpus(expanded), '"' + glyph + '"', 8, lambda: None, offset=0)
    assert reverse["hits"][0]["matched_terms"] == [expanded]


def test_exact_match_rejects_partial_glyph_numbers_and_inner_acronyms():
    for query, text in [("“f”", "ﬁ"), ('"if"', "ﬁﬂ"), ('"2"', "²"), ("RAG", "ﬁRAG RAGﬃ")]:
        assert literal_preview(corpus(text), query, 8, lambda: None, offset=0)["hits"] == []
    for query, text, match in [
        ('"ff"', "fﬀ", "ﬀ"),
        ("RAG", "FRAGMENT rag", "rag"),
        ("95.3%", "195.3% ９５．３ ％", "９５．３ ％"),
    ]:
        (hit,) = literal_preview(corpus(text), query, 8, lambda: None, offset=0)["hits"]
        marker = hit["literal_match"]
        assert text[marker["start"] : marker["end"]] == match
        assert marker["occurrences"] == 1


def test_literal_pagination_is_version_bound_and_exact_across_papers(tmp_path):
    store = Library(tmp_path / "data")
    a = store.put_pdf(pdf("RAG RAG", "", "rag", "A", "RAG"), title="A")
    b = store.put_pdf(pdf("B", "RAG", "rag RAG RAG"), title="B")
    body = {
        "paper_ids": [a.id, b.id],
        "pdf_versions": {a.id: a.pdf_sha256, b.id: b.pdf_sha256},
        "query": "RAG",
        "automatic": True,
        "limit": 2,
    }
    seen = []
    with app_client(tmp_path) as api:
        for offset in (0, 2, 4):
            response = api.post(URL, json={**body, "literal_offset": offset})
            assert response.status_code == 200
            page = response.json()
            assert page["literal_page"] == {
                "offset": offset,
                "limit": 2,
                "pages": 5,
                "occurrences": 8,
            }
            assert (page["pages"], page["total_pages"]) == (7, 8)
            seen.extend(
                (h["title"], h["page"], h["literal_match"]["occurrences"]) for h in page["hits"]
            )
        assert seen == [("A", 1, 2), ("B", 2, 1), ("A", 3, 1), ("A", 5, 1), ("B", 3, 3)]
        for invalid in (False, -1, 900, "2", 1.5):
            assert api.post(URL, json={**body, "literal_offset": invalid}).status_code == 422
        for change in ({"query": "natural question"}, {"automatic": False}, {"pdf_versions": None}):
            response = api.post(URL, json={**body, **change, "literal_offset": 2})
            assert response.status_code == 422
        natural = api.post(URL, json={**body, "literal_offset": 0, "query": "natural question"})
        assert natural.status_code == 200 and "literal_page" not in natural.json()
        empty = api.post(URL, json={**body, "literal_offset": 0, "query": "NOPE"}).json()
        assert empty["hits"] == [] and empty["literal_page"]["pages"] == 0
        store.remove_pdf(b.id)
        store.put_pdf(pdf("replacement"), paper_id=b.id)
        assert api.post(URL, json={**body, "literal_offset": 2}).status_code == 409


def test_literal_counting_can_be_cancelled_within_a_dense_page():
    checks = 0

    def stop():
        nonlocal checks
        checks += 1
        if checks > 1:
            raise RuntimeError("cancelled in page")

    with pytest.raises(RuntimeError, match="cancelled in page"):
        literal_preview(corpus("abc " * 3000), '"abc"', 8, stop, offset=0)


def test_literal_page_totals_exclude_blank_and_unindexable_punctuation_pages(tmp_path):
    store = Library(tmp_path / "data")
    item = store.put_pdf(pdf("!!!", "", "Warning!!!", "???", "Text"), title="Punctuation")
    body = {
        "paper_ids": [item.id],
        "pdf_versions": {item.id: item.pdf_sha256},
        "automatic": True,
        "literal_offset": 0,
        "query": '"!!!"',
    }
    with app_client(tmp_path) as api:
        page = api.post(URL, json=body).json()
    assert (page["pages"], page["total_pages"]) == (2, 5)
    assert page["literal_page"]["pages"] == page["literal_page"]["occurrences"] == 1
    assert [hit["page"] for hit in page["hits"]] == [3]


def test_cancelled_scan_and_validation(tmp_path):
    def stop():
        raise RuntimeError("stopped")

    with pytest.raises(RuntimeError, match="stopped"):
        literal_preview(corpus("abc"), '"xyz"', 8, stop)
    item = Library(tmp_path / "data").put_pdf(pdf("alpha"), title="A")
    with app_client(tmp_path) as api:
        body = {"paper_ids": [item.id], "query": "alpha", "automatic": True}
        for change in ({"automatic": "yes"}, {"query": "“ ”"}, {"query": "a" * 501}, {"limit": 11}):
            assert api.post(URL, json={**body, **change}).status_code == 422


@pytest.mark.parametrize(
    "query",
    [
        "feedback",
        "如何用 RAG 减少幻觉？",
        "How does F1 change?",
        "RAG 0.5",
        "find 10.1234/x",
        "https://arxiv.org/abs/2403.08904?tab=foo explain method",
    ],
)
def test_natural_queries_keep_the_neural_preview_path(tmp_path, monkeypatch, query):
    from test_hybrid_search import Axes

    encoder = Axes()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    p = Library(tmp_path / "data").put_pdf(pdf("feedback retrieval"), title="Test")
    with app_client(tmp_path) as api:
        response = api.post(
            URL,
            json={"paper_ids": [p.id], "query": query, "retrieval": "embedding", "automatic": True},
        )
        data = response.json()
        assert "literal" not in data and data["ranking"]["method"] == "embedding"
        assert encoder.queries == [query]
