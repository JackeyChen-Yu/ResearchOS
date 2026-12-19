from pathlib import Path

import httpx

from researchos.config import Settings
from researchos.contracts import PaperAction, PaperSearchArgs, Request
from researchos.evidence.ledger import Ledger
from researchos.service import run_online
from researchos.tools.papers import PaperTools, parse_arxiv, parse_openalex, reconstruct_abstract

ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/9912.99991v2</id>
    <title>Fictitious test paper</title>
    <published>2025-01-02T12:00:00Z</published>
    <summary>A controlled test with a concrete reported outcome.</summary>
    <arxiv:doi>10.5555/EXAMPLE</arxiv:doi>
  </entry>
</feed>"""
OPENALEX = {
    "results": [
        {
            "id": "https://openalex.org/W99901",
            "display_name": "Fictitious test paper",
            "doi": "HTTPS://DOI.ORG/10.5555/Example",
            "publication_date": "2025-01-02",
            "abstract_inverted_index": {
                "test.": [3],
                "A": [0],
                "controlled": [1],
                "synthetic": [2],
            },
        },
        {"id": "https://openalex.org/W99902", "display_name": "Fictitious metadata-only lead"},
    ],
}


def test_author_order_original_spelling_and_metadata_merge():
    (arxiv,) = parse_arxiv(
        ATOM.replace(
            b"<entry>",
            b"<entry><author><name>A.   Lee</name></author><author><name>J. Wu</name></author>",
        )
    )
    authorships = [
        {"raw_author_name": "李明", "author": {"display_name": "Ming Li"}},
        {"author": {"display_name": "Anne Müller"}},
        None,
        {"author": None},
        {"raw_author_name": "J. Wu"},
    ]
    item = {**OPENALEX["results"][0], "authorships": authorships}
    (indexed,) = parse_openalex({"results": [item]})
    assert arxiv.authors == ("A. Lee", "J. Wu")
    assert indexed.authors == ("李明", "Anne Müller", "J. Wu")
    old = parse_openalex(OPENALEX)[0]
    assert old.authors == ()
    ledger = Ledger()
    for paper in (old, indexed, arxiv, old):
        ledger.register_paper("test", paper)
    (source,) = ledger.sources.values()
    assert source.authors == indexed.authors
    assert type(source).model_validate(source.model_dump(exclude={"authors"})).authors == ()


def test_index_order_versions_and_s03_same_doi_is_one_independent_source():
    openalex, lead = parse_openalex(OPENALEX)
    (arxiv,) = parse_arxiv(ATOM)
    assert reconstruct_abstract({"a": [2], "b": [2]}) is None
    assert openalex.abstract == "A controlled synthetic test."
    assert arxiv.arxiv_id == "9912.99991" and arxiv.version == "v2"
    ledger = Ledger()
    first = ledger.register_paper("openalex", openalex)
    second = ledger.register_paper("arxiv", arxiv)
    assert first and second
    assert ledger.register_paper("lead", lead) is None
    assert ledger.verifies(first) and ledger.verifies(second)
    assert ledger.evidence[first].source_id == ledger.evidence[second].source_id
    assert len(ledger.independent((first, second))) == 1
    assert len(ledger.snapshots) == 2
    assert ledger.leads()[0].title == lead.title
    item = ledger.evidence[second]
    ledger.evidence[second] = item.model_copy(update={"exact_span": "made-up"})
    assert not ledger.verifies(second)


def test_s03_arxiv_version_alias_and_providers_keep_provenance():
    (v2,) = parse_arxiv(ATOM)
    v1 = v2.model_copy(update={"doi": None, "version": "v1"})
    from_index = parse_openalex(
        {
            "results": [
                {
                    **OPENALEX["results"][0],
                    "doi": "https://doi.org/10.48550/arXiv.9912.99991",
                }
            ]
        }
    )[0]
    ledger = Ledger()
    left = ledger.register_paper("first", v1)
    right = ledger.register_paper("second", from_index)
    assert left and right
    assert len(ledger.independent((left, right))) == 1
    (source,) = ledger.sources.values()
    assert set(source.providers) == {"search_arxiv", "search_openalex"}
    assert {item.version for item in ledger.snapshots.values()} == {"v1", None}


def test_provider_http_validation_cache_rate_limit_and_year_filter():
    requests = []
    pauses = []
    ticks = [100.0]

    def pause(seconds):
        pauses.append(seconds)
        ticks[0] += seconds

    def handler(request):
        requests.append(request)
        if request.url.host == "api.openalex.org":
            assert request.url.params["api_key"] == "mock-openalex"
            assert "authorships" in request.url.params["select"].split(",")
            assert "from_publication_date:2020" in request.url.params["filter"]
            return httpx.Response(200, json=OPENALEX)
        assert request.url.host == "export.arxiv.org"
        assert 'all:"test"' in request.url.params["search_query"]
        return httpx.Response(200, content=ATOM)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        tools = PaperTools(client, "mock-openalex", clock=lambda: ticks[0], pause=pause)
        action = PaperAction(
            tool="search_openalex", args=PaperSearchArgs(query="test", year_range=(2020, 2026))
        )
        assert tools.search(action, 200).requested
        assert tools.search(action, 200).cache_hit
        for text in ("test first", "test second"):
            reply = tools.search(
                PaperAction(tool="search_arxiv", args=PaperSearchArgs(query=text)), 200
            )
            assert reply.ok and reply.requested
        blocked = tools.search(
            PaperAction(tool="search_arxiv", args=PaperSearchArgs(query="test third")), 104
        )
        assert not blocked.requested and blocked.error_code == "time_budget"
    assert len(requests) == 3
    assert pauses == [3.0]


def test_http_failure_classification_and_no_credential_in_error():
    def handler(request):
        if request.url.host == "api.openalex.org":
            return httpx.Response(429, json={"error": "mock-openalex"})
        return httpx.Response(200, content=b'<!DOCTYPE feed [<!ENTITY bad "data">]><feed/>')

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        tools = PaperTools(client, "mock-openalex")
        for tool, code, retryable in (
            ("search_openalex", "http_429", True),
            ("search_arxiv", "invalid_response", False),
        ):
            reply = tools.search(
                PaperAction(tool=tool, args=PaperSearchArgs(query="test")), float("inf")
            )
            assert reply.error_code == code and reply.retryable is retryable and reply.requested
            assert "mock-openalex" not in reply.model_dump_json()


def test_papers_mode_excerpts_and_metadata_only_leads(tmp_path: Path):
    def handler(request):
        assert request.url.host == "api.openalex.org"
        return httpx.Response(200, json=OPENALEX)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = run_online(
            Request(question="controlled synthetic test", mode="papers"),
            Settings(_env_file=None),
            tmp_path,
            client,
            paper_source="search_openalex",
        )
    assert run.report.mode == "papers"
    assert len(run.report.references) == len(run.report.leads) == 1
    assert run.report.references[0].evidence.scope == "abstract"
    markdown = (run.directory / "report.md").read_text()
    assert "论文材料清单" in markdown and "文献线索" in markdown
    assert "模型请求 0 次" in markdown and "外部请求 1 次" in markdown
