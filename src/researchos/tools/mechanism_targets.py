"""Prioritize a mechanism's operation and its local explanation, retaining source offsets."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from unicodedata import normalize

from researchos.tools.table_targets import Window

_REQUEST = re.compile(
    r"\b(?:how|mechanisms?|formulas?|equations?|formulation|define|defined|definition|"
    r"compute[ds]?|derivation|algorithms?|procedures?)\b|如何|怎样|机制|公式|定义|原理|推导|算法"
)
_MEASUREMENT = re.compile(
    r"\b(?:table\s+\w*\d+|accuracy|metrics?|scores?|latency|hyperparameters?)\b"
    r"|表\s*\d|准确率|分数|超参数|实验设置"
)
_EXCLUDED = re.compile(
    r"\b(?:references|related work|prior work|experiments?|results?|ablation|evaluation|"
    r"conclusions?)\b|参考文献|相关工作|实验结果|消融|评测|结论"
)
_ABSTRACT = re.compile(r"\babstract\b|摘要")
_TABLE = re.compile(r"(?m)^\s*(?:table\s+|表\s*)[a-z]?\d+[.:。]")
_EQUATION = re.compile(r"[\w)\]}]\s*(?:=|≜|:=|←|∝)\s*[\w−(∑∫∏\[{]|[∑∫∏]")
_GLOSS = re.compile(
    r"\b(?:where|denotes?|stands? for|represents?|corresponds? to|indexes|is defined as)\b"
    r"|其中|表示|代表|对应于|定义为"
)
_OPERATION = re.compile(
    r"\b(?:is|are|we|then|to)\s+(?:\w+\s+)?(?:comput|obtain|transform|calculat|"
    r"project|deriv|combin|normaliz|predict|aggregat|assign|pass|extract|map|construct|"
    r"generat|convert|estimat|encod|decod|select|appl|determin|updat|fed)\w*\b"
    r"|\b(?:takes? as input|fed (?:to|into)|in implementation)\b"
    r"|(?:通过|根据|利用|输入|采用|再将).{0,30}(?:计算|得到|生成|聚合|变换|映射|选择|确定|更新)"
)
_OVERHEAD = re.compile(r"\b(?:computational complexity|runtime|flops)\b|计算复杂度|计算量")
_GENERIC = frozenset("the in on with from to an for how is are what of and by a".split())


def _flat(raw: str) -> str:
    text = normalize("NFKC", raw).casefold()
    return " ".join(re.sub(r"(?<=[a-z])-[ \t]*\r?\n(?=[a-z])", "", text).split())


@dataclass(frozen=True)
class _Excerpt[T]:
    span: Window[T]
    words: set[str]
    flat: str
    actions: int
    overview: bool


def _overlap[T](left: _Excerpt[T], right: _Excerpt[T]) -> int:
    a, b = left.span, right.span
    if a.owner != b.owner or a.page is None or a.page != b.page or a.start >= b.start:
        return 0
    size = a.start + len(a.text) - b.start
    if not (0 < size < min(len(a.text), len(b.text)) and a.text[-size:] == b.text[:size]):
        return 0
    return size if left.words & right.words else 0


def _explanation(text: str) -> bool:
    formula = _EQUATION.search(text)
    return bool(formula and _GLOSS.search(text, formula.end(), formula.end() + 320))


def mechanism_choices[T](
    goal: str, windows: Sequence[Window[T]], *, deferred: list[T] | None = None
) -> list[T]:
    """Reserve complementary passages for one task and paper.

    Use only matched windows. A continuation must overlap exactly in source
    coordinates and content; it is never copied into the anchor's citation.
    """
    task = _flat(goal)
    if not _REQUEST.search(task) or _MEASUREMENT.search(task):
        return []
    items: list[_Excerpt[T]] = []
    for item in windows:
        words = item.matched - _GENERIC
        if not words or item.structured or _EXCLUDED.search(_flat(item.section)):
            continue
        text = _flat(item.text)
        if _TABLE.search(item.text.casefold()) or _OVERHEAD.search(text):
            continue
        abstract = bool(_ABSTRACT.search(_flat(item.section)) or _ABSTRACT.search(text))
        items.append(_Excerpt(item, words, text, len(_OPERATION.findall(text)), abstract))

    # Consider adjacent source windows even if their retrieval ranks are far apart.
    ordered = sorted(items, key=lambda w: (w.span.owner, w.span.page or 0, w.span.start))
    previous: dict[T, _Excerpt[T]] = {}
    following: dict[T, _Excerpt[T]] = {}
    for left, right in zip(ordered, ordered[1:], strict=False):
        if _overlap(left, right):
            previous[right.span.key] = left
            following[left.span.key] = right

    best: tuple[int, ...] = ()
    anchor = None
    before = None
    for candidate in items:
        prefix = previous.get(candidate.span.key)
        gloss = _explanation(candidate.flat)
        # A formula may end just before the window containing the variable definitions.
        connected = bool(
            prefix
            and _EQUATION.search(prefix.flat[-240:])
            and (_EQUATION.search(candidate.flat[:180]) or _GLOSS.search(candidate.flat[:180]))
        )
        explained = gloss or (connected and bool(_GLOSS.search(candidate.flat[:180])))
        if len(candidate.words) < 2 or not (explained or candidate.actions):
            continue
        score = (
            int(explained),
            int(bool(candidate.actions)),
            int(connected),
            len(candidate.words),
            candidate.actions,
        )
        if score > best:
            best, anchor, before = score, candidate, prefix if connected else None
    if anchor is None:
        return []

    # A broad description is useful if it supplies a different requested concept.
    covered = anchor.words | (before.words if before else set())
    overview = next(
        (
            w
            for w in items
            if w.overview
            and w.span.owner == anchor.span.owner
            and w.words - covered
            and len(w.words) >= len(covered)
        ),
        None,
    )
    selected = [overview, anchor]
    if overview and not overview.flat.endswith((".", "。", "!", "?")):
        continuation = following.get(overview.span.key)
        if continuation:
            end = _flat(continuation.span.text[_overlap(overview, continuation) :])
            sentence = re.split(r"[.!?。]", end, maxsplit=1)[0]
            if any(word in sentence for word in overview.words & continuation.words):
                selected.append(continuation)
    selected.append(before)
    tail = following.get(anchor.span.key)
    if tail and not anchor.flat.endswith((".", "。", "!", "?")):
        suffix = _flat(tail.span.text[_overlap(anchor, tail) :])
        if _OPERATION.search(suffix[:220]) or _GLOSS.search(suffix[:120]):
            # An implementation detail after a complete formula is useful,
            # but should not replace another task's only requested setting.
            if deferred is not None and before and _explanation(anchor.flat):
                deferred.append(tail.span.key)
            else:
                selected.append(tail)
    return list(dict.fromkeys(w.span.key for w in selected if w is not None))[:4]
