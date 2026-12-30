import re
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from hashlib import sha256
from threading import Lock
from time import monotonic, sleep, time
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

import httpx
from pydantic import Field, HttpUrl, ValidationError

from researchos.config import MAX_TOOL_CALLS
from researchos.contracts import Contract, Paper, PaperAction, PaperSearchArgs, PaperTool
from researchos.persistence.retry import backoff, retry_after
from researchos.storage import Trace

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV = "{http://arxiv.org/schemas/atom}"
DOI = re.compile(r"10\.\d{4,9}/[^\s]+", re.IGNORECASE)
ARXIV_ID = re.compile(r"((?:\d{4}\.\d{4,5}|[a-z][a-z.-]*/\d{7}))(v\d+)?", re.IGNORECASE)
OPENALEX_ID = re.compile(r"https://openalex\.org/W\d+/?", re.IGNORECASE)


def normalize_doi(value: str | None) -> str | None:
    raw = (value or "").strip()
    try:
        parsed = urlsplit(raw)
        if parsed.scheme in ("https", "http") and parsed.hostname in ("doi.org", "dx.doi.org"):
            raw = parsed.path.lstrip("/")
    except ValueError:
        return None
    cleaned = re.sub(r"^doi:\s*", "", unquote(raw), flags=re.IGNORECASE)
    return cleaned.casefold() if DOI.fullmatch(cleaned) else None


def arxiv_parts(value: str | None) -> tuple[str | None, str | None]:
    value = (value or "").strip()
    if "://" in value:
        try:
            parsed = urlsplit(value)
        except ValueError:
            return None, None
        if parsed.hostname not in ("arxiv.org", "www.arxiv.org", "export.arxiv.org"):
            return None, None
        value = re.sub(r"^/(?:abs|pdf)/", "", parsed.path).removesuffix(".pdf")
    value = re.sub(r"^arxiv:\s*", "", value, flags=re.IGNORECASE)
    match = ARXIV_ID.fullmatch(value)
    if match:
        return match[1].casefold(), match[2]
    return None, None


def valid_arxiv_version(version: str) -> bool:
    return bool(re.fullmatch(r"v[1-9][0-9]{0,5}", version, re.I))


def study_identifier(value: str) -> tuple[str, str]:
    doi = normalize_doi(value)
    arxiv_id, version = arxiv_parts(
        doi.removeprefix("10.48550/arxiv.") if doi and doi.startswith("10.48550/arxiv.") else value
    )
    if arxiv_id and len(arxiv_id) <= 80 and (version is None or valid_arxiv_version(version)):
        return "arxiv:" + arxiv_id, (version or "").lower()
    if (
        doi
        and not doi.startswith("10.48550/arxiv.")
        and len(doi) <= 496
        and not any(c in doi for c in ",|\\")
    ):
        return "doi:" + doi, ""
    raise ValueError("请填写有效的 arXiv ID、DOI 或对应的论文链接")


def reconstruct_abstract(index: object) -> str | None:
    if not isinstance(index, dict):
        return None
    positions: dict[int, str] = {}
    for word, indices in index.items():
        if not isinstance(word, str) or not isinstance(indices, list):
            continue
        for position in indices:
            if type(position) is int and 0 <= position < 12000:
                if position in positions and positions[position] != word:
                    return None
                positions[position] = word
    text = " ".join(word for _, word in sorted(positions.items()))
    return text[:12000] or None


def safe_date(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value)
    except ValueError:
        return None
    return date if date.tzinfo else date.replace(tzinfo=UTC)


def _author_names(values: Iterable[object]) -> tuple[str, ...]:
    names = []
    for value in values:
        if isinstance(value, str) and (name := " ".join(value.split())):
            names.append(name[:200])
            if len(names) == 100:
                break
    return tuple(names)


def _openalex_authors(authorships: object) -> tuple[str, ...]:
    if not isinstance(authorships, list):
        return ()
    names: list[object] = []
    for entry in authorships:
        if not isinstance(entry, dict):
            continue
        raw = entry.get("raw_author_name")
        author = entry.get("author")
        if isinstance(raw, str) and raw.strip():
            names.append(raw)
        elif isinstance(author, dict):
            names.append(author.get("display_name"))
    return _author_names(names)


def parse_openalex(payload: object) -> tuple[Paper, ...]:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("OpenAlex response shape")
    papers: list[Paper] = []
    for item in payload["results"]:
        if not isinstance(item, dict):
            continue
        work_id = item.get("id")
        title = item.get("display_name")
        if not isinstance(work_id, str) or not OPENALEX_ID.fullmatch(work_id):
            continue
        if not isinstance(title, str) or not title.strip():
            continue
        raw_doi = item.get("doi")
        doi = normalize_doi(raw_doi if isinstance(raw_doi, str) else None)
        links = [item.get("primary_location"), item.get("best_oa_location")]
        locations = item.get("locations")
        if isinstance(locations, list):
            links.extend(locations)
        arxiv_id = version = None
        for location in links:
            if isinstance(location, dict) and isinstance(
                url := location.get("landing_page_url"), str
            ):
                arxiv_id, version = arxiv_parts(url)
                if arxiv_id:
                    break
        if not arxiv_id and doi and doi.startswith("10.48550/arxiv."):
            arxiv_id, version = arxiv_parts(doi.removeprefix("10.48550/arxiv."))
        if doi:
            canonical = f"https://doi.org/{quote(doi, safe='/')}"
        elif arxiv_id:
            canonical = f"https://arxiv.org/abs/{arxiv_id}{version or ''}"
        else:
            canonical = work_id
        try:
            papers.append(
                Paper(
                    title=title,
                    authors=_openalex_authors(item.get("authorships")),
                    canonical_url=HttpUrl(canonical),
                    doi=doi,
                    arxiv_id=arxiv_id,
                    version=version,
                    published_at=safe_date(item.get("publication_date")),
                    cited_by_count=count
                    if type(count := item.get("cited_by_count")) is int and count >= 0
                    else None,
                    abstract=reconstruct_abstract(item.get("abstract_inverted_index")),
                    provider="search_openalex",
                )
            )
        except ValidationError:
            continue
    return tuple(papers)


def parse_arxiv(payload: bytes) -> tuple[Paper, ...]:
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", payload, re.IGNORECASE):
        raise ValueError("unsafe XML")
    root = ElementTree.fromstring(payload)
    if root.tag != f"{ATOM}feed":
        raise ValueError("arXiv response shape")
    papers = []
    for row in root.findall(f"{ATOM}entry"):
        record_id = row.findtext(f"{ATOM}id")
        arxiv_id, version = arxiv_parts(record_id)
        title = " ".join((row.findtext(f"{ATOM}title") or "").split())
        if not arxiv_id and title.casefold() == "error":
            raise ValueError("arXiv query error")
        if not arxiv_id or not title:
            continue
        raw = row.findtext(f"{ATOM}summary") or ""
        # The snapshot uses a single whitespace normalization for provider text.
        abstract = " ".join(raw.split())[:12000] or None
        try:
            papers.append(
                Paper(
                    title=title,
                    authors=_author_names(
                        author.findtext(f"{ATOM}name") for author in row.iterfind(f"{ATOM}author")
                    ),
                    canonical_url=HttpUrl(f"https://arxiv.org/abs/{arxiv_id}{version or ''}"),
                    doi=normalize_doi(row.findtext(f"{ARXIV}doi")),
                    arxiv_id=arxiv_id,
                    version=version,
                    published_at=safe_date(row.findtext(f"{ATOM}published")),
                    abstract=abstract,
                    provider="search_arxiv",
                )
            )
        except ValidationError:
            continue
    return tuple(papers)


def _dates(args: PaperSearchArgs) -> tuple[date, date] | None:
    if args.date_range:
        return args.date_range
    if args.year_range:
        first, last = args.year_range
        return date(first, 1, 1), date(last, 12, 31)
    return None


def query_parameters(tool: PaperTool, args: PaperSearchArgs) -> dict[str, str | int]:
    dates = _dates(args)
    if tool == "search_openalex":
        if args.title_only:
            raise ValueError("标题检索仅适用于 arXiv")
        params: dict[str, str | int] = {
            "search": args.query,
            "per_page": args.limit,
            "select": "id,display_name,doi,publication_date,abstract_inverted_index,"
            "primary_location,best_oa_location,locations,cited_by_count,authorships",
        }
        if dates:
            start, end = dates
            params["filter"] = f"from_publication_date:{start},to_publication_date:{end}"
        if args.sort == "citations":
            params["sort"] = "cited_by_count:desc"
        elif args.sort == "recent":
            params["sort"] = "publication_date:desc"
        return params
    # Emit only a literal phrase or a conjunction of simple terms, never raw arXiv operators.
    terms = re.findall(r"[^\W_]+", args.query, re.UNICODE)[:24]
    field = "ti" if args.title_only else "all"
    query = " AND ".join(f'{field}:"{word}"' for word in terms)
    if not query:
        raise ValueError("empty arXiv query")
    if dates:
        start, end = dates
        query += f" AND submittedDate:[{start:%Y%m%d}0000 TO {end:%Y%m%d}2359]"
    params = {
        "search_query": query,
        "max_results": args.limit,
        "sortBy": "submittedDate" if args.sort in ("recent", "citations") else "relevance",
    }
    if args.sort in ("recent", "citations"):
        params["sortOrder"] = "descending"
    return params


def _page_size(limit: int) -> int:
    # No pagination or extra requests. Keep probes at one record. Discovery
    # can inspect up to two spare records but never send them all downstream.
    return limit if limit == 1 else limit + 2


def _independent(rows: tuple[Paper, ...]) -> tuple[Paper, ...]:
    """Group one bounded page by explicit aliases, keeping one intact record per work."""
    # A later DOI + arXiv bridge can unite two earlier groups. Assign groups
    # before choosing representatives or applying the public return limit.
    groups: list[set[str]] = []
    aliases: list[set[str]] = []
    for paper in rows:
        keys: set[str] = set()
        if paper.doi:
            keys.add("doi:" + paper.doi)
        if paper.arxiv_id:
            keys.add("arxiv:" + paper.arxiv_id)
        if not keys:
            keys.add("url:" + str(paper.canonical_url).rstrip("/"))
        aliases.append(keys)
        linked = [g for g in groups if not g.isdisjoint(keys)]
        if not linked:
            groups.append(set(keys))
        else:
            linked[0].update(keys, *linked[1:])
            for g in linked[1:]:
                groups.remove(g)

    # Keep group rank. Prefer an abstract, then a record carrying both
    # identifiers. Never splice text, links or dates across paper versions.
    def quality(paper: Paper) -> tuple[bool, bool]:
        return bool(paper.abstract), bool(paper.doi and paper.arxiv_id)

    return tuple(
        max(
            (p for p, keys in zip(rows, aliases, strict=True) if not g.isdisjoint(keys)),
            key=quality,
        )
        for g in groups
    )


class SelectionCounts(Contract):
    """Only counts, never titles, abstracts or identifiers of rejected records."""

    parsed: int
    out_of_range: int
    duplicates: int
    trimmed: int
    returned: int


class PaperResult(Contract):
    ok: bool
    data: tuple[Paper, ...] = ()
    error_code: str | None = None
    retryable: bool = False
    duration_ms: float = 0
    cache_hit: bool = False
    provider: PaperTool
    requested: bool = False
    retry_after_seconds: float = 0
    selection: SelectionCounts | None = Field(None, exclude_if=lambda value: value is None)


class PaperTools:
    ENDPOINTS: dict[PaperTool, str] = {
        "search_openalex": "https://api.openalex.org/works",
        "search_arxiv": "https://export.arxiv.org/api/query",
    }

    def __init__(
        self,
        client: httpx.Client,
        openalex_key: str = "",
        *,
        clock: Callable[[], float] = monotonic,
        pause: Callable[[float], None] = sleep,
        trace: Trace | None = None,
        max_calls: int = MAX_TOOL_CALLS,
    ) -> None:
        self.client = client
        self.openalex_key = openalex_key
        self.clock = clock
        self.pause = pause
        self.trace = trace
        self.store = trace.store if trace else None
        self.max_calls = max_calls
        self.locks = {tool: Lock() for tool in self.ENDPOINTS}
        self.last_start: dict[PaperTool, float] = {}
        self.cache: dict[str, PaperResult] = {}

    def research(
        self,
        action: PaperAction,
        allowed: tuple[PaperTool, ...],
        deadline: float,
        task_id: str,
        max_attempts: int,
    ) -> tuple[PaperResult, int]:
        # A narrower arXiv title query cannot be sent to OpenAlex. Preserve
        # the actual response (including a confirmed empty result).
        backup = (
            None
            if action.args.title_only
            else next((name for name in allowed if name != action.tool), None)
        )
        current = action
        physical = 0
        primary: PaperResult | None = None
        reply = PaperResult(ok=False, provider=action.tool, error_code="tool_budget")
        for attempt in range(1, max_attempts + 1):
            marker = sha256(current.model_dump_json().encode()).hexdigest()
            key = f"tool:v1:{task_id}:{attempt}:{marker}"
            reply = self.search(current, deadline, key=key)
            physical += int(reply.requested)
            if self.trace:
                self.trace.emit(
                    "researcher",
                    "tool_attempt_finished",
                    reply.error_code or "ok",
                    task_id=task_id,
                    once=key,
                    usage={"external_tool_calls": int(reply.requested)},
                    details={
                        "attempt": attempt,
                        "provider": current.tool,
                        "retryable": reply.retryable,
                        "cache_hit": reply.cache_hit,
                        "retry_after_seconds": reply.retry_after_seconds,
                        **({"selection": reply.selection.model_dump()} if reply.selection else {}),
                    },
                )
            if reply.data and not reply.cache_hit:
                break
            if reply.error_code in {"unknown_operation", "tool_budget", "time_budget", "cancelled"}:
                break
            if attempt == max_attempts:
                break
            delay = backoff(attempt, reply.retry_after_seconds)
            if (
                current.tool == action.tool
                and backup
                and (
                    not reply.retryable
                    or attempt + 1 == max_attempts
                    or self.clock() + delay >= deadline
                )
            ):
                if self.trace:
                    self.trace.emit(
                        "researcher",
                        "tool_fallback",
                        reply.error_code or "empty_or_duplicate",
                        task_id=task_id,
                        once=f"fallback:{key}",
                        details={"from": current.tool, "to": backup},
                    )
                primary = reply
                current = current.model_copy(update={"tool": backup})
                continue
            if not reply.retryable or self.clock() + delay >= deadline:
                break
            if self.trace:
                self.trace.emit(
                    "researcher",
                    "tool_retry",
                    reply.error_code or "retry",
                    task_id=task_id,
                    once=f"retry:{key}",
                    details={"delay_seconds": delay},
                )
            if self.store and self.store.cancelled():
                break
            self.pause(delay)
        if not reply.data and primary is not None and primary.data:
            return primary, physical
        return reply, physical

    def search(
        self,
        action: PaperAction,
        deadline: float,
        *,
        key: str | None = None,
        exact: bool = False,
    ) -> PaperResult:
        start = self.clock()
        tool = action.tool
        try:
            params = query_parameters(tool, action.args)
        except ValueError:
            return PaperResult(ok=False, provider=tool, error_code="invalid_query")
        if exact:
            identifier = action.args.query
            if tool == "search_arxiv":
                params.pop("search_query")
                params["id_list"] = identifier
            else:
                params.pop("search")
                params["filter"] = "doi:" + identifier
        else:
            params["per_page" if tool == "search_openalex" else "max_results"] = _page_size(
                action.args.limit
            )
        # Isolate discovery pages from pre-filter caches and from exact lookup.
        # Keep operation keys unchanged: never reissue a journaled request.
        signature = (tool, sorted(params.items()))
        if exact and not _dates(action.args):
            cache_key = "paper-cache:" + sha256(repr(signature).encode()).hexdigest()
        else:
            scoped = (signature, _dates(action.args), exact)
            cache_key = "paper-cache:v2:" + sha256(repr(scoped).encode()).hexdigest()
        if tool == "search_openalex" and self.openalex_key:
            params["api_key"] = self.openalex_key
        interval = 3.0 if tool == "search_arxiv" else 0.15
        with self.locks[tool]:
            if self.store and key and (previous := self.store.get_operation(key)):
                if previous.status == "done" and previous.payload:
                    return PaperResult.model_validate_json(previous.payload)
                return PaperResult(ok=False, provider=tool, error_code="unknown_operation")
            if self.clock() >= deadline:
                return PaperResult(ok=False, provider=tool, error_code="time_budget")
            if self.store and self.store.disabled(tool):
                return PaperResult(ok=False, provider=tool, error_code="provider_disabled")
            cached = self.cache.get(cache_key)
            if cached is None and self.store and (raw := self.store.get(cache_key)):
                cached = PaperResult.model_validate_json(raw)
            if cached:
                return cached.model_copy(
                    update={"requested": False, "cache_hit": True, "duration_ms": 0}
                )
            wait = self.last_start.get(tool, self.clock() - interval) + interval - self.clock()
            if self.store and (stamp := self.store.get(f"rate:{tool}")):
                wait = max(wait, float(stamp) + interval - time())
            if wait > 0:
                if self.clock() + wait >= deadline:
                    return PaperResult(ok=False, provider=tool, error_code="time_budget")
                self.pause(wait)
            remaining = deadline - self.clock()
            if remaining <= 0:
                return PaperResult(ok=False, provider=tool, error_code="time_budget")
            if self.store and key:
                reservation = self.store.reserve(key, "tool", self.max_calls)
                if reservation.status != "reserved":
                    code = "tool_budget" if reservation.status == "budget" else reservation.status
                    return PaperResult(ok=False, provider=tool, error_code=code)
            self.last_start[tool] = self.clock()
            if self.store:
                self.store.put(f"rate:{tool}", time())
            result = self._request(tool, params, action.args, deadline, start, exact=exact)
            unconfirmed = exact and result.error_code in ("timeout", "connection_error")
            if unconfirmed:
                result = result.model_copy(
                    update={"error_code": "unknown_operation", "retryable": False}
                )
            if self.trace:
                result = PaperResult.model_validate(
                    self.trace.redactor.value(result.model_dump(mode="json"))
                )
            if self.store and key:
                self.store.finish(
                    key,
                    result.model_dump_json(),
                    status="unknown" if unconfirmed else "done",
                    cache_key=cache_key if result.data else None,
                    disable_provider=tool
                    if result.error_code in ("http_401", "http_403")
                    else None,
                )
            if result.data:
                self.cache[cache_key] = result
            return result

    def _request(
        self,
        tool: PaperTool,
        params: dict[str, str | int],
        args: PaperSearchArgs,
        deadline: float,
        start: float,
        *,
        exact: bool,
    ) -> PaperResult:
        try:
            with self.client.stream(
                "GET",
                self.ENDPOINTS[tool],
                params=params,
                headers={"User-Agent": "ResearchOS/0.2 (local research CLI)"},
                timeout=max(0.001, min(15, deadline - self.clock())),
                follow_redirects=False,
            ) as response:
                if response.status_code >= 300:
                    status = response.status_code
                    return PaperResult(
                        ok=False,
                        provider=tool,
                        error_code=f"http_{status}",
                        retryable=status == 429 or status >= 500,
                        retry_after_seconds=retry_after(response.headers.get("Retry-After")),
                        requested=True,
                        duration_ms=(self.clock() - start) * 1000,
                    )
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 2_000_000 or self.clock() >= deadline:
                        raise ValueError("tool response limit")
                if tool == "search_openalex":
                    data = parse_openalex(httpx.Response(200, content=bytes(raw)).json())
                else:
                    data = parse_arxiv(bytes(raw))
        except httpx.TimeoutException:
            err, retryable = "timeout", True
        except httpx.RequestError:
            err, retryable = "connection_error", True
        except (ValueError, ElementTree.ParseError):
            err, retryable = "invalid_response", False
        else:
            data = data[: args.limit if exact else _page_size(args.limit)]
            parsed = len(data)
            if dates := _dates(args):
                first, last = dates
                data = tuple(
                    paper
                    for paper in data
                    if paper.published_at
                    and first <= paper.published_at.astimezone(UTC).date() <= last
                )
            counts = None
            if not exact:
                eligible = len(data)
                data = _independent(data)
                counts = SelectionCounts(
                    parsed=parsed,
                    out_of_range=parsed - eligible,
                    duplicates=eligible - len(data),
                    trimmed=max(0, len(data) - args.limit),
                    returned=min(len(data), args.limit),
                )
            return PaperResult(
                ok=True,
                provider=tool,
                data=data[: args.limit],
                selection=counts,
                requested=True,
                duration_ms=(self.clock() - start) * 1000,
            )
        return PaperResult(
            ok=False,
            provider=tool,
            error_code=err,
            retryable=retryable,
            requested=True,
            duration_ms=(self.clock() - start) * 1000,
        )
