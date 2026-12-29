"""Local retrieval for frozen passages and PDF spans. No labels or external services."""

import math
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from time import perf_counter
from typing import Literal

from researchos.contracts import Request, Retriever, SearchArgs
from researchos.evidence.ledger import passage_evidence_id
from researchos.tools import embedding
from researchos.tools.embedding import MODEL_ID, EmbeddingError, Encoder
from researchos.tools.local import (
    PAPER_LIMIT,
    TOKEN,
    Channels,
    Fixture,
    Hit,
    RankedSearch,
    Ranking,
    RerankStep,
)
from researchos.tools.pdf_index import Passage, PDFIndex, cover_papers, query_terms
from researchos.tools.ranking import BM25, rrf
from researchos.tools.reranker import MODEL_ID as RERANK_ID
from researchos.tools.reranker import Reranker, pair_scores

DEPTH = 32
RRF_K = 60


def query_inputs(query: SearchArgs, *, pdf: bool) -> tuple[tuple[str, ...], str]:
    """Return the sparse terms and the exact text for E5 and the cross-encoder."""
    text = " ".join(query.terms)
    if pdf:
        return query_terms(text), text
    words = tuple(dict.fromkeys(TOKEN.findall(text.casefold())))[:12]
    return words, " ".join(words)


def query_signature(request: Request, query: SearchArgs) -> tuple[str, tuple[str, ...]]:
    """Compare planned queries, leaving persisted SearchArgs and per-call cache keys intact."""
    if request.retrieval in ("baseline", "bm25"):
        if request.library_ids:
            # Reordering can change both the 48-term cutoff and floating-point BM25 sums.
            return query.match, query_terms(" ".join(query.terms))
        return query.signature
    # Equal dense inputs imply equal sparse terms in both corpora. Match still
    # matters because 'all' also restricts which passages can be scored.
    _, dense_text = query_inputs(query, pdf=bool(request.library_ids))
    return query.match, (dense_text,)


def profile(mode: Retriever) -> dict[str, object]:
    """Pin the on-disk identity without exposing a machine's model path."""
    return {
        "mode": mode,
        "version": 1,
        "channel_depth": DEPTH if mode != "baseline" else None,
        "embedding": MODEL_ID if mode in ("embedding", "rrf", "rerank") else None,
        "rrf_k": RRF_K if mode in ("rrf", "rerank") else None,
        **({"reranker": RERANK_ID} if mode == "rerank" else {}),
    }


def unit(vector: tuple[float, ...]) -> tuple[float, ...]:
    length = math.hypot(*vector)
    if not length or not math.isfinite(length):
        raise EmbeddingError("本机编码器返回无效向量")
    return tuple(x / length for x in vector)


@dataclass
class PassageVectors:
    lock: Lock = field(default_factory=Lock)
    rows: tuple[tuple[float, ...], ...] | None = None

    @contextmanager
    def acquire(self, check: Callable[[], None] | None) -> Iterator[None]:
        # An abandoned preview or a timed-out worker must not wait for an entire
        # paper to finish encoding on another thread.
        while not self.lock.acquire(timeout=0.1 if check else -1):
            if check:
                check()
        try:
            if check:
                check()
            yield
        finally:
            self.lock.release()


class HybridIndex:
    def __init__(
        self,
        documents: Sequence[Fixture],
        pdf: PDFIndex | None,
        mode: Literal["bm25", "embedding", "rrf", "rerank"],
        encoder: Encoder | None,
        ranker: Reranker | None = None,
    ):
        self.mode = mode
        self.pdf = pdf
        self.encoder = encoder
        self.ranker = ranker
        if mode == "rerank" and (ranker is None or encoder is None):
            raise EmbeddingError("重排序需要本机 E5 和 Cross-Encoder")
        self.vectors = PassageVectors()
        self.sparse = pdf.bm25 if pdf else BM25()
        self.rows: list[Passage] = []
        if pdf:
            self.rows = pdf.passages
        else:
            # Same title, tokenization and tie-break as the legacy passage scorer.
            for doc in sorted(documents, key=lambda item: item.id):
                words = TOKEN.findall(f"{doc.title} {doc.text}".casefold())
                self.sparse.add(words)
                self.rows.append(
                    Passage(doc, 0, len(doc.text), None, len(words), passage_evidence_id(doc))
                )
        self.ids = [p.evidence_id for p in self.rows]
        self.positions = {key: i for i, key in enumerate(self.ids)}
        if len(self.positions) != len(self.rows):
            raise ValueError("检索语料含有重复证据 ID")

    def _text(self, row: Passage) -> str:
        if self.pdf:
            return row.doc.text[row.start : row.end]
        return f"{row.doc.title} {row.doc.text}"

    def _query_vector(
        self,
        text: str,
        matrix: tuple[tuple[float, ...], ...],
        check: Callable[[], None] | None,
    ) -> tuple[float, ...]:
        assert self.encoder is not None
        if check:
            check()
        query = self.encoder.encode([text], query=True)
        if check:
            check()
        if len(query) != 1 or any(len(row) != len(query[0]) for row in matrix):
            raise EmbeddingError("查询与段落向量维度不一致")
        return unit(query[0])

    def _dense(
        self, text: str, allowed: set[int] | None, check: Callable[[], None] | None
    ) -> tuple[dict[int, float], int]:
        assert self.encoder is not None
        built = 0
        q = None
        with self.vectors.acquire(check):
            matrix = self.vectors.rows
            if matrix is None:
                texts = [self._text(p) for p in self.rows]
                # Length buckets avoid wasting padding. Publish only a complete index.
                order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
                vectors: list[tuple[float, ...]] = [()] * len(texts)
                for offset in range(0, len(order), embedding.BATCH):
                    if check:
                        check()
                    batch = order[offset : offset + embedding.BATCH]
                    rows = self.encoder.encode([texts[i] for i in batch], query=False)
                    if len(rows) != len(batch):
                        raise EmbeddingError("段落向量数量错误")
                    for i, row in zip(batch, rows, strict=True):
                        vectors[i] = unit(row)
                # Validate against the first query before publishing to waiting readers.
                matrix = tuple(vectors)
                q = self._query_vector(text, matrix, check)
                self.vectors.rows = matrix
                built = len(texts)
        if q is None:
            q = self._query_vector(text, matrix, check)
        scores = {
            i: math.sumprod(row, q)
            for i, row in enumerate(matrix)
            if allowed is None or i in allowed
        }
        return scores, built

    def _channel(self, scores: dict[int, float]) -> tuple[str, ...]:
        order = sorted(scores, key=lambda i: (-scores[i], i))
        if self.pdf and len(order) > DEPTH:
            # Avoid removing a small paper from the pool before coverage is applied.
            kept = set(cover_papers(order, self.rows)[:DEPTH])
            order = [i for i in order if i in kept]
        return tuple(self.ids[i] for i in order[:DEPTH])

    def rerank_candidates(
        self,
        order: list[int],
        dense_text: str,
        ranker: Reranker,
        check: Callable[[], None] | None = None,
    ) -> tuple[dict[str, float], RerankStep]:
        """Score the given RRF positions once and reorder them in place, before PDF coverage."""
        displayed = cover_papers(order, self.rows) if self.pdf else order
        before = tuple(self.ids[i] for i in displayed)
        start = perf_counter()
        values = pair_scores(
            ranker, dense_text, [self._text(self.rows[i]) for i in displayed], check
        )
        scores = dict(zip(before, values, strict=True))
        # Break ties on unpromoted RRF. Apply paper coverage only to the display order.
        order.sort(key=lambda i: -scores[self.ids[i]])
        return scores, RerankStep(
            before_ids=before,
            pairs=len(before),
            duration_ms=round((perf_counter() - start) * 1000, 3),
        )

    def search(self, query: SearchArgs, check: Callable[[], None] | None = None) -> RankedSearch:
        words, dense_text = query_inputs(query, pdf=self.pdf is not None)
        limit = query.limit if self.pdf else min(query.limit, PAPER_LIMIT)
        strict = query.match == "all"
        if self.mode == "embedding" and not strict:
            sparse: dict[int, float] = {}
            matched: dict[int, list[str]] = {}
        else:
            sparse, matched = self.sparse.search_with_matches(
                words, require_all=strict, check=check if self.pdf else None
            )
        bm = self._channel(sparse) if self.mode != "embedding" else ()
        dense: dict[int, float] = {}
        built = queries = 0
        if self.encoder and self.rows and words and (not strict or sparse):
            # All frozen strategies see exactly the same 12 unique tokens.
            # For PDF questions keep the natural sentence instead of joining CJK bigrams.
            dense, built = self._dense(dense_text, set(sparse) if strict else None, check)
            queries = 1
        vectors = self._channel(dense)
        if self.mode in ("rrf", "rerank"):
            scores = rrf((bm, vectors), k=RRF_K)
        elif self.mode == "embedding":
            scores = {key: dense[self.positions[key]] for key in vectors}
        else:
            scores = {key: sparse[self.positions[key]] for key in bm}
        order = sorted(
            (self.positions[key] for key in scores), key=lambda i: (-scores[self.ids[i]], i)
        )
        rerank = None
        if self.mode == "rerank":
            assert self.ranker
            scores, rerank = self.rerank_candidates(order, dense_text, self.ranker, check)
        ranks = {}
        if self.pdf:
            if len(self.pdf.versions) > 1:
                ranks = {idx: pos for pos, idx in enumerate(order, 1)}
            order = cover_papers(order, self.rows, matched=matched)
        ids = tuple(self.ids[i] for i in order)
        hits = tuple(
            Hit(
                document=p.doc,
                matched_terms=tuple(matched.get(i, ())),
                score=round(scores[p.evidence_id] * 1_000_000),
                relevance_rank=ranks.get(i),
                start=p.start,
                end=p.end if self.pdf else None,
                section=p.section,
            )
            for i in order[:limit]
            for p in (self.rows[i],)
        )
        return RankedSearch(
            hits=hits,
            ranking=Ranking(
                method=self.mode,
                rerank=rerank,
                candidate_ids=ids,
                returned_ids=ids[:limit],
                relevance_ranks=tuple(ranks[i] for i in order[:limit]) if ranks else (),
                limit=limit,
                channels=Channels(
                    bm25=bm,
                    embedding=vectors,
                    depth=DEPTH,
                    rrf_k=RRF_K if self.mode in ("rrf", "rerank") else None,
                    encoded_passages=built,
                    encoded_queries=queries,
                ),
            ),
        )
