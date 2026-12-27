"""Question-paired Top 5 contrasts for the m9 query experiment. No file access."""

from statistics import fmean
from typing import Any

from view_probe import GROUPS, count, paired_interval

ARMS = ("r0", "r1", "s00", "s01", "s10", "s11")
METRICS = {"recall": ("hits", "targets"), "coverage": ("covered", "required")}
# In sXY, X selects the E5 query and Y the cross-encoder query.
PAIRS = (
    ("s10", "s00"),
    ("s11", "s01"),
    ("s01", "s00"),
    ("s11", "s10"),
    ("s11", "s00"),
    ("r1", "r0"),
    ("s00", "r0"),
    ("s11", "r1"),
)
type Row = dict[str, Any]
type Contrast = tuple[tuple[str, str], ...]
CONTRASTS: dict[str, Contrast] = {f"{a}_minus_{b}": ((a, b),) for a, b in PAIRS}
CONTRASTS["interaction"] = (("s11", "s10"), ("s00", "s01"))


def _validate(tasks: list[Row]) -> None:
    if not isinstance(tasks, list) or len(tasks) != GROUPS["all"]:
        raise ValueError("查询对照需要完整的 20 道开发题")
    for i, row in enumerate(tasks, 1):
        if (
            not isinstance(row, dict)
            or count(row.get("number")) != i
            or row.get("category") not in ("fact_check", "synthesis")
        ):
            raise ValueError("开发题题序或题型无效")
        targets, required = count(row.get("targets"), 1), count(row.get("required"), 1)
        arms = row.get("arms")
        if not isinstance(arms, dict) or arms.keys() != set(ARMS):
            raise ValueError("每题需要完整的六组检索记录")
        for arm in arms.values():
            if not isinstance(arm, dict):
                raise ValueError("检索记录格式无效")
            hits, covered = count(arm.get("hits")), count(arm.get("covered"))
            # One passage can cover multiple aspects. Some require several passages.
            if hits > min(5, targets) or covered > required or (covered and not hits):
                raise ValueError("前五段命中或必答点覆盖与分母不符")


def _rate(rows: list[Row], arm: str, field: str, total: str) -> Row:
    hits = sum(row["arms"][arm][field] for row in rows)
    denominator = sum(row[total] for row in rows)
    return {
        "numerator": hits,
        "denominator": denominator,
        "macro": fmean(row["arms"][arm][field] / row[total] for row in rows),
        "micro": hits / denominator,
    }


def _contrast(rows: list[Row], pairs: Contrast, field: str, total: str) -> Row:
    # Difference the counts first. This keeps exact ties in the interaction
    # and the four arms of each question together in every bootstrap draw.
    changes = [sum(row["arms"][a][field] - row["arms"][b][field] for a, b in pairs) for row in rows]
    denominator = sum(row[total] for row in rows)
    deltas = tuple(d / row[total] for d, row in zip(changes, rows, strict=True))
    interval = paired_interval(deltas)
    return {
        "numerator_delta": sum(changes),
        "denominator": denominator,
        "macro_delta_pp": 100 * fmean(deltas),
        "micro_delta_pp": 100 * (sum(changes) / denominator),
        "bootstrap_95_pp": [100 * edge for edge in interval] if interval else None,
        "improved": sum(d > 0 for d in changes),
        "tied": changes.count(0),
        "regressed": sum(d < 0 for d in changes),
    }


def effects(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Report fractions per arm and differences in percentage points.

    Intervals apply to the question mean only. For the interaction, the three
    direction counters describe the sign of the difference in differences.
    """
    _validate(tasks)
    output = {}
    for group, size in GROUPS.items():
        rows = [r for r in tasks if group == "all" or r["category"] == group]
        if len(rows) != size:
            raise ValueError("开发题的两种题型必须分别为 12 题和 8 题")
        output[group] = {
            "questions": size,
            "arms": {
                key: {name: _rate(rows, key, *fields) for name, fields in METRICS.items()}
                for key in ARMS
            },
            "contrasts": {
                key: {name: _contrast(rows, pairs, *fields) for name, fields in METRICS.items()}
                for key, pairs in CONTRASTS.items()
            },
        }
    return output
