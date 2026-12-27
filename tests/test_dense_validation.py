"""Integrity checks on already anonymized ranking files. No model or task input."""

import json
from collections.abc import Callable
from copy import deepcopy
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from typing import Any, cast

import pytest

HERE = Path(__file__).resolve().parents[1] / "examples" / "phase11"
SOURCE = (HERE / "m9-lineage.json").read_bytes()
type Row = dict[str, Any]
type Validator = Callable[[object, bytes], None]


@pytest.fixture
def check(monkeypatch: pytest.MonkeyPatch) -> Validator:
    monkeypatch.syspath_prepend(str(HERE))
    return cast(Validator, import_module("dense_validation").validate_dense)


@pytest.fixture
def data() -> Row:
    return cast(Row, json.loads((HERE / "m9-dense-rerank.json").read_bytes()))


def filtered(number: int) -> list[int]:
    pool = json.loads(SOURCE)["tasks"][number - 1]["pool"]
    dense = [i for i, item in enumerate(pool, 1) if item[1] is not None]
    return sorted(dense, key=lambda slot: pool[slot - 1][2])


def test_public_record_and_source_pin(check: Validator, data: Row) -> None:
    before = deepcopy(data)
    check(data, SOURCE)
    assert data == before
    assert (data["full_pairs"], data["dense_pairs"]) == (780, 593)
    changed = SOURCE + b" "
    data["lineage_sha256"] = sha256(changed).hexdigest()
    for raw in (SOURCE, changed, b"invalid"):
        with pytest.raises(ValueError):
            check(data, raw)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("schema", "m9-dense-rerank-v2"),
        ("query_policy", "raw"),
        ("mode", "formal"),
        ("paid_requests", False),
        ("local_searches", 40),
        ("batch_size", 16),
        ("full_pairs", 779),
        ("dense_pairs", 593.0),
        ("k", 10),
        ("query", "PRIVATE"),
        ("tasks", []),
        ("tasks.0.number", True),
        ("tasks.0.scores", ["PRIVATE"]),
        ("tasks.0.dense_ce.0", True),
        ("tasks.0.retied", None),
        ("tasks.0.retied", [1]),
        ("tasks.0.changed_scores", False),
        ("tasks.0.changed_scores", 21),
        ("tasks.0.dense_covered", 4),
        ("tasks.0.retied_covered", 1),
        ("tasks.0.filtered_covered", False),
    ],
)
def test_strict_controls_types_and_privacy(
    check: Validator, data: Row, path: str, value: object
) -> None:
    parent: Any = data
    *parts, last = path.split(".")
    for key in parts:
        parent = parent[int(key) if isinstance(parent, list) else key]
    parent[int(last) if isinstance(parent, list) else last] = value
    with pytest.raises(ValueError) as error:
        check(data, SOURCE)
    assert "PRIVATE" not in str(error.value)


def test_sparse_only_slot_or_duplicate_cannot_enter_e5(check: Validator, data: Row) -> None:
    order = data["tasks"][2]["dense_ce"]
    for slot in (order[1], next(i for i in range(1, 44) if i not in order)):
        order[0] = slot
        with pytest.raises(ValueError):
            check(data, SOURCE)


@pytest.mark.parametrize(
    ("number", "index"),
    [
        (1, 5),  # Already in E5 order.
        (1, 6),  # Full CE order was descending in RRF slots, so it cannot be a tie.
        (5, 23),  # Slots 15 and 16 straddle sparse-only slot 28 in full CE order.
    ],
)
def test_impossible_tie_block(check: Validator, data: Row, number: int, index: int) -> None:
    row = data["tasks"][number - 1]
    order = filtered(number)
    order[index], order[index + 1] = order[index + 1], order[index]
    row.update(retied=order, dense_ce=order, changed_scores=0)
    row["dense_covered"] = row["retied_covered"] = row["filtered_covered"]
    with pytest.raises(ValueError):
        check(data, SOURCE)


def test_tie_only_change_is_possible_without_new_scores(check: Validator, data: Row) -> None:
    row = data["tasks"][0]
    order = filtered(1)
    row.update(retied=order, dense_ce=order, changed_scores=0)
    with pytest.raises(ValueError):  # Identical tie order must use [].
        check(data, SOURCE)
    # Reversing these slots is consistent with a tie, not proof of one.
    assert order[11:13] == [7, 8]
    order[11:13] = [8, 7]
    check(data, SOURCE)


def test_unchanged_scores_preserve_relative_order(check: Validator, data: Row) -> None:
    row = data["tasks"][0]
    order = filtered(1)
    order[-3:] = reversed(order[-3:])
    row.update(retied=[], dense_ce=order)
    for changes in (0, 1):
        row["changed_scores"] = changes
        with pytest.raises(ValueError):
            check(data, SOURCE)
    row["changed_scores"] = 2
    check(data, SOURCE)


def test_all_arms_must_share_aspect_groups(check: Validator, data: Row) -> None:
    # On question 13 the filtered top five contain one target. Its exact
    # coverage isn't published by lineage, but an identical hit must agree.
    row = data["tasks"][12]
    row.update(retied=[], dense_ce=filtered(13), changed_scores=0)
    row["dense_covered"] = row["retied_covered"] = row["filtered_covered"]
    check(data, SOURCE)
    row["dense_covered"] = 1 if row["filtered_covered"] != 1 else 2
    with pytest.raises(ValueError):
        check(data, SOURCE)
