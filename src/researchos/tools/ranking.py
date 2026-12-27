"""Sparse scoring and rank fusion. Callers control tokenization, ties and cutoffs."""

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence


class BM25:
    """Append rows during indexing, then share the index across search workers."""

    def __init__(self) -> None:
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self._lengths: list[int] = []
        self._total = 0

    def add(self, tokens: Iterable[str]) -> int:
        """Return the zero-based row number, even for an empty token stream."""
        counts = Counter(tokens)
        row = len(self._lengths)
        length = counts.total()
        self._lengths.append(length)
        self._total += length
        for word, freq in counts.items():
            self.postings[word].append((row, freq))
        return row

    @property
    def average(self) -> float:
        return self._total / max(1, len(self._lengths))

    def search(self, words: Sequence[str], *, require_all: bool = False) -> dict[int, float]:
        scores, _ = self.search_with_matches(words, require_all=require_all)
        return scores

    def search_with_matches(
        self,
        words: Sequence[str],
        *,
        require_all: bool = False,
        check: Callable[[], None] | None = None,
    ) -> tuple[dict[int, float], dict[int, list[str]]]:
        """Use the PDF index's k1=1.2, b=0.75 and positive log1p IDF."""
        scores: dict[int, float] = defaultdict(float)
        matched: dict[int, list[str]] = defaultdict(list)
        unique = dict.fromkeys(words)
        average = self.average
        for word in unique:
            if check:
                check()
            postings = self.postings.get(word, ())
            if require_all and not postings:
                return {}, {}
            idf = math.log1p((len(self._lengths) - len(postings) + 0.5) / (len(postings) + 0.5))
            for i, freq in postings:
                norm = 1.2 * (0.25 + 0.75 * self._lengths[i] / average)
                scores[i] += idf * freq * 2.2 / (freq + norm)
                matched[i].append(word)
        if require_all:
            matched = {i: terms for i, terms in matched.items() if len(terms) == len(unique)}
            scores = {i: scores[i] for i in matched}
        return dict(scores), dict(matched)


def rrf(rankings: Sequence[Sequence[str]], *, k: int = 60) -> dict[str, float]:
    """Fuse one-based rank positions. Repeated IDs consume one slot per list."""
    if k < 0:
        raise ValueError("RRF 的 k 不能为负数")
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(dict.fromkeys(ranking), 1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return scores
