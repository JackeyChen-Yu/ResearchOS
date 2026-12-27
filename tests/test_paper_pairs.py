"""Recalculate coverage differences directly from anonymous public counts."""

import csv
import json
from importlib import import_module
from itertools import combinations
from pathlib import Path

import pytest


@pytest.fixture
def pairs(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("paper_pairs")


def test_all_m9_contrasts_and_single_paper_exclusions(pairs):
    first = pairs.SOURCE.read_bytes()
    data = pairs.analyze(first, pairs.SOURCE.with_name("m9-replay.json").read_bytes())
    assert data["new_requests"] == 0 and len(data["cases"]) == 20
    assert all(
        set(r) == {"number", "group", "documents", "category", "required", "covered"}
        for r in data["cases"]
    )
    for group, comparisons in data["slices"].items():
        rows = [r for r in json.loads(first)["tasks"] if group == "all" or r["category"] == group]
        for left, right in combinations(pairs.METHODS, 2):
            result = comparisons[left + "/" + right]
            delta = [
                int(r["results"][right]["top_k"]["outcome"] == "complete")
                - int(r["results"][left]["top_k"]["outcome"] == "complete")
                for r in rows
            ]
            removed = [100 * (sum(delta) - value) / (len(rows) - 1) for value in delta]
            assert result["sensitivity"] == (min(removed), max(removed))
            assert result["delta"] == 100 * sum(delta) / len(rows)
            assert result["groups"] == result["n"] == len(rows)
            assert result["gained"] == delta.count(1) and result["lost"] == delta.count(-1)
            assert result["tied"] == delta.count(0)
            assert (result["interval"] is None) == (len(rows) < 20)
    proof = data["slices"]["all"]["rrf/rerank"]
    assert proof["gained"] == proof["lost"] == 3
    assert proof["before"] == proof["after"] == 10
    assert proof["interval"] == (-25.0, 25.0)


def test_reject_foreign_records_duplicates_and_foreign_manifest(pairs, tmp_path):
    first, second = pairs.SOURCE.read_bytes(), pairs.SOURCE.with_name("m9-replay.json").read_bytes()
    for bad in (first, second + b"\n", b"unrelated"):
        with pytest.raises(ValueError):
            pairs.analyze(first, bad)
    (tmp_path / "manifest.json").write_bytes(b"{}")
    with pytest.raises(ValueError):
        pairs.analyze(first, second, tmp_path)


def test_cli_offline_reproducibility_and_no_overwrite(pairs, tmp_path, capsys):
    html, csv_path = tmp_path / "local.html", tmp_path / "out.csv"
    args = ["--output", str(html), "--csv", str(csv_path)]
    pairs.main(args)
    output = json.loads(capsys.readouterr().out)
    assert output["new_model_requests"] == 0 and not output["dataset_checked"]
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    assert len(rows) == 31 and all(len(row) == 15 for row in rows)
    assert sum(r[-2:] == ["N/A", "N/A"] for r in rows) == 20
    page = html.read_bytes()
    assert pairs.SLOT.encode() not in page and b"script src=" not in page
    with pytest.raises(SystemExit):
        pairs.main(args)
    assert page == html.read_bytes()
    duplicate = tmp_path / "other"
    with pytest.raises(SystemExit):
        pairs.main(["--output", str(duplicate), "--csv", str(duplicate)])
    assert not duplicate.exists()
