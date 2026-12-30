"""Local metadata extension tests with synthetic records and no HTTP client."""

import json
from datetime import date

import pytest

from researchos.contracts import PaperSearchArgs, PaperStudy
from researchos.tools import local_source
from researchos.tools.local_source import Candidate, LocalPaperSearch, SemanticScholar, main
from researchos.topic_registry import TopicRegistry, Work


@pytest.fixture
def records(tmp_path):
    path = tmp_path / "sample.json"
    rows = [
        {
            "paperId": "one",
            "title": "Synthetic memory",
            "abstract": "Unpublished metadata, not a citable passage.",
            "year": 2022,
            "externalIds": {"DOI": "10.5555/EXAMPLE"},
            "authors": [{"name": "A Lee"}],
            "citationCount": 20,
        },
        {
            "paperId": "two",
            "title": "Synthetic memory",
            "publicationDate": "2024-02-10",
            "externalIds": {"ArXiv": "9912.99999v2"},
            "citationCount": 2,
        },
        {
            "paperId": "bridge",
            "title": "Unmatched title",
            "externalIds": {"DOI": "10.5555/example", "ArXiv": "9912.99999v1"},
        },
        {
            "paperId": "three",
            "title": "Synthetic memory",
            "externalIds": {"DOI": "https://doi.org/10.5555/DIFFERENT"},
            "year": 2023,
            "citationCount": 0,
        },
        {"paperId": "four", "title": "Other topic", "abstract": "memory"},
    ]
    path.write_text(json.dumps({"data": rows}), encoding="utf-8")
    return path


def test_local_provider_has_its_own_identity_and_only_suggests_papers(records):
    search = LocalPaperSearch(records, SemanticScholar(), max_calls=2)
    result = search.search(PaperSearchArgs(query="memory", sort="recent"))
    assert result.provider == "semantic_scholar"
    assert result.local_calls == 1 and result.max_calls == 2
    assert result.model_requests == result.external_requests == 0
    assert result.rows == 5
    assert [r.record_id for r in result.data] == ["two", "three", "four"]
    assert result.reading_ids == ("arxiv:9912.99999v2", "doi:10.5555/different")
    assert PaperStudy(identifiers=result.reading_ids).identifiers == result.reading_ids
    assert "abstract" not in result.model_dump_json()
    assert str(records) not in result.model_dump_json()
    by_count = search.search(PaperSearchArgs(query="memory", sort="citations"))
    assert by_count.file_sha256 == result.file_sha256
    assert by_count.local_calls == 2
    assert by_count.data[0].authors == ("A Lee",)
    assert by_count.reading_ids[0] == "doi:10.5555/example"
    with pytest.raises(ValueError, match="预算已用尽"):
        search.search(PaperSearchArgs(query="other"))


def test_known_works_are_removed_before_limit_even_through_an_unmatched_bridge(records):
    key = "doi:10.5555/example"
    work = Work(
        work_id=key,
        identifiers=(key,),
        source_ids=("source",),
        task_ids=(),
        evidence_ids=(),
        claim_ids=(),
    )
    known = TopicRegistry(
        question="fixture",
        works={key: work},
        sources={},
        tasks={},
        evidence={},
        claims={},
        reviews=(),
        study_papers=(),
    )
    chosen = LocalPaperSearch(records, SemanticScholar()).search(
        PaperSearchArgs(query="memory", sort="recent", limit=1), known=known
    )
    assert [r.record_id for r in chosen.data] == ["three"]


def test_exact_dates_do_not_promote_year_only_records(records):
    search = LocalPaperSearch(records, SemanticScholar(), max_calls=3)
    dates = (date(2022, 1, 1), date(2024, 2, 10))
    exact = search.search(PaperSearchArgs(query="memory", date_range=dates))
    assert [r.record_id for r in exact.data] == ["two"]
    year = search.search(PaperSearchArgs(query="memory", year_range=(2022, 2022)))
    assert [r.record_id for r in year.data] == ["one"]
    assert search.search(PaperSearchArgs(query="absent")).data == ()


def test_contributed_adapter_cannot_reuse_builtin_identity_and_receives_just_json(tmp_path):
    class Custom:
        provider = "lab_export"

        def rows(self, payload):
            yield Candidate(record_id="one", title=payload["label"])

    path = tmp_path / "label.json"
    path.write_text('{"label": "Synthetic memory"}', encoding="utf-8")
    adapter = Custom()
    result = LocalPaperSearch(path, adapter).search(PaperSearchArgs(query="memory"))
    assert result.provider == "lab_export"
    assert result.data[0].record_id == "one" and not result.reading_ids
    adapter.provider = "search_arxiv"
    with pytest.raises(ValueError, match="独立来源"):
        LocalPaperSearch(path, adapter)


def test_cancellation_timeout_and_invalid_input_never_retry(records, monkeypatch):
    args = PaperSearchArgs(query="memory")
    stopped = LocalPaperSearch(records, SemanticScholar(), cancelled=lambda: True)
    with pytest.raises(ValueError, match="取消"):
        stopped.search(args)
    ticks = iter([0, 0, 0, 10])
    monkeypatch.setattr(local_source, "monotonic", lambda: next(ticks, 10))
    slow = LocalPaperSearch(records, SemanticScholar(), max_seconds=1)
    with pytest.raises(ValueError, match="超时"):
        slow.search(args)
    with pytest.raises(ValueError, match="预算已用尽"):
        slow.search(args)
    bad = LocalPaperSearch(records, SemanticScholar())
    records.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="无法读取"):
        bad.search(args)
    with pytest.raises(ValueError, match="预算已用尽"):
        bad.search(args)


def test_cli_avoids_leaking_input_paths_secrets_or_payload(records, capsys, monkeypatch):
    argv = ["--semantic-scholar", str(records), "--query", "memory"]
    assert main(argv) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["external_requests"] == 0
    assert result["data"] and "abstract" not in result["data"][0]
    records.write_text(
        json.dumps([{"paperId": "x", "title": "memory password=sensitive"}]), encoding="utf-8"
    )
    assert main(argv) == 2
    out = capsys.readouterr()
    assert "sensitive" not in out.err and str(records) not in out.err and not out.out
    monkeypatch.setattr(local_source, "MAX_BYTES", 10)
    with pytest.raises(ValueError, match="过大"):
        LocalPaperSearch(records, SemanticScholar()).search(PaperSearchArgs(query="memory"))
