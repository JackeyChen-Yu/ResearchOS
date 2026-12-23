from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import HttpUrl, TypeAdapter

from researchos.contracts import Evidence, Locator, Paper, Snapshot, Source
from researchos.tools.local import Fixture
from researchos.tools.papers import arxiv_parts, normalize_doi


def digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def frozen_paper_source_id(document: Fixture) -> str:
    return f"src-{digest(f'{document.canonical_url}:{document.id}')[:16]}"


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
        evidence_id = f"ev-{digest(snapshot_id + ':0:' + str(len(document.text)))[:16]}"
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
        snapshot_id = paper_snapshot_id(source_id, content_hash, paper.provider, version)
        self.snapshots.setdefault(
            snapshot_id,
            Snapshot(
                snapshot_id=snapshot_id,
                source_id=source_id,
                content_hash=content_hash,
                text=paper.abstract,
                provider=paper.provider,
                version=version,
            ),
        )
        excerpt = paper.abstract[:1800].rstrip()
        evidence_id = f"ev-{digest(f'{snapshot_id}:0:{len(excerpt)}')[:16]}"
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

    def verifies(self, evidence_id: str) -> bool:
        evidence = self.evidence.get(evidence_id)
        if evidence is None:
            return False
        snapshot = self.snapshots.get(evidence.snapshot_id)
        source = self.sources.get(evidence.source_id)
        if not snapshot or not source:
            return False
        start, end = evidence.locator.start, evidence.locator.end
        if source.source_type == "paper":
            if snapshot.snapshot_id != paper_snapshot_id(
                snapshot.source_id, snapshot.content_hash, snapshot.provider, snapshot.version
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


def paper_snapshot_id(
    source_id: str, content_hash: str, provider: str | None, version: str | None
) -> str:
    return f"snap-{digest(f'{source_id}:{content_hash}:{provider}:{version}')[:16]}"
