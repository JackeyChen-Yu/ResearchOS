"""Check only public, anonymized m9 rank records. No retrieval runtime or source data."""

import json
from collections.abc import Callable
from copy import deepcopy
from importlib import import_module
from pathlib import Path
from typing import Any, cast

import pytest

HERE = Path(__file__).resolve().parents[1] / "examples" / "phase11"
type Row = dict[str, Any]
type Validator = Callable[[object], None]


@pytest.fixture
def validate(monkeypatch: pytest.MonkeyPatch) -> Validator:
    monkeypatch.syspath_prepend(str(HERE))
    return cast(Validator, import_module("lineage_validation").validate)


@pytest.fixture
def data() -> Row:
    return cast(Row, json.loads((HERE / "m9-lineage.json").read_bytes()))


def test_published_lineage_is_read_only(validate: Validator, data: Row) -> None:
    before = deepcopy(data)
    validate(data)
    assert data == before
    # One supporting passage can satisfy several aspects, and vice versa.
    assert data["tasks"][0]["aspect_paths"]["101"] == 3
    assert data["tasks"][2]["required"] == 1 and data["tasks"][2]["targets"] == 2


@pytest.mark.parametrize(
    ("path", "replacement"),
    [
        ("question", "PRIVATE"),
        ("schema", "m9-lineage-v2"),
        ("mode", "formal_evaluation"),
        ("dataset_sha256", {"public.jsonl": "1" * 64}),
        ("model_sha256.reranker", {"tokenizer.json": "2" * 64}),
        ("profile.version", True),
        ("profile.rrf_k", 61),
        ("inference.runtime.numpy", "0.0.0"),
        ("inference.embedding.batch_size", 16),
        ("inference.reranker.path", "PRIVATE"),
        ("query_policy", "original"),
        ("paid_requests", False),
        ("local_searches", 19),
        ("k", 5.0),
        ("tasks", []),
        ("tasks.0.number", True),
        ("tasks.0.category", "synthesis"),
        ("tasks.0.targets", 2),
        ("tasks.0.required", 1),
        ("tasks.0.documents", 21),
        ("tasks.0.order_sha256", "A" * 64),
        ("tasks.0.order_sha256", "PRIVATE"),
        ("tasks.0.source_groups", ["PRIVATE"]),
        ("tasks.0.pool.0", [None, None, 1, False]),
        ("tasks.0.pool.0", [1, 1, 1, False, "PRIVATE"]),
        ("tasks.0.pool.0.0", False),
        ("tasks.0.pool.0.1", 1.0),
        ("tasks.0.pool.0.2", True),
        ("tasks.0.pool.0.3", 0),
        ("tasks.0.aspect_paths.000", False),
        ("tasks.0.aspect_paths.111", -1),
        ("tasks.0.outside_aspects", False),
        ("tasks.5.outside_aspects", 1),
    ],
)
def test_closed_schema_and_pinned_controls(
    validate: Validator, data: Row, path: str, replacement: object
) -> None:
    parent: Any = data
    *parts, last = path.split(".")
    for key in parts:
        parent = parent[int(key) if isinstance(parent, list) else key]
    parent[int(last) if isinstance(parent, list) else last] = replacement
    with pytest.raises(ValueError) as error:
        validate(data)
    assert "PRIVATE" not in str(error.value)


@pytest.mark.parametrize("column", [0, 1, 2])
def test_ranks_are_permutations(validate: Validator, data: Row, column: int) -> None:
    rows = [item for item in data["tasks"][0]["pool"] if item[column] is not None]
    rows[0][column] = rows[1][column]
    with pytest.raises(ValueError):
        validate(data)


def test_rrf_order_and_target_positions(validate: Validator, data: Row) -> None:
    pool = data["tasks"][0]["pool"]
    # Moving non-targets preserves every marginal target rank and every permutation.
    pool[0], pool[-2] = pool[-2], pool[0]
    with pytest.raises(ValueError):
        validate(data)
    pool[0], pool[-2] = pool[-2], pool[0]
    pool[0][2], pool[-1][2] = pool[-1][2], pool[0][2]
    with pytest.raises(ValueError):
        validate(data)


def test_aspect_paths_need_joint_support(validate: Validator, data: Row) -> None:
    # On question 15 both CE hits are also E5 hits. Keep all three totals
    # (3, 0, 2), but assign one aspect to CE alone, which is impossible.
    row = data["tasks"][14]
    row["aspect_paths"].update({"000": 0, "100": 2, "001": 1, "101": 1})
    with pytest.raises(ValueError):
        validate(data)


def test_equal_scores_cannot_reveal_hidden_input_order(validate: Validator, data: Row) -> None:
    pool = data["tasks"][2]["pool"]
    left, right = pool[27:29]
    assert not left[3] and not right[3] and left[:2] == right[1::-1]
    pool[27], pool[28] = right, left
    validate(data)


def test_missing_or_changed_reference(
    validate: Validator, data: Row, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(import_module("lineage_validation"), "__file__", str(tmp_path / "test.py"))
    with pytest.raises(ValueError):
        validate(data)
    (tmp_path / "m9-regression.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        validate(data)
