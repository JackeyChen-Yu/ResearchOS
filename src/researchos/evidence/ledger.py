import re
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import HttpUrl, TypeAdapter

from researchos.contracts import Evidence, Locator, Paper, Snapshot, Source
from researchos.tools.local import Fixture, Hit
from researchos.tools.papers import arxiv_parts, normalize_doi


def digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def frozen_paper_source_id(document: Fixture) -> str:
    return f"src-{digest(f'{document.canonical_url}:{document.id}')[:16]}"


def span_evidence_id(snapshot_id: str, start: int, end: int) -> str:
    return f"ev-{digest(f'{snapshot_id}:{start}:{end}')[:16]}"


def passage_evidence_id(document: Fixture) -> str:
    """Identify a frozen corpus passage without adding it to the evidence ledger."""
    if document.source_type != "paper" or document.pdf:
        raise ValueError("仅支持冻结的论文段落")
    snapshot = paper_snapshot_id(
        frozen_paper_source_id(document), digest(document.text), None, None
    )
    return span_evidence_id(snapshot, 0, len(document.text))


def pdf_page_identity(document: Fixture) -> tuple[str, str, str]:
    pdf = document.pdf
    if pdf is None:
        raise ValueError("缺少 PDF 定位信息")
    source_id = pdf_source_id(pdf.paper_id, pdf.sha256)
    page_hash = digest(document.text)
    snapshot = paper_snapshot_id(source_id, page_hash, None, pdf_version(pdf.page, pdf.table_index))
    return source_id, page_hash, snapshot


def pdf_version(page: int | None, table_index: int | None) -> str:
    version = f"pdf-page-{page}"
    return version if table_index is None else f"{version}-table-{table_index}"


class Ledger:
    def __init__(self) -> None:
        self.sources: dict[str, Source] = {}
        self.snapshots: dict[str, Snapshot] = {}
        self.evidence: dict[str, Evidence] = {}
        self.aliases: dict[str, str] = {}
        self.work_by_source: dict[str, str] = {}

    def snapshot(self) -> dict[str, object]:
        return {
            "sources": {k: v.model_dump(mode="json") for k, v in self.sources.items()},
            "snapshots": {k: v.model_dump(mode="json") for k, v in self.snapshots.items()},
            "evidence": {k: v.model_dump(mode="json") for k, v in self.evidence.items()},
            "aliases": self.aliases,
            "work_by_source": self.work_by_source,
        }

    def restore(self, state: dict[str, object]) -> None:
        self.sources.update(TypeAdapter(dict[str, Source]).validate_python(state["sources"]))
        self.snapshots.update(TypeAdapter(dict[str, Snapshot]).validate_python(state["snapshots"]))
        self.evidence.update(TypeAdapter(dict[str, Evidence]).validate_python(state["evidence"]))
        mapping = TypeAdapter(dict[str, str])
        self.aliases.update(mapping.validate_python(state["aliases"]))
        self.work_by_source.update(mapping.validate_python(state["work_by_source"]))

    def register(self, task_id: str, document: Fixture) -> str:
        if document.pdf:
            return self.register_pdf(task_id, Hit(document=document, matched_terms=(), score=0))
        url = str(
            document.canonical_url or f"https://fixtures.researchos.invalid/synthetic/{document.id}"
        )
        is_paper = document.source_type == "paper"
        source_id = frozen_paper_source_id(document) if is_paper else f"src-{digest(url)[:16]}"
        content_hash = digest(document.text)
        snapshot_id = (
            paper_snapshot_id(source_id, content_hash, None, None)
            if is_paper
            else f"snap-{digest(source_id + content_hash)[:16]}"
        )
        evidence_id = span_evidence_id(snapshot_id, 0, len(document.text))
        self.sources.setdefault(
            source_id,
            Source(
                source_id=source_id,
                title=document.title,
                canonical_url=HttpUrl(url),
                retrieved_at=datetime.now(UTC),
                content_hash=content_hash,
                source_type=document.source_type,
            ),
        )
        self.snapshots.setdefault(
            snapshot_id,
            Snapshot(
                snapshot_id=snapshot_id,
                source_id=source_id,
                content_hash=content_hash,
                text=document.text,
            ),
        )
        self.evidence.setdefault(
            evidence_id,
            Evidence(
                evidence_id=evidence_id,
                source_id=source_id,
                snapshot_id=snapshot_id,
                exact_span=document.text,
                locator=Locator(start=0, end=len(document.text)),
                scope="full_text" if is_paper else "fixture",
                task_id=task_id,
            ),
        )
        return evidence_id

    def register_pdf(self, task_id: str, hit: Hit) -> str:
        doc = hit.document
        pdf = doc.pdf
        if pdf is None:
            raise ValueError("缺少 PDF 定位信息")
        start, end = hit.start, hit.end if hit.end is not None else len(doc.text)
        if not 0 <= start < end <= len(doc.text):
            raise ValueError("PDF 片段超出页内范围")
        source_id, page_hash, snapshot_id = pdf_page_identity(doc)
        self.sources.setdefault(
            source_id,
            Source(
                source_id=source_id,
                work_id=source_id,
                library_id=pdf.paper_id,
                canonical_url=doc.canonical_url,
                title=doc.title,
                source_type="paper",
                retrieved_at=datetime.now(UTC),
                content_hash=pdf.sha256,
            ),
        )
        self.work_by_source[source_id] = source_id
        version = pdf_version(pdf.page, pdf.table_index)
        self.snapshots.setdefault(
            snapshot_id,
            Snapshot(
                snapshot_id=snapshot_id,
                source_id=source_id,
                content_hash=page_hash,
                text=doc.text,
                version=version,
            ),
        )
        evidence_id = span_evidence_id(snapshot_id, start, end)
        self.evidence.setdefault(
            evidence_id,
            Evidence(
                evidence_id=evidence_id,
                source_id=source_id,
                snapshot_id=snapshot_id,
                locator=Locator(
                    page=pdf.page,
                    start=start,
                    end=end,
                    section=hit.section,
                    table_index=pdf.table_index,
                ),
                exact_span=doc.text[start:end],
                task_id=task_id,
                scope="full_text",
            ),
        )
        return evidence_id

    def register_paper(self, task_id: str, paper: Paper) -> str | None:
        doi = normalize_doi(paper.doi)
        arxiv_id, normalized_version = arxiv_parts(paper.arxiv_id)
        version = paper.version or normalized_version
        url = canonical_url(str(paper.canonical_url))
        keys = [f"url:{url}"]
        if arxiv_id:
            keys.insert(0, f"arxiv:{arxiv_id}")
            keys.append(f"doi:10.48550/arxiv.{arxiv_id}")
        if doi:
            keys.insert(0, f"doi:{doi}")
        existing = tuple(dict.fromkeys(self.aliases[key] for key in keys if key in self.aliases))
        source_id = existing[0] if existing else f"src-{digest(keys[0])[:16]}"
        merged = set(existing[1:])
        for alias, reference in self.aliases.items():
            if reference in merged:
                self.aliases[alias] = source_id
        for key in keys:
            self.aliases[key] = source_id

        content_hash = digest(paper.abstract or "")
        previous = self.sources.get(source_id)
        previous_providers = () if previous is None else previous.providers
        providers = set(previous_providers) | {paper.provider}
        # Keep the most complete byline intact, preserving the original order on ties.
        authors = max([self.sources[key].authors for key in existing] + [paper.authors], key=len)
        for reference in merged:
            providers.update(self.sources[reference].providers)
        self.sources[source_id] = Source(
            source_id=source_id,
            title=previous.title if previous else paper.title,
            authors=authors,
            canonical_url=HttpUrl(url if doi or previous is None else str(previous.canonical_url)),
            doi=doi or (previous.doi if previous else None),
            arxiv_id=arxiv_id or (previous.arxiv_id if previous else None),
            published_at=paper.published_at or (previous.published_at if previous else None),
            cited_by_count=paper.cited_by_count
            if paper.cited_by_count is not None
            else (previous.cited_by_count if previous else None),
            citation_count_retrieved_at=datetime.now(UTC)
            if paper.cited_by_count is not None
            else (previous.citation_count_retrieved_at if previous else None),
            retrieved_at=previous.retrieved_at if previous else datetime.now(UTC),
            content_hash=previous.content_hash if previous else content_hash,
            source_type="paper",
            work_id=source_id,
            providers=tuple(sorted(providers)),
        )
        for other, work in self.work_by_source.items():
            if work in merged:
                self.work_by_source[other] = source_id
                self.sources[other] = self.sources[other].model_copy(update={"work_id": source_id})
        self.work_by_source[source_id] = source_id
        if not paper.abstract:
            return None
        origin = abstract_url(HttpUrl(url), arxiv_id, version)
        snapshot_id = paper_snapshot_id(source_id, content_hash, paper.provider, version, origin)
        self.snapshots.setdefault(
            snapshot_id,
            Snapshot(
                snapshot_id=snapshot_id,
                source_id=source_id,
                content_hash=content_hash,
                text=paper.abstract,
                provider=paper.provider,
                version=version,
                origin_url=origin,
            ),
        )
        excerpt = paper.abstract[:1800].rstrip()
        evidence_id = span_evidence_id(snapshot_id, 0, len(excerpt))
        self.evidence.setdefault(
            evidence_id,
            Evidence(
                evidence_id=evidence_id,
                source_id=source_id,
                snapshot_id=snapshot_id,
                exact_span=excerpt,
                locator=Locator(start=0, end=len(excerpt)),
                scope="abstract",
                task_id=task_id,
            ),
        )
        return evidence_id

    def independent(self, evidence_ids: tuple[str, ...]) -> tuple[Evidence, ...]:
        best: dict[str, Evidence] = {}
        for key in evidence_ids:
            if not self.verifies(key):
                continue
            item = self.evidence[key]
            group = self.work_by_source.get(item.source_id, item.source_id)
            # A PDF is one independent work but may support several separate claims.
            if item.locator.page is not None:
                group = item.evidence_id
            previous = best.get(group)
            if previous is None or len(item.exact_span) > len(previous.exact_span):
                best[group] = item
        return tuple(best.values())

    def leads(self) -> tuple[Source, ...]:
        cited_works = {
            self.work_by_source.get(item.source_id, item.source_id)
            for item in self.evidence.values()
            if self.verifies(item.evidence_id)
        }
        return tuple(
            source
            for source in self.sources.values()
            if source.source_type == "paper"
            and source.work_id == source.source_id
            and source.work_id not in cited_works
        )

    def citation_source(self, evidence_id: str) -> Source:
        """Bind a verified quotation to its own edition without mutating the work."""
        row = self.evidence[evidence_id]
        source = self.sources[row.source_id]
        if row.scope != "abstract" or source.source_type != "paper":
            return source
        if not self.verifies(evidence_id) or source.canonical_url is None:
            raise ValueError("摘要快照或引用定位不一致")
        snap = self.snapshots[row.snapshot_id]
        # Pre-binding archives retain only the work metadata and snapshot version.
        origin = snap.origin_url or abstract_url(
            source.canonical_url, source.arxiv_id, snap.version
        )
        update: dict[str, object] = {"canonical_url": origin, "content_hash": snap.content_hash}
        if identifier := arxiv_parts(str(origin))[0]:
            update["arxiv_id"] = identifier
        return source.model_copy(update=update)

    def verifies(self, evidence_id: str) -> bool:
        evidence = self.evidence.get(evidence_id)
        if evidence is None:
            return False
        snapshot = self.snapshots.get(evidence.snapshot_id)
        source = self.sources.get(evidence.source_id)
        if not snapshot or not source:
            return False
        start, end = evidence.locator.start, evidence.locator.end
        if (
            evidence.evidence_id != evidence_id
            or evidence.snapshot_id != snapshot.snapshot_id
            or evidence.source_id != source.source_id
            or evidence_id != span_evidence_id(snapshot.snapshot_id, start, end)
            or (
                snapshot.origin_url is not None
                and (
                    evidence.scope != "abstract"
                    or not snapshot.provider
                    or source.source_type != "paper"
                )
            )
        ):
            return False
        if source.library_id or evidence.locator.page is not None:
            if (
                not source.library_id
                or source.source_type != "paper"
                or evidence.scope != "full_text"
                or source.source_id != pdf_source_id(source.library_id, source.content_hash)
                or snapshot.version
                != pdf_version(evidence.locator.page, evidence.locator.table_index)
            ):
                return False
        if source.source_type == "paper":
            if snapshot.snapshot_id != paper_snapshot_id(
                snapshot.source_id,
                snapshot.content_hash,
                snapshot.provider,
                snapshot.version,
                snapshot.origin_url,
            ):
                return False
        elif source.content_hash != snapshot.content_hash:
            return False
        return (
            snapshot.source_id == source.source_id
            and snapshot.content_hash == digest(snapshot.text)
            and 0 <= start < end <= len(snapshot.text)
            and snapshot.text[start:end] == evidence.exact_span
        )


def pdf_source_id(paper_id: str, file_hash: str) -> str:
    return f"src-{digest(f'pdf:{paper_id}:{file_hash}')[:16]}"


def canonical_url(value: str) -> str:
    parsed = urlsplit(value)
    query = urlencode(
        sorted(
            (key, item)
            for key, item in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_") and key.casefold() not in {"fbclid", "gclid"}
        )
    )
    return urlunsplit((parsed.scheme, parsed.netloc.casefold(), parsed.path, query, ""))


def abstract_url(url: HttpUrl, arxiv_id: str | None, version: str | None) -> HttpUrl:
    """Never take a version suffix from a mutable work URL."""
    base, _ = arxiv_parts(arxiv_id)
    linked, _ = arxiv_parts(str(url))
    doi = normalize_doi(str(url))
    if doi and doi.startswith("10.48550/arxiv."):
        linked, _ = arxiv_parts(doi.removeprefix("10.48550/arxiv."))
    suffix = version.lower() if version and re.fullmatch(r"v[1-9][0-9]{0,5}", version, re.I) else ""
    # A journal URL remains the observed source when no preprint edition was recorded.
    arxiv_host = url.host in ("arxiv.org", "www.arxiv.org", "export.arxiv.org")
    identifier = (base or linked) if suffix or arxiv_host else linked
    if identifier and identifier.isascii() and len(identifier) <= 80:
        return HttpUrl(f"https://arxiv.org/abs/{identifier}{suffix}")
    return url


def paper_snapshot_id(
    source_id: str,
    content_hash: str,
    provider: str | None,
    version: str | None,
    origin_url: HttpUrl | None = None,
) -> str:
    payload = f"{source_id}:{content_hash}:{provider}:{version}"
    if origin_url is not None:
        payload = f"abstract-v2:{payload}:{origin_url}"
    return f"snap-{digest(payload)[:16]}"
