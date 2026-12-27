"""Synthetic counts for the fixed-query 2 × 2 contrasts. No model or dataset."""

import json
from importlib import import_module
from math import fsum
from pathlib import Path
from random import Random
from statistics import quantiles
from types import ModuleType
from typing import Any

import pytest

KEYS = ("r0", "r1", "s00", "s01", "s10", "s11")
type Row = dict[str, Any]


@pytest.fixture
def calc(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("query_effects")


def sample() -> list[Row]:
    return [
        {
            "number": n,
            "category": "fact_check" if n <= 12 else "synthesis",
            "targets": 1,
            "required": 2,
            "arms": {k: {"hits": 0, "covered": 0, "title": "PRIVATE"} for k in KEYS},
            "question": "PRIVATE",
        }
        for n in range(1, 21)
    ]


def test_macro_micro_and_paired_bootstrap_keep_different_denominators(calc: ModuleType) -> None:
    rows = sample()
    rows[0]["arms"]["s11"].update(hits=1, covered=2)
    rows[-1].update(targets=4, required=1)
    rows[-1]["arms"]["s00"].update(hits=1, covered=1)
    result = calc.effects(rows)
    assert json.loads(json.dumps(result, allow_nan=False)) == result == calc.effects(rows)
    assert "PRIVATE" not in json.dumps(result)
    assert {k: g["questions"] for k, g in result.items()} == {
        "all": 20,
        "fact_check": 12,
        "synthesis": 8,
    }
    overall = result["all"]
    assert set(overall["arms"]) == set(KEYS)
    assert overall["arms"]["s00"]["recall"] == {
        "numerator": 1,
        "denominator": 23,
        "macro": 1 / 80,
        "micro": 1 / 23,
    }
    assert overall["arms"]["s11"]["coverage"] == {
        "numerator": 2,
        "denominator": 39,
        "macro": 1 / 20,
        "micro": 2 / 39,
    }
    joint = overall["contrasts"]["s11_minus_s00"]
    recall, coverage = joint["recall"], joint["coverage"]
    assert (recall["improved"], recall["tied"], recall["regressed"]) == (1, 18, 1)
    assert recall["numerator_delta"] == recall["micro_delta_pp"] == 0
    assert recall["denominator"] == 23 and recall["macro_delta_pp"] == pytest.approx(3.75)
    assert coverage["numerator_delta"] == 1 and coverage["macro_delta_pp"] == 0
    assert coverage["denominator"] == 39 and coverage["micro_delta_pp"] == pytest.approx(100 / 39)
    # Resample 20 whole questions, including the 18 ties, never individual passages.
    rng = Random(2026)
    changes = [1.0, *([0.0] * 18), -0.25]
    means = [100 * fsum(rng.choices(changes, k=20)) / 20 for _ in range(2000)]
    edges = quantiles(means, n=40, method="inclusive")
    assert recall["bootstrap_95_pp"] == pytest.approx([edges[0], edges[-1]])
    for key in ("fact_check", "synthesis"):
        for contrast in result[key]["contrasts"].values():
            for values in contrast.values():
                assert values["bootstrap_95_pp"] is None
                assert (
                    sum(values[k] for k in ("improved", "tied", "regressed"))
                    == result[key]["questions"]
                )
    assert result["fact_check"]["contrasts"]["s11_minus_s00"]["recall"]["improved"] == 1
    assert result["synthesis"]["contrasts"]["s11_minus_s00"]["recall"]["regressed"] == 1


def test_signed_conditional_effects_interaction_and_rrf_controls(calc: ModuleType) -> None:
    rows = sample()
    for row in rows:
        row.update(targets=5, required=10)
        for key, n in zip(KEYS, (2, 3, 1, 4, 2, 3), strict=True):
            row["arms"][key].update(hits=n, covered=n)
    contrasts = calc.effects(rows)["all"]["contrasts"]
    expected = {
        "s10_minus_s00": 1,
        "s11_minus_s01": -1,
        "s01_minus_s00": 3,
        "s11_minus_s10": 1,
        "interaction": -2,
        "s11_minus_s00": 2,
        "r1_minus_r0": 1,
        "s00_minus_r0": -1,
        "s11_minus_r1": 0,
    }
    assert contrasts.keys() == expected.keys()
    for key, delta in expected.items():
        for metric, factor in (("recall", 20), ("coverage", 10)):
            score = contrasts[key][metric]
            assert score["numerator_delta"] == 20 * delta
            assert score["micro_delta_pp"] == pytest.approx(factor * delta)
            assert score["macro_delta_pp"] == pytest.approx(factor * delta)
            assert score["bootstrap_95_pp"] == pytest.approx([factor * delta] * 2)
            outcome = "improved" if delta > 0 else "regressed" if delta < 0 else "tied"
            assert score[outcome] == 20


def test_interaction_uses_signed_counts_before_division_and_is_not_clipped(
    calc: ModuleType,
) -> None:
    rows = sample()
    for row in rows:
        row.update(targets=7)
        for key, n in zip(KEYS[2:], (1, 2, 4, 5), strict=True):
            row["arms"][key].update(hits=n, covered=2 if key in ("s00", "s11") else 0)
    interaction = calc.effects(rows)["all"]["contrasts"]["interaction"]
    assert interaction["recall"]["tied"] == 20
    assert interaction["recall"]["bootstrap_95_pp"] == [0.0, 0.0]
    assert interaction["coverage"]["macro_delta_pp"] == 200
    assert interaction["coverage"]["improved"] == 20


@pytest.mark.parametrize(
    "update",
    [
        {"number": 2},
        {"number": True},
        {"category": "synthesis"},
        {"category": "unknown"},
        {"targets": 0},
        {"targets": True},
        {"required": -1},
        {"required": 2.0},
        {"arms": None},
        {"arms": {}},
    ],
)
def test_reject_malformed_questions(calc: ModuleType, update: Row) -> None:
    rows = sample()
    rows[0].update(update)
    with pytest.raises(ValueError):
        calc.effects(rows)


@pytest.mark.parametrize(
    "arm",
    [
        None,
        {},
        {"hits": 1},
        {"hits": 1.0, "covered": 0},
        {"hits": -1, "covered": 0},
        {"hits": True, "covered": 0},
        {"hits": 1, "covered": False},
        {"hits": 1, "covered": 3},
        {"hits": 0, "covered": 1},
        {"hits": 2, "covered": 1},
    ],
)
def test_reject_missing_and_impossible_counts(calc: ModuleType, arm: object) -> None:
    rows = sample()
    rows[-1]["arms"]["r1"] = arm
    with pytest.raises(ValueError):
        calc.effects(rows)


def test_require_exact_questions_arms_and_top_five(calc: ModuleType) -> None:
    rows = sample()
    for malformed in ([], rows[:-1], rows + [rows[-1]], rows[::-1]):
        with pytest.raises(ValueError):
            calc.effects(malformed)
    arms = rows[0]["arms"]
    arms["extra"] = arms["s11"]
    with pytest.raises(ValueError):
        calc.effects(rows)
    del arms["s11"]
    with pytest.raises(ValueError):
        calc.effects(rows)
    arms["s11"] = arms.pop("extra")
    rows[0]["targets"] = 6
    arms["s11"]["hits"] = 6
    with pytest.raises(ValueError):
        calc.effects(rows)
