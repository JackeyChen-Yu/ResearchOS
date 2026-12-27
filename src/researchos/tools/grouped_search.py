"""Group identical neural inputs within a single frozen-paper graph execution."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock

from researchos.contracts import SearchArgs
from researchos.tools.hybrid import query_inputs
from researchos.tools.local import PAPER_LIMIT, LocalCorpus, RankedSearch


@dataclass
class _Entry:
    lock: Lock = field(default_factory=Lock)
    result: RankedSearch | None = None


def _take(full: RankedSearch, limit: int, *, reused: bool) -> RankedSearch:
    # K is applied only after scoring the full channel union. The task retains
    # its own return limit, matched words and ordered hits, never its peer's K.
    ranking = full.ranking
    channels = ranking.channels
    assert channels
    rerank = ranking.rerank
    if reused:
        channels = channels.model_copy(update={"encoded_passages": 0, "encoded_queries": 0})
        if rerank:
            rerank = rerank.model_copy(update={"pairs": 0, "duration_ms": 0.0})
    return RankedSearch(
        hits=full.hits[:limit],
        ranking=ranking.model_copy(
            update={
                "returned_ids": ranking.candidate_ids[:limit],
                "limit": limit,
                "channels": channels,
                "rerank": rerank,
                "reused": reused,
            }
        ),
    )


class FrozenSearches:
    """One graph, one immutable passage index. At most one slot per local tool call."""

    def __init__(self, corpus: LocalCorpus) -> None:
        if (
            corpus.pdf_index is not None
            or not corpus.is_paper
            or corpus.index is None
            or corpus.index.mode not in ("embedding", "rrf", "rerank")
        ):
            raise ValueError("仅支持冻结段落的本机神经检索")
        self._corpus = corpus
        self._guard = Lock()
        self._entries: dict[tuple[str, str], _Entry] = {}

    def search(self, query: SearchArgs, check: Callable[[], None]) -> RankedSearch:
        """Non-persistent probes have no operation or trace to commit."""
        with self.pending(query, check) as ranked:
            return ranked

    @contextmanager
    def pending(self, query: SearchArgs, check: Callable[[], None]) -> Iterator[RankedSearch]:
        """Share the computation only after the caller saves its result and trace."""
        # For frozen passages the dense text is the exact space-joined tuple
        # of canonical sparse tokens. Match mode also controls the dense pool.
        _, text = query_inputs(query, pdf=False)
        key = (query.match, text)
        with self._guard:
            entry = self._entries.setdefault(key, _Entry())
        while not entry.lock.acquire(timeout=0.1):
            check()
        try:
            check()
            full = entry.result
            if full is None:
                full = self._corpus.search_ranked(
                    query.model_copy(update={"limit": PAPER_LIMIT}), check=check
                )
                check()
            yield _take(full, min(PAPER_LIMIT, query.limit), reused=entry.result is not None)
            # An exception in either write skips publication and lets a peer retry.
            entry.result = full
        finally:
            entry.lock.release()
