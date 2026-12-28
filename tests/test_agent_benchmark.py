from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def bench(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    return import_module("agent_benchmark")


def test_reliability_counts_trials_not_successful_tasks(bench):
    attempts = {(q, i): i <= wins for q, wins in (("a", 2), ("b", 3), ("c", 0)) for i in (1, 2, 3)}
    result = bench.reliability(attempts, 3)
    assert result["pass@1"] == pytest.approx(5 / 9)
    assert result["pass@2"] == pytest.approx(2 / 3)
    assert result["pass^2"] == pytest.approx(4 / 9)
    assert result["pass@3"] == pytest.approx(2 / 3)
    assert result["pass^3"] == pytest.approx(1 / 3)
    attempts.pop(("c", 2))
    with pytest.raises(ValueError):
        bench.reliability(attempts, 3)


def test_pairs_cluster_repeated_trials_and_keep_missing_usage(bench):
    rows = [
        dict(
            task="t",
            strategy=s,
            repeat=i,
            strict=s == "F" and i == 1,
            retrieved=1,
            required=2,
            failures=[],
            seconds=i,
            category="fact_check",
            input_tokens=None if i == 2 else 24,
        )
        for s in ("B1", "F")
        for i in (1, 2)
    ]
    result = bench.compare(rows, {"t": 1}, 2, 2026)
    assert result["pairs"]["B1"]["success_delta_pp"] == 50
    assert result["pairs"]["B1"]["bootstrap_95_pp"] is None
    assert result["board"]["F"]["input_tokens"] is None
    with pytest.raises(ValueError):
        bench.compare([*rows, rows[0]], {"t": 1}, 2, 2026)


def test_ranking_separates_query_ranks_from_union(bench):
    from researchos.evaluation.dataset import Aspect, Label

    replay = import_module("agent_replay")
    label = Label(
        id="q",
        status="draft",
        aspects=(Aspect(id="a", patterns=("x",), source_groups=(("p",), ("q",))),),
    )
    result = replay.metrics(label, {"p": "1", "q": "2"}, [("x", "1"), ("2", "1"), ()])
    assert result["complete"] and result["hits"] == 2
    assert result["mrr"] == 0.5
    assert result["ndcg"] == pytest.approx((1 + 1 / (1 + 1.5849625)) / 3)


def test_skips_and_failures_cannot_pass_scenarios(bench, monkeypatch):
    from types import SimpleNamespace

    def run(cmd, **kwargs):
        target = Path(cmd[cmd.index("--junitxml") + 1])
        target.write_text(
            "<testsuite>"
            + "".join(
                f'<testcase name="test_{case.lower()}_x"><skipped/></testcase>'
                for case in bench.CASES
            )
            + "</testsuite>",
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bench.subprocess, "run", run)
    assert bench.scenarios(1)["metrics"]["pass@1"] == 0
