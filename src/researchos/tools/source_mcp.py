"""Optional stdio MCP bridge for a single explicitly selected local paper catalog."""

import argparse
import re
import sys
from collections.abc import Sequence
from contextvars import ContextVar
from importlib import import_module, metadata
from pathlib import Path
from threading import Event
from typing import Any

import anyio
from pydantic import Field, ValidationError

from researchos.contracts import Contract, PaperSearchArgs
from researchos.persistence.redact import Redactor
from researchos.tools.local import TOKEN
from researchos.tools.local_source import LocalPaperSearch, LocalSource, SemanticScholar

TOOL = "search_papers"
EXTRA = (
    "需要可选 SDK。请使用 uv run --frozen --with 'mcp>=1.20,<2' "
    "python -m researchos.tools.source_mcp"
)
_STOP: ContextVar[Event] = ContextVar("source_mcp_stop")


class SearchArguments(Contract):
    query: str = Field(min_length=1, max_length=500, strict=True)
    limit: int = Field(default=3, ge=1, le=5, strict=True)


class ToolError(ValueError):
    """Only fixed error codes cross the MCP boundary."""


def catalog(
    path: Path, max_calls: int, max_seconds: float, *, source: LocalSource | None = None
) -> LocalPaperSearch:
    """Only the process owner selects the adapter, never an MCP request."""
    path = path.absolute()
    if (
        path.suffix.lower() != ".json"
        or path.drive.startswith("\\\\")
        or path.is_symlink()
        or not path.is_file()
        or path.resolve() != path
    ):
        raise ValueError("需要本机 JSON 文件")
    return LocalPaperSearch(
        path,
        source if source is not None else SemanticScholar(),
        max_calls=max_calls,
        max_seconds=max_seconds,
        cancelled=lambda: _STOP.get().is_set(),
    )


async def search(tool: LocalPaperSearch, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name != TOOL:
        raise ToolError("unknown_tool")
    try:
        selection = SearchArguments.model_validate(arguments)
    except ValidationError:
        raise ToolError("invalid_arguments") from None
    query = selection.query
    if not TOKEN.search(query) or Redactor().text(query) != query:
        raise ToolError("invalid_arguments")
    # AnyIO propagates context into its worker thread. A cancelled call must
    # signal only its own worker, while all calls share one budget reservation lock.
    stop = Event()
    token = _STOP.set(stop)
    try:
        args = PaperSearchArgs(query=query, limit=selection.limit)
        with anyio.fail_after(tool.max_seconds):
            result = await anyio.to_thread.run_sync(tool.search, args, abandon_on_cancel=True)
        # Normalization can decode a percent-encoded DOI, so inspect public
        # fields once more after transformation and before handing them to MCP.
        public = result.model_dump(mode="json")
        if Redactor().value(public) != public:
            raise ValueError("敏感元数据")
        return public
    except TimeoutError:
        raise ToolError("time_budget") from None
    except (ValueError, OSError) as exc:
        code = {
            "本机文献检索预算已用尽": "tool_budget",
            "本机文献检索超时": "time_budget",
            "本机文献检索已取消": "cancelled",
        }.get(str(exc), "invalid_catalog")
        raise ToolError(code) from None
    finally:
        stop.set()
        _STOP.reset(token)


async def serve(tool: LocalPaperSearch) -> None:
    # Lazy imports keep the optional SDK outside the application and its lockfile.
    server = import_module("mcp.server").Server("researchos-local-papers")
    types = import_module("mcp.types")
    stdio = import_module("mcp.server.stdio").stdio_server

    async def discover() -> list[Any]:
        return [
            types.Tool(
                name=TOOL,
                description="只读检索用户已选择的本机文献清单。结果是待核对的元数据线索。",
                inputSchema=SearchArguments.model_json_schema(),
                annotations=types.ToolAnnotations(
                    readOnlyHint=True, destructiveHint=False, openWorldHint=False
                ),
            )
        ]

    async def call(name: str, arguments: dict[str, Any]) -> Any:
        try:
            return await search(tool, name, arguments)
        except ToolError as exc:
            return types.CallToolResult(
                isError=True, content=[types.TextContent(type="text", text=str(exc))]
            )

    server.list_tools()(discover)
    # JSON Schema validation errors can repeat caller-supplied paths or secrets.
    # Validate with the same strict model used to advertise the schema instead.
    server.call_tool(validate_input=False)(call)
    async with stdio() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--semantic-scholar", type=Path, required=True)
    parser.add_argument("--max-calls", type=int, default=1)
    parser.add_argument("--max-seconds", type=float, default=5)
    args = parser.parse_args(argv)
    try:
        version = re.match(r"^1\.(\d+)\.", metadata.version("mcp"))
        if version is None or int(version[1]) < 20:
            raise ImportError
        tool = catalog(args.semantic_scholar, args.max_calls, args.max_seconds)
        anyio.run(serve, tool)
    except (ImportError, metadata.PackageNotFoundError):
        print(EXTRA + " --semantic-scholar papers.json", file=sys.stderr)
        return 2
    except (OSError, ValueError):
        print("请检查本机文献清单及调用和时间上限。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
