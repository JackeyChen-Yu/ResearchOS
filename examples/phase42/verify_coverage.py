"""Recount one frozen ResearchOS retrieval comparison, using only CSV, JSON and Python 3.12."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Any

METHODS = ("bm25", "embedding", "rrf", "rerank")
POLICIES = ("as_planned", "plain", "procedure")
VIEWS = (*POLICIES, "initial_only", "pool")
# Freeze the *input*, never the output counts. Insensitive to JSON whitespace and object order.
SUMMARY_SHA256 = "e37ea7bd00a2099fdbee5c0f644ebd875caa15e75bc85c1dd032a1a9cd1893d8"
BASE = ("plan", "key", "paper", "page", "offset", "rule")
FIELDS = (
    "returned",
    "returned_positions",
    "plain",
    "procedure",
    "initial_only",
    "pool",
    "best_pool_rank",
)
HEADER = [*BASE, *(f"{m}_{k}" for m in METHODS for k in FIELDS)]
type Record = dict[str, Any]
type Hits = dict[str, dict[str, set[str]]]


class VerificationError(ValueError):
    """A checked diagnostic without any input values or local paths."""


def check(ok: bool, subject: str) -> None:
    if not ok:
        raise VerificationError(f"Invalid {subject}")


def unique_members(pairs: list[tuple[str, Any]]) -> Record:
    obj = dict(pairs)
    check(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def read_matrix(path: Path) -> dict[tuple[str, str], dict[str, str]]:
    data = {}
    coordinates = set()
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, strict=True)
        check(next(reader, []) == HEADER, "CSV header")
        for values in reader:
            check(len(values) == len(HEADER), "CSV column count")
            row = dict(zip(HEADER, values, strict=True))
            key = row["plan"], row["key"]
            coord = row["plan"], row["paper"], row["page"], row["offset"]
            check(key not in data and coord not in coordinates, "duplicate CSV row")
            coordinates.add(coord)
            data[key] = row
    check(len(data) == 159, "CSV row count")
    return data


def verify_plan(plan: Record, rows: dict[tuple[str, str], dict[str, str]]) -> Hits:
    limits = plan["limits"]
    check(len(limits) == plan["queries"] and set(limits) <= {5, 8}, "query limits")
    check(len(plan["targets"]) == plan["points"], "plan size")
    hits: Hits = {v: {m: set() for m in METHODS} for v in VIEWS}
    for point in plan["targets"]:
        key = point["key"]
        row = rows.pop((plan["id"], key))
        check(all(row[k] == str(point[k]) for k in BASE[2:]), "point coordinates")
        for m in METHODS:
            mark = point["marks"][m]
            for view in VIEWS:
                field = "returned" if view == "as_planned" else view
                bit = row[f"{m}_{field}"]
                check(bit in {"0", "1"}, f"non-binary flag at CSV {m}_{field}")
                check(mark[view] is (bit == "1"), "CSV / JSON flag mismatch")
                if bit == "1":
                    hits[view][m].add(key)
            positions = mark["returned"]
            check(bool(positions) == mark["as_planned"], "return flag")
            check(
                any(t.startswith("pdf-") for t, _, _ in positions) == mark["initial_only"],
                "first-round flag",
            )
            check(all(1 <= i <= cap for _, i, cap in positions), "return rank")
            text = " | ".join(f"{t} #{i}/{cap}" for t, i, cap in positions)
            check(row[m + "_returned_positions"] == text, "return positions")
            best = mark["best_pool_rank"]
            check(bool(best) == mark["pool"], "pool flag")
            rank = f"{best[0]} #{best[1]}" if best else ""
            check(row[m + "_best_pool_rank"] == rank, "candidate rank")
            for task, pos, limit in positions + ([best] if best else []):
                index = len(limits) if task == "supplement-1" else int(task.removeprefix("pdf-"))
                check(
                    1 <= index <= len(limits) and limit == limits[index - 1] and pos > 0,
                    "query identity or limit",
                )
    check(hits["pool"]["rrf"] == hits["pool"]["rerank"], "RRF / CE pool")
    for v in VIEWS:
        for m in METHODS:
            check(hits[v][m] <= hits["pool"][m], "hit outside pool")
            check(len(hits[v][m]) == plan["coverage"][v][m], "per-plan coverage")
    return hits


def compare(plans: list[Hits], view: str, left: str, right: str) -> dict[str, int]:
    counts = dict.fromkeys(
        ("common", "new", "dropped", "improved", "regressed", "tied", "identical", "different"), 0
    )
    for plan in plans:
        a, b = plan[view][left], plan[view][right]
        counts["common"] += len(a & b)
        counts["new"] += len(b - a)
        counts["dropped"] += len(a - b)
        counts["improved" if len(a) < len(b) else "regressed" if len(a) > len(b) else "tied"] += 1
        counts["identical" if a == b else "different"] += 1
    return counts


def recount(block: Record, plans: list[Record], hits: dict[str, Hits]) -> Record:
    group = [hits[p["id"]] for p in plans]
    slots = sum(sum(p["limits"]) for p in plans)
    counts = {
        "plans": len(plans),
        "queries": sum(len(p["limits"]) for p in plans),
        "slots": slots,
        "points": sum(len(p["targets"]) for p in plans),
        "archive": sum(p["archive"] for p in plans),
        "bm25_return_order_mismatch": sum(len(p["bm25_order_mismatch"]) for p in plans),
    }
    check(all(block[k] == value for k, value in counts.items()), "group sizes")
    results: dict[str, dict[str, int]] = {}
    for v in VIEWS:
        results[v] = {}
        for m in METHODS:
            stats = block["scores"][v][m]
            d = compare(group, v, "bm25", m)
            found = d["common"] + d["new"]
            expected = {
                "covered": found,
                "gained": d["new"],
                "lost": d["dropped"],
                "stronger": d["improved"],
                "tie": d["tied"],
                "weaker": d["regressed"],
            }
            check(all(stats[k] == value for k, value in expected.items()), f"{v} / {m} scores")
            if v in POLICIES:
                check(stats["returned"] == slots, "returned slot count")
            results[v][m] = found
    return {**counts, "coverage": results}


def verify(directory: Path) -> Record:
    """Independently aggregate the positions, then check the frozen summary for other edits."""
    data = json.loads(
        (directory / "summary.json").read_text(encoding="utf-8-sig"),
        object_pairs_hook=unique_members,
    )
    rows = read_matrix(directory / "point-matrix.csv")
    rules = Counter(r["rule"] for r in rows.values())
    coords = {(r["paper"], r["page"], r["offset"]) for r in rows.values()}
    check(rules == data["rules"] == {"contains": 94, "exact_start": 65}, "position rules")
    check(len(coords) == data["distinct_coordinates"] == 49, "distinct positions")
    plans = data["plans"]
    hits = {p["id"]: verify_plan(p, rows) for p in plans}
    check(not rows and len(hits) == len(plans) == 16, "plan membership")
    total = recount(data["total"], plans, hits)
    receipt = data["receipt"]
    check(receipt["plans"] == 16 and receipt["methods"] == len(METHODS), "receipt")
    check(receipt["queries"] == total["queries"] == 68 and total["slots"] == 373, "budget")
    limits = Counter(str(n) for p in plans for n in p["limits"])
    check(limits == data["input_details"]["limits"] == {"5": 57, "8": 11}, "limit distribution")
    focus = [p for p in plans if p["dataset"] == "phase38-e2e"]
    phase38 = recount(data["phase38"], focus, hits)
    check(phase38["points"] == 10 and phase38["queries"] == 5, "Phase 38")
    families = data["families"]
    check(len(families) == len({p["family"] for p in plans}) == 5, "paper groups")
    for family in families:
        selected = [p for p in plans if p["family"] == family["name"]]
        recount(family, selected, hits)
    for v in POLICIES:
        pairs = {
            f"{a}_to_{b}": compare(list(hits.values()), v, a, b)
            for a, b in combinations(METHODS, 2)
        }
        check(pairs == data["deltas"][v], "paired changes")
        for m in METHODS:
            # IDs of non-target windows are absent, so these totals can only be cross-checked.
            unique = sum(f["scores"][v][m]["unique_windows_within_plan"] for f in families)
            check(
                unique == data["total"]["scores"][v][m]["unique_windows_within_plan"],
                "unique window count",
            )
    canonical = json.dumps(
        data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()
    check(hashlib.sha256(canonical).hexdigest() == SUMMARY_SHA256, "frozen summary checksum")
    return {"total": total, "phase38": phase38, "verified": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=Path(__file__).resolve().parent)
    try:
        result = verify(parser.parse_args().directory)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        RecursionError,
        csv.Error,
    ) as exc:
        # Never echo potentially private paths or arbitrary input values.
        reason = str(exc) if isinstance(exc, VerificationError) else "invalid data"
        print(f"Coverage verification failed: {reason}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
