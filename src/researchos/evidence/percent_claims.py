"""Check literal percentage equalities and explicit subtractions within one claim."""

import re
import unicodedata
from collections.abc import Iterable
from decimal import Decimal

from researchos.contracts import Claim

PERCENT_GAP = (
    "同一句中声明相同的百分数或百分点减法无法按显示精度核对。"
    "分别标明每个数值对应的对象、指标和单位，逐项重算。数值相同也不能证明数据同源。"
)

_NUM = r"[0-9]{1,3}(?:\.[0-9]{1,6})?"
_START = r"(?<![0-9.,+\-/≈~<>≤≥±])"
# A second model name is allowed, but not an intervening measurement, negation,
# conversion or qualifier. No inference from a shared trend or nearby percentages.
_EQUAL = re.compile(
    rf"{_START}({_NUM})\s*%\s*,?\s*(?:"
    r"(?:与|和|同)\s*(?:[A-Za-z][A-Za-z0-9._-]{0,30}\s*的?\s*)?"
    rf"({_NUM})\s*%\s*(?:完全)?(?:相同|相等|一致)(?!性)"
    rf"|(?:equals?|is (?:identical|equal) to)\s+({_NUM})\s*%"
    r")",
    re.I,
)
_DIFFERENCE = re.compile(
    rf"{_START}({_NUM})\s*(%?)\s*-\s*({_NUM})\s*\2\s*=\s*([+-]?{_NUM})"
    r"\s*(?:个?百分点|percentage points?\b|pp\b)",
    re.I,
)
_APPROX = re.compile(
    r"(?:约(?:为)?|近|大约|大致|接近|近似|并非|不是|并不|about|roughly|not|approx\.?)\s*$", re.I
)


def _half_step(value: str) -> Decimal:
    return Decimal(1).scaleb(-len(value.partition(".")[2])) / 2


def percent_mismatch(text: str) -> bool:
    """Allow rounding on every operand. Do not determine which value is true."""
    clean = unicodedata.normalize("NFKC", text).replace("−", "-")
    for pattern in (_EQUAL, _DIFFERENCE):
        for m in pattern.finditer(clean):
            if _APPROX.search(clean[max(0, m.start() - 15) : m.start()]):
                continue
            if pattern is _EQUAL:
                left, right, result = m[1], m[2] or m[3], None
            else:
                left, right, result = m[1], m[3], m[4]
            residual = Decimal(left) - Decimal(right)
            tolerance = _half_step(left) + _half_step(right)
            if result is not None:
                residual -= Decimal(result)
                tolerance += _half_step(result)
            if abs(residual) > tolerance:
                return True
    return False


def percent_gaps(claims: Iterable[Claim]) -> dict[str, str]:
    return {
        claim.claim_id: PERCENT_GAP
        for claim in claims
        if claim.kind in ("fact", "inference")
        and claim.evidence_ids
        and percent_mismatch(claim.text)
    }
