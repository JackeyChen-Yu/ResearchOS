"""Cross-check two local batch-size probes against the short-query ranking controls."""

import json
from hashlib import sha256
from math import ceil, comb
from typing import Any

from view_probe import GROUPS, count, number, read_trial, require

KEYS = ("batch", "single")
K = 5
type Row = dict[str, Any]


def _same(actual: object, expected: object) -> None:
    require(
        json.dumps(actual, sort_keys=True, allow_nan=False)
        == json.dumps(expected, sort_keys=True, allow_nan=False)
    )


def _task(row: Row, old: Row) -> None:
    require(
        set(row)
        == set(
            (
                "number category documents targets required pool pool_ranks "
                "pool_covered order rrf_ms changed_scores max_abs_change changed_ranks order_pairs "
                "inversions top5_overlap changed_top5_positions shared_targets_at_k arms"
            ).split()
        )
    )
    for name in ("number", "category", "documents", "targets", "required"):
        _same(row[name], old[name])
    require(row["order"] == list(KEYS if row["number"] % 2 else KEYS[::-1]))
    pool = old["arms"]["r0"]
    n = count(row["pool"], K)
    require(n == pool["pool"])
    _same(row["pool_ranks"], pool["ranks"])
    _same(row["pool_covered"], pool["pool_covered"])
    require(number(row["rrf_ms"]) > 0)
    changed = count(row["changed_scores"])
    moves = count(row["changed_ranks"])
    inversions = count(row["inversions"])
    maximum = number(row["max_abs_change"])
    require(changed <= n and bool(changed) == bool(maximum))
    require(moves <= n and moves != 1 and (not moves or changed > 0))
    require(count(row["order_pairs"]) == comb(n, 2))
    require(ceil(moves / 2) <= inversions <= comb(n, 2) - comb(n - moves, 2))
    overlap = count(row["top5_overlap"])
    swaps = count(row["changed_top5_positions"])
    require(overlap <= K and K - overlap <= swaps <= min(moves, K))
    require(moves >= swaps + K - overlap and not (overlap == K and swaps == 1))
    arms = row["arms"]
    require(set(arms) == set(KEYS))
    for key in KEYS:
        a = arms[key]
        require(set(a) == set("pairs score_calls ms ranks hits covered".split()))
        require(count(a["pairs"]) == n and number(a["ms"]) > 0)
        require(count(a["score_calls"]) == (ceil(n / 8) if key == "batch" else n))
        ranks = a["ranks"]
        require(isinstance(ranks, list) and len(ranks) == len(pool["ranks"]))
        require(all(count(r, 1) <= n for r in ranks) and ranks == sorted(set(ranks)))
        require(count(a["hits"]) == sum(r <= K for r in ranks))
        require(
            count(a["covered"]) <= pool["pool_covered"] and bool(a["hits"]) == bool(a["covered"])
        )
        if a["hits"] == len(ranks):
            require(a["covered"] == pool["pool_covered"])
        if key == "batch":
            for field in ("hits", "covered", "ranks"):
                _same(a[field], old["arms"]["s00"][field])
    left, right = arms["batch"], arms["single"]
    x, y = left["hits"], right["hits"]
    common = count(row["shared_targets_at_k"])
    require(x + y - len(pool["ranks"]) <= common <= min(x, y, overlap))
    require(max(x, y) - common <= K - overlap)
    require(x + y - common <= 2 * K - overlap)
    if common == x:
        require(left["covered"] <= right["covered"])
    if common == y:
        require(right["covered"] <= left["covered"])
    require(len(set(left["ranks"]) ^ set(right["ranks"])) <= moves)
    if not swaps:
        require([r for r in left["ranks"] if r <= K] == [r for r in right["ranks"] if r <= K])


def _summary(rows: list[Row]) -> Row:
    totals = {
        k: sum(t[k] for t in rows)
        for k in (
            "pool targets required changed_scores changed_ranks order_pairs inversions "
            "top5_overlap changed_top5_positions shared_targets_at_k"
        ).split()
    }
    arms = {}
    for key in KEYS:
        entries = [t["arms"][key] for t in rows]
        arm = {k: sum(e[k] for e in entries) for k in ("pairs", "score_calls", "hits", "covered")}
        arms[key] = {
            **arm,
            "ms": round(sum(e["ms"] for e in entries), 3),
            "recall": arm["hits"] / totals["targets"],
            "coverage": arm["covered"] / totals["required"],
        }
    return {
        **totals,
        "questions": len(rows),
        "top5_slots": len(rows) * K,
        "max_abs_change": max(t["max_abs_change"] for t in rows),
        "rrf_ms": round(sum(t["rrf_ms"] for t in rows), 3),
        "questions_with_score_change": sum(t["changed_scores"] > 0 for t in rows),
        "questions_with_rank_change": sum(t["changed_ranks"] > 0 for t in rows),
        "questions_with_top5_change": sum(t["top5_overlap"] < K for t in rows),
        "questions_with_top5_position_change": sum(t["changed_top5_positions"] > 0 for t in rows),
        "arms": arms,
    }


def checked(first: bytes, second: bytes, query: Row) -> Row:
    control_rows = query["tasks"]
    control = {
        **query["controls"],
        "schema": "m9-ce-batching-v1",
        "mode": "development_retrieval_only",
        "query_policy": "fixed_query_terms",
        "batch_size": 8,
        "limit": K,
        "paid_requests": 0,
        "rrf_calls": 20,
        "ce_calls": 40,
        "passages_encoded": query["passages_encoded"],
    }
    timing = []
    trials = []
    summaries = []
    require(first != second)
    for raw in (first, second):
        d = read_trial(raw)
        _same({name: d.pop(name) for name in control}, control)
        _same(
            d.pop("warmup"), {"kind": "synthetic_cross_encoder_pair", "pairs": 1, "excluded": True}
        )
        require(number(d.pop("model_load_ms")) > 0 and number(d.pop("warmup_ms")) > 0)
        wall = number(d.pop("retrieval_ms"))
        rows = d.pop("tasks")
        require(isinstance(rows, list) and len(rows) == 20)
        for row, old in zip(rows, control_rows, strict=True):
            _task(row, old)
        groups = {
            k: _summary([t for t in rows if k == "all" or t["category"] == k]) for k in GROUPS
        }
        _same(d.pop("summary"), groups)
        total = groups["all"]
        require(count(d.pop("pairs")) == 2 * total["pool"] and not d)
        require(total["rrf_ms"] + sum(t["ms"] for t in total["arms"].values()) <= wall + 0.1)
        times = [{k: t["arms"][k].pop("ms") for k in KEYS} for t in rows]
        timing.append(times)
        for t in rows:
            t.pop("rrf_ms")
        trials.append(rows)
        summaries.append(groups)
    _same(trials[0], trials[1])
    require(timing[0] != timing[1])
    return {
        "tasks": trials[0],
        "trials": summaries,
        "source_sha256": [sha256(r).hexdigest() for r in (first, second)],
    }
