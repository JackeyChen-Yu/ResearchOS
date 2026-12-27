"""Read only redacted development counters. Never load a model or a question set."""

import json
from importlib import import_module
from pathlib import Path

import pytest
from test_view_probe import unpack


@pytest.fixture
def records(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    view = import_module("view_probe")
    a = view.SOURCE.with_name("m9-depth.json").read_bytes()
    b = view.SOURCE.with_name("m9-depth-replay.json").read_bytes()
    return view, a, b


def test_two_independent_trials_render_only_checked_rows(records, tmp_path):
    view, a, b = records
    first = tmp_path / "trial-a.json"
    second = tmp_path / "trial-b.json"
    destination = tmp_path / "depth.html"
    source = json.loads(a)
    source["tasks"][0]["text"] = "never include arbitrary task fields"
    first.write_text(json.dumps(source), encoding="utf-8")
    second.write_bytes(b)
    assert view.main(["--depth", str(first), str(second), "--output", str(destination)]) == 0
    html = destination.read_text(encoding="utf-8")
    assert "never include" not in html
    payload = unpack(html)
    assert len(payload["depth"]["hashes"]) == 2
    rows = payload["depth"]["rows"]
    assert len(rows) == 20
    assert sum(row["full"]["pairs"] for row in rows) == 780
    assert sum(row["full"]["top"]["covered"] for row in rows) == 29
    for result in rows:
        pairs = [result[d]["pairs"] for d in view.DEPTHS]
        assert sorted(pairs) == pairs
        assert all(len(item["ms"]) == 2 for item in result.values())
    for widget in ("depth-options", "depth-body", "depth-grid", "depth-summary", "depth-detail"):
        assert f'id="{widget}"' in html


@pytest.mark.parametrize(
    "issue",
    [
        "negative",
        "pairs",
        "wrong-file",
        "duplicate",
        "schedule",
        "reference",
        "two-policies",
        "warmup",
        "runtime",
        "summary",
        "inconsistent-label",
        "full",
        "unknown-rank",
        "forged-group",
    ],
)
def test_reject_bad_or_mixed_depth_trials(records, issue):
    view, a, b = records
    master = view.SOURCE.read_bytes()
    data = view.payload(master)
    copy = json.loads(b)
    task = copy["tasks"][0]
    arm = task["depths"]["8"]
    if issue == "negative":
        arm["rerank_ms"] = -1
    elif issue == "pairs":
        arm["pairs"] = False
    elif issue == "wrong-file":
        copy["dataset_sha256"]["public.jsonl"] = "0" * 64
    elif issue == "duplicate":
        # Different serialization of a single run is not a second measurement.
        copy = json.loads(a)
    elif issue == "schedule":
        task["order"].reverse()
    elif issue == "two-policies":
        copy.update(query="fixed_query", query_policy="fixed_query")
    elif issue == "reference":
        copy["reference"]["same_full_top_k"] = False
    elif issue == "warmup":
        copy["warmup"]["excluded"] = False
    elif issue == "runtime":
        copy["runtime"]["numpy"] = "unrelated"
    elif issue == "summary":
        copy["summary"]["all"]["depths"]["16"]["pairs"] += 1
    elif issue == "inconsistent-label":
        arm["top_k"]["required"] += 1
    elif issue == "full":
        task["depths"]["full"]["top_k"]["passages"] += 1
    elif issue == "unknown-rank":
        arm["prefix"]["target_ranks"] = [9999]
    elif issue == "forged-group":
        copy["summary"]["synthesis"]["rrf"]["search_ms"] += 1000
    with pytest.raises(ValueError):
        view.depth_comparison(a, json.dumps(copy).encode(), master, data)


def test_reject_ambiguous_fields_without_creating_output(records, tmp_path):
    view, a, b = records
    first = tmp_path / "trial.json"
    second = tmp_path / "replay.json"
    first.write_bytes(b'{"paid_requests": 1,' + a[1:])
    second.write_bytes(b)
    out = tmp_path / "unsafe.html"
    with pytest.raises(SystemExit):
        view.main(["--depth", str(first), str(second), "--output", str(out)])
    assert not out.exists()
