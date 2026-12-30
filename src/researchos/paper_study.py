"""Resolve explicitly named works and pin the available full texts for one run."""

from collections.abc import Iterator
from contextlib import contextmanager
from time import monotonic

import httpx
from pydantic import TypeAdapter

from researchos.config import Settings
from researchos.contracts import (
    Contract,
    LibraryID,
    Paper,
    PaperAction,
    PaperSearchArgs,
    Request,
    StudyPaper,
)
from researchos.persistence.library import Library, LibraryConflict, LibraryPaper, PaperMissing
from researchos.persistence.run import RunStore
from researchos.storage import Trace
from researchos.tools.fulltext import FullTextError, download_pdf
from researchos.tools.local import Fixture, LocalCorpus
from researchos.tools.papers import PaperTools, arxiv_parts, study_identifier

STUDY_RESULTS = TypeAdapter(tuple[StudyPaper, ...])


class StudySourceError(FullTextError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def paper_version(paper: LibraryPaper) -> str | None:
    return paper.arxiv_version


class StudyCandidate(Contract):
    identifier: str
    library_id: LibraryID
    title: str
    sha256: str | None
    version: str | None
    version_matches: bool


def study_candidates(
    papers: tuple[StudyPaper, ...], library: Library
) -> tuple[StudyCandidate, ...]:
    candidates = []
    for target in papers:
        if target.status != "missing":
            continue
        identity, version = study_identifier(target.identifier)
        kind, _, value = identity.partition(":")
        try:
            match = library.find(
                doi=value if kind == "doi" else None,
                arxiv_id=value if kind == "arxiv" else None,
            )
        except LibraryConflict:
            continue
        if match is None and target.library_id:
            # A confirmed external DOI may be associated with an arXiv library record.
            try:
                match = library.get(target.library_id)
            except PaperMissing:
                continue
        if match:
            observed = paper_version(match)
            candidates.append(
                StudyCandidate(
                    identifier=target.identifier,
                    library_id=match.id,
                    title=match.title,
                    sha256=match.pdf_sha256,
                    version=observed,
                    version_matches=not version or observed == version,
                )
            )
    return tuple(candidates)


def continuation_sources(
    papers: tuple[StudyPaper, ...],
    library: Library,
    choices: dict[str, str],
    *,
    reviewed: tuple[StudyCandidate, ...] | None = None,
) -> tuple[tuple[StudyPaper, ...], tuple[str, ...]]:
    current = study_candidates(papers, library)
    if reviewed is not None and current != reviewed:
        raise LibraryConflict("待补论文或版本已变化，请刷新后重新确认")
    candidates = {item.identifier: item for item in current}
    expected_choices = {item.library_id: item.sha256 for item in candidates.values() if item.sha256}
    if any(expected_choices.get(key) != value for key, value in choices.items()):
        raise LibraryConflict("确认的 PDF 版本已变化，请刷新后重新选择")
    ready = {item.library_id for item in papers if item.status in ("local", "downloaded")}
    result = []
    added = []
    for target in papers:
        item = candidates.get(target.identifier)
        if (
            not item
            or not item.sha256
            or (bool(choices) and item.library_id not in choices)
            or (not item.version_matches and choices.get(item.library_id) != item.sha256)
        ):
            result.append(target)
            continue
        duplicate = item.library_id in ready
        if not duplicate:
            added.append(item.library_id)
            ready.add(item.library_id)
        result.append(
            target.model_copy(
                update={
                    "status": "duplicate" if duplicate else "local",
                    "library_id": item.library_id,
                    "title": item.title,
                    "sha256": item.sha256,
                    "version": item.version,
                    "reason": None if item.version_matches else "已确认使用论文库中的版本",
                    "reason_code": None,
                }
            )
        )
    if not added:
        raise LibraryConflict("请先导入缺失论文的 PDF，或确认使用论文库中的版本")
    return tuple(result), tuple(added)


def find_paper(
    identifier: str, request: Request, tools: PaperTools, library: Library, trace: Trace, key: str
) -> tuple[LibraryPaper, Paper | None]:
    identity, version = study_identifier(identifier)
    kind, _, value = identity.partition(":")
    arxiv_id = value if kind == "arxiv" else None
    doi = value if kind == "doi" else None
    saved = library.find(doi=doi, arxiv_id=arxiv_id)
    if saved and (not version or paper_version(saved) == version) and saved.has_pdf:
        return saved, None

    study = request.paper_study
    assert study is not None
    if saved and saved.has_pdf:
        raise LibraryConflict("论文库中的 PDF 版本与指定版本不同，请确认原件版本")
    tool = "search_arxiv" if arxiv_id else "search_openalex"
    if tool not in study.sources:
        raise StudySourceError("source_disabled", "对应的文献来源未启用")
    action = PaperAction(tool=tool, args=PaperSearchArgs(query=value + version))
    reply = tools.search(action, trace.deadline, key=key + ":lookup", exact=True)
    if not reply.ok:
        messages = {
            "unknown_operation": "论文检索结果未确认",
            "tool_budget": "已达到检索预算",
            "time_budget": "已达到运行时限",
            "cancelled": "研究已停止",
        }
        code = reply.error_code or "lookup_failed"
        raise StudySourceError(code, messages.get(code, "文献检索服务未返回可用结果"))
    if arxiv_id:
        matches = [
            paper
            for paper in reply.data
            if paper.arxiv_id == arxiv_id and (not version or paper.version == version)
        ]
    else:
        matches = [paper for paper in reply.data if paper.doi == doi]
    if not matches:
        raise StudySourceError("no_match", "未找到与标识及版本匹配的论文")
    if len({(paper.arxiv_id, paper.version) for paper in matches}) > 1:
        raise LibraryConflict("检索返回不同版本，请指定所需版本")
    found = matches[0]
    trace.emit(
        "acquisition",
        "paper_study_matched",
        f"{identifier} · {found.title}",
        details={"provider": found.provider, "identifier": identifier},
        once=key + ":matched",
    )
    # Recheck aliases learned from the exact external record before adding or downloading.
    saved = library.find(doi=found.doi, arxiv_id=found.arxiv_id)
    if saved:
        saved_arxiv, _ = arxiv_parts(saved.arxiv_id)
        if (saved_arxiv and found.arxiv_id and saved_arxiv != found.arxiv_id) or (
            saved.doi and found.doi and saved.doi != found.doi
        ):
            raise LibraryConflict("检索结果与论文库中的标识冲突，请先核对已有条目")
    if saved and saved.has_pdf and version and paper_version(saved) != version:
        raise LibraryConflict("论文库中的 PDF 版本与指定版本不同，请确认原件版本")
    # Do not relabel a previous bookmark when only the metadata lookup succeeded.
    # The PDF and verified revision are saved together by acquire_pdf().
    if saved and not saved.has_pdf and found.version and saved.arxiv_version != found.version:
        return saved, found
    if not saved or not saved.has_pdf:
        saved = library.add(
            LibraryPaper(
                title=found.title,
                authors=found.authors,
                doi=found.doi,
                arxiv_id=found.arxiv_id,
                canonical_url=str(found.canonical_url),
                published_at=found.published_at,
                abstract=found.abstract or "",
            )
        )
    return saved, found


def acquire_pdf(
    paper: LibraryPaper,
    found: Paper | None,
    request: Request,
    client: httpx.Client,
    settings: Settings,
    library: Library,
    trace: Trace,
    store: RunStore,
    key: str,
) -> LibraryPaper:
    study = request.paper_study
    assert study is not None
    if not study.allow_download:
        raise StudySourceError("download_not_allowed", "本次未授权下载开放全文，请从论文库导入")
    attempt_number = 0

    @contextmanager
    def attempt() -> Iterator[None]:
        nonlocal attempt_number
        attempt_number += 1
        operation = f"{key}:download:{attempt_number}"
        reservation = store.reserve(operation, "tool", request.max_tools - 1)
        if reservation.status != "reserved":
            code, reason = {
                "budget": ("tool_budget", "已达到全文获取预算"),
                "cancelled": ("cancelled", "研究已停止"),
            }.get(
                reservation.status,
                ("unknown_operation", "先前全文请求的文件未确认，请核对或导入原件"),
            )
            raise StudySourceError(code, reason)
        # A response is only useful if the completed PDF made it into the library.
        # The reservation still counts if transport or process failure leaves it unknown.
        try:
            yield
        except httpx.RequestError:
            store.finish(operation, '"transport_error"', status="unknown")
            raise StudySourceError(
                "unknown_operation", "全文获取结果未确认，请核对或导入原件"
            ) from None
        except FullTextError:
            store.finish(operation, '"failed"')
            raise
        else:
            store.finish(operation, '"received"')

    trace.emit(
        "acquisition",
        "paper_study_fetching",
        f"获取《{paper.title}》开放全文",
        once=key + ":fetching",
    )
    arxiv = (found.arxiv_id if found else None) or paper.arxiv_id
    if arxiv and found and found.version:
        arxiv += found.version
    body = download_pdf(
        client,
        arxiv_id=arxiv,
        doi=paper.doi,
        canonical_url=paper.canonical_url,
        openalex_key=settings.openalex_api_key.get_secret_value().strip(),
        deadline=trace.deadline,
        attempt=attempt,
    )
    return library.put_pdf(
        body,
        paper_id=paper.id,
        revision=paper.revision,
        arxiv_version=arxiv if found and found.version else None,
    )


def prepare_study(
    request: Request, settings: Settings, client: httpx.Client, store: RunStore, trace: Trace
) -> tuple[tuple[StudyPaper, ...], LocalCorpus | None]:
    study = request.paper_study
    assert study is not None
    library = Library(settings.researchos_data_dir)
    tools = PaperTools(
        client,
        settings.openalex_api_key.get_secret_value().strip(),
        trace=trace,
        max_calls=request.max_tools - 1,
    )
    results: list[StudyPaper] = []
    documents: list[Fixture] = []
    seen: set[str] = set()

    def check() -> None:
        if store.cancelled():
            raise StudySourceError("cancelled", "研究已停止")
        if monotonic() >= trace.deadline:
            raise StudySourceError("time_budget", "已达到运行时限")

    for index, identifier in enumerate(study.identifiers):
        key = f"paper-study:{index}"
        saved = store.get(key)
        paper = None
        found = None
        result = StudyPaper.model_validate_json(saved) if saved else None
        try:
            if result is None:
                check()
                trace.emit(
                    "acquisition",
                    "paper_study_resolving",
                    f"确认 {identifier} 的原文",
                    once=key + ":resolving",
                )
                paper, found = find_paper(identifier, request, tools, library, trace, key)
                local = paper.has_pdf
                if not local:
                    paper = acquire_pdf(
                        paper, found, request, client, settings, library, trace, store, key
                    )
                result = StudyPaper(
                    identifier=identifier,
                    status="local" if local else "downloaded",
                    title=paper.title,
                    library_id=paper.id,
                    sha256=paper.pdf_sha256,
                    version=paper_version(paper) or (found.version if found else None),
                    provider=found.provider if found else None,
                )
            if result.status in ("local", "downloaded"):
                library_id, sha256 = result.library_id, result.sha256
                assert library_id and sha256
                if library_id in seen:
                    result = result.model_copy(update={"status": "duplicate"})
                else:
                    # Previously completed work can still be reported when interrupted.
                    check_read = check if not saved else None
                    corpus = library.corpus(
                        (library_id,), check=check_read, table_papers=(library_id,)
                    )
                    if not corpus.pdf_index or corpus.pdf_index.versions != {library_id: sha256}:
                        raise LibraryConflict("论文库的 PDF 已更换，请核对原版本")
                    seen.add(library_id)
                    documents.extend(corpus.documents)
        except (FullTextError, LibraryConflict, PaperMissing) as exc:
            result = StudyPaper(
                identifier=identifier,
                status="missing",
                title=paper.title if paper else result.title if result else None,
                library_id=paper.id if paper else result.library_id if result else None,
                provider=found.provider if found else result.provider if result else None,
                reason=trace.redactor.text(str(exc)),
                reason_code=exc.code if isinstance(exc, StudySourceError) else "pdf_unavailable",
            )
        store.put(key, result.model_dump(mode="json"))
        results.append(result)
        message = result.title or identifier
        if result.reason:
            message = f"{message} · {result.reason}"
        trace.emit(
            "acquisition",
            f"paper_study_{result.status}",
            message,
            details={
                "identifier": identifier,
                **({"error_code": result.reason_code} if result.reason_code else {}),
            },
            once=key + ":result",
        )
    return tuple(results), LocalCorpus(documents) if documents else None
