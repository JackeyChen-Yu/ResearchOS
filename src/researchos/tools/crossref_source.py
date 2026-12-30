"""Search one explicitly selected Crossref REST JSON response without following links."""

import argparse
import re
import sys
from collections.abc import Iterable, Sequence
from datetime import date
from hashlib import sha256
from importlib import metadata
from pathlib import Path, PureWindowsPath
from typing import NoReturn

import anyio

from researchos.contracts import PaperSearchArgs
from researchos.persistence.redact import Redactor
from researchos.tools import source_mcp
from researchos.tools.local_source import Candidate, LocalPaperSearch
from researchos.tools.papers import normalize_doi

# Accept bare DOI values only. Resolver URLs, escapes, and query strings are
# ambiguous on a second normalization, e.g. when passing reading_ids to a study.
_DOI = re.compile(r"10\.[0-9]{4,9}/[-._;()/:a-zA-Z0-9+]+")
_ERROR = "无效的 Crossref 题录"


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(_ERROR)
    text = " ".join(value.split())
    if re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", text):
        raise ValueError(_ERROR)
    return text


def _author(value: object) -> str:
    if not isinstance(value, dict):
        raise ValueError(_ERROR)
    if "name" in value:
        return _text(value["name"], 300)
    family = _text(value.get("family"), 150)
    if "given" in value:
        return _text(value["given"], 150) + " " + family
    return family


def _issued(value: object) -> tuple[int, date | None]:
    parts = value.get("date-parts") if isinstance(value, dict) else None
    if not isinstance(parts, list) or len(parts) != 1:
        raise ValueError(_ERROR)
    fields = parts[0]
    if (
        not isinstance(fields, list)
        or not 1 <= len(fields) <= 3
        or any(type(part) is not int for part in fields)
        or (len(fields) >= 2 and not 1 <= fields[1] <= 12)
    ):
        raise ValueError(_ERROR)
    return fields[0], date(*fields) if len(fields) == 3 else None


def _candidate(item: object) -> Candidate:
    if not isinstance(item, dict) or item.get("source", "Crossref") != "Crossref":
        raise ValueError(_ERROR)
    titles, authors = item.get("title"), item.get("author", [])
    raw = _text(item.get("DOI"), 496)
    if (
        not _DOI.fullmatch(raw)
        or "//" in raw
        or any(segment in (".", "..") for segment in raw.split("/"))
        or not isinstance(titles, list)
        or not titles
        or not all(isinstance(title, str) for title in titles)
        or not isinstance(authors, list)
        or len(authors) > 100
    ):
        raise ValueError(_ERROR)
    doi = normalize_doi(raw)
    if not doi:
        raise ValueError(_ERROR)
    year, published = _issued(item["issued"]) if "issued" in item else (None, None)
    return Candidate(
        record_id="crossref-" + sha256(doi.encode("ascii")).hexdigest(),
        doi=doi,
        title=_text(titles[0], 1000),
        authors=tuple(_author(a) for a in authors),
        year=year,
        published=published,
        citation_count=item.get("is-referenced-by-count"),
    )


class Crossref:
    """A title index of /works or /works/{doi}. Never expand references or relations."""

    provider = "crossref"

    def rows(self, payload: object) -> Iterable[Candidate]:
        if (
            not isinstance(payload, dict)
            or payload.get("status") != "ok"
            or payload.get("message-version") != "1.0.0"
            or not isinstance(message := payload.get("message"), dict)
        ):
            raise ValueError(_ERROR)
        kind = payload.get("message-type")
        if kind == "work" and "items" not in message:
            items = [message]
        elif kind == "work-list" and isinstance(message.get("items"), list):
            items = message["items"]
        else:
            raise ValueError(_ERROR)
        for item in items:
            try:
                candidate = _candidate(item)
            except (ValueError, TypeError, OverflowError):
                raise ValueError(_ERROR) from None
            yield candidate


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse's standard diagnostic can repeat paths and raw arguments.
        raise ValueError("无效的参数")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--crossref", required=True, type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--query")
    action.add_argument("--stdio", action="store_true", help="只读 MCP 服务")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--sort", choices=("relevance", "recent", "citations"))
    parser.add_argument("--max-calls", type=int, default=1)
    parser.add_argument("--max-seconds", type=float, default=5)
    try:
        options = parser.parse_args(argv)
        path: Path = options.crossref
        if (
            ".." in path.parts
            or path.as_posix().startswith("//")
            or PureWindowsPath(path).drive.startswith("\\\\")
            or PureWindowsPath(path).is_reserved()
            or any(":" in p for p in path.parts if p != path.anchor)
        ):
            raise ValueError("请选择本机文件")
        if options.stdio:
            if options.limit is not None or options.sort is not None:
                raise ValueError("MCP 参数无效")
            tool = source_mcp.catalog(
                path, options.max_calls, options.max_seconds, source=Crossref()
            )
            version = re.match(r"^1\.(\d+)\.", metadata.version("mcp"))
            if version is None or int(version[1]) < 20:
                raise ImportError
            anyio.run(source_mcp.serve, tool)
        else:
            args = PaperSearchArgs(
                query=options.query,
                limit=3 if options.limit is None else options.limit,
                sort=options.sort or "relevance",
            )
            if options.max_calls != 1 or Redactor().text(args.query) != args.query:
                raise ValueError("查询参数无效")
            search = LocalPaperSearch(path, Crossref(), max_seconds=options.max_seconds)
            print(search.search(args).model_dump_json(indent=2))
    except ImportError:
        print("请安装可选依赖 mcp>=1.20,<2。", file=sys.stderr)
        return 2
    except (OSError, ValueError, RuntimeError, OverflowError):
        print("请检查 Crossref JSON 文件、查询参数和调用上限。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
