"""The preview experiment runs on fixtures here, and the archived public replay needs no model."""

import json
from importlib import import_module
from pathlib import Path

import pytest
from test_hybrid_search import Axes

from researchos.contracts import SearchArgs
from researchos.persistence.library import page_documents
from researchos.tools import embedding
from researchos.tools.local import LocalCorpus


@pytest.fixture
def report(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("preview_report")


def test_recorded_public_preview_matches_in_full(report, tmp_path, capsys):
    report.main([])
    result = json.loads(capsys.readouterr().out)
    assert result["paid_requests"] == 0
    assert result["local_searches"] == 28
    assert result["identical_searches_per_session"] == 7
    assert [r["encoded_passages"] for r in result["sessions"]] == [1016, 508, 508, 1016]
    assert all(r["encoded_queries"] == 7 for r in result["sessions"])
    files = []
    for i, session in enumerate(json.loads(report.DEFAULT.read_bytes())["sessions"]):
        path = tmp_path / f"{i}.json"
        path.write_text(json.dumps(session), encoding="utf-8")
        files.append(str(path))
    report.main(files)
    assert json.loads(capsys.readouterr().out) == result
    target = tmp_path / "preview.html"
    report.main(["--html", str(target)])
    html = target.read_text(encoding="utf8")
    assert "52.908 秒" in html and "0.151 秒" in html
    assert html.count('<div class="line">') == 4
    assert "<script" not in html and "results_sha256" not in html and "http:" not in html
    with pytest.raises(SystemExit):
        report.main(["--html", str(target)])
    assert target.read_text(encoding="utf8") == html
    with pytest.raises(SystemExit):
        report.main(files[::-1][1:])


@pytest.mark.parametrize(
    "field,value",
    [
        ("results_sha256", "b" * 64),
        ("elapsed_ms", float("nan")),
        ("selection", "AB"),
        ("method", "bm25"),
        ("encoded_passages", 163),
        ("encoded_queries", False),
        ("windows", 254),
        ("raw", "PRIVATE"),
    ],
)
def test_recorded_preview_rejects_inconsistent_revisits(report, field, value):
    data = json.loads(report.DEFAULT.read_bytes())
    data["sessions"][1]["searches"][3][field] = value
    with pytest.raises(ValueError):
        report.compare(data)


def test_preview_rejects_model_runtime_or_trajectory_drift(report):
    for change in [
        lambda s: s[1]["inference"]["runtime"].update(numpy="0.0.1"),
        lambda s: s[2].update(paid_requests=False),
        lambda s: s[0].update(policy="bounded"),
        lambda s: s[1]["searches"].pop(),
        lambda s: s.pop(),
        lambda s: s[3].update(protocol_sha256="c" * 64),
    ]:
        data = json.loads(report.DEFAULT.read_bytes())
        change(data["sessions"])
        with pytest.raises(ValueError):
            report.compare(data)


def test_probe_reencodes_queries_and_never_includes_content(report, tmp_path, monkeypatch):
    probe = import_module("probe_pdf_preview")
    docs = [
        page
        for i in (1, 2)
        for page in page_documents(
            str(i) * 32,
            "PRIVATE",
            str(i) * 64,
            ["", *(f"PRIVATE feedback {i} {n}" for n in range(6))],
        )
    ]
    queries = [SearchArgs(terms=("feedback", str(i)), match="any", limit=5) for i in range(4)]
    encoder = Axes()
    monkeypatch.setattr(probe, "inputs", lambda _: (LocalCorpus(docs), queries, []))
    monkeypatch.setattr(probe, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    a = probe.run([], tmp_path, True)
    b = probe.run([], tmp_path, False)
    assert len(encoder.queries) == 14 and len(encoder.seen) == 72
    assert "PRIVATE" not in json.dumps([a, b])
    assert [r["results_sha256"] for r in a["searches"]] == [
        r["results_sha256"] for r in b["searches"]
    ]
    assert [r["encoded_passages"] for r in b["searches"]] == [6, 6, 12, 0, 0, 0, 0]
    dest = tmp_path / "existing.json"
    dest.write_bytes(b"unchanged")
    with pytest.raises(SystemExit):
        probe.main(["a", "b", "--output", str(dest)])
    assert dest.read_bytes() == b"unchanged"
