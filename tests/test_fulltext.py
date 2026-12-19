import httpx
import pytest

from researchos.tools import fulltext
from researchos.tools.fulltext import FullTextError, download_pdf, validate_pdf

PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def fetch(handler, *, arxiv_id=None, doi=None, canonical_url=None):
    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
        auth=("do-not-send", "password"),
        cookies={"session": "private"},
        headers={"x-api-key": "private"},
        params={"default": "private"},
    ) as client:
        return download_pdf(
            client,
            arxiv_id=arxiv_id,
            doi=doi,
            canonical_url=canonical_url,
            openalex_key="index-key",
        )


@pytest.mark.parametrize(
    "fields, identifier",
    [
        ({"arxiv_id": "2401.00001v3"}, "2401.00001v3"),
        ({"doi": "https://doi.org/10.48550/arXiv.hep-th/9711200"}, "hep-th/9711200"),
        (
            {"arxiv_id": "2401.00001", "canonical_url": "https://arxiv.org/abs/2401.00001v2"},
            "2401.00001v2",
        ),
    ],
)
def test_canonical_arxiv_without_index_requests(fields, identifier):
    def respond(request):
        assert str(request.url) == f"https://arxiv.org/pdf/{identifier}"
        assert not {"authorization", "cookie", "x-api-key"} & set(request.headers)
        return httpx.Response(200, content=PDF)

    assert fetch(respond, **fields) == PDF


def test_openalex_doi_prefers_arxiv_and_omits_key_on_every_pdf_hop():
    urls = []

    def respond(request):
        urls.append(request.url)
        assert not {"authorization", "cookie", "x-api-key"} & set(request.headers)
        if request.url.host == "api.openalex.org":
            assert request.url.path == "/works/doi:10.1234/abc"
            assert request.url.params["api_key"] == "index-key"
            return httpx.Response(
                200,
                json={
                    "best_oa_location": {"pdf_url": "https://aclanthology.org/sample.pdf"},
                    "locations": [
                        {"is_oa": True, "landing_page_url": "http://arxiv.org/abs/2401.00001v2"}
                    ],
                },
            )
        if len(urls) == 2:
            return httpx.Response(
                302, headers={"Location": "/pdf/2401.00001v2.pdf", "Set-Cookie": "site=abc"}
            )
        return httpx.Response(200, content=PDF)

    assert fetch(respond, canonical_url="https://doi.org/10.1234/ABC") == PDF
    assert [str(url) for url in urls[1:]] == [
        "https://arxiv.org/pdf/2401.00001v2",
        "https://arxiv.org/pdf/2401.00001v2.pdf",
    ]


def test_work_id_with_untrusted_and_closed_locations_then_public_pdf():
    def respond(request):
        if request.url.host == "api.openalex.org":
            assert request.url.path == "/works/W123"
            return httpx.Response(
                200,
                json={
                    "best_oa_location": {"pdf_url": "https://unlisted.example/paper.pdf"},
                    "locations": [
                        {"is_oa": False, "pdf_url": "https://link.springer.com/private.pdf"},
                        {"is_oa": True, "pdf_url": "https://openreview.net/pdf?id=paper"},
                    ],
                },
            )
        assert str(request.url) == "https://openreview.net/pdf?id=paper"
        return httpx.Response(200, content=PDF)

    assert fetch(respond, canonical_url="https://openalex.org/W123") == PDF


@pytest.mark.parametrize(
    "destination",
    [
        "http://arxiv.org/paper.pdf",
        "https://arxiv.org.example.org/paper.pdf",
        "https://arxiv.org:444/paper.pdf",
        "https://user:secret@arxiv.org/paper.pdf",
        "https://127.0.0.1/paper.pdf",
        "//localhost/paper.pdf",
    ],
)
def test_redirects_cannot_escape_the_https_allowlist(destination):
    def respond(request):
        assert str(request.url) == "https://arxiv.org/pdf/2401.00001"
        return httpx.Response(302, headers={"Location": destination})

    with pytest.raises(FullTextError):
        fetch(respond, arxiv_id="2401.00001")


def test_no_direct_download_from_arbitrary_links_or_metadata_redirects():
    def respond(request):
        assert request.url.host == "api.openalex.org"
        return httpx.Response(302, headers={"Location": "https://arxiv.org/pdf/2401.00001"})

    with pytest.raises(FullTextError):
        fetch(respond, canonical_url="https://openreview.net/pdf?id=paper")
    with pytest.raises(FullTextError):
        fetch(respond, doi="10.1234/abc")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"{not a valid object}"),
        httpx.Response(200, headers={"Content-Length": "1200000"}, stream=httpx.ByteStream(b"")),
        httpx.Response(200, json={"best_oa_location": {"pdf_url": "https://localhost/a.pdf"}}),
        httpx.Response(403, text="index-key"),
    ],
)
def test_metadata_is_bounded_and_untrusted(response):
    def respond(request):
        assert request.url.host == "api.openalex.org"
        return response

    with pytest.raises(FullTextError) as exc:
        fetch(respond, doi="10.1234/abc")
    assert response.is_closed
    assert "index-key" not in str(exc.value)


@pytest.mark.parametrize("payload", [b"", b"%PDF-1.7\n", b"<html>login</html>", PDF + b"<html>"])
def test_invalid_pdf_imports(payload):
    with pytest.raises(FullTextError):
        validate_pdf(payload)


def test_stream_and_declared_length_are_both_limited(monkeypatch):
    monkeypatch.setattr(fulltext, "MAX_PDF_BYTES", len(PDF) - 1)
    with pytest.raises(FullTextError, match="40 MiB"):
        validate_pdf(PDF)
    for headers in ({}, {"Content-Length": "90000000"}):
        response = httpx.Response(200, headers=headers, stream=httpx.ByteStream(PDF))
        with pytest.raises(FullTextError, match="40 MiB"):
            fetch(lambda request, response=response: response, arxiv_id="2401.00001")
        assert response.is_closed


def test_rejects_html_redirect_loops_and_network_errors_without_leaking_credentials():
    calls = []

    def redirect(request):
        calls.append(request.url)
        return httpx.Response(302, headers={"Location": "/loop"})

    def timeout(request):
        raise httpx.ReadTimeout(str(request.url))

    with pytest.raises(FullTextError, match="重定向"):
        fetch(redirect, arxiv_id="2401.00001")
    assert len(calls) == 4
    with pytest.raises(FullTextError, match="超时") as exc:
        fetch(timeout, doi="10.1234/abc")
    assert "index-key" not in str(exc.value)
    with pytest.raises(FullTextError):
        fetch(lambda _: httpx.Response(200, text="login"), arxiv_id="2401.00001")
