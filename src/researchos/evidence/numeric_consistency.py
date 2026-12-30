"""Recognize a narrow, fully reversible transcription error in classification tables.

Only compare two explicitly named protocols and two labelled percentage metrics.
This checks internal agreement, never which claim agrees with the source table.
"""

import re
from collections.abc import Iterator
from decimal import Decimal
from itertools import combinations
from typing import NamedTuple
from unicodedata import normalize

from researchos.contracts import ReportDraft

type _Pair = tuple[Decimal, Decimal]


class _Binding(NamedTuple):
    model: str
    dataset: str
    split: str
    measure: str
    single: _Pair
    ten: _Pair

    def reversed(self) -> "_Binding":
        return self._replace(single=self.ten, ten=self.single)


_MODEL = r"(?P<model>[a-z][a-z0-9-]{0,40}-[0-9]{1,5}[a-z]?)"
_HEADER = re.compile(
    rf"(?:^|,){_MODEL}在(?P<dataset>[a-z][a-z0-9._-]{{0,50}})"
    r"(?P<split>验证集|测试集|训练集)上?的?[:,]?"
)
_NEXT_MODEL = re.compile(rf"{_MODEL}的?")
_SINGLE = r"(?:单裁剪|single-?crop|1-crop)"
_CROP = rf"(?:{_SINGLE}|10-crop|ten-?crop|十裁剪)"
_MEASURE = r"(?P<measure>错误率|误差率|准确率)"
_PERCENT = r"([0-9]{1,3}(?:\.[0-9]{1,8})?)%"
_VALUES = rf"(?:分别)?为?:?{_PERCENT}/{_PERCENT}"

# Column order is supplied by the protocol header. Each metric lists both columns.
_TABLE = re.compile(
    rf"(?P<first>{_CROP})/(?P<second>{_CROP})(?:测试)?的?{_MEASURE}(?:分别)?为?:?"
    rf"top-?1{_VALUES}[,、]top-?5{_VALUES}"
)
# Row order is supplied by the protocols. Each row lists both metrics.
_ROW = re.compile(rf"(?P<crop>{_CROP})(?:测试)?下?的?(?:top-?1/top-?5{_MEASURE}|结果){_VALUES}")


def _binding(sentence: str) -> _Binding | None:
    header = _HEADER.search(sentence)
    if not header:
        return None
    model, dataset, split = header.groups()
    body = sentence[header.end() :]
    table = _TABLE.fullmatch(body)
    if table:
        first, second, measure, a, b, c, d = table.groups()
        left = Decimal(a), Decimal(c)
        right = Decimal(b), Decimal(d)
    else:
        # In a parallel sentence a preceding model can introduce the split and
        # metric order. Only inherit both from a complete neighbouring result.
        lead, _, following = body.partition(";")
        prior = _ROW.fullmatch(lead)
        next_model = _NEXT_MODEL.match(following)
        measure = ""
        if prior and prior["measure"] and next_model:
            measure = prior["measure"]
            model = next_model["model"]
            body = following[next_model.end() :]
        parts = re.split(r"[,;、](?:而)?(?:其)?", body)
        if len(parts) != 2:
            return None
        row1, row2 = (_ROW.fullmatch(part) for part in parts)
        if not row1 or not row2:
            return None
        first, metric1, a, b = row1.groups()
        second, metric2, c, d = row2.groups()
        measure = metric1 or measure
        if not measure or (metric2 and metric2 != measure):
            return None
        left = Decimal(a), Decimal(b)
        right = Decimal(c), Decimal(d)

    if (
        bool(re.fullmatch(_SINGLE, first)) == bool(re.fullmatch(_SINGLE, second))
        or max(*left, *right) > 100
        or left[0] == right[0]
        or left[1] == right[1]
    ):
        return None
    single, ten = (left, right) if re.fullmatch(_SINGLE, first) else (right, left)
    return _Binding(model, dataset, split, measure, single, ten)


def _bindings(text: str) -> Iterator[_Binding]:
    normalized = normalize("NFKC", text).casefold()
    normalized = re.sub("[‐‑–−]", "-", normalized)
    for sentence in re.split(r"[。!?\n]|(?<!\d)\.", normalized):
        if "%" not in sentence or re.search("并非|不是|不应|假设|如果|误写|错误地", sentence):
            continue
        binding = _binding(re.sub(r"\s+", "", sentence))
        if binding:
            yield binding


def numeric_conflicts(draft: ReportDraft) -> tuple[tuple[str, str], ...]:
    """Return claim pairs in report order, once per pair, with shared evidence."""
    observations = [
        (claim.claim_id, set(claim.evidence_ids), values)
        for claim in draft.iter_claims()
        if claim.kind in ("fact", "inference")
        and claim.evidence_ids
        and (values := set(_bindings(claim.text)))
    ]
    conflicts = []
    for (a, refs_a, rows_a), (b, refs_b, rows_b) in combinations(observations, 2):
        if a != b and refs_a & refs_b and any(row.reversed() in rows_b for row in rows_a):
            conflicts.append((a, b))
    return tuple(dict.fromkeys(conflicts))
