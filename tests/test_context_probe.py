from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    return import_module("probe_context")


def test_historical_rows_resolve_to_tests_without_identifiers_in_search_text(probe):
    tests, rows, other = probe.passages(probe.ROOT)
    assert not any(probe.CASE_ID.search(item.text) for item in tests + rows + other)
    assert all(item.node for item in tests)
    assert {t.case for t in tests if t.case} == {row.case for row in rows} == probe.CASES.keys()


def test_wrong_labels_and_zero_overlap_are_not_hits(probe, tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "CASES", {"S01": ("alpha", "none"), "S02": ("beta", "none")})
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_cases.py").write_text(
        "def test_s01_a(): pass\ndef test_s02_b(): pass\n", encoding="utf-8"
    )
    (tmp_path / "PROGRESS.md").write_text("| S01 | alpha |\n| S02 | beta |\n", encoding="utf-8")
    assert not probe.find(tmp_path, "none")
    assert "_s01_" in probe.find(tmp_path, "alpha")[0]
    report = probe.probe(tmp_path)
    assert report["top3_loss_if_removed"] == {"S01": 1, "S02": 1}
    assert report["results"]["code"]["top3"] == report["results"]["shifted"]["top3"] == 0
    assert report["results"]["rows"]["top3"] == report["results"]["log"]["top3"] == 2
