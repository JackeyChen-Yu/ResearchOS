"""Reproduce the published aggregates from anonymous per-paper counts, Python 3.12+."""

import argparse
import csv
import json
import random
import sys
from collections import Counter
from collections.abc import Sequence
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

DATA = Path(__file__).with_name("papers.csv")
DIGEST = "400b9dc2a8dcf6306be1a85bb4a462e42032f3c9bc63ab07085817b5a8c08228"
POLICIES = {
    "BM25": (0, 0),
    "E5": (1, 1),
    "RRF": (2, 2),
    "CE": (3, 3),
    "client": (1, 3),
    "candidate": (2, 3),
}
type Key = tuple[int, int, int, int]
type Table = dict[Key, Counter[str]]
type Draws = tuple[tuple[int, ...], ...]


def load() -> Table:
    # Git may have checked out CRLF. Only normalize line endings, never fields.
    raw = DATA.read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != DIGEST:
        raise ValueError("published counts differ")
    rows: Table = {}
    for record in csv.DictReader(raw.decode("ascii").splitlines()):
        batch, paper, scope, mode = (
            int(record.pop(k)) for k in ("batch", "paper", "scope", "mode")
        )
        counts = Counter({key: int(value) for key, value in record.items()})
        counts["eligible"] = counts["questions"] - counts["unlabeled"] - counts["unmapped"]
        rows[batch, paper, scope, mode] = counts
    return rows


def select(rows: Table, sizes: tuple[int, int], scope: int, method: str) -> list[Counter[str]]:
    """Repeat a question over both scopes within the same cluster if scope is zero."""
    result = []
    for batch, size in enumerate(sizes, 1):
        for paper in range(1, size + 1):
            counts: Counter[str] = Counter()
            for n, mode in zip((1, 3), POLICIES[method], strict=True):
                if scope in (0, n):
                    counts.update(rows[batch, paper, n, mode])
            result.append(counts)
    return result


def totals(papers: list[Counter[str]]) -> dict[str, int | float]:
    aggregate: Counter[str] = Counter()
    for counts in papers:
        aggregate.update(counts)
    # 840 = lcm(1,...,8). No per-query ranks or texts are needed for exact MRR.
    mrr = aggregate.pop("rr840") / (840 * aggregate["eligible"])
    if any(row["aligned12"] < 0 for row in papers):
        aggregate.pop("aligned12")
        aggregate.pop("hits12")
    return {"papers": len(papers), **aggregate, "mrr_8": mrr}


@lru_cache(maxsize=3)
def resample(sizes: tuple[int, int]) -> Draws:
    rng = random.Random(20261229)
    strata = [range(sizes[0]), range(sizes[0], sum(sizes))]
    return tuple(
        tuple(i for group in strata if group for i in rng.choices(group, k=len(group)))
        for _ in range(10_000)
    )


def quantile(values: list[float], fraction: float) -> float:
    index = fraction * (len(values) - 1)
    lo = int(index)
    return values[lo] + (index - lo) * (values[lo + 1] - values[lo])


def paired(
    left: list[Counter[str]],
    right: list[Counter[str]],
    draws: Draws,
    metric: str = "hits_8",
    denominator: str = "aligned",
) -> dict[str, int | float]:
    # Keep within-paper denominators fixed for each paired contrast.
    differences: list[int] = []
    deltas: list[float] = []
    for a, b in zip(left, right, strict=True):
        if a[denominator] != b[denominator] or a[denominator] <= 0:
            raise ValueError("incompatible paper denominators")
        differences.append(a[metric] - b[metric])
        deltas.append(differences[-1] / a[denominator])
    scale = 100 / len(deltas)
    distribution = sorted(sum(map(deltas.__getitem__, draw)) * scale for draw in draws)
    net = sum(differences)
    return {
        "net": net,
        "paper_delta_pp": sum(deltas) * scale,
        "lo95_pp": quantile(distribution, 0.025),
        "hi95_pp": quantile(distribution, 0.975),
        "wins": sum(x > 0 for x in differences),
        "ties": differences.count(0),
        "losses": sum(x < 0 for x in differences),
        "omit_one_min": net - max(differences),
        "omit_one_max": net - min(differences),
    }


def single(rows: Table, sensitivity: bool = False) -> dict[str, int | float]:
    sizes = (0, 24)
    return paired(
        select(rows, sizes, 1, "RRF"),
        select(rows, sizes, 1, "E5"),
        resample(sizes),
        "hits12" if sensitivity else "hits_8",
        "aligned12" if sensitivity else "aligned",
    )


def details(rows: Table) -> dict[str, object]:
    result: dict[str, object] = {}
    for group, sizes in (("discovery", (20, 0)), ("independent", (0, 24)), ("combined", (20, 24))):
        draws = resample(sizes)
        for scope in (1, 3, 0):
            selected = {key: select(rows, sizes, scope, key) for key in POLICIES}
            pairs = (
                (("CE", "E5"), ("CE", "RRF"), ("RRF", "E5"))
                if scope
                else (
                    ("client", "E5"),
                    ("client", "RRF"),
                    ("client", "CE"),
                    ("candidate", "client"),
                )
            )
            effects = {}
            for left, right in pairs:
                a, b = selected[left], selected[right]
                effects[f"{left}-{right}"] = {
                    "hits_8": paired(a, b, draws),
                    "any_8": paired(a, b, draws, "any_8", "eligible"),
                }
            result[f"{group}/{scope or 'both'}"] = {
                "methods": {key: totals(v) for key, v in selected.items()},
                "paired": effects,
            }
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--all", action="store_true", help="Include both batches and post hoc contrasts."
    )
    args = parser.parse_args(argv)
    try:
        rows = load()
    except (OSError, ValueError):
        print("Cannot verify the published papers.csv.", file=sys.stderr)
        return 1
    primary = single(rows)
    report: dict[str, object] = {
        "independent_single_RRF_minus_E5": primary,
        "criterion_met": primary["lo95_pp"] > 0 and primary["net"] > 0,
        "sensitivity_12": single(rows, True),
    }
    if args.all:
        report["descriptive"] = details(rows)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
