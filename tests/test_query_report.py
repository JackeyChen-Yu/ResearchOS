"""Archived retrieval-only trials. No labels, model loads or remote services."""

import csv
import json
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def report(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("query_report")


def records(report):
    return tuple(p.read_bytes() for p in report.TRIALS)


def test_archived_pairs_match_old_rrf_and_rerank(report, tmp_path):
    raw = records(report)
    data = report.compare(*raw)
    assert len(data["tasks"]) == 20
    group = data["summary"]["all"]
    assert [group["arms"][k]["recall"]["numerator"] for k in report.ARMS] == [
        15,
        15,
        20,
        23,
        18,
        22,
    ]
    assert [group["arms"][k]["coverage"]["numerator"] for k in report.ARMS] == [
        27,
        27,
        29,
        35,
        27,
        35,
    ]
    primary = group["contrasts"]["s11_minus_s00"]["recall"]
    assert primary["macro_delta_pp"] == 5
    assert primary["bootstrap_95_pp"][0] < 0 < primary["bootstrap_95_pp"][1]
    assert data["pairs"] == 3146 and data["passages_encoded"] == 1079
    assert [r["number"] for r in data["tasks"] if r["terms_truncated"]] == [8]
    assert sum(r["shared_targets_at_k"]["s00_s11"] for r in data["tasks"]) == 19
    assert all(len(t["arm_ms"]) == 6 for t in data["trials"])
    page, table = tmp_path / "page.html", tmp_path / "table.csv"
    args = ["--output", str(page), "--csv", str(table)]
    report.main(args)
    assert page.read_bytes() == report.render(data).encode()
    assert all(s not in page.read_text("utf-8") for s in ("http://", "https://", report.SLOT))
    with table.open(encoding="utf-8-sig", newline="") as stream:
        header, *rows = csv.reader(stream)
    assert len(header) == 12 and len(rows) == 120
    assert all(len(row) == 12 for row in rows)
    assert sum(int(row[7]) for row in rows[5::6]) == 22
    assert sum(int(row[-1]) for row in rows[5::6]) == 19
    with pytest.raises(SystemExit):
        report.main(args)
    with pytest.raises(SystemExit):
        report.main(["--csv", str(tmp_path / "new"), "--output", str(tmp_path / "new")])
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda d: d.update(protocol_sha256="invalid"),
        lambda d: d.update(paid_requests=True),
        lambda d: d.update(pairs=0),
        lambda d: d["profiles"]["rrf"].update(version=True),
        lambda d: d["runtime"].update(numpy="PRIVATE"),
        lambda d: d["model_sha256"]["reranker"].clear(),
        lambda d: d["tasks"].pop(),
        lambda d: d["tasks"][0].update(terms_truncated=0),
        lambda d: d["tasks"][0]["order"].reverse(),
        lambda d: d["tasks"][0]["arms"]["r0"].update(ranks=[18]),
        lambda d: d["tasks"][0]["arms"]["s11"].update(ms=float("nan")),
        lambda d: d["tasks"][0]["arms"]["s11"].update(ms=-1),
        lambda d: d["tasks"][0]["arms"]["s11"].update(trace="PRIVATE"),
        lambda d: d["tasks"][0]["arms"]["s11"].update(covered=2),
        lambda d: d["tasks"][0]["shared_targets_at_k"].update(s00_s11=0),
        lambda d: d["tasks"][1]["arms"]["s11"].update(ranks=[1, 1, 2]),
        lambda d: d["tasks"][1].update(shared_targets_in_pool=2),
        lambda d: d["tasks"][9]["arms"]["s01"].update(ranks=[1]),
        lambda d: d.update(retrieval_ms=0),
    ],
)
def test_two_matching_records_are_not_sufficient(report, corrupt):
    def altered(raw):
        data = json.loads(raw)
        corrupt(data)
        return json.dumps(data).encode()

    with pytest.raises(ValueError):
        report.compare(*(altered(r) for r in records(report)))


def test_repeat_checks_rank_even_if_recall_unchanged(report):
    first, second = records(report)
    data = json.loads(second)
    data["tasks"][0]["arms"]["s11"]["ranks"] = [4]
    with pytest.raises(ValueError):
        report.compare(first, json.dumps(data).encode())
    with pytest.raises(ValueError):
        report.compare(first, first)
    data = json.loads(first)
    data["model_load_ms"] += 1
    with pytest.raises(ValueError):
        report.compare(first, json.dumps(data).encode())


def test_common_sparse_evidence_and_possible_overlap(report):
    row = json.loads(records(report)[0])["tasks"][0]
    row.update(documents=64, targets=2, required=2, shared_pool=32, shared_targets_in_pool=2)
    for arm in row["arms"].values():
        arm.update(pool=32, hits=1, covered=1, ranks=[1, 7], pool_covered=2)
    common = row["shared_targets_at_k"]
    common.update(dict.fromkeys(common, 1))
    top = {"targets": 2, "required": 2, "covered": 1}
    candidates = {"passages": 32, "target_hits": 2, "target_ranks": [1, 7], "covered": 2}
    old = {
        **row,
        "results": dict.fromkeys(
            ["bm25", "rrf", "rerank"], {"candidates": candidates, "top_k": top}
        ),
    }
    report._check_task(row, old)
    with pytest.raises(ValueError):
        report._check_task({**row, "shared_pool": 31}, old)
    common.update(dict.fromkeys(common, 0))
    with pytest.raises(ValueError):
        report._check_task(row, old)


def test_truncated_and_duplicate_keys_never_publish(report, tmp_path, capsys):
    a, b = records(report)
    path = tmp_path / "broken.json"
    for raw in (a[:-2], b'{"PRIVATE":1,"PRIVATE":2}', b"[]", b"\xff"):
        path.write_bytes(raw)
        output = tmp_path / "empty"
        with pytest.raises(SystemExit):
            report.main(["--trials", str(path), str(report.TRIALS[1]), "--output", str(output)])
        assert not output.exists()
        assert "PRIVATE" not in capsys.readouterr().err
