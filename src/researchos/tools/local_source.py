"""Read a deliberately selected metadata file. No links are followed or papers downloaded."""

import argparse
import json
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from hashlib import sha256
from math import isfinite
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Literal, Protocol, Self

from pydantic import Field, model_validator

from researchos.config import MAX_ACTIVE_SECONDS, MAX_TOOL_CALLS
from researchos.contracts import Contract, PaperSearchArgs
from researchos.persistence.redact import Redactor
from researchos.tools.local import TOKEN
from researchos.tools.papers import normalize_doi, study_identifier
from researchos.tools.ranking import BM25
from researchos.topic_registry import TopicRegistry, read_registry

MAX_BYTES = 2_000_000
MAX_ROWS = 2_000


class Candidate(Contract):
    """A metadata lead. Abstract text is searchable but excluded from serialized results."""

    record_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,128}$")
    title: str = Field(min_length=1, max_length=1000)
    authors: tuple[str, ...] = Field((), max_length=100)
    year: int | None = Field(None, strict=True, ge=1800, le=2100)
    published: date | None = None
    citation_count: int | None = Field(None, strict=True, ge=0)
    doi: str | None = None
    arxiv: str | None = None
    abstract: str | None = Field(None, max_length=12000, exclude=True)

    @model_validator(mode="after")
    def check_identity(self) -> Self:
        if self.year and self.published and self.published.year != self.year:
            raise ValueError("出版年与日期不一致")
        if self.arxiv and not study_identifier(self.arxiv)[0].startswith("arxiv:"):
            raise ValueError("无效的 arXiv 标识")
        if self.doi and not normalize_doi(self.doi):
            raise ValueError("无效的 DOI")
        if self.doi:
            study_identifier(self.doi)
        return self

    @property
    def identifiers(self) -> tuple[str, ...]:
        return tuple(study_identifier(v)[0] for v in (self.arxiv, self.doi) if v)


class LocalSource(Protocol):
    """Trusted adapters only decode data. They receive no path, HTTP client, keys or query."""

    @property
    def provider(self) -> str: ...

    def rows(self, payload: object) -> Iterable[Candidate]: ...


class SemanticScholar:
    provider = "semantic_scholar"

    def rows(self, payload: object) -> Iterable[Candidate]:
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise ValueError("缺少文献列表")
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("无效的文献记录")
            ids = row.get("externalIds")
            if ids is None:
                ids = {}
            authors = row.get("authors", [])
            if (
                not isinstance(ids, dict)
                or not isinstance(authors, list)
                or not all(isinstance(a, dict) and isinstance(a.get("name"), str) for a in authors)
            ):
                raise ValueError("无效的作者或外部标识")
            yield Candidate.model_validate(
                {
                    "record_id": row.get("paperId"),
                    "title": row.get("title"),
                    "authors": [a["name"] for a in authors],
                    "year": row.get("year"),
                    "published": row.get("publicationDate"),
                    "citation_count": row.get("citationCount"),
                    "doi": ids.get("DOI"),
                    "arxiv": ids.get("ArXiv"),
                    "abstract": row.get("abstract"),
                }
            )


class LocalResult(Contract):
    provider: str
    file_sha256: str
    rows: int
    local_calls: int
    max_calls: int
    external_requests: Literal[0] = 0
    model_requests: Literal[0] = 0
    data: tuple[Candidate, ...]
    reading_ids: tuple[str, ...]


def _eligible(row: Candidate, args: PaperSearchArgs) -> bool:
    if args.date_range:
        start, end = args.date_range
        if row.published is None or not start <= row.published <= end:
            return False
    if args.year_range:
        year = row.published.year if row.published else row.year
        return year is not None and args.year_range[0] <= year <= args.year_range[1]
    return True


def _ranked(
    rows: list[Candidate],
    args: PaperSearchArgs,
    known: TopicRegistry | None,
    check: Callable[[], None],
) -> tuple[Candidate, ...]:
    terms = TOKEN.findall(args.query.casefold())
    if not terms:
        raise ValueError("请提供可检索的词语")
    index = BM25()
    # Connect aliases before filtering. A bridge record may not match the query.
    roots = list(range(len(rows)))
    owners: dict[str, int] = {}

    def root(i: int) -> int:
        while i != roots[i]:
            roots[i] = roots[roots[i]]
            i = roots[i]
        return i

    for i, row in enumerate(rows):
        check()
        for alias in ("record:" + row.record_id, *row.identifiers):
            roots[root(i)] = root(owners.setdefault(alias, i))
        index.add(TOKEN.findall(f"{row.title} {row.abstract or ''}".casefold()))
    seen = {
        root(owners[key])
        for work in (known.works.values() if known else ())
        for key in work.identifiers
        if key in owners
    }
    scores, _ = index.search_with_matches(terms, check=check)

    def sort_key(i: int) -> tuple[int, int, float, int]:
        row = rows[i]
        if args.sort == "recent":
            return (
                -(row.published.year if row.published else row.year or 0),
                -row.published.toordinal() if row.published else 0,
                -scores[i],
                i,
            )
        if args.sort == "citations":
            return -(row.citation_count if row.citation_count is not None else -1), 0, -scores[i], i
        return 0, 0, -scores[i], i

    selected = []
    for i in sorted(scores, key=sort_key):
        check()
        if root(i) not in seen and _eligible(rows[i], args):
            seen.add(root(i))
            selected.append(rows[i].model_copy(update={"abstract": None}))
            if len(selected) == args.limit:
                break
    return tuple(selected)


class _Stopped(ValueError):
    pass


class LocalPaperSearch:
    """One selected input path, a finite number of reads and no automatic retry."""

    def __init__(
        self,
        path: Path,
        source: LocalSource,
        *,
        max_calls: int = 1,
        max_seconds: float = 5,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> None:
        if (
            type(max_calls) is not int
            or not 1 <= max_calls <= MAX_TOOL_CALLS
            or type(max_seconds) not in (int, float)
            or not isfinite(max_seconds)
            or not 0 < max_seconds <= MAX_ACTIVE_SECONDS
        ):
            raise ValueError("无效的本机文献检索预算")
        self.provider = source.provider
        if not re.fullmatch("[a-z][a-z0-9_]{0,63}", self.provider) or self.provider in (
            "search_openalex",
            "search_arxiv",
            "search_local",
        ):
            raise ValueError("本机适配器需要独立来源名称")
        self.path = path.absolute()
        self.source = source
        self.max_calls = max_calls
        self.max_seconds = max_seconds
        self.cancelled = cancelled
        self._lock = Lock()
        self._used = 0

    def search(self, args: PaperSearchArgs, *, known: TopicRegistry | None = None) -> LocalResult:
        deadline = monotonic() + self.max_seconds

        def check() -> None:
            if self.cancelled():
                raise _Stopped("本机文献检索已取消")
            if monotonic() >= deadline:
                raise _Stopped("本机文献检索超时")

        check()
        with self._lock:
            if self._used >= self.max_calls:
                raise ValueError("本机文献检索预算已用尽")
            self._used += 1
            call_number = self._used
        path = self.path
        if (
            path.suffix.lower() != ".json"
            or path.drive.startswith("\\\\")
            or path.is_symlink()
            or not path.is_file()
            or path.resolve() != path
        ):
            raise ValueError("请选择本机 JSON 普通文件")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("本机文献文件过大")
        check()
        rows: list[Candidate] = []
        safe = Redactor()
        try:
            for row in self.source.rows(json.loads(raw)):
                check()
                if len(rows) >= MAX_ROWS or not isinstance(row, Candidate):
                    raise ValueError("文献记录无效或过多")
                if any(
                    safe.text(text) != text
                    for text in (
                        row.record_id,
                        row.title,
                        row.doi or "",
                        row.arxiv or "",
                        *row.authors,
                    )
                ):
                    raise ValueError("元数据中包含敏感内容")
                rows.append(row)
        except _Stopped:
            raise
        except (ValueError, TypeError, RecursionError, KeyError, OverflowError):
            raise ValueError("无法读取本机文献，请检查字段、记录数和敏感内容") from None
        selected = _ranked(rows, args, known, check)
        check()
        reading = tuple(
            "".join(study_identifier(value)) for row in selected if (value := row.arxiv or row.doi)
        )
        return LocalResult(
            provider=self.provider,
            file_sha256=sha256(raw).hexdigest(),
            rows=len(rows),
            local_calls=call_number,
            max_calls=self.max_calls,
            data=selected,
            reading_ids=reading[:3],
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--semantic-scholar", required=True, type=Path, help="明确选择本机 JSON")
    parser.add_argument("--query", required=True)
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--sort", choices=("relevance", "recent", "citations"), default="relevance")
    parser.add_argument("--known-run", type=Path, help="从本机研究归档排除已发现的文献")
    options = parser.parse_args(argv)
    try:
        args = PaperSearchArgs(query=options.query, limit=options.limit, sort=options.sort)
        known = read_registry(options.known_run) if options.known_run else None
        search = LocalPaperSearch(options.semantic_scholar, SemanticScholar())
        print(search.search(args, known=known).model_dump_json(indent=2))
    except (ValueError, OSError):
        print("本机文献检索失败，请检查参数、已选文件或运行归档。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
