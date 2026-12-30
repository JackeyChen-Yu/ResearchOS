import re
from collections.abc import Callable
from copy import copy
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Self, TypedDict, Unpack

from pydantic import Field, TypeAdapter, model_validator

from researchos.contracts import Contract, LibraryID, Retriever, SearchArgs, SerializedURL

if TYPE_CHECKING:
    from researchos.tools.embedding import Encoder
    from researchos.tools.hybrid import HybridIndex
    from researchos.tools.reranker import Reranker

TOKEN = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]*|[\u3400-\u9fff]+")
PAPER_LIMIT = 5


class StudyTargets(TypedDict, total=False):
    """PDF coverage flags shared by BM25 and the neural retrieval modes."""

    native_targets: bool
    balanced_targets: bool
    explicit_targets: bool
    combined_targets: bool
    scoped_targets: bool
    mechanism_targets: bool


class PDFPage(Contract):
    paper_id: LibraryID
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page: int = Field(ge=1)
    total: int = Field(ge=1)
    table_index: int | None = Field(None, ge=1, exclude_if=lambda value: value is None)
    native_table_text: bool = Field(False, exclude_if=lambda value: not value)


class Fixture(Contract):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    title: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=50_000)
    tags: tuple[str, ...]
    source_type: Literal["fictitious", "paper"] = "fictitious"
    canonical_url: SerializedURL | None = Field(None, exclude_if=lambda value: value is None)
    pdf: PDFPage | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def check_source(self) -> "Fixture":
        if self.pdf:
            if self.source_type != "paper" or self.pdf.page > self.pdf.total:
                raise ValueError("无效的 PDF 页码或来源")
            return self
        if len(self.text) > 4000:
            raise ValueError("非 PDF 段落超过长度上限")
        if (self.source_type == "paper") != (self.canonical_url is not None):
            raise ValueError("真实论文段落需要来源 URL")
        return self


class Hit(Contract):
    document: Fixture
    matched_terms: tuple[str, ...]
    score: int
    start: int = 0
    end: int | None = None
    section: str | None = None
    relevance_rank: int | None = Field(default=None, ge=1, exclude_if=lambda rank: rank is None)


type CandidateID = Annotated[str, Field(pattern=r"^ev-[0-9a-f]{16}$")]


class Channels(Contract):
    """Ranked inputs before fusion and cross-paper coverage. No text or vectors."""

    bm25: tuple[CandidateID, ...]
    embedding: tuple[CandidateID, ...]
    depth: int
    rrf_k: int | None
    encoded_passages: int = Field(ge=0)
    encoded_queries: int = Field(ge=0)


class RerankStep(Contract):
    before_ids: tuple[CandidateID, ...]
    duration_ms: float = Field(ge=0, allow_inf_nan=False)
    pairs: int = Field(ge=0)


class Ranking(Contract):
    """Final search order after matching and before truncation. No document contents."""

    method: Literal["lexical", "pdf_bm25", "bm25", "embedding", "rrf", "rerank"]
    rerank: RerankStep | None = Field(None, exclude_if=lambda value: value is None)
    reused: bool = Field(False, exclude_if=lambda value: not value)
    channels: Channels | None = Field(None, exclude_if=lambda value: value is None)
    candidate_ids: tuple[CandidateID, ...]
    returned_ids: tuple[CandidateID, ...]
    relevance_ranks: tuple[int, ...] = Field(default=(), exclude_if=lambda ranks: not ranks)
    limit: int = Field(ge=1, le=10)

    @model_validator(mode="after")
    def verify_pool(self) -> Self:
        if self.reused and (
            self.method not in ("embedding", "rrf", "rerank")
            or self.channels is None
            or self.channels.encoded_queries
            or self.channels.encoded_passages
            or self.relevance_ranks
            or self.returned_ids != self.candidate_ids[: self.limit]
            or (self.rerank and self.rerank.duration_ms)
        ):
            raise ValueError("复用检索的通道、开销或返回结果不一致")
        if self.relevance_ranks and (
            len(self.relevance_ranks) != len(self.returned_ids)
            or min(self.relevance_ranks) < 1
            or max(self.relevance_ranks) > len(self.candidate_ids)
            or len(set(self.relevance_ranks)) != len(self.relevance_ranks)
            or self.returned_ids != self.candidate_ids[: self.limit]
        ):
            raise ValueError("覆盖调整前的名次与返回结果不一致")
        if self.method != "rerank":
            if self.rerank is not None:
                raise ValueError("未启用重排，不能写入重排记录")
            return self
        if self.channels is None or self.rerank is None:
            raise ValueError("缺少重排通道记录")
        pool = set(self.channels.embedding) | set(self.channels.bm25)
        if (
            self.rerank.pairs != (0 if self.reused else len(pool))
            or len(self.candidate_ids) != len(pool)
            or len(self.rerank.before_ids) != len(pool)
            or set(self.candidate_ids) != pool
            or set(self.rerank.before_ids) != pool
            or self.returned_ids != self.candidate_ids[: self.limit]
        ):
            raise ValueError("重排前后候选集合或返回上限不一致")
        return self


class RankedSearch(Contract):
    hits: tuple[Hit, ...]
    ranking: Ranking
    search_ms: float | None = Field(None, ge=0)

    @model_validator(mode="after")
    def aligned_ranks(self) -> Self:
        if self.ranking.relevance_ranks or any(h.relevance_rank is not None for h in self.hits):
            if self.ranking.relevance_ranks != tuple(h.relevance_rank for h in self.hits):
                raise ValueError("命中片段与候选记录的原始名次不一致")
            from researchos.evidence.ledger import pdf_page_identity, span_evidence_id

            for hit, expected in zip(self.hits, self.ranking.returned_ids, strict=True):
                end = hit.end if hit.end is not None else len(hit.document.text)
                snapshot = pdf_page_identity(hit.document)[2]
                if (
                    not 0 <= hit.start < end <= len(hit.document.text)
                    or span_evidence_id(snapshot, hit.start, end) != expected
                ):
                    raise ValueError("候选 ID 与 PDF 快照或页内区间不一致")
        return self


def default_corpus() -> Path:
    package = Path(__file__).resolve().parents[1]
    included = package / "data" / "synthetic" / "corpus.json"
    if included.is_file():
        return included
    return package.parents[1] / "fixtures" / "synthetic" / "corpus.json"


def retrieval_models(
    mode: Retriever, model_dir: Path | None, reranker_dir: Path | None
) -> tuple["Encoder | None", "Reranker | None"]:
    """Check pinned local weights before a run can send a request. No downloads."""
    from researchos.tools.embedding import local_encoder
    from researchos.tools.reranker import local_reranker

    encoder = local_encoder(model_dir) if mode in ("embedding", "rrf", "rerank") else None
    ranker = local_reranker(reranker_dir) if mode == "rerank" else None
    return encoder, ranker


class LocalCorpus:
    def __init__(
        self, documents: list[Fixture], *, check: Callable[[], None] | None = None
    ) -> None:
        from researchos.tools.pdf_index import PDFIndex

        # Keep the same order when table excerpts are restored from a run checkpoint.
        tables = tuple(doc for doc in documents if doc.pdf and doc.pdf.table_index is not None)
        self.pdf_tables = tables
        self.documents = (
            (*[doc for doc in documents if not doc.pdf or doc.pdf.table_index is None], *tables)
            if tables
            else tuple(documents)
        )
        self.is_paper = bool(documents) and all(doc.source_type == "paper" for doc in documents)
        self.pdf_index = (
            PDFIndex(self.documents, check=check) if any(d.pdf for d in self.documents) else None
        )
        self.index: HybridIndex | None = None
        if len({document.id for document in documents}) != len(documents):
            raise ValueError("语料中有重复的文档 ID")

    def fingerprint(self) -> str:
        """Stable hash used by live manifests and post-run corpus checks."""
        data = "\n".join(
            doc.model_dump_json() for doc in sorted(self.documents, key=lambda doc: doc.id)
        )
        return sha256(data.encode()).hexdigest()

    def pdf_index_fingerprint(self) -> str:
        """Bind every cleaned page and the exact order and boundaries of its search windows."""
        if not self.pdf_index:
            raise ValueError("缺少 PDF 索引")
        result = sha256()
        for doc in self.documents:
            result.update(doc.model_dump_json().encode())
            result.update(b"\n")
        for span in self.pdf_index.passages:
            result.update(
                f"{span.evidence_id}:{span.start}:{span.end}:{span.section or ''}\n".encode()
            )
        return result.hexdigest()

    @classmethod
    def load(cls, path: Path) -> "LocalCorpus":
        return cls(TypeAdapter(list[Fixture]).validate_json(path.read_bytes()))

    def with_retrieval(
        self,
        mode: Retriever,
        model_dir: Path | None = None,
        reranker_dir: Path | None = None,
        *,
        study: bool = False,
    ) -> Self:
        """Each run owns its vectors, while the immutable source index can be shared."""
        from researchos.tools.hybrid import HybridIndex

        if mode == "baseline" and self.index is None:
            return self
        if not self.is_paper:
            raise ValueError("可选检索只支持论文段落与全文 PDF")
        result = copy(self)
        result.index = None
        if mode != "baseline" and not (mode == "bm25" and self.pdf_index):
            encoder, ranker = retrieval_models(mode, model_dir, reranker_dir)
            result.index = HybridIndex(
                self.documents, self.pdf_index, mode, encoder, ranker, study=study
            )
        return result

    def search(self, query: SearchArgs) -> tuple[Hit, ...]:
        if self.index:
            return self.index.search(query).hits
        if self.pdf_index:
            return self.pdf_index.search(query)
        if self.is_paper:
            return self.search_passages(query)
        terms = tuple(sorted(set(query.signature[1])))
        hits: list[Hit] = []
        for document in self.documents:
            tags = {tag.casefold() for tag in document.tags}
            words = set(TOKEN.findall(f"{document.title} {document.text}".casefold()))
            if query.match == "all":
                matches = tuple(term for term in terms if term in tags)
                if len(matches) != len(terms):
                    continue
            else:
                matches = tuple(term for term in terms if term in tags or term in words)
                if not matches:
                    continue
            score = sum(2 if term in tags else 1 for term in matches)
            hits.append(Hit(document=document, matched_terms=matches, score=score))
        return tuple(sorted(hits, key=lambda hit: (-hit.score, hit.document.id))[: query.limit])

    def search_passages(self, query: SearchArgs) -> tuple[Hit, ...]:
        if self.index:
            return self.index.search(query).hits
        return tuple(self._passage_candidates(query)[: min(query.limit, PAPER_LIMIT)])

    def search_ranked(
        self,
        query: SearchArgs,
        *,
        check: Callable[[], None] | None = None,
        paper_ids: tuple[str, ...] | None = None,
        study_goal: str = "",
        focus_goal: str = "",
        procedure_goal: str = "",
        **targets: Unpack[StudyTargets],
    ) -> RankedSearch:
        """Retrieve once, retaining only opaque IDs for candidates outside the return limit."""
        from researchos.evidence.ledger import passage_evidence_id

        if self.index:
            return self.index.search(
                query,
                check,
                paper_ids=paper_ids,
                study_goal=study_goal,
                focus_goal=focus_goal,
                procedure_goal=procedure_goal,
                **targets,
            )
        if paper_ids is not None and (
            not self.pdf_index
            or not paper_ids
            or not set(paper_ids) <= self.pdf_index.versions.keys()
        ):
            raise ValueError("检索范围包含未选中的论文")
        if self.pdf_index:
            return self.pdf_index.search_ranked(
                query,
                check=check,
                paper_ids=paper_ids,
                study_goal=study_goal,
                focus_goal=focus_goal,
                procedure_goal=procedure_goal,
                **targets,
            )
        if not self.is_paper:
            raise ValueError("候选诊断仅支持论文语料")
        candidates = self._passage_candidates(query)
        limit = min(query.limit, PAPER_LIMIT)
        ids = tuple(passage_evidence_id(hit.document) for hit in candidates)
        return RankedSearch(
            hits=tuple(candidates[:limit]),
            ranking=Ranking(
                method="lexical", candidate_ids=ids, returned_ids=ids[:limit], limit=limit
            ),
        )

    def _passage_candidates(self, query: SearchArgs) -> list[Hit]:
        terms = tuple(dict.fromkeys(TOKEN.findall(" ".join(query.terms).casefold())))[:12]
        hits: list[Hit] = []
        for doc in self.documents:
            words = set(TOKEN.findall(f"{doc.title} {doc.text}".casefold()))
            matches = tuple(sorted(term for term in terms if term in words))
            if not matches or (query.match == "all" and len(matches) != len(terms)):
                continue
            hits.append(Hit(document=doc, matched_terms=matches, score=len(matches)))
        hits.sort(key=lambda hit: (-hit.score, hit.document.id))
        return hits
