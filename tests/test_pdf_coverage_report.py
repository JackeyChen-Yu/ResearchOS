"""Cross-check the two previously published, public regression records with no models."""

import csv
import json
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def report(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("coverage_report")


def test_public_top_fives_match_earlier_writer_context(report, tmp_path):
    raw = report.SOURCE.read_bytes()
    replay = tmp_path / "replay.json"
    replay.write_bytes(raw)
    data = report.compare(raw, report.CONTEXT.read_bytes())
    assert sum(r["summary"]["changes"]["replacement"] for r in data["runs"].values()) == 14
    assert data["runs"]["rerank"]["flow"] == {
        "candidate": [0, 1, 2, 3],
        "relevance": [0, 3],
        "display": [0, 3],
        "ranked_context": [3],
    }
    for run in data["runs"].values():
        assert run["summary"]["display"]["both_papers"] == 4
        assert run["flow"]["display"] == run["flow"]["relevance"]
        selected = {
            report.location(w)
            for row in run["searches"]
            for w in row["display"]["windows"]
            if w["writer"]
        }
        assert len(selected) == 8
    page = tmp_path / "report.html"
    table = tmp_path / "report.csv"
    report.main(["--replay", str(replay), "--output", str(page), "--csv", str(table)])
    text = page.read_text(encoding="utf-8")
    assert "default-src 'none'" in text and report.SLOT not in text
    assert "feedback-regression" not in text and str(tmp_path) not in text
    with table.open(encoding="utf-8-sig", newline="") as stream:
        cells = list(csv.DictReader(stream))
    assert len(cells) == 160
    assert sum(not row["展示名次"] for row in cells) == 14
    assert {row["论文"] for row in cells} == {"ReAct", "Reflexion"}
    assert cells[6]["原名次"] == "18" and cells[6]["展示名次"] == "2"


def test_preflight_rejects_tampering_and_stale_archives(report, tmp_path):
    raw = report.SOURCE.read_bytes()
    context = json.loads(report.CONTEXT.read_bytes())
    context["runs"]["bm25"]["ranked_context"][0][2] += 1
    with pytest.raises(ValueError):
        report.compare(raw, json.dumps(context).encode())
    replay = tmp_path / "wrong.json"
    replay.write_bytes(raw.replace(b'"paid_requests": 0', b'"paid_requests": 0,"paid_requests": 0'))
    out = tmp_path / "unused.html"
    exist = tmp_path / "existing.csv"
    exist.write_bytes(b"mine")
    for args in (["--replay", str(f)] for f in (replay, report.SOURCE)):
        with pytest.raises(SystemExit):
            report.main(["--output", str(out), *args])
    for dest in (out, exist):
        with pytest.raises(SystemExit):
            report.main(["--output", str(out), "--csv", str(dest)])
    assert not out.exists()
    assert exist.read_bytes() == b"mine"


def test_shared_windows_require_same_physical_page_and_full_containment(report):
    anchor = (2, 5, 99, 501)
    assert report.matches(anchor, anchor)
    assert report.matches((2, 5, 0, 501), anchor)
    for loc in ((1, 5, 0, 600), (2, 6, 0, 600), (2, 5, 105, 600), (2, 5, 0, 500)):
        assert not report.matches(loc, anchor)
