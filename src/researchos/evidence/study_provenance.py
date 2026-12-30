"""Detect one narrow form of second-hand reporting in a two-paper comparison.

Check only explicit named scores whose *two named rows* occur in one paper's
cited text. Absence alone, source order and unrelated numbers prove nothing.
A hit in a paper's own excerpts vetoes rejection; it does not verify the claim.
This deliberately misses rounded, implicit, translated and multi-line bindings.
"""

import re
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import NamedTuple
from unicodedata import normalize

from researchos.contracts import Claim, Evidence, Source

_WORD = re.compile(r"(?<![a-zA-Z0-9_-])[a-zA-Z][a-zA-Z0-9-]{1,39}(?![a-zA-Z0-9_-])")
_NUMBER = re.compile(
    r"(?<![a-zA-Z0-9.+-])(?P<value>(?:[0-9]{1,3}(?:\.[0-9]{1,9})?|\.[0-9]{1,9}))"
    r"(?![a-zA-Z0-9]|\.[0-9])(?P<percent>[ \t]*%)?"
)
_MEASURE = re.compile(
    r"准确率|精度|得分|分数|错误率|召回率|"
    r"\b(?:accuracy|scores?|precision|recall|top[- ]?[15]|auc|f1|bleu|rouge[-\w]*)\b",
    re.I,
)
_IGNORE = re.compile(
    r"转述|引用|复现|误写|并非|改进|增幅|提升|提高|降低|差值|相差|领先|落后|"
    r"\b(?:cites?|quoted|according to|reproduced|incorrect|instead|not|increase[ds]?|"
    r"gain[sed]*|improve[ds]?|difference|delta|by|gap|relative)\b",
    re.I,
)
_UNIT = re.compile(
    r"\s*(?:个百分点|百分点|倍|亿|万|百万|参数|percentage points?|pp\b|"
    r"[kmgbt](?:illion)?\b|parameters?\b|epochs?\b|[×x])",
    re.I,
)
_SPLIT = re.compile(r"[。!?;\n]|(?<!\d)(?<!\bvs)\.(?=\s|$)", re.I)
_CLAUSE = re.compile(r"[。!?\n]|(?<!\d)(?<!\bvs)\.(?=\s|$)", re.I)
_GENERIC = frozenset(
    "the ours model method paper table top accuracy score baseline results image data "
    "training experiment comparison learning and with for on as of at in by".split()
)


class _Score(NamedTuple):
    value: Decimal
    percent: bool

    def equivalents(self) -> set[Decimal]:
        # Unmarked tables may use either percentages or fractions.
        if self.percent:
            return {self.value, self.value / 100}
        return {self.value, self.value * 100} if self.value <= 1 else {self.value}


def _clean(text: str) -> str:
    return re.sub("[‐‑–−]", "-", normalize("NFKC", text))


def _owns(name: str, title: str, excerpts: str) -> bool:
    """Prefer a title label, a two-stem abbreviation or a row marked as our method."""
    words = _WORD.findall(title)
    if name.casefold() in {word.casefold() for word in words}:
        return True
    if re.fullmatch(r"[\u4e00-\u9fff]{2,12}", name):
        return name == title.partition(":")[0]
    stems = re.fullmatch(r"([A-Z][a-z]{1,5})([A-Z][a-z]{1,5})", name)
    if stems and len(words) >= 2:
        if all(
            word.lower().startswith(part.lower())
            for word, part in zip(words[:2], stems.groups(), strict=True)
        ):
            return True
    return bool(
        re.search(rf"(?<![\w-]){re.escape(name)}[ \t]*\((?:ours|our method)\)", excerpts, re.I)
    )


def _labels(text: str, papers: dict[str, tuple[str, str]]) -> dict[str, str]:
    labels = {}
    names = {word for word in _WORD.findall(text) if word.casefold() not in _GENERIC}
    for title, _ in papers.values():
        prefix = title.partition(":")[0]
        if re.fullmatch(r"[\u4e00-\u9fff]{2,12}", prefix) and prefix in text:
            names.add(prefix)
    for name in names:
        owners = [key for key, (title, rows) in papers.items() if _owns(name, title, rows)]
        if len(owners) == 1:
            labels[name] = owners[0]
    return labels


def _label_pattern(name: str) -> str:
    term = re.escape(name)
    return rf"(?<![a-zA-Z0-9_-]){term}(?![a-zA-Z0-9_-])" if name.isascii() else term


def _bindings(text: str, labels: dict[str, str]) -> dict[str, _Score]:
    """Two local assignments or a list with an explicit 'respectively' marker."""
    if len(labels) != 2 or len(set(labels.values())) != 2:
        return {}
    positions: list[tuple[int, str]] = []
    for name in labels:
        positions.extend((m.start(), name) for m in re.finditer(_label_pattern(name), text))
    if len(positions) != 2:
        return {}
    (left, a), (right, b) = sorted(positions)
    if a == b:
        return {}
    values = []
    metric = _MEASURE.search(text)
    for match in _NUMBER.finditer(text, left):
        raw = match["value"]
        percent = bool(match["percent"])
        if not percent and ("." not in raw or not metric):
            continue
        if _UNIT.match(text, match.end()) or Decimal(raw) > 100:
            continue
        values.append((match.start(), _Score(Decimal(raw), percent)))
    if len(values) != 2 or _IGNORE.search(text[: values[-1][0]]):
        return {}
    (i, first), (j, second) = values
    if first.percent != second.percent or first.value == second.value:
        return {}
    if i < right < j and i - left <= 80 and j - right <= 80:
        return {a: first, b: second}
    if right < i and j - right <= 80 and re.search(r"分别|\brespectively\b", text, re.I):
        return {a: first, b: second}
    return {}


def _named_results(text: str, readings: dict[str, _Score]) -> bool:
    """Never borrow a value across a line, sentence or second method name."""
    expected = {label.casefold(): score.value for label, score in readings.items()}
    labels = re.compile("|".join(_label_pattern(label) for label in readings), re.I)
    found = set()
    for row in _SPLIT.split(text):
        matches = list(labels.finditer(row))
        for i, match in enumerate(matches):
            key = match[0].casefold()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(row)
            for number in _NUMBER.finditer(row, match.end(), end):
                if number.start() - match.end() > 80:
                    break
                if (
                    Decimal(number["value"]) == expected.get(key)
                    and not _UNIT.match(row, number.end())
                    and not _IGNORE.search(row[match.end() : number.start()])
                ):
                    found.add(key)
    return len(found) == 2


def _gap(item: Claim, evidence: Mapping[str, Evidence], sources: Mapping[str, Source]) -> str:
    spans: dict[str, list[str]] = {}
    for ref in item.evidence_ids:
        row = evidence.get(ref)
        if row is None or row.evidence_id != ref or row.source_id not in sources:
            return ""
        spans.setdefault(row.source_id, []).append(_clean(row.exact_span))
    if len(spans) != 2 or any(sources[key].source_id != key for key in spans):
        return ""
    a, b = (sources[key] for key in spans)
    if (
        a.title.casefold() == b.title.casefold()
        or (a.work_id and a.work_id == b.work_id)
        or (a.library_id and a.library_id == b.library_id)
        or (a.doi and b.doi and a.doi.casefold() == b.doi.casefold())
        or (
            a.arxiv_id
            and b.arxiv_id
            and re.sub(r"v\d+$", "", a.arxiv_id) == re.sub(r"v\d+$", "", b.arxiv_id)
        )
    ):
        return ""
    papers = {key: (_clean(sources[key].title), "\n".join(rows)) for key, rows in spans.items()}
    text = _clean(item.text)
    # Semicolons may either separate parallel readings or introduce a separate
    # explanation repeating both names. Prefer the local bindings.
    for sentence in dict.fromkeys((*_SPLIT.split(text), *_CLAUSE.split(text))):
        if "%" not in sentence and not _MEASURE.search(sentence):
            continue
        labels = _labels(sentence, papers)
        readings = _bindings(sentence, labels)
        for name, score in readings.items():
            owner = labels[name]
            own = papers[owner][1]
            equivalents = score.equivalents()
            if any(Decimal(m["value"]) in equivalents for m in _NUMBER.finditer(own)):
                continue
            other = next(text for key, (_, text) in papers.items() if key != owner)
            if _named_results(other, readings):
                return f"{name} 的数值仅见于另一篇的对照结果。请引用该方法原论文的结果行或正文。"
    return ""


def attribution_gaps(
    claims: Iterable[Claim], evidence: Mapping[str, Evidence], sources: Mapping[str, Source]
) -> dict[str, str]:
    """Reject an inference only when a second-hand result is positively identifiable."""
    return {
        item.claim_id: reason
        for item in claims
        if item.kind == "inference" and (reason := _gap(item, evidence, sources))
    }
