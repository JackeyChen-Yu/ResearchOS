"""Contract tests use synthetic Crossref REST messages only, including the stdio test."""

import json
import sys
from datetime import date
from hashlib import sha256
from importlib import metadata

import anyio
import pytest

from researchos.contracts import PaperSearchArgs, PaperStudy
from researchos.tools import local_source, source_mcp
from researchos.tools.crossref_source import Crossref, main
from researchos.tools.local_source import LocalPaperSearch


def _work(doi="10.5555/SYNTHETIC", **fields):
    return {"title": ["Synthetic memory study"], "DOI": doi, **fields}


def _response(*items, single=False):
    return {
        "status": "ok",
        "message-type": "work" if single else "work-list",
        "message-version": "1.0.0",
        "message": items[0] if single else {"items": list(items), "total-results": 9000},
    }


def _catalog(tmp_path, payload):
    path = tmp_path / "私人 目录.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_selected_fields_only_and_deduplicate_before_limit(tmp_path):
    payload = _response(
        _work(
            author=[{"family": "Lee", "given": "Kai"}, {"name": "Example Lab"}],
            issued={"date-parts": [[2024, 2, 29]]},
            **{
                "is-referenced-by-count": 3,
                "references-count": 999,
                "link": [{"URL": "file:///private-link"}],
                "abstract": "unpublished",
                "relation": {"is-version-of": [{"id": "10.5555/OTHER"}]},
            },
        ),
        _work("10.5555/synthetic", **{"is-referenced-by-count": 2}),
        _work("10.5555/OTHER", issued={"date-parts": [[2024, 2]]}),
    )
    path = _catalog(tmp_path, payload)
    tool = LocalPaperSearch(path, Crossref(), max_calls=3)
    result = tool.search(PaperSearchArgs(query="memory", sort="citations", limit=2))
    assert result.provider == "crossref" and result.rows == 3
    assert result.file_sha256 == sha256(path.read_bytes()).hexdigest()
    assert result.external_requests == result.model_requests == 0
    assert result.reading_ids == ("doi:10.5555/synthetic", "doi:10.5555/other")
    assert result.data[0].authors == ("Kai Lee", "Example Lab")
    assert result.data[0].published == date(2024, 2, 29)
    assert result.data[0].citation_count == 3
    assert result.data[1].year == 2024 and result.data[1].published is None
    assert "private-link" not in result.model_dump_json()
    assert "unpublished" not in result.model_dump_json()
    dates = (date(2024, 2, 1), date(2024, 2, 29))
    exact = tool.search(PaperSearchArgs(query="memory", date_range=dates))
    assert exact.data == result.data[:1]
    assert tool.search(PaperSearchArgs(query="unpublished")).data == ()


def test_work_envelope_and_doi_version_identity(tmp_path, capsys):
    work = _work("10.48550/arXiv.9912.99999v2", issued={"date-parts": [[1999]]})
    path = _catalog(tmp_path, _response(work, single=True))
    assert main(["--crossref", str(path), "--query", "memory"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["data"][0]["year"] == 1999
    assert result["data"][0]["published"] is None
    assert result["reading_ids"] == ["arxiv:9912.99999v2"]
    assert PaperStudy(identifiers=result["reading_ids"]).identifiers == ("arxiv:9912.99999v2",)
    earlier = _work("10.48550/ArXiv.9912.99999v1", issued={"date-parts": [[1998]]})
    path = _catalog(tmp_path, _response(earlier, work))
    hits = LocalPaperSearch(path, Crossref()).search(PaperSearchArgs(query="memory", sort="recent"))
    assert hits.reading_ids == ("arxiv:9912.99999v2",)
    assert hits.data[0].record_id == result["data"][0]["record_id"]


def test_empty_page_is_not_a_failure(tmp_path):
    tool = LocalPaperSearch(_catalog(tmp_path, _response()), Crossref())
    assert tool.search(PaperSearchArgs(query="memory")).rows == 0


@pytest.mark.parametrize(
    "invalid",
    [
        {"status": "failed"},
        {"message-type": "work"},
        {"message-type": "member-list"},
        {"message-version": "1.0.1"},
        {"message": {"items": {}}},
        {"message": {}},
    ],
)
def test_incompatible_envelopes_are_not_treated_as_empty(invalid):
    with pytest.raises(ValueError, match="Crossref"):
        list(Crossref().rows(_response() | invalid))


@pytest.mark.parametrize(
    "bad",
    [
        {"DOI": "https://doi.org/10.5555/SYNTHETIC"},
        {"DOI": "10.5555/x%3Fapi_key%3Dsecret"},
        {"DOI": "10.5555/x?token=secret"},
        {"DOI": "10.5555/../secret"},
        {"DOI": "10.48550/arxiv.9912.99999v0"},
        {"DOI": "10.5555/" + "x" * 500},
        {"source": "Other"},
        {"title": "secret"},
        {"title": []},
        {"title": ["memory", False]},
        {"title": ["memory\x00"]},
        {"title": ["x" * 1001]},
        {"title": ["memory password=secret"]},
        {"author": [{"given": "missing family"}]},
        {"author": [{"name": "x" * 301}]},
        {"author": [{"name": "Lab"}] * 101},
        {"issued": {"date-parts": [[2023, 2, 29]]}},
        {"issued": {"date-parts": [[2020, 0]]}},
        {"issued": {"date-parts": [[2020, True]]}},
        {"issued": {"date-parts": [[2020], [2022]]}},
        {"is-referenced-by-count": True},
        {"is-referenced-by-count": -1},
    ],
)
def test_one_invalid_record_fails_whole_call_with_no_leak_or_refund(tmp_path, bad):
    path = _catalog(tmp_path, _response(_work(), _work() | bad))
    tool = LocalPaperSearch(path, Crossref())
    args = PaperSearchArgs(query="memory")
    with pytest.raises(ValueError, match="无法读取") as error:
        tool.search(args)
    assert "secret" not in str(error.value) and path.name not in str(error.value)
    with pytest.raises(ValueError, match="预算已用尽"):
        tool.search(args)


def test_cli_rejects_unsafe_paths_invalid_limits_and_oversized_files(tmp_path, capsys, monkeypatch):
    path = _catalog(tmp_path, _response(_work()))
    argv = ["--crossref", str(path), "--query", "memory"]
    for extra in (
        ["--sort", "secret"],
        ["--limit", "secret"],
        ["--limit", "0"],
        ["--query", "password=secret"],
        ["--query", "x" * 501],
        ["--max-seconds", "nan"],
        ["--max-calls", "2"],
        ["--crossref", str(tmp_path / "secret" / ".." / path.name)],
        ["--crossref", "https://example.invalid/secret.json"],
        ["--crossref", r"\\secret\share\papers.json"],
        ["--crossref", "secret.txt"],
        ["--stdio"],
    ):
        assert main([*argv, *extra]) == 2
        output = capsys.readouterr()
        assert output.err and "secret" not in output.err and path.name not in output.err
        assert not output.out
    monkeypatch.setattr(local_source, "MAX_BYTES", 8)
    assert main(argv) == 2
    monkeypatch.setattr(local_source, "MAX_BYTES", 10000)
    monkeypatch.setattr(local_source, "MAX_ROWS", 1)
    _catalog(tmp_path, _response(_work(), _work()))
    assert main(argv) == 2


def test_cli_and_stdio_reject_symlink_before_reading(tmp_path, monkeypatch, capsys):
    path = _catalog(tmp_path, _response(_work()))
    monkeypatch.setattr(type(path), "is_symlink", lambda current: current == path)
    for args in (["--query", "memory"], ["--stdio"]):
        assert main(["--crossref", str(path), *args]) == 2
        output = capsys.readouterr()
        assert "Crossref JSON" in output.err and path.name not in output.err and not output.out


def test_stdio_requires_a_supported_sdk(tmp_path, capsys, monkeypatch):
    path = _catalog(tmp_path, _response(_work()))
    monkeypatch.setattr(metadata, "version", lambda _name: "1.19.0")
    assert main(["--crossref", str(path), "--stdio"]) == 2
    out = capsys.readouterr()
    assert "mcp>=1.20,<2" in out.err and path.name not in out.err


@pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
def test_mcp_preserves_default_and_does_not_choose_adapter_from_payload(tmp_path):
    path = _catalog(tmp_path, _response(_work()))
    original = source_mcp.catalog(path, 1, 5)
    custom = source_mcp.catalog(path, 1, 5, source=Crossref())

    async def run():
        with pytest.raises(source_mcp.ToolError, match="^invalid_catalog$"):
            await source_mcp.search(original, "search_papers", {"query": "memory"})
        args = {"query": "memory", "source": "semantic_scholar"}
        with pytest.raises(source_mcp.ToolError, match="^invalid_arguments$"):
            await source_mcp.search(custom, "search_papers", args)
        result = await source_mcp.search(custom, "search_papers", {"query": "memory"})
        assert result["provider"] == "crossref" and result["local_calls"] == 1

    anyio.run(run)


@pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
def test_official_stdio_client_reads_only_the_selected_export(tmp_path):
    sdk = pytest.importorskip("mcp")
    from mcp.client.stdio import stdio_client

    path = _catalog(tmp_path, _response(_work()))
    params = sdk.StdioServerParameters(
        command=sys.executable,
        args=["-m", "researchos.tools.crossref_source", "--crossref", str(path), "--stdio"],
    )

    async def run():
        with anyio.fail_after(40):
            async with stdio_client(params) as streams, sdk.ClientSession(*streams) as client:
                await client.initialize()
                (tool,) = (await client.list_tools()).tools
                assert tool.name == "search_papers" and tool.annotations.readOnlyHint
                query = {"query": "memory"}
                bad = await client.call_tool(tool.name, query | {"path": "secret.json"})
                assert bad.isError and bad.content[0].text == "invalid_arguments"
                hit = await client.call_tool(tool.name, query)
                assert hit.structuredContent["reading_ids"] == ["doi:10.5555/synthetic"]
                assert hit.structuredContent["provider"] == "crossref"
                assert path.name not in hit.model_dump_json()
                denied = await client.call_tool(tool.name, query)
                assert denied.isError and denied.content[0].text == "tool_budget"

    anyio.run(run)
