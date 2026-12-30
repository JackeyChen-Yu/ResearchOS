"""Expose only the ranks of displayed PDF spans, without searching or scoring again."""

from fastapi import HTTPException

from researchos.tools.local import RankedSearch
from researchos.tools.pdf_index import PDFIndex


def _check(aligned: bool) -> None:
    if not aligned:
        raise HTTPException(500, "本机查找的排名与片段不一致，请重新查找")


def _positions(keys: tuple[str, ...]) -> dict[str, int]:
    positions = {key: i for i, key in enumerate(keys, 1)}
    _check(len(positions) == len(keys))
    return positions


def explain_search(result: RankedSearch, index: PDFIndex) -> dict[str, object]:
    ranking = result.ranking
    channels, rerank = ranking.channels, ranking.rerank
    coverage = len(index.versions) > 1
    pool = set(ranking.candidate_ids)
    _check(
        ranking.method != "lexical"
        and len(pool) == len(ranking.candidate_ids)
        and ranking.returned_ids == ranking.candidate_ids[: ranking.limit]
        and len(ranking.returned_ids) == len(result.hits)
        and (ranking.method == "rerank") == (rerank is not None)
    )
    # The original PDFIndex records the full BM25 pool, without a Channels object.
    dense = ranking.method in ("embedding", "rrf", "rerank")
    fused = ranking.method in ("rrf", "rerank")
    bm25 = _positions(channels.bm25) if channels else {}
    embedding = _positions(channels.embedding) if channels else {}
    before = _positions(rerank.before_ids) if rerank else {}
    if channels:
        _check(
            bm25.keys() | embedding.keys() == pool
            and (dense or not embedding)
            and (ranking.method != "embedding" or not bm25)
            and fused == (channels.rrf_k is not None)
        )
    else:
        _check(not dense)
    if rerank:
        _check(before.keys() == pool and rerank.pairs == len(pool))
    bm25_pool = len(bm25) if channels else len(pool)

    # Join by stable span identity, not page or text. Different windows can
    # share a page and different papers can contain the same excerpt.
    returned = set(ranking.returned_ids)
    spans = (
        {p.evidence_id: p for p in index.passages if p.evidence_id in returned} if returned else {}
    )
    _check(spans.keys() == returned)
    hits = []
    for display, (key, hit) in enumerate(zip(ranking.returned_ids, result.hits, strict=True), 1):
        span = spans[key]
        # Hit strips boundary whitespace through Contract. A PDF heading can
        # end in a non-breaking space. Preserve the original indexed window
        # and its fingerprint while comparing the displayed heading.
        heading = span.section.strip() if span.section is not None else None
        _check(
            span.doc == hit.document
            and span.start == hit.start
            and span.end == hit.end
            and heading == hit.section
            and (not coverage or hit.relevance_rank is not None)
        )
        pdf = span.doc.pdf
        assert pdf is not None
        relevance = hit.relevance_rank or display
        hits.append(
            {
                "paper_id": pdf.paper_id,
                "sha256": pdf.sha256,
                "title": span.doc.title,
                "page": pdf.page,
                "section": hit.section,
                "start": span.start,
                "end": span.end,
                "excerpt": span.doc.text[span.start : span.end],
                "matched_terms": hit.matched_terms,
                "ranks": {
                    "display": display,
                    "relevance": relevance,
                    "bm25": bm25.get(key) if channels else relevance,
                    "embedding": embedding.get(key),
                    # Input order already includes the RRF paper coverage adjustment.
                    "before_rerank": before.get(key),
                },
            }
        )
    return {
        "ranking": {
            "method": ranking.method,
            "pool": len(pool),
            "limit": ranking.limit,
            "bm25_pool": None if ranking.method == "embedding" else bm25_pool,
            "embedding_pool": len(embedding) if dense else None,
            "shared_pool": len(bm25.keys() & embedding.keys()) if fused else None,
            "rrf_k": channels.rrf_k if channels else None,
            "rerank_ms": rerank.duration_ms if rerank else None,
            "coverage": coverage,
        },
        "hits": hits,
    }
