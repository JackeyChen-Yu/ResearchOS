"""Exercise the optional local-only MCP bridge, including SDK stdio when available."""

import json
import sys
from importlib import metadata
from threading import Event
from time import sleep

import anyio
import pytest

from researchos.tools import source_mcp

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture
def papers(tmp_path):
    path = tmp_path / "本地 papers.json"
    path.write_text(
        json.dumps(
            [{"paperId": "demo", "title": "Synthetic study", "abstract": "private memory text"}]
        ),
        encoding="utf-8",
    )
    return path


def test_requires_explicit_optional_sdk(monkeypatch, papers, capsys):
    def missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "version", missing)
    assert source_mcp.main(["--semantic-scholar", str(papers)]) == 2
    out = capsys.readouterr()
    assert not out.out and "mcp>=1.20,<2" in out.err and str(papers) not in out.err


def test_tool_inputs_are_strict_and_fail_without_echoing_content(papers):
    tool = source_mcp.catalog(papers, 1, 5)

    async def exercise():
        for invalid in (
            {"query": "ok", "path": "private-path"},
            {"query": "password=sensitive"},
            {"query": "ok", "limit": "2"},
            {"query": "ok", "limit": True},
            {"query": "ok", "limit": 6},
            {"query": " "},
        ):
            with pytest.raises(source_mcp.ToolError, match="^invalid_arguments$"):
                await source_mcp.search(tool, "search_papers", invalid)
        with pytest.raises(source_mcp.ToolError, match="^unknown_tool$"):
            await source_mcp.search(tool, "read_file", {})
        papers.write_text('[{"paperId":"demo","title":"password=sensitive"}]', encoding="utf-8")
        with pytest.raises(source_mcp.ToolError, match="^invalid_catalog$"):
            await source_mcp.search(tool, "search_papers", {"query": "memory"})
        with pytest.raises(source_mcp.ToolError, match="^tool_budget$"):
            await source_mcp.search(tool, "search_papers", {"query": "memory"})

    anyio.run(exercise)


@pytest.mark.parametrize("timeout", [False, True])
def test_request_cancellation_is_per_worker_and_does_not_refund(papers, monkeypatch, timeout):
    tool = source_mcp.catalog(papers, 2, 0.3 if timeout else 5)
    entered, stopped = Event(), Event()
    original = tool.source.rows

    def slow(payload):
        if not entered.is_set():
            entered.set()
            for _ in range(1000):
                if tool.cancelled():
                    stopped.set()
                    break
                sleep(0.002)
        return original(payload)

    monkeypatch.setattr(tool.source, "rows", slow)

    async def request():
        return await source_mcp.search(tool, "search_papers", {"query": "memory"})

    async def exercise():
        with anyio.fail_after(4):
            if timeout:
                with pytest.raises(source_mcp.ToolError, match="^time_budget$"):
                    await request()
            else:
                async with anyio.create_task_group() as group:
                    group.start_soon(request)
                    while not entered.is_set():
                        await anyio.sleep(0.005)
                    group.cancel_scope.cancel()
            while not stopped.is_set():
                await anyio.sleep(0.005)
            result = await request()
            assert result["local_calls"] == 2
            assert result["data"][0]["title"] == "Synthetic study"
            with pytest.raises(source_mcp.ToolError, match="^tool_budget$"):
                await request()

    anyio.run(exercise)


def test_official_stdio_handshake_query_and_budget(papers):
    sdk = pytest.importorskip("mcp")
    from mcp.client.stdio import stdio_client

    params = sdk.StdioServerParameters(
        command=sys.executable,
        args=["-m", "researchos.tools.source_mcp", "--semantic-scholar", str(papers)],
    )

    async def exercise():
        with anyio.fail_after(40):
            async with stdio_client(params) as streams, sdk.ClientSession(*streams) as client:
                info = await client.initialize()
                assert info.serverInfo.name == "researchos-local-papers"
                (tool,) = (await client.list_tools()).tools
                assert tool.name == "search_papers"
                assert tool.annotations.readOnlyHint and not tool.annotations.openWorldHint
                assert set(tool.inputSchema["properties"]) == {"query", "limit"}
                assert tool.inputSchema["additionalProperties"] is False
                bad = await client.call_tool(tool.name, {"query": "memory", "path": str(papers)})
                assert bad.isError and bad.content[0].text == "invalid_arguments"
                hit = await client.call_tool(tool.name, {"query": "memory", "limit": 1})
                assert not hit.isError
                result = hit.structuredContent
                assert result["provider"] == "semantic_scholar"
                assert result["local_calls"] == result["max_calls"] == 1
                assert result["external_requests"] == result["model_requests"] == 0
                assert result["data"][0]["record_id"] == "demo"
                assert "abstract" not in result["data"][0]
                assert "private memory" not in hit.model_dump_json()
                assert str(papers) not in hit.content[0].text
                denied = await client.call_tool(tool.name, {"query": "memory"})
                assert denied.isError and denied.content[0].text == "tool_budget"

    anyio.run(exercise)
