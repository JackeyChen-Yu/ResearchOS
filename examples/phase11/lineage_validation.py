"""Cross-check the public m9 lineage export without passages, labels or model access.

The omitted passage IDs and input positions preclude recomputing order_sha256
or deciding ties. Compare those digests separately across independent trials.
"""

import json
import re
from collections import Counter
from functools import reduce
from hashlib import sha256
from itertools import combinations_with_replacement
from operator import and_, or_
from pathlib import Path
from typing import Any, cast

type Row = dict[str, Any]
# Each check is (target bit mask in RRF slot order, number of covered aspects).
type Coverage = tuple[tuple[int, int], ...]
MODES = ("bm25", "embedding", "rrf", "rerank")
PATHS = tuple(f"{i:03b}" for i in range(8))
K = 5


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError("m9 检索来源、名次或覆盖统计不一致")


def _reference(name: str, digest: str) -> Row:
    try:
        raw = Path(__file__).with_name(name).read_bytes()
    except OSError:
        raise ValueError("缺少已发布的 m9 参照记录") from None
    _require(sha256(raw).hexdigest() == digest)
    return cast(Row, json.loads(raw))


def check_fields(value: Any, expected: Row, *extra: str) -> Row:
    """Only fixed metadata and the explicitly checked numeric fields may pass."""
    _require(type(value) is dict and value.keys() == {*expected, *extra})
    for key, item in expected.items():
        if type(item) is dict:
            check_fields(value[key], item)
        else:
            _require(type(value[key]) is type(item) and value[key] == item)
    return cast(Row, value)


def _array(value: Any, size: int) -> list[Any]:
    _require(type(value) is list and len(value) == size)
    return cast(list[Any], value)


def _layers(pool: Any, results: Row) -> dict[str, tuple[int, int]]:
    """Check permutations, scores and old target ranks. Return candidate/top-5 target masks."""
    size = results["rrf"]["candidates"]["passages"]
    rows: list[tuple[int, ...]] = []
    targets: list[tuple[int, ...]] = []
    previous = float("inf")
    for position, item in enumerate(_array(pool, size), 1):
        bm, e5, ce, target = _array(item, 4)
        _require(type(target) is bool and type(ce) is int and 1 <= ce <= size)
        channels = [rank for rank in (bm, e5) if rank is not None]
        _require(bool(channels) and all(type(r) is int and 1 <= r <= 32 for r in channels))
        score = sum(1 / (60 + rank) for rank in channels)
        _require(score <= previous)
        previous = score
        ranks = (bm or 0, e5 or 0, position, ce)
        rows.append(ranks)
        if target:
            targets.append(ranks)

    masks = {}
    for i, mode in enumerate(MODES):
        old = results[mode]
        count = old["candidates"]["passages"]
        _require(sorted(r[i] for r in rows if r[i]) == list(range(1, count + 1)))
        full = top = 0
        for j, row in enumerate(targets):
            if row[i]:
                full |= 1 << j
                if row[i] <= K:
                    top |= 1 << j
        for key, mask in (("candidates", full), ("top_k", top)):
            found = sorted(r[i] for j, r in enumerate(targets) if mask & (1 << j))
            _require(found == [r for r in old[key]["target_ranks"] if r is not None])
        masks[mode] = (full, top)
    return masks


def _possible(
    paths: Row, masks: dict[str, tuple[int, int]], old: Row, trial: Row, extra: Coverage
) -> bool:
    # build_qasper.gold_aspects gives each m9 aspect ONE group of alternatives.
    # Test feasibility only: at most four anonymous target bits (including misses)
    # and four unordered groups, or C(18,4) = 3060 cases for the largest task.
    all_bits = (1 << trial["targets"]) - 1
    required = trial["required"]
    expected = Counter(paths)
    checks = [
        (mask, old[mode][key]["covered"])
        for mode in MODES
        for mask, key in zip(masks[mode], ("candidates", "top_k"), strict=True)
    ]
    checks.extend(extra)
    for groups in combinations_with_replacement(range(1, all_bits + 1), required):
        if reduce(or_, groups) != all_bits:
            continue
        # The pinned builder calls a task fact_check iff one passage supports all aspects.
        if bool(reduce(and_, groups)) != (trial["category"] == "fact_check"):
            continue
        if any(sum(bool(g & mask) for g in groups) != count for mask, count in checks):
            continue
        observed = Counter(
            "".join("1" if g & masks[m][1] else "0" for m in MODES[1:]) for g in groups
        )
        if observed == expected:
            return True
    return False


def _task(value: Any, old: Row, trial: Row, extra: Coverage) -> None:
    meta = {key: trial[key] for key in ("number", "category", "documents", "targets", "required")}
    row = check_fields(value, meta, "pool", "aspect_paths", "outside_aspects", "order_sha256")
    digest = row["order_sha256"]
    _require(type(digest) is str and bool(re.fullmatch("[a-f0-9]{64}", digest)))
    results = old["results"]
    masks = _layers(row["pool"], results)
    shared = (masks["rrf"][1] & masks["rerank"][1]).bit_count()
    _require(shared == trial["shared_targets_at_k"]["r0_s00"])
    paths = check_fields(row["aspect_paths"], {}, *PATHS)
    required = trial["required"]
    _require(all(type(n) is int and 0 <= n <= required for n in paths.values()))
    _require(sum(paths.values()) == required)
    outside = row["outside_aspects"]
    _require(type(outside) is int and 0 <= outside <= paths["000"])
    _require(outside == required - results["rrf"]["candidates"]["covered"])
    _require(_possible(paths, masks, results, trial, extra))


def validate(data: object, *, extra_coverage: tuple[Coverage, ...] | None = None) -> None:
    """Validate m9, optionally requiring extra observations to fit the same source groups."""
    original = _reference(
        "m9-regression.json", "95f518a3e17a3945cb589743f5166560ec19a130301e1b9b7bc1a4c037fd8685"
    )
    query = _reference(
        "m9-query.json", "611df8b3af27bd2ff7c1b0b51e0a781c1d6b53aa4f6607c387460daf3731a639"
    )
    stage = {"batch_size": 8, "length_buckets": "ascending_passage_characters", "max_length": 512}
    expected = {
        "schema": "m9-lineage-v1",
        "mode": "development_retrieval_only",
        "dataset": original["dataset"],
        "dataset_sha256": original["dataset_sha256"],
        "model_sha256": original["model_sha256"],
        "profile": original["profiles"]["rerank"],
        "inference": {
            "engine": "CPUExecutionProvider",
            "intra_op_num_threads": 4,
            "runtime": query["runtime"],
            "embedding": stage,
            "reranker": stage,
        },
        "query_policy": "fixed_query_terms",
        "k": K,
        "paid_requests": 0,
        "local_searches": 20,
    }
    rows = _array(check_fields(data, expected, "tasks")["tasks"], 20)
    extra = extra_coverage if extra_coverage is not None else ((),) * len(rows)
    for row, old, trial, checks in zip(rows, original["tasks"], query["tasks"], extra, strict=True):
        _task(row, old, trial, checks)
