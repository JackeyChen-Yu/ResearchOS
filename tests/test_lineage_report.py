"""Public aggregate cross-checks only. These tests require neither a model nor the dataset."""

import csv
import json
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def report(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("lineage_report")


def test_concordance_counts_only_common_pairs(report):
    first = {1: 1, 2: 2, 3: 3, 4: 4}
    second = {1: 7, 2: 2, 3: 1, 5: 3}
    assert report.concordance(first, second) == {
        "shared_top": 2,
        "common": 3,
        "inverted": 3,
        "comparable": 3,
    }
    assert report.concordance({3: 1}, {4: 1})["comparable"] == 0
    assert report.path_of([None, 5, 6]) == "010"


def test_case_level_identity_and_source_groups_are_distinct(report):
    data = report.analyze(report.SOURCE.read_bytes())
    all_rows = data["groups"]["all"]
    assert all_rows["targets"]["hits"] == [20, 15, 20]
    assert all_rows["aspects"]["hits"] == [34, 27, 29]
    assert all_rows["targets"]["paths"]["101"] == 5
    assert all_rows["aspects"]["paths"]["101"] == 7
    assert all_rows["targets"]["outside"] == 5
    assert all_rows["targets"]["never_in_top"] == 10
    assert all_rows["lexical_only"] == 187 and all_rows["lexical_only_targets"] == 0
    assert all_rows["orders"]["dense_rerank"]["shared_top"] == 46
    assert all_rows["orders"]["fusion_rerank"]["common"] == 780
    assert data["tasks"][12]["targets"]["hits"] == [1, 1, 0]
    assert data["tasks"][12]["aspects"]["hits"] == [4, 4, 0]
    for key in report.METRICS:
        for path in report.PATHS:
            assert (
                sum(
                    data["groups"][group][key]["paths"][path]
                    for group in ("synthesis", "fact_check")
                )
                == all_rows[key]["paths"][path]
            )


def test_real_rescoring_is_distinct_from_the_fixed_score_filter(report):
    raw = report.SOURCE.read_bytes()
    trial = report.SOURCE.with_name("m9-dense-rerank.json").read_bytes()
    data = report.analyze(raw)
    report.attach_dense(data, raw, trial)
    totals = data["dense"]["all"]
    assert totals["scores"] == 440
    assert [r["pool"] for r in totals["steps"]] == [780, 593, 593, 593]
    assert [r["hits"] for r in totals["steps"]] == [20, 21, 21, 19]
    assert [r["covered"] for r in totals["steps"]] == [29, 33, 33, 28]
    assert [r["changed_sets"] for r in totals["steps"]] == [0, 6, 0, 8]
    assert [r["changed_slots"] for r in totals["steps"]] == [0, 16, 0, 22]
    assert [s["covered"] for s in data["tasks"][12]["dense"]["steps"]] == [0, 4, 4, 0]


def test_exports_disclose_counts_only_and_replay_binds_both_files(report, tmp_path, capsys):
    raw = report.SOURCE.read_bytes()
    trial = report.SOURCE.with_name("m9-dense-rerank.json").read_bytes()
    fresh = tmp_path / "lineage.json"
    extra = tmp_path / "dense.json"
    fresh.write_bytes(raw)
    extra.write_bytes(trial)
    page, table = tmp_path / "view.html", tmp_path / "case.csv"
    args = [
        "--replay",
        str(fresh),
        "--dense-replay",
        str(extra),
        "--output",
        str(page),
        "--csv",
        str(table),
    ]
    report.main(args)
    assert json.loads(capsys.readouterr().out)["dense"]["scores"] == 440
    text = page.read_text(encoding="utf-8")
    assert "default-src 'none'" in text and report.SLOT not in text
    assert "order_sha256" not in text and str(tmp_path) not in text
    with table.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 20 and all(None not in row and None not in row.values() for row in rows)
    assert sum(int(r["段落101"]) for r in rows) == 5
    assert sum(int(r["向量池重算覆盖"]) for r in rows) == 28
    with pytest.raises(SystemExit):
        report.main(args)
    assert page.read_text(encoding="utf-8") == text


def test_rejects_mismatched_order_digests_and_duplicate_fields(report, tmp_path):
    raw = report.SOURCE.read_bytes()
    doc = json.loads(raw)
    doc["tasks"][0]["order_sha256"] = "f" * 64
    with pytest.raises(ValueError):
        report.analyze(raw, json.dumps(doc).encode())
    with pytest.raises(ValueError):
        report.analyze(raw.replace(b'"k": 5', b'"k": 4,"k": 5'))
    out = tmp_path / "kept.csv"
    with pytest.raises(SystemExit):
        report.main(["--csv", str(out), "--output", str(out)])
    assert not out.exists()
