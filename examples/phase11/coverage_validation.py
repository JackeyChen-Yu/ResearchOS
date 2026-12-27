"""Read-only consistency checks for pdf-coverage-v1, without the PDFs or retrieval runtime.

Only the displayed and unpromoted top five are present. Candidate counts outside
their union can be bounded but the omitted windows cannot be independently verified.
"""

from __future__ import annotations

from typing import Any, cast

MODES = ("bm25", "embedding", "rrf", "rerank")
CHANGES = ("unchanged", "reorder_only", "replacement")
ANCHORS = ((1, 3, 2543, 2830), (1, 3, 3327, 3800), (2, 5, 99, 501), (2, 5, 3237, 3668))
# Physical pages and total indexed windows from phase10/feedback-locations.json.
PAGES = (33, 19)
WINDOWS = 254
K = 5
Span = tuple[int, int, int, int]
Window = tuple[Span, int]
Row = dict[str, Any]


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError("双论文覆盖记录的字段、顺序、窗口或统计不一致")


def _record(value: Any, fields: str) -> Row:
    _require(type(value) is dict and value.keys() == set(fields.split()))
    return cast(Row, value)


def _list(value: Any, size: int) -> list[Any]:
    _require(type(value) is list and len(value) == size)
    return cast(list[Any], value)


def _count(value: Any, upper: int, lower: int = 0) -> int:
    _require(type(value) is int and lower <= value <= upper)
    return cast(int, value)


def _exact(value: Any, expected: Any) -> None:
    """Python equality alone would accept True or 1.0 for an integer count."""
    _require(type(value) is type(expected))
    if type(expected) is dict:
        _require(value.keys() == expected.keys())
        for key, item in expected.items():
            _exact(value[key], item)
    elif type(expected) is list:
        _require(len(value) == len(expected))
        for actual, item in zip(value, expected, strict=True):
            _exact(actual, item)
    else:
        _require(value == expected)


def _counts(spans: list[Span]) -> list[int]:
    first = sum(s[0] == 1 for s in spans)
    return [first, len(spans) - first]


def _hits(spans: list[Span]) -> list[Span]:
    return [
        a for a in ANCHORS if any(w[:2] == a[:2] and w[2] <= a[2] and a[3] <= w[3] for w in spans)
    ]


def _arm(value: object, size: int) -> list[Window]:
    arm = _record(value, "windows paper_counts papers contained")
    windows: list[Window] = []
    for item in _list(arm["windows"], K):
        w = _record(item, "paper page start end rank")
        paper = _count(w["paper"], 2, 1)
        page = _count(w["page"], PAGES[paper - 1], 1)
        start = _count(w["start"], 49_999)
        end = _count(w["end"], min(start + 900, 50_000), start + 1)
        windows.append(((paper, page, start, end), _count(w["rank"], size, 1)))
    spans = [s for s, _ in windows]
    _require(len(set(spans)) == K)
    _exact(arm["paper_counts"], _counts(spans))
    _exact(arm["papers"], len({s[0] for s in spans}))
    _exact(arm["contained"], len(_hits(spans)))
    return windows


def _search(value: object, mode: str, number: int) -> tuple[list[Window], list[Window]]:
    row = _record(
        value,
        "number k candidates candidate_paper_counts candidate_contained relevance display "
        "overlap changed_positions change promoted_ranks removed_ranks",
    )
    _exact(row["number"], number)
    _exact(row["k"], K)
    low, high = {"bm25": (K, WINDOWS), "embedding": (32, 32)}.get(mode, (32, 64))
    size = _count(row["candidates"], high, low)
    counts = [_count(n, size) for n in _list(row["candidate_paper_counts"], 2)]
    _require(sum(counts) == size and (mode == "bm25" or min(counts) > 0))
    raw, shown = (_arm(row[key], size) for key in ("relevance", "display"))
    _require([r for _, r in raw] == list(range(1, K + 1)))

    # For two papers the first item is fixed. Only the earliest window from
    # the other paper may move to slot two. Its absence from top five implies
    # exactly one displacement when both papers occur in the pool.
    first = raw[0][0][0]
    other = next((w for w in raw if w[0][0] != first), None)
    replacement = other is None and min(counts) > 0
    if replacement:
        other = shown[1]
        _require(other[0][0] != first and K < other[1] <= counts[first - 1] + 1)
    expected = [raw[0], other, *(w for w in raw[1:] if w != other)][:K] if other else raw
    _require(shown == expected)
    _exact(
        row["change"],
        "replacement" if replacement else "unchanged" if raw == shown else "reorder_only",
    )
    _exact(row["promoted_ranks"], [shown[1][1]] if replacement else [])
    _exact(row["removed_ranks"], [K] if replacement else [])
    _exact(row["overlap"], K - int(replacement))
    _exact(row["changed_positions"], sum(a != b for a, b in zip(raw, shown, strict=True)))

    _pool(row, {s for s, _ in raw + shown})
    return raw, shown


def _pool(row: Row, visible: set[Span]) -> None:
    # An unseen window can add at most one of these four anchors. Two anchors
    # in the same paper span more than the 900-character indexing window.
    counts = row["candidate_paper_counts"]
    known = list(visible)
    observed = _counts(known)
    hits = _counts(_hits(known))
    _require(all(n <= total for n, total in zip(observed, counts, strict=True)))
    possible = sum(min(2, hits[i] + counts[i] - observed[i]) for i in range(2))
    _count(row["candidate_contained"], possible, sum(hits))


def _fusion(rows: list[Row], visible: set[Span]) -> None:
    sparse, dense, fused, reranked = rows
    # Independent executions of the same fixed inputs should have compatible
    # channel totals. These aggregates cannot prove identity of unseen items.
    for field in ("candidates", "candidate_paper_counts", "candidate_contained"):
        _require(fused[field] == reranked[field])
    for i in (0, 1):
        base = dense["candidate_paper_counts"][i]
        extra = sparse["candidate_paper_counts"][i]
        _require(base <= fused["candidate_paper_counts"][i] <= base + min(extra, 32))
    anchors = dense["candidate_contained"]
    _require(anchors <= fused["candidate_contained"] <= anchors + sparse["candidate_contained"])
    # Each channel retains up to 32 windows. Even a displaced fifth sparse
    # window must survive that cut because at most one window is promoted.
    _pool(fused, visible)


def _summary(views: list[list[Window]]) -> Row:
    spans = [s for group in views for s, _ in group]
    return {
        "paper_counts": _counts(spans),
        "both_papers": sum(len({s[0] for s, _ in group}) == 2 for group in views),
        "unique_windows": len(set(spans)),
        "contained": len(_hits(spans)),
    }


def validate(data: object) -> None:
    """Reject unknown fields, malformed values and impossible promotions or aggregates."""
    meta = {
        "schema": "pdf-coverage-v1",
        "scope": "one_public_regression",
        "post_hoc": True,
        "formal_evaluation": False,
        "generation_repeated": False,
        "paid_requests": 0,
        "papers": 2,
        "queries": 4,
        "k": K,
        "anchors": [dict(paper=p, page=n, start=a, end=b) for p, n, a, b in ANCHORS],
    }
    doc = _record(data, " ".join((*meta, "runs")))
    _exact({key: doc[key] for key in meta}, meta)
    modes = _record(doc["runs"], " ".join(MODES))
    _require(tuple(modes) == MODES)
    visible: list[set[Span]] = [set() for _ in range(4)]
    for mode in MODES:
        run = _record(modes[mode], "searches summary")
        rows = _list(run["searches"], 4)
        views = [_search(row, mode, i) for i, row in enumerate(rows, 1)]
        for i, (raw, shown) in enumerate(views):
            visible[i].update(s for s, _ in raw + shown)
        _exact(
            run["summary"],
            {
                "relevance": _summary([raw for raw, _ in views]),
                "display": _summary([shown for _, shown in views]),
                "changes": {name: sum(row["change"] == name for row in rows) for name in CHANGES},
                "overlap": sum(row["overlap"] for row in rows),
                "changed_positions": sum(row["changed_positions"] for row in rows),
                "promoted_ranks": [n for row in rows for n in row["promoted_ranks"]],
                "removed_ranks": [n for row in rows for n in row["removed_ranks"]],
            },
        )
    for i, windows in enumerate(visible):
        _fusion([modes[mode]["searches"][i] for mode in MODES], windows)
