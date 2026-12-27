"""Check only the public numeric export. No PDF, model or retrieval code."""

import json
from collections.abc import Callable
from copy import deepcopy
from importlib import import_module
from pathlib import Path
from typing import Any, cast

import pytest

HERE = Path(__file__).resolve().parents[1] / "examples" / "phase11"
Validator = Callable[[object], None]


@pytest.fixture
def validate(monkeypatch: pytest.MonkeyPatch) -> Validator:
    monkeypatch.syspath_prepend(str(HERE))
    return cast(Validator, import_module("coverage_validation").validate)


@pytest.fixture
def data() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((HERE / "pdf-coverage.json").read_bytes()))


def test_public_probe_is_valid_and_read_only(validate: Validator, data: dict[str, Any]) -> None:
    before = deepcopy(data)
    validate(data)
    assert data == before


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("post_hoc", 1),
        ("formal_evaluation", True),
        ("paid_requests", False),
        ("anchors.0.start", 2544),
        ("anchors.0.paper", True),
        ("runs.bm25.searches.0.number", 1.0),
        ("runs.bm25.searches.0.k", 6),
        ("runs.bm25.searches.0.candidate_contained", -1),
        ("runs.bm25.searches.0.candidate_paper_counts.0", True),
        ("runs.bm25.searches.0.relevance.windows.0.start", -1),
        ("runs.bm25.searches.0.relevance.windows.0.page", 34),
        ("runs.bm25.searches.0.display.windows.1.rank", False),
        ("runs.bm25.searches.0.display.windows.1.end", 50001),
        ("runs.bm25.searches.0.display.papers", 1),
        ("runs.bm25.searches.0.display.contained", 1.0),
        ("runs.bm25.searches.0.changed_positions", 3),
        ("runs.bm25.searches.0.overlap", 5),
        ("runs.bm25.searches.0.removed_ranks", []),
        ("runs.bm25.searches.0.change", "reorder_only"),
        ("runs.bm25.summary.changes.replacement", 3),
        ("runs.bm25.summary.display.paper_counts", [20, 0]),
        ("runs.bm25.summary.relevance.both_papers", True),
        ("runs.embedding.summary.display.unique_windows", 21),
        ("runs.rrf.summary.relevance.contained", 5),
        ("runs.rerank.summary.promoted_ranks", []),
    ],
)
def test_counts_types_and_coordinates_are_strict(
    validate: Validator, data: dict[str, Any], path: str, value: object
) -> None:
    parent: Any = data
    *keys, final = path.split(".")
    for key in keys:
        parent = parent[int(key) if key.isdigit() else key]
    parent[int(final) if final.isdigit() else final] = value
    with pytest.raises(ValueError):
        validate(data)


def test_closed_schema_and_order(validate: Validator, data: dict[str, Any]) -> None:
    invalid: tuple[object, ...] = (None, [], {"runs": {}})
    for value in invalid:
        with pytest.raises(ValueError):
            validate(value)
    modes = data["runs"]
    with pytest.raises(ValueError):
        validate({**data, "runs": dict(reversed(list(modes.items())))})
    rows = modes["bm25"]["searches"]
    rows.reverse()
    with pytest.raises(ValueError):
        validate(data)
    rows.reverse()
    rows[0]["display"]["windows"][0]["excerpt"] = "PRIVATE"
    with pytest.raises(ValueError) as error:
        validate(data)
    assert "PRIVATE" not in str(error.value)


def test_counts_alone_do_not_establish_window_identity(
    validate: Validator, data: dict[str, Any]
) -> None:
    row = data["runs"]["bm25"]["searches"][0]
    shown = row["display"]["windows"]
    shown[2], shown[3] = shown[3], shown[2]
    with pytest.raises(ValueError):
        validate(data)
    shown[2], shown[3] = shown[3], shown[2]
    shown[2].update({k: shown[3][k] for k in ("page", "start", "end")})
    with pytest.raises(ValueError):
        validate(data)


def test_promotion_must_be_first_of_other_paper(validate: Validator, data: dict[str, Any]) -> None:
    run = data["runs"]["bm25"]
    row = run["searches"][0]
    arm = row["display"]["windows"]
    impossible = row["candidate_paper_counts"][arm[0]["paper"] - 1] + 2
    assert impossible <= row["candidates"]
    arm[1]["rank"] = row["promoted_ranks"][0] = run["summary"]["promoted_ranks"][0] = impossible
    with pytest.raises(ValueError):
        validate(data)


def test_reordering_within_window_is_not_replacement(
    validate: Validator, data: dict[str, Any]
) -> None:
    # Construct the missing boundary case from the same spans. The first
    # window from the other paper now has raw rank 5 instead of being outside.
    run = data["runs"]["bm25"]
    for row in run["searches"]:
        shown = row["display"]
        shown["windows"][1]["rank"] = 5
        raw = deepcopy(shown)
        raw["windows"].append(raw["windows"].pop(1))
        row.update(
            relevance=raw, change="reorder_only", promoted_ranks=[], removed_ranks=[], overlap=5
        )
    totals = run["summary"]
    totals.update(
        relevance=deepcopy(totals["display"]),
        overlap=20,
        promoted_ranks=[],
        removed_ranks=[],
        changes={"unchanged": 0, "reorder_only": 4, "replacement": 0},
    )
    validate(data)
    run["searches"][0]["display"]["windows"][1]["rank"] = 6
    with pytest.raises(ValueError):
        validate(data)


def test_incompatible_rrf_and_rerank_candidate_counts(
    validate: Validator, data: dict[str, Any]
) -> None:
    row = data["runs"]["rerank"]["searches"][0]
    row["candidates"] += 1
    row["candidate_paper_counts"][0] += 1
    with pytest.raises(ValueError):
        validate(data)
