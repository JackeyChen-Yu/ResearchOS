"""Narrow local hold for a comparison whose only numeric source is an indented row."""

import re
from collections import Counter
from collections.abc import Sequence

CONDITION_GAP = (
    "缩进行数值对比缺少可核对的上级条件。请结合表注核对并写出上级条件的原文标签，"
    "不能确认时省略这组数字。"
)
# Restrict this check to directly transcribed decimals. Dates, task counts, integers,
# rounded values and unit conversions are for the semantic review.
_DECIMAL = re.compile(r"(?<![a-zA-Z0-9.])[+-]?[0-9]+\.[0-9]+(?![0-9]|\.[0-9])")
_COLUMNS = re.compile(r"(?:\s+[+-]?\d+(?:\.\d+)?%?)+\s*$")


def _normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def ambiguous_pair(
    text: str, excerpt: str, hints: Sequence[tuple[str, str | None]], cited: Sequence[str]
) -> bool:
    """A repeated value is ambiguous in its own right. Do not guess which row was used."""
    numbers = set(_DECIMAL.findall(text)).intersection(_DECIMAL.findall(excerpt))
    if len(numbers) < 2:
        return False
    counts = Counter(number for span in cited for number in _DECIMAL.findall(span))
    for line, above in hints:
        row = set(_DECIMAL.findall(line))
        if not numbers - row or not any(counts[n] == 1 for n in numbers & row):
            continue
        # A parent metric may be a useful direct comparison. Never infer which
        # condition it represents, or whether the claim itself is supported.
        if above:
            label = _normalize(_COLUMNS.sub("", above))
            if (label and label in _normalize(text)) or numbers.intersection(
                _DECIMAL.findall(above)
            ):
                continue
        return True
    return False
