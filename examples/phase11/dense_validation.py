"""Check the public E5-only reranking record against its exact m9 lineage source.

Scores are private. We can rule out impossible tie breaks and too few reported
score changes, but cannot independently recover scores or certify their equality.
"""

import json
from bisect import bisect_left
from hashlib import sha256
from typing import Any, cast

from lineage_validation import Coverage, K, check_fields, validate

SOURCE_SHA256 = "a3af9967dd219c57b31dd7a2bd9416b27d10ad94624f9ca9a3e9e9cd2b0f4b8f"
type Row = dict[str, Any]


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError("m9 向量候选重排的来源、次序或计数不一致")


def _order(value: Any, e5: dict[int, int]) -> list[int]:
    _require(type(value) is list and len(value) == len(e5))
    _require(all(type(slot) is int for slot in value) and set(value) == e5.keys())
    return cast(list[int], value)


def _ties(full: list[int], filtered: list[int], retied: list[int], e5: dict[int, int]) -> None:
    # A prefix containing the same slots in both orders ends a minimal block.
    # Within a reordered block every item MUST have had the same score, even
    # intervening sparse-only slots in the original full-pool ordering.
    left = 0
    right = 0
    for i, slot in enumerate(retied):
        right = max(right, filtered.index(slot))
        if right == i:
            original = full[full.index(filtered[left]) : full.index(filtered[i]) + 1]
            new = retied[left : i + 1]
            _require(original == sorted(original) and new == sorted(new, key=e5.__getitem__))
            left = i + 1


def _min_changes(retied: list[int], dense: list[int]) -> int:
    # Both break ties by E5 order. All unchanged scores must therefore form
    # a common subsequence. Its maximum length is the LIS of the old positions.
    tails: list[int] = []
    for slot in dense:
        position = retied.index(slot)
        i = bisect_left(tails, position)
        tails[i : i + 1] = [position]
    return len(dense) - len(tails)


def _task(value: Any, old: Row) -> Coverage:
    row = check_fields(
        value,
        {"number": old["number"]},
        "dense_ce",
        "retied",
        "changed_scores",
        "filtered_covered",
        "retied_covered",
        "dense_covered",
    )
    pool = old["pool"]
    full = sorted(range(1, len(pool) + 1), key=lambda slot: pool[slot - 1][2])
    e5 = {i: item[1] for i, item in enumerate(pool, 1) if item[1] is not None}
    filtered = [slot for slot in full if slot in e5]
    dense = _order(row["dense_ce"], e5)
    retied = filtered
    if row["retied"] != []:
        retied = _order(row["retied"], e5)
        _require(retied != filtered)
        _ties(full, filtered, retied, e5)
    changed = row["changed_scores"]
    _require(type(changed) is int and _min_changes(retied, dense) <= changed <= len(e5))

    targets = [i for i, item in enumerate(pool, 1) if item[3]]
    checks = []
    for name, order in (("filtered", filtered), ("retied", retied), ("dense", dense)):
        count = row[name + "_covered"]
        _require(type(count) is int and 0 <= count <= old["required"])
        mask = sum(1 << i for i, slot in enumerate(targets) if slot in order[:K])
        checks.append((mask, count))
    return tuple(checks)


def validate_dense(data: object, source: bytes) -> None:
    """Require the published source, an exact slot permutation and feasible joint coverage."""
    _require(type(source) is bytes and sha256(source).hexdigest() == SOURCE_SHA256)
    lineage = json.loads(source)
    tasks = lineage["tasks"]
    controls = {
        "schema": "m9-dense-rerank-v1",
        "lineage_sha256": SOURCE_SHA256,
        "mode": lineage["mode"],
        "query_policy": lineage["query_policy"],
        "k": K,
        "batch_size": lineage["inference"]["reranker"]["batch_size"],
        "paid_requests": 0,
        "local_searches": len(tasks),
        "full_pairs": sum(len(t["pool"]) for t in tasks),
        "dense_pairs": sum(item[1] is not None for t in tasks for item in t["pool"]),
    }
    rows = check_fields(data, controls, "tasks")["tasks"]
    _require(type(rows) is list and len(rows) == len(tasks))
    extra = tuple(_task(row, old) for row, old in zip(rows, tasks, strict=True))
    validate(lineage, extra_coverage=extra)
